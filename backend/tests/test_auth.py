"""Authentication, sessions, CSRF, password change and rate-limit tests (0.3.0)."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path
from typing import Any

import httpx
from sqlalchemy import select

from app.models import User, UserSession, utcnow
from app.services.auth import csrf_token_for_session, hash_session_token
from tests.conftest import (
    DEFAULT_TEST_USER,
    make_settings,
    running_unsigned_client,
)

PASSWORD = DEFAULT_TEST_USER["password"]


async def _register(client: httpx.AsyncClient, **overrides: Any) -> dict[str, Any]:
    payload = {"email": "alice@example.test", "display_name": "Alice", "password": PASSWORD}
    payload.update(overrides)
    response = await client.post("/api/auth/register", json=payload)
    assert response.status_code == 201, response.text
    data = response.json()
    client.headers["X-CSRF-Token"] = data["csrf_token"]
    return data


async def test_protected_endpoints_require_authentication_but_health_is_public(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    async with running_unsigned_client(settings) as (client, _app):
        for method, path, kwargs in (
            ("GET", "/api/workspaces", {}),
            ("POST", "/api/workspaces", {"json": {"title": "Nope"}}),
            ("GET", "/api/system", {}),
            ("GET", "/api/metrics", {}),
            ("GET", "/api/graph", {}),
            ("GET", "/api/search?q=x", {}),
            ("GET", "/api/search/web?q=x", {}),
            ("GET", "/api/ai/status", {}),
            ("GET", "/api/workspaces/ws/schedule", {}),
            ("GET", "/api/crawl/jobs/job", {}),
            ("GET", "/api/nodes/node", {}),
            ("GET", "/api/edges/edge?workspace_id=ws", {}),
            ("GET", "/api/health", {}),
        ):
            response = await client.request(method, path, **kwargs)
            if path == "/api/health":
                assert response.status_code == 200, response.text
            else:
                assert response.status_code == 401, (path, response.status_code, response.text)
                assert response.json()["detail"] == "Требуется вход"
        me = await client.get("/api/auth/me")
        assert me.status_code == 401
        logout = await client.post("/api/auth/logout")
        assert logout.status_code == 204


async def test_register_sets_secure_session_cookie_and_stores_argon2id_hash(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, session_cookie_secure=True)
    async with running_unsigned_client(settings) as (client, app):
        response = await client.post(
            "/api/auth/register",
            json={
                "email": "  Alice@Example.TEST ",
                "display_name": " Alice Researcher ",
                "password": PASSWORD,
            },
        )
        assert response.status_code == 201, response.text
        data = response.json()
        assert data["user"]["email"] == "alice@example.test"
        assert data["user"]["display_name"] == "Alice Researcher"
        assert "password_hash" not in response.text
        assert "password" not in data["user"]
        assert len(data["csrf_token"]) == 64
        cookie_header = response.headers["set-cookie"]
        assert "HttpOnly" in cookie_header
        assert "Secure" in cookie_header
        assert "samesite=lax" in cookie_header.lower()
        assert "Path=/" in cookie_header
        raw_cookie = client.cookies.get("atlas_session")
        assert raw_cookie and raw_cookie != data["csrf_token"]

        async with app.state.session_factory() as session:
            user = await session.scalar(select(User).where(User.email == "alice@example.test"))
            assert user is not None
            assert user.password_hash.startswith("$argon2id$")
            assert PASSWORD not in user.password_hash
            sessions = (
                await session.scalars(select(UserSession).where(UserSession.user_id == user.id))
            ).all()
            assert len(sessions) == 1
            assert sessions[0].token_hash == hash_session_token(raw_cookie)
            assert sessions[0].token_hash != raw_cookie
            assert raw_cookie not in sessions[0].token_hash
            assert data["csrf_token"] == csrf_token_for_session(raw_cookie)

        me = await client.get("/api/auth/me", headers={"Cookie": f"atlas_session={raw_cookie}"})
        assert me.status_code == 200
        assert me.json()["user"]["email"] == "alice@example.test"
        assert me.json()["csrf_token"] == data["csrf_token"]
        assert "password_hash" not in me.text

        duplicate = await client.post(
            "/api/auth/register",
            json={"email": "ALICE@example.test", "display_name": "Dup", "password": PASSWORD},
        )
        assert duplicate.status_code == 409
        assert "argon2" not in duplicate.text.lower()


async def test_registration_can_be_disabled_and_password_policy_is_enforced(tmp_path: Path) -> None:
    settings = make_settings(tmp_path, allow_registration=False)
    async with running_unsigned_client(settings) as (client, _app):
        response = await client.post(
            "/api/auth/register",
            json={"email": "alice@example.test", "display_name": "Alice", "password": PASSWORD},
        )
        assert response.status_code == 403

    async with running_unsigned_client(make_settings(tmp_path / "validation")) as (client, _app):
        short = await client.post(
            "/api/auth/register",
            json={"email": "alice@example.test", "display_name": "Alice", "password": "short"},
        )
        assert short.status_code == 422
        bad_email = await client.post(
            "/api/auth/register",
            json={"email": "not-an-email", "display_name": "Alice", "password": PASSWORD},
        )
        assert bad_email.status_code == 422
        control = await client.post(
            "/api/auth/register",
            json={"email": "alice@example.test", "display_name": "Alice", "password": "LongPass\x00word1"},
        )
        assert control.status_code == 422


async def test_csrf_is_required_for_unsafe_requests_and_logout_revokes_session(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    async with running_unsigned_client(settings) as (client, app):
        await _register(client)
        csrf = client.headers["X-CSRF-Token"]

        created = await client.post("/api/workspaces", json={"title": "Secure"})
        assert created.status_code == 201
        workspace_id = created.json()["id"]

        del client.headers["X-CSRF-Token"]
        missing = await client.post("/api/workspaces", json={"title": "No CSRF"})
        assert missing.status_code == 403
        assert "CSRF" in missing.json()["detail"]
        wrong = await client.patch(
            f"/api/workspaces/{workspace_id}",
            json={"title": "Still secured"},
            headers={"X-CSRF-Token": "wrong"},
        )
        assert wrong.status_code == 403
        assert (await client.get(f"/api/workspaces/{workspace_id}")).json()["title"] == "Secure"
        assert (await client.post("/api/auth/logout")).status_code == 403

        # Read requests do not require CSRF.
        assert (await client.get("/api/workspaces")).status_code == 200

        client.headers["X-CSRF-Token"] = csrf
        raw_cookie = client.cookies.get("atlas_session")
        logout = await client.post("/api/auth/logout")
        assert logout.status_code == 204
        assert "atlas_session" in logout.headers.get("set-cookie", "")
        assert client.cookies.get("atlas_session") in {None, ""}

        async with app.state.session_factory() as session:
            rows = (await session.scalars(select(UserSession))).all()
            assert len(rows) == 1 and rows[0].revoked_at is not None

        # Replaying the old cookie after logout must fail.
        replayed = httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")
        async with replayed:
            replayed.cookies.set("atlas_session", raw_cookie)
            assert (await replayed.get("/api/auth/me")).status_code == 401
            assert (await replayed.get("/api/workspaces")).status_code == 401


async def test_login_errors_are_uniform_and_password_change_revokes_sessions(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    async with running_unsigned_client(settings) as (device_a, app):
        registered = await _register(device_a, email="alice@example.test")
        password_hash = None
        async with app.state.session_factory() as session:
            user = await session.scalar(select(User).where(User.email == "alice@example.test"))
            assert user is not None
            password_hash = user.password_hash

        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app), base_url="http://test"
        ) as device_b:
            wrong = await device_b.post(
                "/api/auth/login", json={"email": "alice@example.test", "password": "WrongPass123!"}
            )
            unknown = await device_b.post(
                "/api/auth/login", json={"email": "missing@example.test", "password": PASSWORD}
            )
            assert wrong.status_code == unknown.status_code == 401
            assert wrong.json() == unknown.json() == {"detail": "Неверный email или пароль"}

            login_b = await device_b.post(
                "/api/auth/login", json={"email": "ALICE@example.test", "password": PASSWORD}
            )
            assert login_b.status_code == 200
            device_b.headers["X-CSRF-Token"] = login_b.json()["csrf_token"]
            assert (await device_b.get("/api/auth/me")).status_code == 200

            # Wrong current password and same-password reuse are rejected.
            wrong_current = await device_a.post(
                "/api/auth/change-password",
                json={"current_password": "WrongPass123!", "new_password": "NewPassw0rd!456"},
            )
            assert wrong_current.status_code == 400
            same = await device_a.post(
                "/api/auth/change-password",
                json={"current_password": PASSWORD, "new_password": PASSWORD},
            )
            assert same.status_code == 422

            changed = await device_a.post(
                "/api/auth/change-password",
                json={"current_password": PASSWORD, "new_password": "NewPassw0rd!456"},
            )
            assert changed.status_code == 200, changed.text
            new_csrf = changed.json()["csrf_token"]
            assert new_csrf != registered["csrf_token"]
            device_a.headers["X-CSRF-Token"] = new_csrf
            # Device A received a fresh session; old cookie was rotated.
            assert (await device_a.get("/api/auth/me")).status_code == 200

            # Device B's old session was revoked by the password change.
            assert (await device_b.get("/api/auth/me")).status_code == 401

            async with app.state.session_factory() as session:
                user = await session.scalar(select(User).where(User.email == "alice@example.test"))
                assert user is not None
                assert user.password_hash != password_hash
                assert user.password_hash.startswith("$argon2id$")
                assert user.password_changed_at is not None
                active = (
                    await session.scalars(
                        select(UserSession).where(
                            UserSession.user_id == user.id,
                            UserSession.revoked_at.is_(None),
                        )
                    )
                ).all()
                assert len(active) == 1

            async with httpx.AsyncClient(
                transport=httpx.ASGITransport(app=app), base_url="http://test"
            ) as fresh:
                old_login = await fresh.post(
                    "/api/auth/login", json={"email": "alice@example.test", "password": PASSWORD}
                )
                assert old_login.status_code == 401
                new_login = await fresh.post(
                    "/api/auth/login",
                    json={"email": "alice@example.test", "password": "NewPassw0rd!456"},
                )
                assert new_login.status_code == 200
                fresh.headers["X-CSRF-Token"] = new_login.json()["csrf_token"]

                # Session list/revocation and logout-all.
                sessions_a = (await device_a.get("/api/auth/sessions")).json()
                sessions_b = (await fresh.get("/api/auth/sessions")).json()
                assert len(sessions_a) == 2 and sum(1 for item in sessions_a if item["current"]) == 1
                other_id = next(item["id"] for item in sessions_a if not item["current"])
                revoked = await device_a.delete(f"/api/auth/sessions/{other_id}")
                assert revoked.status_code == 204
                assert (await fresh.get("/api/auth/me")).status_code == 401
                assert (await device_b.get("/api/auth/me")).status_code == 401
                foreign_or_missing = await device_a.delete("/api/auth/sessions/does-not-exist")
                assert foreign_or_missing.status_code == 404
                assert len(sessions_b) == 2  # snapshot before revocation

            logout_all = await device_a.post("/api/auth/logout-all")
            assert logout_all.status_code == 204
            assert (await device_a.get("/api/auth/me")).status_code == 401
            async with app.state.session_factory() as session:
                user = await session.scalar(select(User).where(User.email == "alice@example.test"))
                assert user is not None
                remaining = (
                    await session.scalars(
                        select(UserSession).where(
                            UserSession.user_id == user.id,
                            UserSession.revoked_at.is_(None),
                        )
                    )
                ).all()
                assert remaining == []


async def test_expired_session_and_inactive_user_are_rejected(tmp_path: Path) -> None:
    settings = make_settings(tmp_path)
    async with running_unsigned_client(settings) as (client, app):
        await _register(client)
        async with app.state.session_factory() as session:
            row = await session.scalar(select(UserSession))
            assert row is not None
            row.expires_at = utcnow().replace(year=2020)
            await session.commit()
        assert (await client.get("/api/auth/me")).status_code == 401

    async with running_unsigned_client(make_settings(tmp_path / "inactive")) as (client, app):
        await _register(client)
        assert (await client.get("/api/auth/me")).status_code == 200
        async with app.state.session_factory() as session:
            user = await session.scalar(select(User))
            assert user is not None
            user.is_active = False
            await session.commit()
        assert (await client.get("/api/auth/me")).status_code == 401
        login = await client.post(
            "/api/auth/login", json={"email": "alice@example.test", "password": PASSWORD}
        )
        assert login.status_code == 401


async def test_auth_rate_limits_return_429_and_retry_after(tmp_path: Path) -> None:
    settings = make_settings(
        tmp_path,
        auth_rate_limit_enabled=True,
        auth_rate_limit_window_s=60,
        auth_login_max_attempts=3,
        auth_register_max_attempts=2,
    )
    async with running_unsigned_client(settings) as (client, _app):
        await _register(client, email="one@example.test")
        # Register limit is per IP: third registration attempt is rate limited.
        second_register = await client.post(
            "/api/auth/register",
            json={
                "email": "extra0@example.test",
                "display_name": "Extra",
                "password": PASSWORD,
            },
        )
        assert second_register.status_code == 201, second_register.text
        limited_register = await client.post(
            "/api/auth/register",
            json={"email": "extra9@example.test", "display_name": "Extra", "password": PASSWORD},
        )
        assert limited_register.status_code == 429
        assert int(limited_register.headers["retry-after"]) >= 1

        for _ in range(3):
            failed = await client.post(
                "/api/auth/login", json={"email": "one@example.test", "password": "WrongPass123!"}
            )
            assert failed.status_code == 401
        limited = await client.post(
            "/api/auth/login", json={"email": "one@example.test", "password": PASSWORD}
        )
        assert limited.status_code == 429
        assert int(limited.headers["retry-after"]) >= 1
        # Even a different email from the same IP is limited by the IP bucket.
        limited_ip = await client.post(
            "/api/auth/login", json={"email": "nobody@example.test", "password": PASSWORD}
        )
        assert limited_ip.status_code == 429


async def test_auth_logs_never_contain_passwords_tokens_or_csrf(tmp_path: Path, caplog: Any) -> None:
    settings = make_settings(tmp_path)
    async with running_unsigned_client(settings) as (client, app):
        data = await _register(client, email="logs@example.test")
        raw_cookie = client.cookies.get("atlas_session")
        assert raw_cookie
        relogin = await client.post(
            "/api/auth/login", json={"email": "logs@example.test", "password": PASSWORD}
        )
        assert relogin.status_code == 200
        client.headers["X-CSRF-Token"] = relogin.json()["csrf_token"]
        second_cookie = client.cookies.get("atlas_session")
        assert second_cookie
        assert (await client.post("/api/auth/logout")).status_code == 204
        parts: list[str] = []
        for record in caplog.records:
            parts.append(record.getMessage())
            structured = getattr(record, "structured", None)
            if isinstance(structured, dict):
                parts.append(json.dumps(structured, ensure_ascii=False))
        combined = "\n".join(parts)
        assert "auth_registered" in combined and "auth_login" in combined
        assert "auth_logout" in combined
        for secret in (
            PASSWORD,
            raw_cookie,
            second_cookie,
            data["csrf_token"],
            relogin.json()["csrf_token"],
            hashlib.sha256(PASSWORD.encode()).hexdigest(),
            hash_session_token(second_cookie),
        ):
            assert secret not in combined
        assert app.state.settings.app_version == "0.3.1"
        assert (await client.get("/api/health")).status_code == 200
