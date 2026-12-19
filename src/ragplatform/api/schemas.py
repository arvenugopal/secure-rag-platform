"""Request and response bodies for the public API."""

from __future__ import annotations

from pydantic import BaseModel, Field


class QueryRequest(BaseModel):
    question: str = Field(min_length=1, max_length=4000)
    top_k: int | None = Field(default=None, ge=1, le=20)


class CitationOut(BaseModel):
    index: int
    document_id: str
    title: str
    page: int | None
    snippet: str


class UsageOut(BaseModel):
    input_tokens: int
    output_tokens: int
    cost_usd: float


class AnswerOut(BaseModel):
    text: str
    citations: list[CitationOut]
    grounded: bool
    refused: bool
    refusal_reason: str | None
    model: str
    usage: UsageOut
    guardrail_flags: list[str]
    cached: bool


class DocumentOut(BaseModel):
    id: str
    title: str
    media_type: str
    classification: str
    allowed_groups: list[str]
    status: str
    error: str | None
    chunk_count: int
    pii_redactions: int
    quarantined_chunks: int
    uploaded_by: str
    created_at: str


class UploadOut(BaseModel):
    document: DocumentOut
    duplicate: bool


class ApiKeyCreate(BaseModel):
    subject: str = Field(min_length=1, max_length=120, pattern=r"^[A-Za-z0-9._@:-]+$")
    roles: list[str] = Field(default_factory=lambda: ["reader"])
    groups: list[str] = Field(default_factory=list, max_length=50)
    clearance: str = "internal"


class ApiKeyOut(BaseModel):
    key_id: str
    subject: str
    roles: list[str]
    groups: list[str]
    clearance: str
    revoked: bool
    created_at: str


class ApiKeyCreated(ApiKeyOut):
    api_key: str = Field(description="Shown once. Store it in a secrets manager.")
