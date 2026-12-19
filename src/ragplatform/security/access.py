"""Attribute-based access rules for documents and chunks.

The same rule is enforced twice: here (memory backend, cache scoping, tests) and in the
PostgreSQL row-level security policies in migrations/001_init.sql. Tests check both agree.
"""

from __future__ import annotations

from collections.abc import Iterable

from ragplatform.domain.models import Classification, Principal, Role


def can_read(principal: Principal, classification: Classification, groups: Iterable[str]) -> bool:
    """Content access: clearance must cover the label, and group lists must intersect.

    Admins get no bypass here. Managing a document is not the same as being cleared to read it.
    """
    if principal.clearance < classification:
        return False
    allowed = frozenset(groups)
    return not allowed or bool(allowed & principal.groups)


def can_see_metadata(principal: Principal, classification: Classification, groups: Iterable[str]) -> bool:
    """Metadata access (title, status). Admins see all documents of their own tenant."""
    return principal.has_role(Role.ADMIN) or can_read(principal, classification, groups)
