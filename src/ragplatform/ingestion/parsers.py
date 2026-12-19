"""Turn uploaded bytes into page-numbered text. Plain text, Markdown and PDF are supported."""

from __future__ import annotations

import io
from dataclasses import dataclass

from ragplatform.domain.errors import PayloadTooLarge, UnsupportedMedia

TEXT_TYPES = {"text/plain", "text/markdown", "text/x-markdown"}
PDF_TYPE = "application/pdf"
SUPPORTED = TEXT_TYPES | {PDF_TYPE}


@dataclass(frozen=True)
class Page:
    number: int | None
    text: str


def sniff_media_type(filename: str, declared: str | None, data: bytes) -> str:
    """Trust the bytes over the client's label: a PDF must start with %PDF."""
    if data.startswith(b"%PDF-"):
        return PDF_TYPE
    lowered = filename.lower()
    if declared == PDF_TYPE or lowered.endswith(".pdf"):
        raise UnsupportedMedia("file is labelled PDF but is not a PDF")
    if lowered.endswith((".md", ".markdown")):
        return "text/markdown"
    if lowered.endswith(".txt") or (declared or "").split(";")[0] in TEXT_TYPES:
        return "text/plain"
    raise UnsupportedMedia(f"unsupported file type for {filename!r}; use .txt, .md or .pdf")


def parse(data: bytes, media_type: str, max_pages: int) -> list[Page]:
    if media_type in TEXT_TYPES:
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError as exc:
            raise UnsupportedMedia("text files must be UTF-8") from exc
        return [Page(None, text.replace("\x00", ""))]
    if media_type == PDF_TYPE:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(data))
        if reader.is_encrypted:
            raise UnsupportedMedia("encrypted PDFs are not accepted")
        if len(reader.pages) > max_pages:
            raise PayloadTooLarge(f"PDF has {len(reader.pages)} pages; limit is {max_pages}")
        return [Page(i + 1, (p.extract_text() or "").replace("\x00", "")) for i, p in enumerate(reader.pages)]
    raise UnsupportedMedia(media_type)
