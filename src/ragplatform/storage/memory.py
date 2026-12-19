"""In-memory adapters. Thread-safe, used for local development and the test suite."""

from __future__ import annotations

import math
import threading
import time
import uuid
from collections import defaultdict, deque
from collections.abc import Callable
from dataclasses import replace
from datetime import datetime

from ragplatform.domain.models import (
    ApiKeyRecord,
    AuditEvent,
    Chunk,
    Document,
    Principal,
    Tenant,
    TokenUsage,
    utcnow,
)
from ragplatform.security.access import can_read, can_see_metadata
from ragplatform.storage.lexical import bm25_scores
from ragplatform.storage.ports import IngestJob


def _cosine(a: list[float] | tuple[float, ...], b: list[float] | tuple[float, ...]) -> float:
    dot = sum(x * y for x, y in zip(a, b, strict=False))
    na = math.sqrt(sum(x * x for x in a))
    nb = math.sqrt(sum(y * y for y in b))
    return dot / (na * nb) if na and nb else 0.0


class MemoryRepository:
    def __init__(self) -> None:
        self._lock = threading.RLock()
        self.tenants: dict[uuid.UUID, Tenant] = {}
        self.keys: dict[str, ApiKeyRecord] = {}
        self.documents: dict[uuid.UUID, Document] = {}
        self.chunks: dict[uuid.UUID, list[Chunk]] = defaultdict(list)
        self.audit: list[AuditEvent] = []
        self.usage: list[tuple[uuid.UUID, str, TokenUsage, datetime]] = []

    def ping(self) -> bool:
        return True

    def create_tenant(self, tenant: Tenant) -> None:
        with self._lock:
            self.tenants[tenant.id] = tenant

    def get_tenant(self, tenant_id: uuid.UUID) -> Tenant | None:
        return self.tenants.get(tenant_id)

    def save_api_key(self, record: ApiKeyRecord) -> None:
        with self._lock:
            self.keys[record.key_id] = record

    def find_api_key(self, key_id: str) -> ApiKeyRecord | None:
        return self.keys.get(key_id)

    def list_api_keys(self, tenant_id: uuid.UUID) -> list[ApiKeyRecord]:
        return [k for k in self.keys.values() if k.tenant_id == tenant_id]

    def revoke_api_key(self, tenant_id: uuid.UUID, key_id: str) -> bool:
        with self._lock:
            rec = self.keys.get(key_id)
            if rec is None or rec.tenant_id != tenant_id:
                return False
            self.keys[key_id] = replace(rec, revoked=True)
            return True

    def add_document(self, doc: Document) -> None:
        with self._lock:
            self.documents[doc.id] = doc

    def update_document(self, doc: Document) -> None:
        with self._lock:
            if doc.id in self.documents:
                self.documents[doc.id] = doc

    def get_document(self, principal: Principal, doc_id: uuid.UUID) -> Document | None:
        doc = self.documents.get(doc_id)
        if doc is None or doc.tenant_id != principal.tenant_id:
            return None
        return doc if can_see_metadata(principal, doc.classification, doc.allowed_groups) else None

    def get_document_internal(self, tenant_id: uuid.UUID, doc_id: uuid.UUID) -> Document | None:
        doc = self.documents.get(doc_id)
        return doc if doc and doc.tenant_id == tenant_id else None

    def find_document_by_hash(self, tenant_id: uuid.UUID, sha256: str) -> Document | None:
        return next(
            (d for d in self.documents.values() if d.tenant_id == tenant_id and d.content_sha256 == sha256),
            None,
        )

    def list_documents(self, principal: Principal) -> list[Document]:
        return sorted(
            (
                d
                for d in self.documents.values()
                if d.tenant_id == principal.tenant_id
                and can_see_metadata(principal, d.classification, d.allowed_groups)
            ),
            key=lambda d: d.created_at,
            reverse=True,
        )

    def delete_document(self, tenant_id: uuid.UUID, doc_id: uuid.UUID) -> bool:
        with self._lock:
            doc = self.documents.get(doc_id)
            if doc is None or doc.tenant_id != tenant_id:
                return False
            del self.documents[doc_id]
            self.chunks.pop(doc_id, None)
            return True

    def add_chunks(self, tenant_id: uuid.UUID, chunks: list[Chunk]) -> None:
        with self._lock:
            for c in chunks:
                if c.tenant_id != tenant_id:
                    raise ValueError("chunk tenant mismatch")
                self.chunks[c.document_id].append(c)

    def _visible(self, principal: Principal) -> list[Chunk]:
        return [
            c
            for doc_chunks in self.chunks.values()
            for c in doc_chunks
            if c.tenant_id == principal.tenant_id
            and not c.quarantined
            and can_read(principal, c.classification, c.allowed_groups)
        ]

    def dense_search(self, principal: Principal, vector: list[float], k: int) -> list[tuple[Chunk, float]]:
        scored = [(c, _cosine(vector, c.embedding)) for c in self._visible(principal)]
        return sorted(scored, key=lambda x: x[1], reverse=True)[:k]

    def lexical_search(self, principal: Principal, text: str, k: int) -> list[tuple[Chunk, float]]:
        visible = self._visible(principal)
        scores = bm25_scores(text, [c.text for c in visible])
        ranked = sorted(zip(visible, scores, strict=True), key=lambda x: x[1], reverse=True)
        return [(c, s) for c, s in ranked if s > 0][:k]

    def record_audit(self, event: AuditEvent) -> None:
        with self._lock:
            self.audit.append(event)

    def list_audit(self, tenant_id: uuid.UUID, limit: int) -> list[AuditEvent]:
        return [e for e in reversed(self.audit) if e.tenant_id == tenant_id][:limit]

    def add_usage(self, tenant_id: uuid.UUID, model: str, usage: TokenUsage) -> None:
        with self._lock:
            self.usage.append((tenant_id, model, usage, utcnow()))

    def month_tokens(self, tenant_id: uuid.UUID) -> int:
        now = utcnow()
        return sum(
            u.input_tokens + u.output_tokens
            for t, _, u, at in self.usage
            if t == tenant_id and (at.year, at.month) == (now.year, now.month)
        )

    def usage_by_model(self, tenant_id: uuid.UUID) -> dict[str, TokenUsage]:
        out: dict[str, TokenUsage] = {}
        for t, model, u, _ in self.usage:
            if t != tenant_id:
                continue
            prev = out.get(model, TokenUsage())
            out[model] = TokenUsage(
                prev.input_tokens + u.input_tokens,
                prev.output_tokens + u.output_tokens,
                round(prev.cost_usd + u.cost_usd, 6),
            )
        return out


class InlineQueue:
    """Runs each job immediately in the caller's thread. For development and tests."""

    def __init__(self) -> None:
        self.handler: Callable[[IngestJob], None] | None = None
        self.processed = 0

    def enqueue(self, job: IngestJob) -> None:
        if self.handler is None:
            raise RuntimeError("no job handler registered")
        self.handler(job)
        self.processed += 1

    def depth(self) -> int:
        return 0


class MemoryRateLimiter:
    """Token bucket per key: `rate_per_minute` sustained, `burst` peak."""

    def __init__(self, rate_per_minute: int, burst: int, clock: Callable[[], float] = time.monotonic) -> None:
        self.rate = rate_per_minute / 60.0
        self.burst = float(burst)
        self._clock = clock
        self._buckets: dict[str, tuple[float, float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str) -> tuple[bool, float]:
        now = self._clock()
        with self._lock:
            tokens, last = self._buckets.get(key, (self.burst, now))
            tokens = min(self.burst, tokens + (now - last) * self.rate)
            if tokens >= 1.0:
                self._buckets[key] = (tokens - 1.0, now)
                return True, 0.0
            self._buckets[key] = (tokens, now)
            return False, round((1.0 - tokens) / self.rate, 2)


class MemoryAnswerCache:
    def __init__(self, clock: Callable[[], float] = time.monotonic, max_items: int = 2048) -> None:
        self._clock = clock
        self._epochs: dict[uuid.UUID, int] = defaultdict(int)
        self._items: dict[str, tuple[str, float]] = {}
        self._order: deque[str] = deque()
        self._max = max_items
        self._lock = threading.Lock()

    def epoch(self, tenant_id: uuid.UUID) -> int:
        return self._epochs[tenant_id]

    def bump(self, tenant_id: uuid.UUID) -> None:
        with self._lock:
            self._epochs[tenant_id] += 1

    def get(self, key: str) -> str | None:
        item = self._items.get(key)
        if item is None or item[1] < self._clock():
            return None
        return item[0]

    def set(self, key: str, value: str, ttl_seconds: int) -> None:
        if ttl_seconds <= 0:
            return
        with self._lock:
            self._items[key] = (value, self._clock() + ttl_seconds)
            self._order.append(key)
            while len(self._order) > self._max:
                self._items.pop(self._order.popleft(), None)
