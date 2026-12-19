"""Composition root: builds every adapter from settings in one place."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from ragplatform.config import Settings
from ragplatform.generation.gateway import ModelGateway
from ragplatform.generation.providers import (
    BedrockConverseProvider,
    ExtractiveProvider,
    OpenAICompatibleProvider,
    Provider,
)
from ragplatform.ingestion.pipeline import IngestionService
from ragplatform.observability import Metrics
from ragplatform.query import QueryService
from ragplatform.retrieval.embeddings import (
    BedrockTitanEmbedder,
    Embedder,
    HashingEmbedder,
    OpenAICompatibleEmbedder,
)
from ragplatform.retrieval.hybrid import HybridRetriever
from ragplatform.security.auth import ApiKeyAuthenticator, Authenticator, OidcVerifier, jwks_resolver
from ragplatform.storage.blobs import LocalBlobStore, MemoryBlobStore, S3BlobStore
from ragplatform.storage.memory import InlineQueue, MemoryAnswerCache, MemoryRateLimiter, MemoryRepository
from ragplatform.storage.ports import AnswerCache, BlobStore, JobQueue, RateLimiter, Repository


@dataclass
class Container:
    settings: Settings
    repo: Repository
    blobs: BlobStore
    queue: JobQueue
    cache: AnswerCache
    limiter: RateLimiter
    embedder: Embedder
    gateway: ModelGateway
    ingestion: IngestionService
    query: QueryService
    authenticator: Authenticator
    metrics: Metrics


def _boto3_client(service: str, region: str) -> Any:
    import boto3  # optional dependency: pip install secure-rag-platform[aws]

    return boto3.client(service, region_name=region)


def _secret(value: Any) -> str:
    if value is None:
        raise ValueError("a required secret setting is missing")
    return str(value.get_secret_value())


def build_embedder(s: Settings) -> Embedder:
    if s.embedding_provider == "openai":
        return OpenAICompatibleEmbedder(
            s.openai_base_url, _secret(s.openai_api_key), s.embedding_model, s.embedding_dim
        )
    if s.embedding_provider == "bedrock":
        return BedrockTitanEmbedder(_boto3_client("bedrock-runtime", s.bedrock_region), dim=s.embedding_dim)
    return HashingEmbedder(s.embedding_dim)


def build_providers(s: Settings) -> list[Provider]:
    providers: list[Provider] = []
    for name in s.provider_chain:
        if name == "openai":
            providers.append(
                OpenAICompatibleProvider(
                    s.openai_base_url, _secret(s.openai_api_key), s.openai_model, s.generation_timeout_seconds
                )
            )
        elif name == "bedrock":
            providers.append(
                BedrockConverseProvider(_boto3_client("bedrock-runtime", s.bedrock_region), s.bedrock_model_id)
            )
        elif name == "extractive":
            providers.append(ExtractiveProvider())
        else:
            raise ValueError(f"unknown generation provider {name!r}")
    return providers


def build_container(settings: Settings, **overrides: Any) -> Container:
    s = settings
    metrics = overrides.get("metrics") or Metrics()

    repo: Repository = overrides.get("repo") or _build_repo(s)
    blobs: BlobStore = overrides.get("blobs") or _build_blobs(s)
    cache: AnswerCache
    limiter: RateLimiter
    queue: JobQueue
    if s.queue_backend == "redis" and "queue" not in overrides:
        from ragplatform.storage.redis_backends import RedisAnswerCache, RedisJobQueue, RedisRateLimiter

        redis_url = _secret(s.redis_url)
        queue = RedisJobQueue(redis_url)
        cache = overrides.get("cache") or RedisAnswerCache(redis_url)
        limiter = overrides.get("limiter") or RedisRateLimiter(
            redis_url,
            s.rate_limit_per_minute,
            s.rate_limit_burst,
            fallback=MemoryRateLimiter(max(1, s.rate_limit_per_minute // 6), max(1, s.rate_limit_burst // 4)),
        )
    else:
        queue = overrides.get("queue") or InlineQueue()
        cache = overrides.get("cache") or MemoryAnswerCache()
        limiter = overrides.get("limiter") or MemoryRateLimiter(s.rate_limit_per_minute, s.rate_limit_burst)

    embedder = overrides.get("embedder") or build_embedder(s)
    gateway = ModelGateway(
        overrides.get("providers") or build_providers(s),
        repo,
        s.tenant_monthly_token_budget,
        s.breaker_failure_threshold,
        s.breaker_cooldown_seconds,
    )
    ingestion = IngestionService(s, repo, blobs, queue, embedder, cache)
    if isinstance(queue, InlineQueue):
        queue.handler = ingestion.process
    retriever = HybridRetriever(repo, embedder, s.candidate_pool, s.min_relevance)
    query = QueryService(s, repo, retriever, gateway, cache, metrics)

    oidc = overrides.get("oidc")
    if oidc is None and s.oidc_issuer and s.oidc_audience and s.oidc_jwks_url:
        oidc = OidcVerifier(
            s.oidc_issuer,
            s.oidc_audience,
            jwks_resolver(s.oidc_jwks_url),
            s.oidc_tenant_claim,
            s.oidc_groups_claim,
            s.oidc_roles_claim,
            s.oidc_clearance_claim,
        )
    authenticator = Authenticator(ApiKeyAuthenticator(repo, s.api_key_pepper.get_secret_value()), oidc)
    return Container(s, repo, blobs, queue, cache, limiter, embedder, gateway, ingestion, query, authenticator, metrics)


def _build_repo(s: Settings) -> Repository:
    if s.repository_backend == "postgres":
        from ragplatform.storage.postgres import PostgresRepository

        return PostgresRepository(_secret(s.database_url), s.embedding_dim)
    return MemoryRepository()


def _build_blobs(s: Settings) -> BlobStore:
    if s.blob_backend == "local":
        return LocalBlobStore(s.blob_local_root)
    if s.blob_backend == "s3":
        if not s.blob_bucket:
            raise ValueError("RAG_BLOB_BUCKET is required for the s3 blob backend")
        return S3BlobStore(_boto3_client("s3", s.bedrock_region), s.blob_bucket, s.blob_kms_key_id)
    return MemoryBlobStore()
