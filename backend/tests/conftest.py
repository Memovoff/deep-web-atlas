from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
import pytest_asyncio

from app.config import Settings
from app.main import create_app

DEFAULT_TEST_USER = {
    "email": "tester@example.test",
    "display_name": "Test User",
    "password": "TestPassw0rd!123",
}
SECOND_TEST_USER = {
    "email": "second@example.test",
    "display_name": "Second User",
    "password": "SecondPassw0rd!456",
}


def make_settings(tmp_path: Path, **overrides: Any) -> Settings:
    values: dict[str, Any] = {
        "database_url": f"sqlite+aiosqlite:///{(tmp_path / 'atlas-test.db').as_posix()}",
        "demo_auto_seed": False,
        "crawler_request_delay_ms": 250,
        "crawler_global_concurrency": 2,
        "app_env": "test",
        "ai_model": "",
        "search_provider": "",
        "redis_enabled": False,
        "crawler_mode": "inline",
        # Keep the Argon2id tests fast while still exercising real hashing.
        "argon2_time_cost": 1,
        "argon2_memory_cost_kib": 4096,
        "argon2_parallelism": 1,
        # Individual tests opt into low limits when exercising rate limiting.
        "auth_register_max_attempts": 100,
        "auth_login_max_attempts": 100,
        "auth_password_max_attempts": 100,
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


@asynccontextmanager
async def running_unsigned_client(
    settings: Settings, **app_kwargs: Any
) -> AsyncIterator[tuple[httpx.AsyncClient, Any]]:
    app = create_app(settings, **app_kwargs)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            yield client, app


async def register_user(
    client: httpx.AsyncClient,
    *,
    email: str,
    display_name: str,
    password: str,
    set_csrf: bool = True,
) -> dict[str, Any]:
    response = await client.post(
        "/api/auth/register",
        json={"email": email, "display_name": display_name, "password": password},
    )
    assert response.status_code == 201, response.text
    data = response.json()
    if set_csrf:
        client.headers["X-CSRF-Token"] = data["csrf_token"]
    return data


async def login_user(client: httpx.AsyncClient, *, email: str, password: str) -> httpx.Response:
    response = await client.post("/api/auth/login", json={"email": email, "password": password})
    if response.status_code == 200:
        client.headers["X-CSRF-Token"] = response.json()["csrf_token"]
    return response


@asynccontextmanager
async def running_client(
    settings: Settings, **app_kwargs: Any
) -> AsyncIterator[tuple[httpx.AsyncClient, Any]]:
    async with running_unsigned_client(settings, **app_kwargs) as (client, app):
        if settings.allow_registration:
            login = await login_user(
                client,
                email=DEFAULT_TEST_USER["email"],
                password=DEFAULT_TEST_USER["password"],
            )
            if login.status_code == 401:
                await register_user(client, **DEFAULT_TEST_USER)
            else:
                assert login.status_code == 200, login.text
        yield client, app


@pytest.fixture
def settings(tmp_path: Path) -> Settings:
    return make_settings(tmp_path)


@pytest_asyncio.fixture
async def client_and_app(settings: Settings) -> AsyncIterator[tuple[httpx.AsyncClient, Any]]:
    async with running_client(settings) as pair:
        yield pair


@pytest_asyncio.fixture
async def client(client_and_app: tuple[httpx.AsyncClient, Any]) -> httpx.AsyncClient:
    return client_and_app[0]


async def create_workspace(client: httpx.AsyncClient, title: str = "Тестовое исследование") -> dict[str, Any]:
    response = await client.post("/api/workspaces", json={"title": title})
    assert response.status_code == 201, response.text
    return response.json()
