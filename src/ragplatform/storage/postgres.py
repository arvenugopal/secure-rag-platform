"""PostgreSQL + pgvector repository. Every tenant-scoped statement runs inside a transaction
that first sets the RLS session context (tenant, clearance, groups, admin flag)."""

from __future__ import annotations

import json
import re
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from typing import Any

import psycopg
from psycopg.rows import dict_row
from psycopg_pool import ConnectionPool

from ragplatform.domain.models import (
    ApiKeyRecord,
    AuditEvent,
    Chunk,
    Classification,
    Document,
    DocumentStatus,
    Principal,
    Role,
    Tenant,
    TokenUsage,
)
from ragplatform.storage.lexical import tokenize

_SAFE_TERM = re.compile(r"^[a-z0-9]+$")
_SYSTEM = "system"


def _vec(values: list[float] | tuple[float, ...]) -> str:
    return "[" + ",".join(f"{v:.7g}" for v in values) + "]"


def or_tsquery(text: str) -> str | None:
    """Build an OR query from sanitised terms so questions match on any keyword."""
    terms = [t for t in dict.fromkeys(tokenize(text)) if _SAFE_TERM.match(t)][:32]
    return " | ".join(terms) if terms else None


class PostgresRepository:
    def __init__(self, dsn: str, embedding_dim: int = 1024, min_size: int = 1, max_size: int = 10) -> None:
        self.dim = embedding_dim
        self.pool = ConnectionPool(
            dsn, min_size=min_size, max_size=max_size, open=True, kwargs={"row_factory": dict_row, "autocommit": False}
        )

    @contextmanager
    def _tx(
        self,
        tenant_id: uuid.UUID | None,
        clearance: int = -1,
        groups: frozenset[str] = frozenset(),
        admin: bool = False,
    ) -> Iterator[psycopg.Cursor[Any]]:
        with self.pool.connection() as conn, conn.transaction(), conn.cursor() as cur:
            cur.execute(
                "SELECT set_config('app.tenant_id', %s, true), set_config('app.clearance', %s, true),"
                " set_config('app.groups', %s, true), set_config('app.is_admin', %s, true)",
                (
                    str(tenant_id) if tenant_id else "",
                    str(clearance),
                    ",".join(sorted(groups)),
                    "on" if admin else "off",
                ),
            )
            cur.execute("SET LOCAL hnsw.ef_search = 100")
            yield cur

    def _as(self, p: Principal) -> Any:
        return self._tx(p.tenant_id, int(p.clearance), p.groups, p.has_role(Role.ADMIN))

    def _system(self, tenant_id: uuid.UUID) -> Any:
        # Worker and governance writes: tenant-scoped, no content read access granted.
        return self._tx(tenant_id, -1, frozenset(), admin=True)

    def ping(self) -> bool:
        with self.pool.connection() as conn:
            conn.execute("SELECT 1")
        return True

    # ---- tenants and keys -----------------------------------------------------------------
    def create_tenant(self, tenant: Tenant) -> None:
        with self._system(tenant.id) as cur:
            cur.execute(
                "INSERT INTO tenants (id, name, data_region, created_at) VALUES (%s, %s, %s, %s)",
                (tenant.id, tenant.name, tenant.data_region, tenant.created_at),
            )

    def get_tenant(self, tenant_id: uuid.UUID) -> Tenant | None:
        with self._system(tenant_id) as cur:
            cur.execute("SELECT * FROM tenants WHERE id = %s", (tenant_id,))
            row = cur.fetchone()
        return Tenant(row["id"], row["name"], row["data_region"], row["created_at"]) if row else None

    @staticmethod
    def _key(row: dict[str, Any]) -> ApiKeyRecord:
        return ApiKeyRecord(
            row["key_id"],
            row["tenant_id"],
            row["secret_hash"],
            row["subject"],
            frozenset(Role(r) for r in row["roles"]),
            frozenset(row["groups"]),
            Classification(row["clearance"]),
            row["revoked"],
            row["created_at"],
        )

    def save_api_key(self, record: ApiKeyRecord) -> None:
        with self._system(record.tenant_id) as cur:
            cur.execute(
                "INSERT INTO api_keys (key_id, tenant_id, secret_hash, subject, roles, groups, clearance, revoked)"
                " VALUES (%s, %s, %s, %s, %s, %s, %s, %s)",
                (
                    record.key_id,
                    record.tenant_id,
                    record.secret_hash,
                    record.subject,
                    sorted(r.value for r in record.roles),
                    sorted(record.groups),
                    int(record.clearance),
                    record.revoked,
                ),
            )

    def find_api_key(self, key_id: str) -> ApiKeyRecord | None:
        with self._tx(None) as cur:
            cur.execute("SELECT * FROM auth_lookup_api_key(%s)", (key_id,))
            row = cur.fetchone()
        return self._key(row) if row else None

    def list_api_keys(self, tenant_id: uuid.UUID) -> list[ApiKeyRecord]:
        with self._system(tenant_id) as cur:
            cur.execute("SELECT * FROM api_keys ORDER BY created_at")
            return [self._key(r) for r in cur.fetchall()]

    def revoke_api_key(self, tenant_id: uuid.UUID, key_id: str) -> bool:
        with self._system(tenant_id) as cur:
            cur.execute("UPDATE api_keys SET revoked = true WHERE key_id = %s", (key_id,))
            return bool(cur.rowcount == 1)

    # ---- documents ------------------------------------------------------------------------
    @staticmethod
    def _doc(row: dict[str, Any]) -> Document:
        return Document(
            id=row["id"],
            tenant_id=row["tenant_id"],
            title=row["title"],
            media_type=row["media_type"],
            content_sha256=row["content_sha256"],
            classification=Classification(row["classification"]),
            allowed_groups=frozenset(row["allowed_groups"]),
            uploaded_by=row["uploaded_by"],
            status=DocumentStatus(row["status"]),
            error=row["error"],
            chunk_count=row["chunk_count"],
            pii_redactions=row["pii_redactions"],
            quarantined_chunks=row["quarantined_chunks"],
            created_at=row["created_at"],
        )

    def add_document(self, doc: Document) -> None:
        with self._system(doc.tenant_id) as cur:
            cur.execute(
                "INSERT INTO documents (id, tenant_id, title, media_type, content_sha256, classification,"
                " allowed_groups, uploaded_by, status, created_at) VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (
                    doc.id,
                    doc.tenant_id,
                    doc.title,
                    doc.media_type,
                    doc.content_sha256,
                    int(doc.classification),
                    sorted(doc.allowed_groups),
                    doc.uploaded_by,
                    doc.status.value,
                    doc.created_at,
                ),
            )

    def update_document(self, doc: Document) -> None:
        with self._system(doc.tenant_id) as cur:
            cur.execute(
                "UPDATE documents SET status=%s, error=%s, chunk_count=%s, pii_redactions=%s,"
                " quarantined_chunks=%s WHERE id=%s",
                (doc.status.value, doc.error, doc.chunk_count, doc.pii_redactions, doc.quarantined_chunks, doc.id),
            )

    def get_document(self, principal: Principal, doc_id: uuid.UUID) -> Document | None:
        with self._as(principal) as cur:
            cur.execute("SELECT * FROM documents WHERE id = %s", (doc_id,))
            row = cur.fetchone()
        return self._doc(row) if row else None

    def get_document_internal(self, tenant_id: uuid.UUID, doc_id: uuid.UUID) -> Document | None:
        with self._system(tenant_id) as cur:
            cur.execute("SELECT * FROM documents WHERE id = %s", (doc_id,))
            row = cur.fetchone()
        return self._doc(row) if row else None

    def find_document_by_hash(self, tenant_id: uuid.UUID, sha256: str) -> Document | None:
        with self._system(tenant_id) as cur:
            cur.execute("SELECT * FROM documents WHERE content_sha256 = %s", (sha256,))
            row = cur.fetchone()
        return self._doc(row) if row else None

    def list_documents(self, principal: Principal) -> list[Document]:
        with self._as(principal) as cur:
            cur.execute("SELECT * FROM documents ORDER BY created_at DESC LIMIT 500")
            return [self._doc(r) for r in cur.fetchall()]

    def delete_document(self, tenant_id: uuid.UUID, doc_id: uuid.UUID) -> bool:
        with self._system(tenant_id) as cur:
            cur.execute("DELETE FROM chunks WHERE document_id = %s", (doc_id,))
            cur.execute("DELETE FROM documents WHERE id = %s", (doc_id,))
            return bool(cur.rowcount == 1)

    # ---- chunks and retrieval -------------------------------------------------------------
    def add_chunks(self, tenant_id: uuid.UUID, chunks: list[Chunk]) -> None:
        with self._system(tenant_id) as cur:
            cur.executemany(
                "INSERT INTO chunks (id, tenant_id, document_id, document_title, ordinal, page, body, embedding,"
                " classification, allowed_groups, quarantined) VALUES (%s,%s,%s,%s,%s,%s,%s,%s::vector,%s,%s,%s)",
                [
                    (
                        c.id,
                        c.tenant_id,
                        c.document_id,
                        c.document_title,
                        c.ordinal,
                        c.page,
                        c.text,
                        _vec(c.embedding),
                        int(c.classification),
                        sorted(c.allowed_groups),
                        c.quarantined,
                    )
                    for c in chunks
                ],
            )

    @staticmethod
    def _chunk(row: dict[str, Any]) -> Chunk:
        return Chunk(
            id=row["id"],
            tenant_id=row["tenant_id"],
            document_id=row["document_id"],
            document_title=row["document_title"],
            ordinal=row["ordinal"],
            page=row["page"],
            text=row["body"],
            embedding=(),
            classification=Classification(row["classification"]),
            allowed_groups=frozenset(row["allowed_groups"]),
            quarantined=row["quarantined"],
        )

    _COLS = (
        "id, tenant_id, document_id, document_title, ordinal, page, body, classification, allowed_groups, quarantined"
    )

    def dense_search(self, principal: Principal, vector: list[float], k: int) -> list[tuple[Chunk, float]]:
        v = _vec(vector)
        with self._as(principal) as cur:
            cur.execute(
                f"SELECT {self._COLS}, 1 - (embedding <=> %s::vector) AS score FROM chunks"  # noqa: S608
                " WHERE NOT quarantined ORDER BY embedding <=> %s::vector LIMIT %s",
                (v, v, k),
            )
            return [(self._chunk(r), float(r["score"])) for r in cur.fetchall()]

    def lexical_search(self, principal: Principal, text: str, k: int) -> list[tuple[Chunk, float]]:
        query = or_tsquery(text)
        if query is None:
            return []
        with self._as(principal) as cur:
            cur.execute(
                f"SELECT {self._COLS}, ts_rank_cd(body_tsv, q) AS score"  # noqa: S608
                " FROM chunks, to_tsquery('english', %s) q"
                " WHERE NOT quarantined AND body_tsv @@ q ORDER BY score DESC LIMIT %s",
                (query, k),
            )
            return [(self._chunk(r), float(r["score"])) for r in cur.fetchall()]

    # ---- governance -----------------------------------------------------------------------
    def record_audit(self, event: AuditEvent) -> None:
        with self._system(event.tenant_id) as cur:
            cur.execute(
                "INSERT INTO audit_events (tenant_id, actor, action, target, outcome, detail, at)"
                " VALUES (%s,%s,%s,%s,%s,%s,%s)",
                (
                    event.tenant_id,
                    event.actor,
                    event.action,
                    event.target,
                    event.outcome,
                    json.dumps(event.detail),
                    event.at,
                ),
            )

    def list_audit(self, tenant_id: uuid.UUID, limit: int) -> list[AuditEvent]:
        with self._system(tenant_id) as cur:
            cur.execute("SELECT * FROM audit_events ORDER BY at DESC, id DESC LIMIT %s", (limit,))
            return [
                AuditEvent(
                    r["tenant_id"], r["actor"], r["action"], r["target"], r["outcome"], dict(r["detail"]), r["at"]
                )
                for r in cur.fetchall()
            ]

    def add_usage(self, tenant_id: uuid.UUID, model: str, usage: TokenUsage) -> None:
        with self._system(tenant_id) as cur:
            cur.execute(
                "INSERT INTO model_usage (tenant_id, model, input_tokens, output_tokens, cost_usd)"
                " VALUES (%s,%s,%s,%s,%s)",
                (tenant_id, model, usage.input_tokens, usage.output_tokens, usage.cost_usd),
            )

    def month_tokens(self, tenant_id: uuid.UUID) -> int:
        with self._system(tenant_id) as cur:
            cur.execute(
                "SELECT coalesce(sum(input_tokens + output_tokens), 0) AS n FROM model_usage"
                " WHERE at >= date_trunc('month', now())"
            )
            row = cur.fetchone()
        return int(row["n"]) if row else 0

    def usage_by_model(self, tenant_id: uuid.UUID) -> dict[str, TokenUsage]:
        with self._system(tenant_id) as cur:
            cur.execute(
                "SELECT model, sum(input_tokens) AS i, sum(output_tokens) AS o, sum(cost_usd) AS c"
                " FROM model_usage GROUP BY model"
            )
            return {r["model"]: TokenUsage(int(r["i"]), int(r["o"]), float(r["c"])) for r in cur.fetchall()}

    def close(self) -> None:
        self.pool.close()
