from __future__ import annotations

import io
import uuid
from collections.abc import Callable

import pytest
from fastapi.testclient import TestClient

from ragplatform.api.app import create_app
from ragplatform.bootstrap import create_tenant, issue_key
from ragplatform.config import Settings
from ragplatform.container import Container, build_container
from ragplatform.domain.models import Classification, Principal, Role

PEPPER = "test-pepper-0123456789-abcdefghijklmnop"


@pytest.fixture
def settings() -> Settings:
    return Settings(
        env="test", api_key_pepper=PEPPER, cache_ttl_seconds=300, rate_limit_burst=1000, rate_limit_per_minute=6000
    )


@pytest.fixture
def container(settings: Settings) -> Container:
    return build_container(settings)


@pytest.fixture
def client(container: Container) -> TestClient:
    return TestClient(create_app(container))


class TenantKit:
    def __init__(self, c: Container) -> None:
        self.c = c
        self.tenant, self.admin_key = create_tenant(c.repo, PEPPER, "Meridian Straits Bank", "ap-southeast-1")

    def key(self, subject: str, roles: set[Role], groups: set[str], clearance: Classification) -> str:
        return issue_key(self.c.repo, PEPPER, self.tenant, subject, roles, groups, clearance)

    def principal(
        self,
        groups: set[str] = frozenset(),
        clearance: Classification = Classification.INTERNAL,
        roles: set[Role] = frozenset({Role.READER}),
        subject: str = "user",
    ) -> Principal:
        return Principal(self.tenant.id, subject, frozenset(roles), frozenset(groups), clearance, "test")


@pytest.fixture
def kit(container: Container) -> TenantKit:
    return TenantKit(container)


def auth(key: str) -> dict[str, str]:
    return {"X-API-Key": key}


@pytest.fixture
def upload(client: TestClient) -> Callable[..., dict]:
    def _upload(key: str, name: str, text: str, classification: str = "internal", groups: str = "") -> dict:
        resp = client.post(
            "/v1/documents",
            headers=auth(key),
            files={"file": (name, io.BytesIO(text.encode()), "text/markdown")},
            data={"classification": classification, "allowed_groups": groups},
        )
        assert resp.status_code == 202, resp.text
        return resp.json()

    return _upload


def other_tenant_id() -> uuid.UUID:
    return uuid.uuid4()
