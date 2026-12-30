from __future__ import annotations

import httpx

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
