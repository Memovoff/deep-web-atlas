"""Compose publication contract: API is loopback-only, internal services stay private."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parents[2]
COMPOSE_FILE = REPO_ROOT / "docker-compose.yml"


def _require_compose() -> str:
    docker = shutil.which("docker")
    if docker is None:
        pytest.skip("docker CLI is not installed")
    probe = subprocess.run(
        [docker, "compose", "version"],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
    )
    if probe.returncode != 0:
        pytest.skip("docker compose plugin is not available")
    return docker


def _resolved_config(
    docker: str,
    tmp_path: Path,
    *,
    api_port: str | None,
) -> dict[str, object]:
    env = os.environ.copy()
    env.pop("API_PORT", None)
    if api_port is not None:
        env["API_PORT"] = api_port
    env_file = tmp_path / "empty.env"
    env_file.write_text("", encoding="utf-8")
    result = subprocess.run(
        [
            docker,
            "compose",
            "--env-file",
            str(env_file),
            "-f",
            str(COMPOSE_FILE),
            "config",
            "--format",
            "json",
        ],
        capture_output=True,
        text=True,
        timeout=30,
        check=False,
        env=env,
        cwd=REPO_ROOT,
    )
    assert result.returncode == 0, f"docker compose config failed: {result.stderr}"
    parsed = json.loads(result.stdout)
    assert isinstance(parsed, dict)
    return parsed


def _assert_loopback_api_port(config: dict[str, object], expected_port: str) -> None:
    services = config["services"]
    assert isinstance(services, dict)
    app = services["app"]
    assert isinstance(app, dict)
    ports = app.get("ports")
    assert isinstance(ports, list) and len(ports) == 1, ports
    mapping = ports[0]
    assert isinstance(mapping, dict), mapping
    assert mapping.get("host_ip") == "127.0.0.1", mapping
    assert str(mapping.get("published")) == expected_port, mapping
    assert int(mapping.get("target")) == 8000, mapping
    assert mapping.get("protocol", "tcp") == "tcp", mapping
    # PostgreSQL, Redis and worker are internal-only and must stay unpublished.
    for service_name in ("postgres", "redis", "worker"):
        service = services[service_name]
        assert isinstance(service, dict)
        assert not service.get("ports"), (service_name, service.get("ports"))


def test_compose_config_publishes_api_only_on_loopback_by_default(tmp_path: Path) -> None:
    docker = _require_compose()
    config = _resolved_config(docker, tmp_path, api_port=None)
    _assert_loopback_api_port(config, "8000")


def test_compose_config_keeps_loopback_binding_with_custom_api_port(tmp_path: Path) -> None:
    docker = _require_compose()
    config = _resolved_config(docker, tmp_path, api_port="18080")
    _assert_loopback_api_port(config, "18080")
