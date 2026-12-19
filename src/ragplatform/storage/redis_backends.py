"""Redis adapters: reliable job queue, distributed token-bucket limiter, tenant-epoch cache."""

from __future__ import annotations

import json
import logging
import time
import uuid
from typing import Any

import redis

from ragplatform.storage.ports import IngestJob, RateLimiter

log = logging.getLogger(__name__)

QUEUE_KEY = "rag:ingest:queue"
INFLIGHT_KEY = "rag:ingest:inflight"

# KEYS[1]=bucket  ARGV: rate_per_sec, burst, now
_TOKEN_BUCKET = """
local data = redis.call('HMGET', KEYS[1], 'tokens', 'ts')
local rate = tonumber(ARGV[1]); local burst = tonumber(ARGV[2]); local now = tonumber(ARGV[3])
local tokens = tonumber(data[1]) or burst
local ts = tonumber(data[2]) or now
tokens = math.min(burst, tokens + (now - ts) * rate)
local allowed = 0
local retry = 0
if tokens >= 1 then tokens = tokens - 1; allowed = 1 else retry = (1 - tokens) / rate end
redis.call('HSET', KEYS[1], 'tokens', tokens, 'ts', now)
redis.call('EXPIRE', KEYS[1], math.ceil(burst / rate) + 60)
return {allowed, tostring(retry)}
"""  # noqa: S105 - a Lua script, not a credential


def _client(url: str, socket_timeout: float = 2.0) -> Any:
    return redis.Redis.from_url(url, decode_responses=True, socket_timeout=socket_timeout, health_check_interval=30)


def _job_json(job: IngestJob) -> str:
    return json.dumps({"tenant_id": str(job.tenant_id), "document_id": str(job.document_id), "attempt": job.attempt})


class RedisJobQueue:
    """LMOVE-based reliable queue: a claimed job stays in the in-flight list until acked."""

    def __init__(self, url: str, max_depth: int = 10_000) -> None:
        self.r = _client(url, socket_timeout=30.0)  # longer than the blocking claim timeout
        self.max_depth = max_depth

    def enqueue(self, job: IngestJob) -> None:
        if self.r.llen(QUEUE_KEY) >= self.max_depth:
            raise RuntimeError("ingestion queue is full")
        self.r.lpush(QUEUE_KEY, _job_json(job))

    def depth(self) -> int:
        return int(self.r.llen(QUEUE_KEY))

    def claim(self, timeout: int = 5) -> IngestJob | None:
        raw = self.r.blmove(QUEUE_KEY, INFLIGHT_KEY, timeout, "RIGHT", "LEFT")
        if raw is None:
            return None
        data = json.loads(raw)
        job = IngestJob(uuid.UUID(data["tenant_id"]), uuid.UUID(data["document_id"]), int(data["attempt"]))
        return job

    def ack(self, job: IngestJob) -> None:
        self.r.lrem(INFLIGHT_KEY, 1, _job_json(job))

    def recover_inflight(self) -> int:
        """On start-up, return jobs a crashed worker left in flight (single-worker-per-start)."""
        moved = 0
        while self.r.lmove(INFLIGHT_KEY, QUEUE_KEY, "RIGHT", "LEFT"):
            moved += 1
        return moved


class RedisRateLimiter:
    def __init__(self, url: str, rate_per_minute: int, burst: int, fallback: RateLimiter) -> None:
        self.r = _client(url)
        self.script = self.r.register_script(_TOKEN_BUCKET)
        self.rate = rate_per_minute / 60.0
        self.burst = burst
        self.fallback = fallback

    def allow(self, key: str) -> tuple[bool, float]:
        try:
            allowed, retry = self.script(keys=[f"rag:rl:{key}"], args=[self.rate, self.burst, time.time()])
            return bool(int(allowed)), float(retry)
        except redis.RedisError:
            log.warning("rate limiter store unavailable; using stricter local limits")
            return self.fallback.allow(key)


class RedisAnswerCache:
    def __init__(self, url: str) -> None:
        self.r = _client(url)

    def epoch(self, tenant_id: uuid.UUID) -> int:
        try:
            return int(self.r.get(f"rag:epoch:{tenant_id}") or 0)
        except redis.RedisError:
            return -1  # cache effectively disabled

    def bump(self, tenant_id: uuid.UUID) -> None:
        self.r.incr(f"rag:epoch:{tenant_id}")

    def get(self, key: str) -> str | None:
        try:
            value = self.r.get(key)
        except redis.RedisError:
            return None
        return str(value) if value is not None else None

    def set(self, key: str, value: str, ttl_seconds: int) -> None:
        if ttl_seconds <= 0:
            return
        try:
            self.r.set(key, value, ex=ttl_seconds)
        except redis.RedisError:
            log.warning("answer cache unavailable")
