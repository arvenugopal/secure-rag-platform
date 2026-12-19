"""Detection and redaction of personal data common in Singapore and Malaysia documents.

Covers e-mail, phone numbers (+65 / +60), Singapore NRIC/FIN (checksum verified), Malaysian
MyKad numbers (date checked) and payment card numbers (Luhn checked). Validators keep false
positives down so ordinary numbers in policies and runbooks are not destroyed.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

_EMAIL = re.compile(r"\b[A-Za-z0-9._%+-]+@[A-Za-z0-9.-]+\.[A-Za-z]{2,}\b")
_PHONE = re.compile(r"(?<!\d)(?:\+65[ -]?[689]\d{3}[ -]?\d{4}|\+?60[ -]?1\d[ -]?\d{3,4}[ -]?\d{4})(?!\d)")
_NRIC = re.compile(r"\b([STFGM])(\d{7})([A-Z])\b", re.IGNORECASE)
_MYKAD = re.compile(r"(?<!\d)(\d{2})(\d{2})(\d{2})-?(\d{2})-?(\d{4})(?!\d)")
_CARD = re.compile(r"(?<!\d)(?:\d[ -]?){12,18}\d(?!\d)")

_WEIGHTS = (2, 7, 6, 5, 4, 3, 2)
_ST = "JZIHGFEDCBA"
_FG = "XWUTRQPNMLK"


def valid_nric(prefix: str, digits: str, check: str) -> bool:
    prefix, check = prefix.upper(), check.upper()
    if prefix == "M":  # newer FIN series: format check only
        return True
    total = sum(w * int(d) for w, d in zip(_WEIGHTS, digits, strict=True))
    if prefix in "TG":
        total += 4
    table = _ST if prefix in "ST" else _FG
    return table[total % 11] == check


def valid_mykad(yy: str, mm: str, dd: str) -> bool:
    return 1 <= int(mm) <= 12 and 1 <= int(dd) <= 31


def luhn_ok(number: str) -> bool:
    digits = [int(c) for c in number if c.isdigit()]
    if not 13 <= len(digits) <= 19:
        return False
    total = 0
    for i, d in enumerate(reversed(digits)):
        if i % 2 == 1:
            d *= 2
            if d > 9:
                d -= 9
        total += d
    return total % 10 == 0


@dataclass(frozen=True)
class PiiFinding:
    kind: str
    start: int
    end: int


def find_pii(text: str) -> list[PiiFinding]:
    found: list[PiiFinding] = []
    found += [PiiFinding("email", m.start(), m.end()) for m in _EMAIL.finditer(text)]
    found += [PiiFinding("phone", m.start(), m.end()) for m in _PHONE.finditer(text)]
    found += [
        PiiFinding("sg_nric", m.start(), m.end())
        for m in _NRIC.finditer(text)
        if valid_nric(m.group(1), m.group(2), m.group(3))
    ]
    found += [
        PiiFinding("my_mykad", m.start(), m.end())
        for m in _MYKAD.finditer(text)
        if valid_mykad(m.group(1), m.group(2), m.group(3))
    ]
    found += [PiiFinding("card", m.start(), m.end()) for m in _CARD.finditer(text) if luhn_ok(m.group())]
    # Drop overlaps, keeping the earliest and then longest match.
    found.sort(key=lambda f: (f.start, -(f.end - f.start)))
    result: list[PiiFinding] = []
    for f in found:
        if not result or f.start >= result[-1].end:
            result.append(f)
    return result


def redact(text: str) -> tuple[str, list[PiiFinding]]:
    findings = find_pii(text)
    out, last = [], 0
    for f in findings:
        out.append(text[last : f.start])
        out.append(f"[REDACTED:{f.kind.upper()}]")
        last = f.end
    out.append(text[last:])
    return "".join(out), findings
