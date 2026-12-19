"""Query orchestration: guardrails, cache, permission-aware retrieval, generation, verification."""

from __future__ import annotations

import hashlib
import json
import time
from collections.abc import Iterator
from dataclasses import asdict, dataclass

from ragplatform.config import Settings
from ragplatform.domain.errors import GuardrailBlocked
from ragplatform.domain.models import Answer, AuditEvent, Citation, Principal, ScoredChunk, TokenUsage
from ragplatform.generation.gateway import ModelGateway
from ragplatform.generation.grounding import verify
from ragplatform.generation.prompts import SYSTEM_PROMPT, build_user_prompt
from ragplatform.generation.providers import CompletionRequest
from ragplatform.observability import Metrics
from ragplatform.retrieval.hybrid import HybridRetriever, pack_context
from ragplatform.security import injection, pii
from ragplatform.storage.ports import AnswerCache, Repository

REFUSAL_TEXT = "I could not find enough support in the documents you can access to answer that."


@dataclass(frozen=True)
class QueryEvent:
    """One step of a streamed answer (used for Server-Sent Events)."""

    event: str
    data: dict[str, object]


def _snippet(text: str, limit: int = 240) -> str:
    flat = " ".join(text.split())
    return flat if len(flat) <= limit else flat[: limit - 1] + "…"


class QueryService:
    def __init__(
        self,
        settings: Settings,
        repo: Repository,
        retriever: HybridRetriever,
        gateway: ModelGateway,
        cache: AnswerCache,
        metrics: Metrics,
    ) -> None:
        self.settings = settings
        self.repo = repo
        self.retriever = retriever
        self.gateway = gateway
        self.cache = cache
        self.metrics = metrics

    def _cache_key(self, principal: Principal, question: str, top_k: int) -> str:
        # The access fingerprint is part of the key, so a cached answer built from restricted
        # sources is never served to someone with less access.
        raw = "|".join(
            [
                str(principal.tenant_id),
                str(self.cache.epoch(principal.tenant_id)),
                principal.access_fingerprint,
                str(top_k),
                " ".join(question.lower().split()),
            ]
        )
        return "answer:" + hashlib.sha256(raw.encode()).hexdigest()

    def _screen(self, principal: Principal, question: str) -> tuple[str, list[str]]:
        flags: list[str] = []
        question = question.strip()
        if not question or len(question) > self.settings.max_question_chars:
            raise GuardrailBlocked(f"question must be 1-{self.settings.max_question_chars} characters")
        verdict = injection.scan(question)
        if verdict.suspicious:
            self.metrics.inc("guardrail_blocks_total", {"stage": "input"})
            self.repo.record_audit(
                AuditEvent(
                    principal.tenant_id, principal.subject, "query", "-", "blocked", {"rules": ",".join(verdict.rules)}
                )
            )
            raise GuardrailBlocked("the question looks like an attempt to override safety rules")
        redacted, found = pii.redact(question)
        if found:
            flags.append("input_pii_redacted")
        return redacted, flags

    def answer(self, principal: Principal, question: str, top_k: int | None = None) -> Answer:
        result: Answer | None = None
        for event in self.stream(principal, question, top_k):
            if event.event == "answer":
                result = _answer_from_dict(event.data)
        assert result is not None
        return result

    def stream(self, principal: Principal, question: str, top_k: int | None = None) -> Iterator[QueryEvent]:
        started = time.perf_counter()
        k = top_k or self.settings.top_k
        clean_question, flags = self._screen(principal, question)
        key = self._cache_key(principal, clean_question, k)
        cached = self.cache.get(key)
        if cached is not None:
            self.metrics.inc("answer_cache_hits_total")
            data = json.loads(cached)
            data["cached"] = True
            yield QueryEvent("answer", data)
            return

        hits = self.retriever.retrieve(principal, clean_question, k)
        context = pack_context(hits, self.settings.context_token_budget)
        yield QueryEvent(
            "retrieval",
            {
                "sources": [
                    {"index": i + 1, "title": s.chunk.document_title, "page": s.chunk.page}
                    for i, s in enumerate(context)
                ]
            },
        )
        answer = self._generate(principal, clean_question, context, flags)
        payload = _answer_to_dict(answer)
        if not answer.refused or not context:
            self.cache.set(key, json.dumps(payload), self.settings.cache_ttl_seconds)
        self.metrics.observe("query_seconds", time.perf_counter() - started)
        self.metrics.inc("queries_total", {"outcome": "refused" if answer.refused else "answered"})
        self.repo.record_audit(
            AuditEvent(
                principal.tenant_id,
                principal.subject,
                "query",
                "-",
                "refused" if answer.refused else "answered",
                {
                    "sources": ",".join(str(c.document_id) for c in answer.citations),
                    "model": answer.model,
                    "flags": ",".join(answer.guardrail_flags),
                },
            )
        )
        yield QueryEvent("answer", payload)

    def _generate(self, principal: Principal, question: str, context: list[ScoredChunk], flags: list[str]) -> Answer:
        if not context:
            return Answer(REFUSAL_TEXT, [], False, True, "no_accessible_evidence", "none", TokenUsage(), flags)
        sources = [(i + 1, s.chunk.document_title, s.chunk.text) for i, s in enumerate(context)]
        request = CompletionRequest(
            SYSTEM_PROMPT, build_user_prompt(question, sources), question, sources, self.settings.max_output_tokens
        )
        result = self.gateway.complete(principal.tenant_id, request)
        if result.fallbacks:
            flags.append(f"model_fallbacks:{result.fallbacks}")
        raw = result.completion.text.strip()
        model = result.completion.model
        if "INSUFFICIENT_EVIDENCE" in raw:
            return Answer(REFUSAL_TEXT, [], False, True, "model_found_no_answer", model, result.usage, flags)
        report = verify(raw, {i: text for i, _, text in sources}, self.settings.grounding_min_support)
        if not report.grounded:
            self.metrics.inc("guardrail_blocks_total", {"stage": "grounding"})
            flags.append("ungrounded_answer_withheld")
            return Answer(REFUSAL_TEXT, [], False, True, "answer_not_supported_by_sources", model, result.usage, flags)
        if report.supported < report.total:
            flags.append("unsupported_sentences_removed")
        text, leaked = pii.redact(report.text)
        if leaked:
            flags.append("output_pii_redacted")
        by_index = {i + 1: s.chunk for i, s in enumerate(context)}
        citations = [
            Citation(
                n, by_index[n].document_id, by_index[n].document_title, by_index[n].page, _snippet(by_index[n].text)
            )
            for n in report.cited
        ]
        return Answer(text, citations, True, False, None, model, result.usage, flags)


def _answer_to_dict(a: Answer) -> dict[str, object]:
    data = asdict(a)
    data["citations"] = [{**asdict(c), "document_id": str(c.document_id)} for c in a.citations]
    return data


def _answer_from_dict(d: dict[str, object]) -> Answer:
    import uuid

    cites = [
        Citation(
            int(c["index"]),
            uuid.UUID(str(c["document_id"])),
            str(c["title"]),
            c["page"] if c["page"] is None else int(c["page"]),
            str(c["snippet"]),
        )
        for c in d["citations"]  # type: ignore[attr-defined]
    ]
    usage = d["usage"]
    return Answer(
        text=str(d["text"]),
        citations=cites,
        grounded=bool(d["grounded"]),
        refused=bool(d["refused"]),
        refusal_reason=d["refusal_reason"] if d["refusal_reason"] is None else str(d["refusal_reason"]),
        model=str(d["model"]),
        usage=TokenUsage(**usage),  # type: ignore[arg-type]
        guardrail_flags=list(d["guardrail_flags"]),  # type: ignore[call-overload]
        cached=bool(d.get("cached", False)),
    )
