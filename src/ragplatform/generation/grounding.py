"""Citation verifier: every sentence must cite a source that actually supports it."""

from __future__ import annotations

import re
from dataclasses import dataclass

from ragplatform.storage.lexical import tokenize

_CITE = re.compile(r"\[(\d{1,2})\]")
# Split after sentence punctuation unless a citation follows, and after a citation that ends one.
_SENT = re.compile(r"(?<=[.!?])\s+(?!\[)|(?<=\])\s+(?=[^\[\s])")


@dataclass(frozen=True)
class GroundingReport:
    text: str
    cited: tuple[int, ...]
    supported: int
    total: int
    grounded: bool


def verify(answer: str, sources: dict[int, str], min_support: float) -> GroundingReport:
    """Keep only sentences whose content words appear in at least one of their cited sources."""
    kept: list[str] = []
    cited: list[int] = []
    sentences = [s.strip() for s in _SENT.split(answer.strip()) if s.strip()]
    total = 0
    for sentence in sentences:
        refs = [int(n) for n in _CITE.findall(sentence)]
        body = _CITE.sub("", sentence)
        words = set(tokenize(body))
        if not words:
            continue
        total += 1
        valid = [r for r in refs if r in sources]
        if not valid:
            continue
        support = max(len(words & set(tokenize(sources[r]))) / len(words) for r in valid)
        if support >= min_support:
            kept.append(sentence)
            cited.extend(r for r in valid if r not in cited)
    grounded = total > 0 and len(kept) / total >= 0.5
    return GroundingReport(" ".join(kept), tuple(cited), len(kept), total, grounded)
