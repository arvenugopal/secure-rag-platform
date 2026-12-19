from __future__ import annotations

import uuid

import pytest

from ragplatform.config import Settings
from ragplatform.storage.blobs import LocalBlobStore, S3BlobStore
from ragplatform.storage.lexical import bm25_scores, tokenize
from ragplatform.storage.memory import MemoryAnswerCache, MemoryRateLimiter


def test_local_blob_store_roundtrip_and_permissions(tmp_path):
    store = LocalBlobStore(str(tmp_path))
    t, d = uuid.uuid4(), uuid.uuid4()
    store.put(t, d, b"data")
    path = tmp_path / str(t) / f"{d}.bin"
    assert store.get(t, d) == b"data" and oct(path.stat().st_mode)[-3:] == "600"
    store.delete(t, d)
    assert not path.exists()


def test_s3_blob_store_uses_kms_and_tenant_prefix():
    calls = {}

    class FakeS3:
        def put_object(self, **kw):
            calls["put"] = kw

        def get_object(self, **kw):
            import io

            return {"Body": io.BytesIO(b"x")}

        def delete_object(self, **kw):
            calls["delete"] = kw

    t, d = uuid.uuid4(), uuid.uuid4()
    store = S3BlobStore(FakeS3(), "bucket", "alias/rag")
    store.put(t, d, b"x")
    assert calls["put"]["ServerSideEncryption"] == "aws:kms" and calls["put"]["SSEKMSKeyId"] == "alias/rag"
    assert calls["put"]["Key"] == f"tenants/{t}/documents/{d}"
    assert store.get(t, d) == b"x"
    store.delete(t, d)
    assert calls["delete"]["Key"].startswith("tenants/")


def test_token_bucket_refills():
    now = [0.0]
    limiter = MemoryRateLimiter(rate_per_minute=60, burst=2, clock=lambda: now[0])
    assert limiter.allow("k")[0] and limiter.allow("k")[0]
    allowed, retry = limiter.allow("k")
    assert not allowed and retry == pytest.approx(1.0, abs=0.01)
    now[0] = 1.0
    assert limiter.allow("k")[0]
    assert limiter.allow("other")[0]


def test_answer_cache_ttl_and_epoch():
    now = [0.0]
    cache = MemoryAnswerCache(clock=lambda: now[0], max_items=2)
    cache.set("a", "1", 10)
    assert cache.get("a") == "1"
    now[0] = 11
    assert cache.get("a") is None
    cache.set("b", "2", 0)
    assert cache.get("b") is None
    for k in "xyz":
        cache.set(k, k, 100)
    assert cache.get("x") is None and cache.get("z") == "z"
    t = uuid.uuid4()
    cache.bump(t)
    assert cache.epoch(t) == 1


def test_bm25_prefers_matching_documents():
    scores = bm25_scores("card dispute days", ["card dispute within 60 days", "travel allowance", ""])
    assert scores[0] > 0 and scores[1] == 0
    assert tokenize("What is the Card?") == ["card"]


def test_settings_refuse_unsafe_production_config():
    with pytest.raises(ValueError):
        Settings(env="production")
    with pytest.raises(ValueError):
        Settings(api_key_pepper="short")
    ok = Settings(env="production", api_key_pepper="p" * 40, repository_backend="postgres", blob_backend="s3")
    assert ok.provider_chain == ["extractive"]
