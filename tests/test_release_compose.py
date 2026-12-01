"""Exercise release interpolation with the Compose CLI, not a Docker daemon."""
import json
import os
from pathlib import Path
import shutil
import subprocess

import pytest


ROOT = Path(__file__).resolve().parents[1]
OVERRIDE = "compose.release.override.example.yml"


@pytest.fixture
def compose(tmp_path):
    docker = shutil.which("docker")
    if not docker:
        pytest.skip("Docker Compose v2 CLI is not installed")
    # Neither interpolation nor the backend env_file may read a developer .env.
    env = {k: v for k, v in os.environ.items() if k.upper() in {
        "PATH", "HOME", "USERPROFILE", "SYSTEMROOT", "APPDATA", "LOCALAPPDATA", "TEMP", "TMP",
        "PROGRAMFILES",  # Docker Desktop locates its Windows CLI plugins here.
    }}
    shutil.copyfile(ROOT / "docker-compose.yml", tmp_path / "docker-compose.yml")
    shutil.copyfile(ROOT / "deploy" / OVERRIDE, tmp_path / OVERRIDE)
    (tmp_path / ".env").write_text("QDRANT_API_KEY=test-only\nAPP_GIT_SHA=stale\n", encoding="utf-8")

    def render(**variables):
        return subprocess.run(
            [docker, "compose", "--env-file", ".env", "-p", "release-check", "-f", "docker-compose.yml",
             "-f", OVERRIDE, "config", "--format", "json"],
            cwd=tmp_path, env={**env, **variables}, capture_output=True, text=True, encoding="utf-8", timeout=30,
        )
    return render


def test_release_requires_its_own_sha(compose):
    result = compose()
    assert result.returncode != 0
    assert "SPARKOFFER_RELEASE_SHA" in result.stderr


def test_release_tags_build_and_runtime_agree_despite_old_env_file(compose):
    sha = "abcde12345" * 4
    result = compose(SPARKOFFER_RELEASE_SHA=sha)
    assert result.returncode == 0, result.stderr
    services = json.loads(result.stdout)["services"]
    for name in ("backend", "frontend"):
        assert services[name]["image"] == f"sparkoffer-{name}:{sha}"
    assert services["backend"]["build"]["args"]["APP_GIT_SHA"] == sha
    assert services["backend"]["environment"]["APP_GIT_SHA"] == sha
