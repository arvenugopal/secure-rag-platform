"""FastAPI application: HTTP transport only. Business rules live in the services."""

import hmac
import json
import logging
import re
import time
import uuid
from collections.abc import Iterator
from dataclasses import asdict
from pathlib import Path
from typing import Annotated

from fastapi import Depends, FastAPI, File, Form, Header, Request, Response, UploadFile
from fastapi.responses import JSONResponse, PlainTextResponse, RedirectResponse, StreamingResponse
from fastapi.staticfiles import StaticFiles

from ragplatform import __version__
from ragplatform.api.schemas import (
    AnswerOut,
    ApiKeyCreate,
    ApiKeyCreated,
    ApiKeyOut,
    DocumentOut,
    QueryRequest,
    UploadOut,
)
from ragplatform.config import Settings, get_settings
from ragplatform.container import Container, build_container
from ragplatform.domain.errors import NotFound, PermissionDenied, RagError, RateLimited
from ragplatform.domain.models import ApiKeyRecord, AuditEvent, Classification, Document, Principal, Role
from ragplatform.query import _answer_to_dict
from ragplatform.security.auth import generate_api_key, hash_secret

log = logging.getLogger("ragplatform.api")
_REQUEST_ID = re.compile(r"^[A-Za-z0-9-]{8,64}$")
WEB_DIR = Path(__file__).resolve().parent.parent / "web"


def _doc_out(d: Document) -> DocumentOut:
    return DocumentOut(
        id=str(d.id),
        title=d.title,
        media_type=d.media_type,
        classification=d.classification.name.lower(),
        allowed_groups=sorted(d.allowed_groups),
        status=d.status.value,
        error=d.error,
        chunk_count=d.chunk_count,
        pii_redactions=d.pii_redactions,
        quarantined_chunks=d.quarantined_chunks,
        uploaded_by=d.uploaded_by,
        created_at=d.created_at.isoformat(),
    )


def _key_out(k: ApiKeyRecord) -> ApiKeyOut:
    return ApiKeyOut(
        key_id=k.key_id,
        subject=k.subject,
        roles=sorted(r.value for r in k.roles),
        groups=sorted(k.groups),
        clearance=k.clearance.name.lower(),
        revoked=k.revoked,
        created_at=k.created_at.isoformat(),
    )


def _parse_groups(raw: str) -> frozenset[str]:
    groups = frozenset(g.strip() for g in raw.split(",") if g.strip())
    if any(not re.fullmatch(r"[A-Za-z0-9._-]{1,64}", g) for g in groups):
        raise RagError("group names may use letters, digits, dot, dash and underscore")
    return groups


def create_app(container: Container | None = None, settings: Settings | None = None) -> FastAPI:
    c = container or build_container(settings or get_settings())
    app = FastAPI(
        title="Secure RAG Platform",
        version=__version__,
        description="Multi-tenant, permission-aware retrieval augmented generation API.",
    )
    app.state.container = c

    @app.middleware("http")
    async def request_context(request: Request, call_next):  # type: ignore[no-untyped-def]
        incoming = request.headers.get("x-request-id", "")
        request_id = incoming if _REQUEST_ID.match(incoming) else str(uuid.uuid4())
        started = time.perf_counter()
        response: Response = await call_next(request)
        elapsed = (time.perf_counter() - started) * 1000
        response.headers["X-Request-ID"] = request_id
        response.headers["X-Content-Type-Options"] = "nosniff"
        response.headers["Referrer-Policy"] = "no-referrer"
        response.headers["Cache-Control"] = "no-store"
        response.headers["Content-Security-Policy"] = (
            "default-src 'self'; script-src 'self'; style-src 'self'; frame-ancestors 'none'"
        )
        route = request.scope.get("route")
        path = getattr(route, "path", "unmatched")
        c.metrics.inc("http_requests_total", {"route": path, "status": str(response.status_code)})
        log.info(
            "request",
            extra={
                "request_id": request_id,
                "path": path,
                "status": response.status_code,
                "duration_ms": round(elapsed, 1),
            },
        )
        return response

    @app.exception_handler(RagError)
    async def rag_error(_: Request, exc: RagError) -> JSONResponse:
        headers = {}
        if isinstance(exc, RateLimited) and exc.args and len(exc.args) > 1:
            headers["Retry-After"] = str(int(float(exc.args[1])) + 1)
        return JSONResponse(
            {"error": exc.code, "detail": str(exc.args[0]) if exc.args else exc.code},
            status_code=exc.status_code,
            headers=headers,
        )

    def principal(
        x_api_key: Annotated[str | None, Header()] = None,
        authorization: Annotated[str | None, Header()] = None,
    ) -> Principal:
        p = c.authenticator.authenticate(x_api_key, authorization)
        allowed, retry_after = c.limiter.allow(f"{p.tenant_id}:{p.subject}")
        if not allowed:
            c.metrics.inc("rate_limited_total")
            raise RateLimited("rate limit exceeded", retry_after)
        return p

    Caller = Annotated[Principal, Depends(principal)]

    def require(p: Principal, role: Role) -> None:
        if not p.has_role(role):
            raise PermissionDenied(f"this action needs the {role.value} role")

    @app.get("/healthz", include_in_schema=False)
    def healthz() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/readyz", include_in_schema=False)
    def readyz() -> JSONResponse:
        checks = {"repository": _safe(c.repo.ping)}
        ok = all(checks.values())
        return JSONResponse({"ready": ok, "checks": checks}, status_code=200 if ok else 503)

    @app.get("/metrics", include_in_schema=False)
    def metrics(authorization: Annotated[str | None, Header()] = None) -> PlainTextResponse:
        token = c.settings.metrics_token
        expected = f"Bearer {token.get_secret_value()}" if token else ""
        if not expected or not hmac.compare_digest(expected.encode(), (authorization or "").encode()):
            return PlainTextResponse("forbidden\n", status_code=403)
        return PlainTextResponse(c.metrics.render())

    @app.post("/v1/documents", response_model=UploadOut, status_code=202)
    async def upload(
        p: Caller,
        file: Annotated[UploadFile, File()],
        classification: Annotated[str, Form()] = "internal",
        allowed_groups: Annotated[str, Form()] = "",
    ) -> UploadOut:
        data = await file.read(c.settings.max_upload_bytes + 1)
        try:
            label = Classification.parse(classification)
        except KeyError as exc:
            raise RagError("classification must be public, internal, confidential or restricted") from exc
        result = c.ingestion.submit(
            p, file.filename or "upload", file.content_type, data, label, _parse_groups(allowed_groups)
        )
        return UploadOut(document=_doc_out(result.document), duplicate=result.duplicate)

    @app.get("/v1/documents", response_model=list[DocumentOut])
    def list_documents(p: Caller) -> list[DocumentOut]:
        return [_doc_out(d) for d in c.repo.list_documents(p)]

    @app.get("/v1/documents/{doc_id}", response_model=DocumentOut)
    def get_document(p: Caller, doc_id: uuid.UUID) -> DocumentOut:
        doc = c.repo.get_document(p, doc_id)
        if doc is None:
            raise NotFound("document not found")
        return _doc_out(doc)

    @app.delete("/v1/documents/{doc_id}", status_code=204)
    def erase_document(p: Caller, doc_id: uuid.UUID) -> Response:
        if not c.ingestion.erase(p, doc_id):
            raise NotFound("document not found")
        return Response(status_code=204)

    @app.post("/v1/query", response_model=AnswerOut)
    def query(p: Caller, body: QueryRequest, request: Request) -> Response:
        if "text/event-stream" in request.headers.get("accept", ""):
            events = c.query.stream(p, body.question, body.top_k)
            first = next(events)  # run guardrails before the stream starts, so errors stay JSON

            def sse() -> Iterator[bytes]:
                for ev in (first, *events):
                    yield f"event: {ev.event}\ndata: {json.dumps(ev.data)}\n\n".encode()
                yield b"event: done\ndata: {}\n\n"

            return StreamingResponse(sse(), media_type="text/event-stream")
        answer = c.query.answer(p, body.question, body.top_k)
        return JSONResponse(_answer_to_dict(answer))

    @app.get("/v1/admin/audit")
    def audit(p: Caller, limit: int = 100) -> list[dict[str, object]]:
        require(p, Role.ADMIN)
        events = c.repo.list_audit(p.tenant_id, max(1, min(limit, 1000)))
        return [{**asdict(e), "tenant_id": str(e.tenant_id), "at": e.at.isoformat()} for e in events]

    @app.get("/v1/admin/usage")
    def usage(p: Caller) -> dict[str, object]:
        require(p, Role.ADMIN)
        by_model = c.repo.usage_by_model(p.tenant_id)
        return {
            "month_tokens": c.repo.month_tokens(p.tenant_id),
            "monthly_budget": c.settings.tenant_monthly_token_budget,
            "by_model": {m: asdict(u) for m, u in by_model.items()},
        }

    @app.get("/v1/admin/api-keys", response_model=list[ApiKeyOut])
    def list_keys(p: Caller) -> list[ApiKeyOut]:
        require(p, Role.ADMIN)
        return [_key_out(k) for k in c.repo.list_api_keys(p.tenant_id)]

    @app.post("/v1/admin/api-keys", response_model=ApiKeyCreated, status_code=201)
    def create_key(p: Caller, body: ApiKeyCreate) -> ApiKeyCreated:
        require(p, Role.ADMIN)
        try:
            roles = frozenset(Role(r) for r in body.roles)
            clearance = Classification.parse(body.clearance)
        except (KeyError, ValueError) as exc:
            raise RagError("unknown role or clearance") from exc
        if clearance > p.clearance:
            raise PermissionDenied("you cannot issue a key above your own clearance")
        key_id, full = generate_api_key()
        record = ApiKeyRecord(
            key_id,
            p.tenant_id,
            hash_secret(c.settings.api_key_pepper.get_secret_value(), full.split("_", 2)[2]),
            body.subject,
            roles,
            _parse_groups(",".join(body.groups)),
            clearance,
        )
        c.repo.save_api_key(record)
        c.repo.record_audit(
            AuditEvent(p.tenant_id, p.subject, "api_key.create", key_id, "created", {"subject": body.subject})
        )
        return ApiKeyCreated(**_key_out(record).model_dump(), api_key=full)

    @app.delete("/v1/admin/api-keys/{key_id}", status_code=204)
    def revoke_key(p: Caller, key_id: str) -> Response:
        require(p, Role.ADMIN)
        if not c.repo.revoke_api_key(p.tenant_id, key_id):
            raise NotFound("API key not found")
        c.repo.record_audit(AuditEvent(p.tenant_id, p.subject, "api_key.revoke", key_id, "revoked"))
        return Response(status_code=204)

    if WEB_DIR.is_dir():
        app.mount("/app", StaticFiles(directory=WEB_DIR, html=True), name="workspace")

        @app.get("/", include_in_schema=False)
        def root() -> RedirectResponse:
            return RedirectResponse("/app/")

    return app


def _safe(check: object) -> bool:
    try:
        return bool(check())  # type: ignore[operator]
    except Exception:
        return False
