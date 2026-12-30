"""R-02: no credentials, tokens or full DSNs in logs/tracebacks/structured events."""

from __future__ import annotations

import io
import json
import logging
from pathlib import Path

import pytest

from app.config import Settings
from app.logging_setup import (
    StructuredFormatter,
    clear_registered_secrets,
    configure_logging,
    log_event,
    redact_text,
    register_secrets_from_settings,
)
from app.services.redis_bridge import RedisBridge
from app.worker import run_worker
from tests.conftest import make_settings

PASSWORD = "SUPER_SECRET_TEST_PASSWORD"
TOKEN = "FAKE_API_TOKEN_123"


def _assert_clean(text: str) -> None:
    assert PASSWORD not in text
    assert TOKEN not in text


def test_redact_text_handles_credentials_ips_schemes_queries_and_headers() -> None:
    cases = [
        f"redis://atlas:{PASSWORD}@127.0.0.1:6379/0",
        f"postgresql+asyncpg://admin:{PASSWORD}@[2001:db8::1]:5432/atlas?sslmode=require",
        f"postgres://user:{PASSWORD}@[::1]:5432/db",
        f"mysql+pymysql://root:{PASSWORD}@10.0.0.42:3306/app",
        f"https://user:{PASSWORD}@example.test/private?page=2",
        f"https://example.test/path?q=ok&token={TOKEN}#frag",
        f"https://example.test/path?api_key={TOKEN}&page=2",
        f"Authorization: Bearer {TOKEN}",
        f"authorization: Basic {TOKEN}",
        f"Cookie: sessionid={TOKEN}; theme=dark",
        f"X-Api-Key: {TOKEN}",
        f"proxy-authorization: Bearer {TOKEN}",
        f'{{"password":"{PASSWORD}","api_key":"{TOKEN}","ok":1}}',
        f"{{'access_token': '{TOKEN}', 'refresh_token': '{PASSWORD}'}}",
        f"password={PASSWORD} token={TOKEN}",
    ]
    for raw in cases:
        redacted = redact_text(raw)
        _assert_clean(redacted)
        assert "[redacted]" in redacted, raw
        assert raw not in redacted

    # URLs without credentials stay readable (including IPv4/IPv6 hosts).
    assert redact_text("https://example.test/path?page=2&q=climate") == (
        "https://example.test/path?page=2&q=climate"
    )
    assert redact_text("http://[::1]:8000/api/health") == "http://[::1]:8000/api/health"
    assert redact_text("https://example.test/a?x=1") == "https://example.test/a?x=1"
    # Multiple URLs/schemes in one message are all sanitized.
    combined = redact_text(f"redis://:{PASSWORD}@[::1]:6379/0 and https://example.test/?token={TOKEN}")
    _assert_clean(combined)
    assert combined.count("[redacted]") >= 2


def test_logging_factory_sanitizes_regular_records_tracebacks_and_structured(
    caplog: pytest.LogCaptureFixture,
) -> None:
    logger = logging.getLogger("atlas.test.secret_factory")
    dsn = f"postgresql://atlas:{PASSWORD}@[::1]:5432/atlas?api_key={TOKEN}"
    with caplog.at_level(logging.DEBUG, logger="atlas.test.secret_factory"):
        logger.warning(
            "Redis connection failed for redis://atlas:%s@127.0.0.1:6379/0 token=%s",
            PASSWORD,
            TOKEN,
        )
        try:
            raise RuntimeError(f"could not connect to {dsn}")
        except RuntimeError:
            logger.exception("Worker background failure")

    _assert_clean(caplog.text)
    assert "[redacted]" in caplog.text
    assert "Worker background failure" in caplog.text
    assert "RuntimeError" in caplog.text

    # Structured atlas events: nested keys/texts are sanitized and content dropped.
    stream = io.StringIO()
    handler = logging.StreamHandler(stream)
    handler.setFormatter(StructuredFormatter())
    isolated = logging.getLogger("atlas.test.secret_structured")
    isolated.handlers = [handler]
    isolated.propagate = False
    isolated.setLevel(logging.DEBUG)
    record = log_event(
        isolated,
        "unit_secret_event",
        service="test",
        crawl_job_id="job-1",
        result="error",
        error_code="redis_unavailable",
        redis_url=f"redis://atlas:{PASSWORD}@10.0.0.5:6379/0",
        nested={
            "password": PASSWORD,
            "Authorization": f"Bearer {TOKEN}",
            "note": f"see https://example.test/?api_key={TOKEN}",
            "headers": {"Cookie": f"session={TOKEN}"},
            "content": "must be dropped",
        },
        text="page text must be dropped",
    )
    _assert_clean(json.dumps(record, ensure_ascii=False))
    assert record["nested"]["password"] == "[redacted]"
    assert record["nested"]["Authorization"] == "[redacted]"
    assert "[redacted]" in record["nested"]["note"]
    assert "headers" not in record["nested"]
    assert "content" not in record["nested"]
    assert "text" not in record

    # The real structured handler output (JSON line) is also clean.
    output = stream.getvalue()
    _assert_clean(output)
    parsed = json.loads(output.strip())
    assert parsed["event"] == "unit_secret_event"
    assert parsed["redis_url"] == "[redacted]"
    assert PASSWORD not in output and TOKEN not in output


def test_registered_settings_and_environment_secrets_are_redacted(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    clear_registered_secrets()
    monkeypatch.setenv("ATLAS_TEST_API_TOKEN", TOKEN)
    monkeypatch.setenv("SUPER_SECRET_TEST_PASSWORD", PASSWORD)
    try:
        settings = make_settings(
            tmp_path,
            redis_url=f"redis://atlas:{PASSWORD}@127.0.0.1:6379/0",
            ai_api_key=TOKEN,
        )
        register_secrets_from_settings(settings)
        leaked = redact_text(
            f"plain value {PASSWORD} and raw token {TOKEN} plus "
            f"{settings.redis_url} and {settings.ai_api_key}"
        )
        _assert_clean(leaked)
    finally:
        clear_registered_secrets()


async def test_worker_startup_error_and_redis_connect_logs_do_not_leak_secrets(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    caplog: pytest.LogCaptureFixture,
) -> None:
    clear_registered_secrets()
    secret_redis_url = f"redis://atlas:{PASSWORD}@127.0.0.1:1/0"
    try:
        settings = make_settings(
            tmp_path,
            redis_enabled=False,
            redis_url=secret_redis_url,
            crawler_mode="redis",
            ai_api_key=TOKEN,
        )
        monkeypatch.setenv("OPENAI_API_KEY", TOKEN)
        configure_logging(settings)
        with pytest.raises(RuntimeError) as excinfo:
            await run_worker(settings, max_empty_polls=1)
        message = str(excinfo.value)
        assert "Redis" in message
        _assert_clean(message)
        assert "redis://" not in message

        # RedisBridge connect failure: exception text and warning are sanitized.
        class FailingRedis:
            async def ping(self) -> None:
                raise RuntimeError(f"Error connecting to {secret_redis_url} api_key={TOKEN}")

            async def aclose(self) -> None:
                return None

        import redis.asyncio

        monkeypatch.setattr(
            redis.asyncio.Redis,
            "from_url",
            classmethod(lambda cls, url, **kwargs: FailingRedis()),
        )
        redis_settings = make_settings(
            tmp_path,
            redis_enabled=True,
            redis_url=secret_redis_url,
            crawler_mode="redis",
        )
        configure_logging(redis_settings)
        bridge = RedisBridge(redis_settings)
        with caplog.at_level(logging.WARNING, logger="atlas.redis"):
            assert await bridge.connect() is False
        assert bridge.connected is False
        assert bridge.last_error is not None
        _assert_clean(bridge.last_error)
        assert "redis://" not in bridge.last_error
        _assert_clean(caplog.text)
        assert "Redis" in caplog.text
    finally:
        clear_registered_secrets()


def test_default_settings_do_not_log_database_or_redis_dsns_on_import(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    clear_registered_secrets()
    settings = Settings(
        _env_file=None,
        database_url=f"sqlite+aiosqlite:///{(tmp_path / 'safe.db').as_posix()}",
        demo_auto_seed=False,
        redis_enabled=False,
    )
    configure_logging(settings)
    logger = logging.getLogger("atlas.test.dsn")
    with caplog.at_level(logging.INFO, logger="atlas.test.dsn"):
        logger.info("configured database_url=%s", settings.database_url)
    assert str(tmp_path) not in caplog.text
    assert "[redacted]" in caplog.text
    clear_registered_secrets()
