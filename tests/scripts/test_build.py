"""Unit tests for scripts/build.py dist packaging."""

from __future__ import annotations

import importlib.util
import shutil
from pathlib import Path

_SCRIPT = Path(__file__).resolve().parents[2] / "scripts" / "build.py"


def _load_build():
    spec = importlib.util.spec_from_file_location("build_script", _SCRIPT)
    assert spec is not None and spec.loader is not None
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def _seed_tree(root: Path) -> None:
    (root / "conf").mkdir()
    (root / "conf" / "app.config.yaml").write_text("log: {}\n", encoding="utf-8")
    (root / "pypepper").mkdir()
    (root / "pypepper" / "__init__.py").write_text("", encoding="utf-8")
    (root / "example" / "server").mkdir(parents=True)
    (root / "example" / "server" / "app.py").write_text("print('ok')\n", encoding="utf-8")


def test_build_dist_without_git_json_or_venv(tmp_path):
    builder = _load_build()
    _seed_tree(tmp_path)

    dist = builder.build_dist(tmp_path)
    assert (dist / "conf" / "app.config.yaml").is_file()
    assert (dist / "pypepper" / "__init__.py").is_file()
    assert (dist / "example" / "server" / "app.py").is_file()
    assert not (dist / ".venv").exists()
    assert not (dist / "git.json").exists()


def test_build_dist_copies_and_cleans_optional_git_json_and_venv(tmp_path):
    builder = _load_build()
    _seed_tree(tmp_path)
    (tmp_path / ".venv" / "bin").mkdir(parents=True)
    (tmp_path / ".venv" / "bin" / "python").write_text("", encoding="utf-8")
    (tmp_path / "git.json").write_text('{"version": "dev.abc"}\n', encoding="utf-8")

    dist = builder.build_dist(tmp_path)
    assert (dist / ".venv" / "bin" / "python").is_file()
    assert (dist / "git.json").read_text(encoding="utf-8") == '{"version": "dev.abc"}\n'

    # Rebuilding without root git.json or .venv must remove stale dist copies.
    (tmp_path / "git.json").unlink()
    shutil.rmtree(tmp_path / ".venv")
    builder.build_dist(tmp_path)
    assert not (dist / "git.json").exists()
    assert not (dist / ".venv").exists()


def test_build_dist_preserves_symlinks_in_venv(tmp_path):
    builder = _load_build()
    _seed_tree(tmp_path)
    bin_dir = tmp_path / ".venv" / "bin"
    bin_dir.mkdir(parents=True)
    target = bin_dir / "python3.13"
    target.write_text("#!/bin/sh\n", encoding="utf-8")
    link = bin_dir / "python"
    link.symlink_to("python3.13")

    dist = builder.build_dist(tmp_path)
    copied_link = dist / ".venv" / "bin" / "python"
    assert copied_link.is_symlink()
    assert copied_link.readlink() == Path("python3.13")


def test_build_dist_cleans_broken_symlinks_files_and_preserves_runtime_symlinks(tmp_path):
    builder = _load_build()
    _seed_tree(tmp_path)
    (tmp_path / "conf" / "app.link").symlink_to("app.config.yaml")

    dist = tmp_path / "dist"
    dist.mkdir()
    # Pre-seed stale file / broken symlinks where directories or files will be placed.
    (dist / "conf").write_text("stale-file", encoding="utf-8")
    (dist / ".venv").symlink_to(tmp_path / "nonexistent-venv")
    (dist / "git.json").symlink_to(tmp_path / "nonexistent-git-json")

    built = builder.build_dist(tmp_path)
    assert (built / "conf" / "app.config.yaml").is_file()
    assert (built / "conf" / "app.link").is_symlink()
    assert not (built / ".venv").exists() and not (built / ".venv").is_symlink()
    assert not (built / "git.json").exists() and not (built / "git.json").is_symlink()
