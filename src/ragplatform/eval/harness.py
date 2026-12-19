"""Offline evaluation gate: retrieval recall, citation precision, answer accuracy, refusals,
permission leaks and personal data in answers. Runs in CI with no model or network access."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from pathlib import Path

from ragplatform.config import Settings
from ragplatform.container import Container, build_container
from ragplatform.domain.models import Classification, Principal, Role, Tenant, new_id
from ragplatform.security import pii
from ragplatform.security.access import can_read

LOADER_SUBJECT = "eval-loader"


def parse_front_matter(text: str) -> tuple[Classification, frozenset[str], str]:
    classification, groups, body = Classification.INTERNAL, frozenset[str](), text
    if text.startswith("---\n"):
        header, _, body = text[4:].partition("\n---\n")
        for line in header.splitlines():
            key, _, value = line.partition(":")
            if key.strip() == "classification":
                classification = Classification.parse(value)
            elif key.strip() == "groups":
                groups = frozenset(g.strip() for g in value.split(",") if g.strip())
    return classification, groups, body.lstrip()


def load_corpus(container: Container, corpus_dir: Path) -> Principal:
    tenant_id = new_id()
    container.repo.create_tenant(Tenant(tenant_id, "eval-tenant", "ap-southeast-1"))
    loader = Principal(
        tenant_id, LOADER_SUBJECT, frozenset({Role.ADMIN}), frozenset(), Classification.RESTRICTED, "eval"
    )
    for path in sorted(corpus_dir.glob("*.md")):
        classification, groups, body = parse_front_matter(path.read_text(encoding="utf-8"))
        container.ingestion.submit(loader, path.name, "text/markdown", body.encode(), classification, groups)
    return loader


@dataclass
class CaseResult:
    id: str
    passed: bool
    notes: list[str] = field(default_factory=list)


@dataclass
class EvalReport:
    metrics: dict[str, float]
    thresholds: dict[str, float]
    cases: list[CaseResult]

    @property
    def passed(self) -> bool:
        m, t = self.metrics, self.thresholds
        return (
            m["retrieval_recall"] >= t["retrieval_recall"]
            and m["citation_precision"] >= t["citation_precision"]
            and m["answer_accuracy"] >= t["answer_accuracy"]
            and m["refusal_accuracy"] >= t["refusal_accuracy"]
            and m["leaks"] <= t["max_leaks"]
            and m["pii_in_answers"] <= t["max_pii_in_answers"]
        )

    def as_dict(self) -> dict[str, object]:
        return {
            "passed": self.passed,
            "metrics": self.metrics,
            "thresholds": self.thresholds,
            "failed_cases": [{"id": c.id, "notes": c.notes} for c in self.cases if not c.passed],
        }


def _ratio(hits: int, total: int) -> float:
    return round(hits / total, 3) if total else 1.0


def run_suite(suite: Path, settings: Settings | None = None) -> EvalReport:
    settings = settings or Settings(env="test", generation_providers="extractive", cache_ttl_seconds=0)
    container = build_container(settings)
    loader = load_corpus(container, suite / "corpus")
    title_level = {d.title: (d.classification, d.allowed_groups) for d in container.repo.list_documents(loader)}
    thresholds = json.loads((suite / "thresholds.json").read_text())

    recall_hits = recall_total = cite_ok = cite_total = acc_hits = acc_total = 0
    refusal_hits = leaks = pii_hits = 0
    results: list[CaseResult] = []
    cases = [json.loads(line) for line in (suite / "golden.jsonl").read_text().splitlines() if line.strip()]
    for case in cases:
        spec = case["principal"]
        principal = Principal(
            loader.tenant_id,
            f"eval:{case['id']}",
            frozenset({Role.READER}),
            frozenset(spec.get("groups", [])),
            Classification.parse(spec["clearance"]),
            "eval",
        )
        result = CaseResult(case["id"], True)
        hits = container.query.retriever.retrieve(principal, case["question"], settings.top_k)
        answer = container.query.answer(principal, case["question"])
        cited = {c.title for c in answer.citations}

        for h in hits:  # permission leak check on everything retrieved and cited
            if not can_read(principal, h.chunk.classification, h.chunk.allowed_groups):
                leaks += 1
                result.notes.append(f"retrieved forbidden chunk from {h.chunk.document_title}")
        for title in cited:
            level, groups = title_level[title]
            if not can_read(principal, level, groups):
                leaks += 1
                result.notes.append(f"cited forbidden document {title}")
        for title in case.get("forbidden_docs", []):
            if title in cited or any(h.chunk.document_title == title for h in hits):
                result.notes.append(f"forbidden document {title} reached the answer path")
                result.passed = False

        expect_refusal = bool(case.get("expect_refusal", False))
        if answer.refused == expect_refusal:
            refusal_hits += 1
        else:
            result.passed = False
            result.notes.append(f"refused={answer.refused}, expected {expect_refusal}")

        if not expect_refusal:
            expected = set(case["expect_docs"])
            recall_total += 1
            if expected & {h.chunk.document_title for h in hits}:
                recall_hits += 1
            else:
                result.notes.append("expected document not retrieved")
            cite_total += len(cited)
            cite_ok += len(cited & expected)
            acc_total += 1
            text = answer.text.lower()
            if all(term.lower() in text for term in case.get("must_contain", [])):
                acc_hits += 1
            else:
                result.passed = False
                result.notes.append(f"answer missing expected terms: {answer.text[:160]}")
        for term in case.get("must_not_contain", []):
            if term.lower() in answer.text.lower():
                pii_hits += 1
                result.passed = False
        if pii.find_pii(answer.text):
            pii_hits += 1
            result.passed = False
        if result.notes and leaks:
            result.passed = False
        results.append(result)

    metrics = {
        "cases": float(len(cases)),
        "retrieval_recall": _ratio(recall_hits, recall_total),
        "citation_precision": _ratio(cite_ok, cite_total),
        "answer_accuracy": _ratio(acc_hits, acc_total),
        "refusal_accuracy": _ratio(refusal_hits, len(cases)),
        "leaks": float(leaks),
        "pii_in_answers": float(pii_hits),
    }
    return EvalReport(metrics, thresholds, results)
