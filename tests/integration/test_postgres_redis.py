"""Integration tests against real PostgreSQL (pgvector, RLS) and Redis.

Set RAG_TEST_DATABASE_URL (the app role, not the table owner) and RAG_TEST_REDIS_URL. CI runs
these against service containers after applying migrations as the owner.
"""

from __future__ import annotations

import os
import time
import uuid
from pathlib import Path

import pytest

from ragplatform.config import Settings
from ragplatform.domain.models import (
    Chunk,
    Classification,
    Document,
    Principal,
    Role,
    Tenant,
    new_id,
)
from ragplatform.retrieval.embeddings import HashingEmbedder

pytestmark = pytest.mark.integration
DB = os.environ.get("RAG_TEST_DATABASE_URL")
REDIS = os.environ.get("RAG_TEST_REDIS_URL")
needs_db = pytest.mark.skipif(not DB, reason="RAG_TEST_DATABASE_URL not set")
needs_redis = pytest.mark.skipif(not REDIS, reason="RAG_TEST_REDIS_URL not set")
EMB = HashingEmbedder(1024)


@pytest.fixture(scope="module")
def repo():
    from ragplatform.storage.postgres import PostgresRepository

    r = PostgresRepository(DB, 1024)  # type: ignore[arg-type]
    yield r
    r.close()


def _tenant(repo) -> Tenant:
    t = Tenant(new_id(), f"t-{uuid.uuid4().hex[:6]}", "ap-southeast-1")
    repo.create_tenant(t)
    return t


def _doc(repo, tenant: Tenant, title: str, text: str, label: Classification, groups: frozenset[str] = frozenset()):
    doc = Document(new_id(), tenant.id, title, "text/plain", uuid.uuid4().hex * 2, label, groups, "loader")
    repo.add_document(doc)
    repo.add_chunks(
        tenant.id,
        [Chunk(new_id(), tenant.id, doc.id, title, 0, None, text, tuple(EMB.embed([text])[0]), label, groups)],
    )
    return doc


def _p(tenant, clearance=Classification.INTERNAL, groups=(), roles=(Role.READER,)) -> Principal:
    return Principal(tenant.id, "u", frozenset(roles), frozenset(groups), clearance, "test")


@needs_db
def test_rls_isolates_tenants(repo):
    a, b = _tenant(repo), _tenant(repo)
    _doc(repo, a, "a.txt", "card dispute window is sixty days", Classification.INTERNAL)
    _doc(repo, b, "b.txt", "card dispute window is ninety days", Classification.INTERNAL)
    hits = repo.lexical_search(_p(a), "card dispute window", 10)
    assert [c.document_title for c, _ in hits] == ["a.txt"]
    dense = repo.dense_search(_p(b), EMB.embed(["card dispute window"])[0], 10)
    assert {c.document_title for c, _ in dense} == {"b.txt"}
    assert [d.title for d in repo.list_documents(_p(a))] == ["a.txt"]


@needs_db
def test_rls_enforces_clearance_and_groups(repo):
    t = _tenant(repo)
    _doc(repo, t, "public.txt", "branch opening hours policy", Classification.PUBLIC)
    _doc(repo, t, "aml.txt", "aml escalation policy threshold", Classification.CONFIDENTIAL, frozenset({"compliance"}))
    teller = _p(t, Classification.INTERNAL, {"retail"})
    analyst = _p(t, Classification.CONFIDENTIAL, {"compliance"})
    wrong_group = _p(t, Classification.RESTRICTED, {"retail"})
    assert {c.document_title for c, _ in repo.lexical_search(teller, "policy", 10)} == {"public.txt"}
    assert {c.document_title for c, _ in repo.lexical_search(analyst, "policy", 10)} == {"public.txt", "aml.txt"}
    assert {c.document_title for c, _ in repo.lexical_search(wrong_group, "policy", 10)} == {"public.txt"}


@needs_db
def test_admin_metadata_without_content(repo):
    t = _tenant(repo)
    doc = _doc(repo, t, "bonus.txt", "executive bonus pool", Classification.RESTRICTED, frozenset({"exec"}))
    admin = _p(t, Classification.INTERNAL, roles=(Role.ADMIN,))
    assert repo.get_document(admin, doc.id) is not None
    assert repo.lexical_search(admin, "executive bonus", 10) == []


@needs_db
def test_raw_sql_without_context_sees_nothing(repo):
    t = _tenant(repo)
    _doc(repo, t, "x.txt", "some text", Classification.PUBLIC)
    with repo.pool.connection() as conn:
        row = conn.execute("SELECT count(*) AS n FROM chunks").fetchone()
        assert row["n"] == 0
        row = conn.execute("SELECT count(*) AS n FROM documents").fetchone()
        assert row["n"] == 0


@needs_db
def test_api_key_lookup_usage_audit_and_erasure(repo):
    from ragplatform.bootstrap import create_tenant
    from ragplatform.security.auth import ApiKeyAuthenticator

    pepper = "p" * 40
    tenant, key = create_tenant(repo, pepper, "Bank", "ap-southeast-1")
    principal = ApiKeyAuthenticator(repo, pepper).authenticate(key)
    assert principal.tenant_id == tenant.id and principal.has_role(Role.ADMIN)
    from ragplatform.domain.models import TokenUsage

    repo.add_usage(tenant.id, "m", TokenUsage(10, 5, 0.01))
    assert repo.month_tokens(tenant.id) == 15
    assert repo.list_audit(tenant.id, 10)[0].action == "api_key.create"
    doc = _doc(repo, tenant, "del.txt", "erase this document", Classification.PUBLIC)
    assert repo.delete_document(tenant.id, doc.id)
    assert repo.get_document_internal(tenant.id, doc.id) is None


@needs_db
def test_eval_suite_passes_on_postgres():
    from ragplatform.eval.harness import run_suite

    settings = Settings(env="test", repository_backend="postgres", database_url=DB, cache_ttl_seconds=0)
    report = run_suite(Path(__file__).resolve().parents[2] / "eval", settings)
    assert report.passed, report.as_dict()


@needs_redis
def test_redis_queue_limiter_cache():
    import redis

    from ragplatform.storage.memory import MemoryRateLimiter
    from ragplatform.storage.ports import IngestJob
    from ragplatform.storage.redis_backends import RedisAnswerCache, RedisJobQueue, RedisRateLimiter

    redis.Redis.from_url(REDIS).flushdb()  # type: ignore[arg-type]
    q = RedisJobQueue(REDIS)  # type: ignore[arg-type]
    job = IngestJob(uuid.uuid4(), uuid.uuid4())
    q.enqueue(job)
    assert q.depth() == 1
    claimed = q.claim(timeout=1)
    assert claimed == job and q.depth() == 0
    assert q.recover_inflight() == 1  # a crash before ack puts the job back
    q.ack(q.claim(timeout=1))  # type: ignore[arg-type]
    assert q.recover_inflight() == 0

    limiter = RedisRateLimiter(REDIS, 60, 2, fallback=MemoryRateLimiter(1, 1))  # type: ignore[arg-type]
    key = f"k-{time.time()}"
    assert [limiter.allow(key)[0] for _ in range(3)] == [True, True, False]

    cache = RedisAnswerCache(REDIS)  # type: ignore[arg-type]
    t = uuid.uuid4()
    assert cache.epoch(t) == 0
    cache.bump(t)
    assert cache.epoch(t) == 1
    cache.set("answer:x", "v", 30)
    assert cache.get("answer:x") == "v"


def test_redis_limiter_falls_back_when_store_is_down():
    from ragplatform.storage.memory import MemoryRateLimiter
    from ragplatform.storage.redis_backends import RedisRateLimiter

    limiter = RedisRateLimiter("redis://127.0.0.1:1/0", 60, 5, fallback=MemoryRateLimiter(60, 1))
    assert limiter.allow("x") == (True, 0.0)
    assert limiter.allow("x")[0] is False
