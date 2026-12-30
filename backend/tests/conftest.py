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
    }
    values.update(overrides)
    return Settings(_env_file=None, **values)


@asynccontextmanager
async def running_client(
    settings: Settings, **app_kwargs: Any
) -> AsyncIterator[tuple[httpx.AsyncClient, Any]]:
    app = create_app(settings, **app_kwargs)
    async with app.router.lifespan_context(app):
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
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
