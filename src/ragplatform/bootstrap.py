"""Operator actions that sit outside the tenant API: creating tenants and their first admin key."""

from __future__ import annotations

from ragplatform.domain.models import ApiKeyRecord, AuditEvent, Classification, Role, Tenant, new_id
from ragplatform.security.auth import generate_api_key, hash_secret
from ragplatform.storage.ports import Repository


def issue_key(
    repo: Repository,
    pepper: str,
    tenant: Tenant,
    subject: str,
    roles: set[Role],
    groups: set[str],
    clearance: Classification,
) -> str:
    key_id, full = generate_api_key()
    repo.save_api_key(
        ApiKeyRecord(
            key_id,
            tenant.id,
            hash_secret(pepper, full.split("_", 2)[2]),
            subject,
            frozenset(roles),
            frozenset(groups),
            clearance,
        )
    )
    repo.record_audit(AuditEvent(tenant.id, "operator", "api_key.create", key_id, "created", {"subject": subject}))
    return full


def create_tenant(repo: Repository, pepper: str, name: str, data_region: str) -> tuple[Tenant, str]:
    """Create a tenant and return it with a one-time admin API key."""
    tenant = Tenant(new_id(), name, data_region)
    repo.create_tenant(tenant)
    key = issue_key(repo, pepper, tenant, "tenant-admin", {Role.ADMIN}, set(), Classification.RESTRICTED)
    return tenant, key
