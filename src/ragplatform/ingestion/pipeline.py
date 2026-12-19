"""Ingestion: accept an upload, then (in a worker) parse, screen, redact, chunk and embed it."""

from __future__ import annotations

import hashlib
import logging
import uuid
from dataclasses import dataclass

from ragplatform.config import Settings
from ragplatform.domain.errors import PayloadTooLarge, PermissionDenied
from ragplatform.domain.models import (
    AuditEvent,
    Chunk,
    Classification,
    Document,
    DocumentStatus,
    Principal,
    Role,
    new_id,
)
from ragplatform.ingestion.chunker import chunk_pages
from ragplatform.ingestion.parsers import parse, sniff_media_type
from ragplatform.retrieval.embeddings import Embedder
from ragplatform.security import injection, pii
from ragplatform.storage.ports import AnswerCache, BlobStore, IngestJob, JobQueue, Repository

log = logging.getLogger(__name__)
MAX_ATTEMPTS = 3
EMBED_BATCH = 32


@dataclass(frozen=True)
class UploadResult:
    document: Document
    duplicate: bool


class IngestionService:
    def __init__(
        self,
        settings: Settings,
        repo: Repository,
        blobs: BlobStore,
        queue: JobQueue,
        embedder: Embedder,
        cache: AnswerCache,
    ) -> None:
        self.settings = settings
        self.repo = repo
        self.blobs = blobs
        self.queue = queue
        self.embedder = embedder
        self.cache = cache

    # ---- API side -------------------------------------------------------------------------
    def submit(
        self,
        principal: Principal,
        filename: str,
        declared_type: str | None,
        data: bytes,
        classification: Classification,
        allowed_groups: frozenset[str],
    ) -> UploadResult:
        if not principal.has_role(Role.EDITOR):
            raise PermissionDenied("uploading needs the editor role")
        if classification > principal.clearance:
            raise PermissionDenied("you cannot label a document above your own clearance")
        if len(data) > self.settings.max_upload_bytes:
            raise PayloadTooLarge(f"upload exceeds {self.settings.max_upload_bytes} bytes")
        media_type = sniff_media_type(filename, declared_type, data)
        digest = hashlib.sha256(data).hexdigest()
        existing = self.repo.find_document_by_hash(principal.tenant_id, digest)
        if existing is not None:
            return UploadResult(existing, duplicate=True)
        doc = Document(
            id=new_id(),
            tenant_id=principal.tenant_id,
            title=filename.rsplit("/", 1)[-1][:200],
            media_type=media_type,
            content_sha256=digest,
            classification=classification,
            allowed_groups=allowed_groups,
            uploaded_by=principal.subject,
        )
        self.blobs.put(doc.tenant_id, doc.id, data)
        self.repo.add_document(doc)
        self.repo.record_audit(
            AuditEvent(
                doc.tenant_id,
                principal.subject,
                "document.upload",
                str(doc.id),
                "accepted",
                {"classification": classification.name, "bytes": str(len(data))},
            )
        )
        self.queue.enqueue(IngestJob(doc.tenant_id, doc.id))
        refreshed = self.repo.get_document_internal(doc.tenant_id, doc.id)
        return UploadResult(refreshed or doc, duplicate=False)

    def erase(self, principal: Principal, doc_id: uuid.UUID) -> bool:
        """Right-to-erasure: removes the blob, document, chunks and cached answers."""
        if not principal.has_role(Role.EDITOR):
            raise PermissionDenied("erasing needs the editor role")
        doc = self.repo.get_document(principal, doc_id)
        if doc is None:
            return False
        if not principal.has_role(Role.ADMIN) and doc.uploaded_by != principal.subject:
            raise PermissionDenied("only the uploader or an admin can erase a document")
        self.blobs.delete(doc.tenant_id, doc.id)
        deleted = self.repo.delete_document(doc.tenant_id, doc.id)
        self.cache.bump(doc.tenant_id)
        self.repo.record_audit(
            AuditEvent(
                doc.tenant_id, principal.subject, "document.erase", str(doc.id), "deleted" if deleted else "missing"
            )
        )
        return deleted

    # ---- worker side ----------------------------------------------------------------------
    def process(self, job: IngestJob) -> None:
        doc = self.repo.get_document_internal(job.tenant_id, job.document_id)
        if doc is None or doc.status == DocumentStatus.READY:
            return  # erased meanwhile, or a duplicate delivery
        doc.status = DocumentStatus.PROCESSING
        self.repo.update_document(doc)
        try:
            chunks, redactions, quarantined = self._build_chunks(doc)
            self.repo.add_chunks(doc.tenant_id, chunks)
        except Exception as exc:
            log.warning("ingestion failed", extra={"document_id": str(doc.id), "attempt": job.attempt})
            if job.attempt + 1 < MAX_ATTEMPTS and not isinstance(exc, ValueError | PayloadTooLarge):
                doc.status = DocumentStatus.QUEUED
                self.repo.update_document(doc)
                self.queue.enqueue(IngestJob(job.tenant_id, job.document_id, job.attempt + 1))
                return
            doc.status, doc.error = DocumentStatus.FAILED, type(exc).__name__
            self.repo.update_document(doc)
            self.repo.record_audit(AuditEvent(doc.tenant_id, "worker", "document.ingest", str(doc.id), "failed"))
            return
        doc.status = DocumentStatus.READY
        doc.chunk_count, doc.pii_redactions, doc.quarantined_chunks = len(chunks), redactions, quarantined
        self.repo.update_document(doc)
        self.cache.bump(doc.tenant_id)
        self.repo.record_audit(
            AuditEvent(
                doc.tenant_id,
                "worker",
                "document.ingest",
                str(doc.id),
                "ready",
                {"chunks": str(len(chunks)), "pii_redactions": str(redactions), "quarantined": str(quarantined)},
            )
        )

    def _build_chunks(self, doc: Document) -> tuple[list[Chunk], int, int]:
        pages = parse(self.blobs.get(doc.tenant_id, doc.id), doc.media_type, self.settings.max_pdf_pages)
        pieces = chunk_pages(pages, self.settings.chunk_chars, self.settings.chunk_overlap_chars)
        if not pieces:
            raise ValueError("document has no extractable text")
        texts, flags, redactions = [], [], 0
        for piece in pieces:
            text = piece.text
            if self.settings.pii_policy == "redact":
                text, found = pii.redact(text)
                redactions += len(found)
            texts.append(text)
            flags.append(injection.scan(text).suspicious)
        vectors: list[list[float]] = []
        for i in range(0, len(texts), EMBED_BATCH):
            vectors.extend(self.embedder.embed(texts[i : i + EMBED_BATCH]))
        chunks = [
            Chunk(
                id=new_id(),
                tenant_id=doc.tenant_id,
                document_id=doc.id,
                document_title=doc.title,
                ordinal=i,
                page=piece.page,
                text=text,
                embedding=tuple(vec),
                classification=doc.classification,
                allowed_groups=doc.allowed_groups,
                quarantined=flag,
            )
            for i, (piece, text, vec, flag) in enumerate(zip(pieces, texts, vectors, flags, strict=True))
        ]
        return chunks, redactions, sum(flags)
