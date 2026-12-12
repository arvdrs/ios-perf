"""Finding ffmpeg and mitmdump without root (ios_perf/tools.py)."""

from __future__ import annotations

import stat
import sys
import types
from pathlib import Path

import pytest

from ios_perf import tools


def make_exe(path: Path) -> Path:
    path.write_text("#!/bin/sh\n")
    path.chmod(path.stat().st_mode | stat.S_IXUSR)
    return path


@pytest.fixture
def empty_path(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> Path:
    """No ffmpeg/mitmdump on PATH, no env overrides, no imageio_ffmpeg, a fake interpreter."""
    monkeypatch.setenv("PATH", str(tmp_path / "nothing"))
    monkeypatch.delenv(tools.FFMPEG_ENV, raising=False)
    monkeypatch.delenv(tools.MITMDUMP_ENV, raising=False)
    monkeypatch.setitem(sys.modules, "imageio_ffmpeg", None)  # import fails
    venv_bin = tmp_path / "venv" / "bin"
    venv_bin.mkdir(parents=True)
    monkeypatch.setattr(sys, "executable", str(venv_bin / "python"))
    monkeypatch.setattr(sys, "prefix", str(tmp_path / "venv"))
    return venv_bin


def test_nothing_found(empty_path: Path) -> None:
    assert tools.find_ffmpeg() is None
    assert tools.find_mitmdump() is None


def test_env_override_wins(empty_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(tools.FFMPEG_ENV, "/opt/ff/ffmpeg")
    monkeypatch.setenv(tools.MITMDUMP_ENV, "/opt/mitm/mitmdump")
    assert tools.find_ffmpeg() == "/opt/ff/ffmpeg"
    assert tools.find_tool("mitmdump") == "/opt/mitm/mitmdump"


def test_path_lookup(empty_path: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    ff = make_exe(bin_dir / "ffmpeg")
    monkeypatch.setenv("PATH", str(bin_dir))
    assert tools.find_ffmpeg() == str(ff)


def test_mitmdump_beside_inactive_venv(empty_path: Path) -> None:
    mitm = make_exe(empty_path / "mitmdump")
    assert tools.find_mitmdump() == str(mitm)


def test_imageio_ffmpeg_fallback(
    empty_path: Path, monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    binary = make_exe(tmp_path / "ffmpeg-linux-x86_64-v9.0.2")
    fake = types.ModuleType("imageio_ffmpeg")
    fake.get_ffmpeg_exe = lambda: str(binary)  # type: ignore[attr-defined]
    monkeypatch.setitem(sys.modules, "imageio_ffmpeg", fake)
    assert tools.find_ffmpeg() == str(binary)
