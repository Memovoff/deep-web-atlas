from __future__ import annotations

import httpx
import pytest
from pydantic import ValidationError

from app.config import Settings
from app.main import CONTENT_SECURITY_POLICY


async def test_security_headers_on_api(client: httpx.AsyncClient) -> None:
    response = await client.get("/api/health")
    assert response.status_code == 200
    assert response.headers["x-content-type-options"] == "nosniff"
    assert response.headers["x-frame-options"] == "DENY"
    assert response.headers["referrer-policy"] == "no-referrer"
    assert "camera=()" in response.headers["permissions-policy"]
    assert response.headers["content-security-policy"] == CONTENT_SECURITY_POLICY
    assert "default-src 'self'" in response.headers["content-security-policy"]
    assert "object-src 'none'" in response.headers["content-security-policy"]
    assert response.headers["x-permitted-cross-domain-policies"] == "none"
    assert response.headers["cache-control"] == "no-store"
    assert response.headers["pragma"] == "no-cache"


async def test_cors_allows_only_configured_origins_with_credentials(client: httpx.AsyncClient) -> None:
    allowed = await client.options(
        "/api/workspaces",
        headers={
            "Origin": "http://localhost:5173",
            "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "content-type,x-csrf-token",
        },
    )
    assert allowed.status_code == 200
    assert allowed.headers["access-control-allow-origin"] == "http://localhost:5173"
    assert allowed.headers["access-control-allow-credentials"] == "true"
    assert "POST" in allowed.headers["access-control-allow-methods"]
    assert "x-csrf-token" in allowed.headers["access-control-allow-headers"].lower()

    denied = await client.options(
        "/api/workspaces",
        headers={
            "Origin": "https://evil.example",
            "Access-Control-Request-Method": "POST",
        },
    )
    assert denied.headers.get("access-control-allow-origin") is None

    actual = await client.get("/api/auth/me", headers={"Origin": "http://localhost:5173"})
    assert actual.status_code == 200
    assert actual.headers["access-control-allow-origin"] == "http://localhost:5173"
    assert actual.headers["access-control-allow-credentials"] == "true"
    assert actual.headers["cache-control"] == "no-store"


async def test_docs_are_excluded_from_csp(client: httpx.AsyncClient) -> None:
    docs = await client.get("/docs")
    assert docs.status_code == 200
    assert "content-security-policy" not in docs.headers
    # Basic hardening headers still apply to documentation pages.
    assert docs.headers["x-content-type-options"] == "nosniff"


async def test_spa_root_gets_security_headers(client: httpx.AsyncClient) -> None:
    # Without a built frontend the root route returns the API notice; headers must still be present.
    root = await client.get("/")
    assert root.status_code == 200
    assert root.headers["content-security-policy"] == CONTENT_SECURITY_POLICY


def test_cors_origins_reject_wildcards_and_require_http_origins() -> None:
    for value in ("*", "https://app.example,*", "null", "javascript:alert(1)"):
        with pytest.raises(ValidationError):
            Settings(_env_file=None, cors_origins=value)
    allowed = Settings(_env_file=None, cors_origins="https://app.example,http://localhost:5173")
    assert allowed.cors_origin_list == ["https://app.example", "http://localhost:5173"]
