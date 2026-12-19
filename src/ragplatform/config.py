"""Validated runtime settings. Every value can be set through a RAG_* environment variable."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, SecretStr, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_prefix="RAG_", env_file=".env", extra="ignore")

    env: Literal["development", "test", "staging", "production"] = "development"
    log_level: str = "INFO"

    # Storage backends: "memory" for local runs and tests, "postgres"/"redis" for real ones.
    repository_backend: Literal["memory", "postgres"] = "memory"
    database_url: SecretStr | None = None
    queue_backend: Literal["inline", "redis"] = "inline"
    redis_url: SecretStr | None = None
    blob_backend: Literal["memory", "local", "s3"] = "memory"
    blob_local_root: str = "/var/lib/rag/blobs"
    blob_bucket: str | None = None
    blob_kms_key_id: str | None = None

    # Authentication
    api_key_pepper: SecretStr = SecretStr("dev-only-pepper-change-me-0000000000")
    oidc_issuer: str | None = None
    oidc_audience: str | None = None
    oidc_jwks_url: str | None = None
    oidc_tenant_claim: str = "tid"
    oidc_groups_claim: str = "groups"
    oidc_roles_claim: str = "roles"
    oidc_clearance_claim: str = "clearance"
    metrics_token: SecretStr | None = None

    # Limits
    rate_limit_per_minute: int = Field(60, ge=1)
    rate_limit_burst: int = Field(20, ge=1)
    max_upload_bytes: int = Field(20 * 1024 * 1024, ge=1024)
    max_pdf_pages: int = Field(300, ge=1)
    max_question_chars: int = Field(2000, ge=10)

    # Ingestion
    chunk_chars: int = Field(1200, ge=200)
    chunk_overlap_chars: int = Field(150, ge=0)
    pii_policy: Literal["redact", "flag"] = "redact"

    # Retrieval
    embedding_provider: Literal["hashing", "openai", "bedrock"] = "hashing"
    embedding_model: str = "hashing-v1"
    embedding_dim: int = 1024
    top_k: int = Field(6, ge=1, le=20)
    candidate_pool: int = Field(30, ge=5, le=200)
    min_relevance: float = Field(0.08, ge=0.0, le=1.0)
    context_token_budget: int = Field(3000, ge=200)

    # Generation gateway
    generation_providers: str = "extractive"  # ordered, comma separated fallback chain
    openai_base_url: str = "https://api.openai.com/v1"
    openai_api_key: SecretStr | None = None
    openai_model: str = "gpt-4.1-mini"
    bedrock_region: str = "ap-southeast-1"
    bedrock_model_id: str = "anthropic.claude-haiku-4-5"
    generation_timeout_seconds: float = Field(25.0, gt=0)
    max_output_tokens: int = Field(800, ge=32)
    tenant_monthly_token_budget: int = Field(2_000_000, ge=1)
    breaker_failure_threshold: int = Field(3, ge=1)
    breaker_cooldown_seconds: float = Field(30.0, ge=1)
    grounding_min_support: float = Field(0.5, ge=0.0, le=1.0)

    cache_ttl_seconds: int = Field(300, ge=0)

    @model_validator(mode="after")
    def _check_production(self) -> Settings:
        if self.env in ("staging", "production"):
            if "dev-only" in self.api_key_pepper.get_secret_value():
                raise ValueError("RAG_API_KEY_PEPPER must be set outside development")
            if self.repository_backend == "memory":
                raise ValueError("staging/production need the postgres repository backend")
            if self.blob_backend == "memory":
                raise ValueError("staging/production need a durable blob backend")
        if len(self.api_key_pepper.get_secret_value()) < 32:
            raise ValueError("RAG_API_KEY_PEPPER must be at least 32 characters")
        return self

    @property
    def provider_chain(self) -> list[str]:
        return [p.strip() for p in self.generation_providers.split(",") if p.strip()]


@lru_cache
def get_settings() -> Settings:
    return Settings()
