"""Shared pytest fixtures and helpers."""

from __future__ import annotations

import os
import subprocess
import sys
import time
from pathlib import Path

import pytest

from aura import configure
from aura.core import resources
from aura.core.resources import MemoryBackend
from tests.resource_helpers import FakeClock


@pytest.fixture(scope="module")
def skillware_installed():
    from aura.hosts import skillware_available

    if not skillware_available():
        pytest.skip("skillware extra not installed (pip install -e '.[skillware]')")
    pytest.importorskip("skillware")


@pytest.fixture
def aura_home(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    """Isolated AURA_HOME with configure() applied."""
    home = tmp_path / "aura_home"
    home.mkdir()
    monkeypatch.setenv("AURA_HOME", str(home))
    configure()
    return home


@pytest.fixture(autouse=True)
def memory_backend(monkeypatch: pytest.MonkeyPatch) -> MemoryBackend:
    """A fresh in-process lease backend per test, so leases never carry over between tests."""
    backend = MemoryBackend()
    monkeypatch.setattr(resources, "_MEMORY_BACKEND", backend)
    return backend


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> FakeClock:
    fake = FakeClock()
    monkeypatch.setattr(time, "time", fake)
    return fake


@pytest.fixture
def project_dir(tmp_path: Path) -> Path:
    proj = tmp_path / "project"
    proj.mkdir()
    return proj


@pytest.fixture
def run_aura(aura_home: Path):
    """Run `python -m aura.cli.main` with isolated AURA_HOME."""

    def _run(
        *args: str,
        cwd: Path | None = None,
        input_text: str | None = None,
    ) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env["AURA_HOME"] = str(aura_home)
        env.setdefault("PYTHONIOENCODING", "utf-8")
        return subprocess.run(
            [sys.executable, "-m", "aura.cli.main", *args],
            env=env,
            cwd=str(cwd) if cwd else None,
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            input=input_text,
        )

    return _run


def run_example(main_py: Path, aura_home: Path) -> subprocess.CompletedProcess[str]:
    """Run an example script with AURA_HOME set."""
    env = os.environ.copy()
    env["AURA_HOME"] = str(aura_home)
    return subprocess.run(
        [sys.executable, str(main_py)],
        env=env,
        capture_output=True,
        text=True,
        cwd=str(main_py.parent),
        timeout=30,
    )
