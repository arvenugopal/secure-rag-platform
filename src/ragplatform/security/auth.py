"""Authentication: hashed API keys for services, OIDC bearer tokens for people."""

from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid
from collections.abc import Callable
from typing import Any, Protocol

import jwt

from ragplatform.domain.errors import AuthenticationError
from ragplatform.domain.models import ApiKeyRecord, Classification, Principal, Role

KEY_PREFIX = "rk"


def generate_api_key() -> tuple[str, str]:
    """Return (key_id, full_key). Only the key_id and an HMAC of the secret are stored."""
    key_id = secrets.token_hex(8)
    secret = secrets.token_urlsafe(32)
    return key_id, f"{KEY_PREFIX}_{key_id}_{secret}"


def split_api_key(full_key: str) -> tuple[str, str]:
    parts = full_key.split("_", 2)
    if len(parts) != 3 or parts[0] != KEY_PREFIX or len(parts[1]) != 16 or not parts[2]:
        raise AuthenticationError("malformed API key")
    return parts[1], parts[2]


def hash_secret(pepper: str, secret: str) -> str:
    return hmac.new(pepper.encode(), secret.encode(), hashlib.sha256).hexdigest()


class KeyLookup(Protocol):
    def find_api_key(self, key_id: str) -> ApiKeyRecord | None: ...


class ApiKeyAuthenticator:
    def __init__(self, lookup: KeyLookup, pepper: str) -> None:
        self._lookup = lookup
        self._pepper = pepper

    def authenticate(self, full_key: str) -> Principal:
        key_id, secret = split_api_key(full_key)
        record = self._lookup.find_api_key(key_id)
        # Compare even when the record is missing so timing does not reveal valid key ids.
        expected = record.secret_hash if record else hash_secret(self._pepper, "missing")
        ok = hmac.compare_digest(expected, hash_secret(self._pepper, secret))
        if record is None or record.revoked or not ok:
            raise AuthenticationError("invalid API key")
        return Principal(
            tenant_id=record.tenant_id,
            subject=record.subject,
            roles=record.roles,
            groups=record.groups,
            clearance=record.clearance,
            auth_method="api_key",
        )


KeyResolver = Callable[[str], Any]


def jwks_resolver(jwks_url: str) -> KeyResolver:
    client = jwt.PyJWKClient(jwks_url, cache_keys=True, lifespan=600)
    return lambda token: client.get_signing_key_from_jwt(token).key


class OidcVerifier:
    """Validates an RS256/ES256 ID or access token and maps its claims to a Principal."""

    def __init__(
        self,
        issuer: str,
        audience: str,
        resolve_key: KeyResolver,
        tenant_claim: str = "tid",
        groups_claim: str = "groups",
        roles_claim: str = "roles",
        clearance_claim: str = "clearance",
    ) -> None:
        self.issuer = issuer
        self.audience = audience
        self._resolve_key = resolve_key
        self._claims = (tenant_claim, groups_claim, roles_claim, clearance_claim)

    def verify(self, token: str) -> Principal:
        tenant_claim, groups_claim, roles_claim, clearance_claim = self._claims
        try:
            claims = jwt.decode(
                token,
                key=self._resolve_key(token),
                algorithms=["RS256", "ES256"],
                audience=self.audience,
                issuer=self.issuer,
                options={"require": ["exp", "iat", "sub", "iss", "aud"]},
                leeway=30,
            )
            tenant_id = uuid.UUID(str(claims[tenant_claim]))
        except (jwt.PyJWTError, KeyError, ValueError) as exc:
            raise AuthenticationError("invalid bearer token") from exc
        roles = frozenset(Role(r) for r in claims.get(roles_claim, ["reader"]) if r in Role._value2member_map_)
        try:
            clearance = Classification.parse(claims.get(clearance_claim, "internal"))
        except (KeyError, ValueError):
            clearance = Classification.PUBLIC
        return Principal(
            tenant_id=tenant_id,
            subject=f"oidc:{claims['sub']}",
            roles=roles or frozenset({Role.READER}),
            groups=frozenset(str(g) for g in claims.get(groups_claim, [])),
            clearance=clearance,
            auth_method="oidc",
        )


class Authenticator:
    """Resolves the caller from either `X-API-Key` or `Authorization: Bearer`."""

    def __init__(self, api_keys: ApiKeyAuthenticator, oidc: OidcVerifier | None) -> None:
        self._api_keys = api_keys
        self._oidc = oidc

    def authenticate(self, api_key: str | None, authorization: str | None) -> Principal:
        if api_key:
            return self._api_keys.authenticate(api_key)
        if authorization and authorization.lower().startswith("bearer "):
            token = authorization[7:].strip()
            if token.startswith(f"{KEY_PREFIX}_"):
                return self._api_keys.authenticate(token)
            if self._oidc is None:
                raise AuthenticationError("OIDC is not configured")
            return self._oidc.verify(token)
        raise AuthenticationError("missing credentials")
