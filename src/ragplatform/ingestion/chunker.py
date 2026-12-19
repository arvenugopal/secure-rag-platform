"""Structure-aware chunking: keeps paragraphs and headings together, never splits a page."""

from __future__ import annotations

import re
from dataclasses import dataclass

from ragplatform.ingestion.parsers import Page

_SENTENCE = re.compile(r"(?<=[.!?])\s+(?=[A-Z0-9\[(])")
_HEADING = re.compile(r"^\s{0,3}#{1,6}\s+(.*)$")


@dataclass(frozen=True)
class TextChunk:
    page: int | None
    text: str
    heading: str | None


def _paragraphs(text: str) -> list[str]:
    return [p.strip() for p in re.split(r"\n\s*\n", text) if p.strip()]


def _split_long(paragraph: str, max_chars: int) -> list[str]:
    if len(paragraph) <= max_chars:
        return [paragraph]
    parts: list[str] = []
    current = ""
    for sentence in _SENTENCE.split(paragraph):
        while len(sentence) > max_chars:  # one enormous sentence: hard wrap
            parts.append(sentence[:max_chars])
            sentence = sentence[max_chars:]
        if current and len(current) + len(sentence) + 1 > max_chars:
            parts.append(current)
            current = sentence
        else:
            current = f"{current} {sentence}".strip()
    if current:
        parts.append(current)
    return parts


def chunk_pages(pages: list[Page], max_chars: int, overlap_chars: int) -> list[TextChunk]:
    chunks: list[TextChunk] = []
    for page in pages:
        heading: str | None = None
        buffer: list[str] = []

        def flush(buf: list[str], head: str | None, page_no: int | None = page.number) -> None:
            body = "\n\n".join(buf).strip()
            if body:
                prefix = f"{head}\n\n" if head and not body.startswith(head) else ""
                chunks.append(TextChunk(page_no, prefix + body, head))

        for para in _paragraphs(page.text):
            match = _HEADING.match(para.splitlines()[0])
            if match:
                flush(buffer, heading)
                buffer = []
                heading = match.group(1).strip()
                rest = "\n".join(para.splitlines()[1:]).strip()
                if not rest:
                    continue
                para = rest
            for piece in _split_long(para, max_chars):
                size = sum(len(b) + 2 for b in buffer)
                if buffer and size + len(piece) > max_chars:
                    flush(buffer, heading)
                    tail = buffer[-1][-overlap_chars:] if overlap_chars else ""
                    buffer = [tail.lstrip()] if tail.strip() else []
                buffer.append(piece)
        flush(buffer, heading)
    return chunks
