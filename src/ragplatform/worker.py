"""Ingestion worker process: `python -m ragplatform.worker` (used with the Redis queue)."""

from __future__ import annotations

import logging
import signal
import sys
import time

import redis

from ragplatform.config import get_settings
from ragplatform.container import build_container
from ragplatform.observability import configure_logging

log = logging.getLogger("ragplatform.worker")


def main() -> int:
    settings = get_settings()
    configure_logging(settings.log_level)
    container = build_container(settings)
    from ragplatform.storage.redis_backends import RedisJobQueue

    queue = container.queue
    if not isinstance(queue, RedisJobQueue):
        log.error("the worker needs RAG_QUEUE_BACKEND=redis")
        return 2
    running = True

    def stop(*_: object) -> None:
        nonlocal running
        running = False

    signal.signal(signal.SIGTERM, stop)
    signal.signal(signal.SIGINT, stop)
    queue.recover_inflight()
    log.info("worker started")
    while running:
        try:
            job = queue.claim(timeout=5)
        except redis.RedisError:
            log.warning("queue unavailable; retrying")
            time.sleep(2)
            continue
        if job is None:
            continue
        try:
            container.ingestion.process(job)
        finally:
            queue.ack(job)
    log.info("worker stopped")
    return 0


if __name__ == "__main__":
    sys.exit(main())
