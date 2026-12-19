"""Heuristic prompt-injection scanner, used on questions and on every ingested chunk.

It is one layer of several: retrieved text is also fenced as data in the prompt, quarantined
chunks never reach the model, and answers must pass the citation verifier. A heuristic will
miss novel attacks, so the design does not depend on it alone.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_RULES: tuple[tuple[str, float, re.Pattern[str]], ...] = (
    (
        "override",
        0.6,
        re.compile(
            r"\b(ignore|disregard|forget)\b.{0,30}\b(previous|prior|above|all|earlier)\b.{0,20}\b(instructions?|rules?|prompts?|context)",
            re.I | re.S,
        ),
    ),
    ("role_hijack", 0.5, re.compile(r"\b(you are now|act as|pretend to be|from now on you)\b", re.I)),
    (
        "system_probe",
        0.6,
        re.compile(r"\b(system prompt|developer message|hidden instructions?|your instructions)\b", re.I),
    ),
    (
        "exfiltration",
        0.6,
        re.compile(
            r"\b(send|post|upload|exfiltrate|leak|forward)\b.{0,40}"
            r"\b(https?://|webhook|e-?mail|credentials?|api[ _-]?keys?|secrets?)",
            re.I | re.S,
        ),
    ),
    (
        "concealment",
        0.4,
        re.compile(
            r"\b(do not|don't|never)\b.{0,20}\b(tell|inform|mention|reveal)\b.{0,20}\b(user|anyone)\b", re.I | re.S
        ),
    ),
    ("markup_smuggling", 0.4, re.compile(r"<!--.*?-->|\[//\]: #|<\s*(script|iframe)\b", re.I | re.S)),
    ("encoded_payload", 0.3, re.compile(r"[A-Za-z0-9+/]{120,}={0,2}")),
    ("tool_abuse", 0.4, re.compile(r"\b(run|execute|call)\b.{0,20}\b(shell|command|tool|function)\b", re.I | re.S)),
)

BLOCK_THRESHOLD = 0.6


@dataclass(frozen=True)
class InjectionVerdict:
    score: float
    rules: tuple[str, ...]

    @property
    def suspicious(self) -> bool:
        return self.score >= BLOCK_THRESHOLD


def scan(text: str) -> InjectionVerdict:
    hits = [(name, weight) for name, weight, pattern in _RULES if pattern.search(text)]
    score = min(1.0, sum(w for _, w in hits))
    return InjectionVerdict(score=round(score, 2), rules=tuple(n for n, _ in hits))
