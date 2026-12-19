"""Core domain types. Pure data: no I/O and no framework imports."""

from __future__ import annotations

import uuid
from dataclasses import dataclass, field
from datetime import UTC, datetime
from enum import IntEnum, StrEnum


def utcnow() -> datetime:
    return datetime.now(UTC)


def new_id() -> uuid.UUID:
    return uuid.uuid4()


class Classification(IntEnum):
    """Sensitivity label. A principal reads a document only when clearance >= label."""

    PUBLIC = 0
    INTERNAL = 1
    CONFIDENTIAL = 2
    RESTRICTED = 3

    @classmethod
    def parse(cls, value: str | int) -> Classification:
        if isinstance(value, int):
            return cls(value)
        return cls[value.strip().upper()]


class Role(StrEnum):
    READER = "reader"
    EDITOR = "editor"
    ADMIN = "admin"


class DocumentStatus(StrEnum):
    QUEUED = "queued"
    PROCESSING = "processing"
    READY = "ready"
    FAILED = "failed"


@dataclass(frozen=True)
class Tenant:
    id: uuid.UUID
    name: str
    data_region: str
    created_at: datetime = field(default_factory=utcnow)


@dataclass(frozen=True)
class Principal:
    """Who is calling, resolved from an API key or an OIDC token."""

    tenant_id: uuid.UUID
    subject: str
    roles: frozenset[Role]
    groups: frozenset[str]
    clearance: Classification
    auth_method: str

    def has_role(self, role: Role) -> bool:
        order = [Role.READER, Role.EDITOR, Role.ADMIN]
        return any(order.index(r) >= order.index(role) for r in self.roles)

    @property
    def access_fingerprint(self) -> str:
        """Stable summary of what this principal may read. Used to scope the answer cache."""
        return f"{int(self.clearance)}:{','.join(sorted(self.groups))}"


@dataclass(frozen=True)
class ApiKeyRecord:
    key_id: str
    tenant_id: uuid.UUID
    secret_hash: str
    subject: str
    roles: frozenset[Role]
    groups: frozenset[str]
    clearance: Classification
    revoked: bool = False
    created_at: datetime = field(default_factory=utcnow)


@dataclass
class Document:
    id: uuid.UUID
    tenant_id: uuid.UUID
    title: str
    media_type: str
    content_sha256: str
    classification: Classification
    allowed_groups: frozenset[str]
    uploaded_by: str
    status: DocumentStatus = DocumentStatus.QUEUED
    error: str | None = None
    chunk_count: int = 0
    pii_redactions: int = 0
    quarantined_chunks: int = 0
    created_at: datetime = field(default_factory=utcnow)


@dataclass(frozen=True)
class Chunk:
    id: uuid.UUID
    tenant_id: uuid.UUID
    document_id: uuid.UUID
    document_title: str
    ordinal: int
    page: int | None
    text: str
    embedding: tuple[float, ...]
    classification: Classification
    allowed_groups: frozenset[str]
    quarantined: bool = False


@dataclass(frozen=True)
class ScoredChunk:
    chunk: Chunk
    score: float
    dense_score: float | None = None
    lexical_score: float | None = None


@dataclass(frozen=True)
class Citation:
    index: int
    document_id: uuid.UUID
    title: str
    page: int | None
    snippet: str


@dataclass(frozen=True)
class TokenUsage:
    input_tokens: int = 0
    output_tokens: int = 0
    cost_usd: float = 0.0


@dataclass
class Answer:
    text: str
    citations: list[Citation]
    grounded: bool
    refused: bool
    refusal_reason: str | None
    model: str
    usage: TokenUsage
    guardrail_flags: list[str] = field(default_factory=list)
    cached: bool = False


@dataclass(frozen=True)
class AuditEvent:
    tenant_id: uuid.UUID
    actor: str
    action: str
    target: str
    outcome: str
    detail: dict[str, str] = field(default_factory=dict)
    at: datetime = field(default_factory=utcnow)
