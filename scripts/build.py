"""Copy runtime source trees and optional .venv/git.json into dist/."""

from __future__ import annotations

import shutil
from pathlib import Path

RUNTIME_DIRS = ("conf", "pypepper", "example")


def _remove_path(path: Path) -> None:
    """Remove an existing file, symlink, or directory tree at ``path``."""
    if not (path.exists() or path.is_symlink()):
        return
    if path.is_dir() and not path.is_symlink():
        shutil.rmtree(path)
    else:
        path.unlink()


def build_dist(root: Path = Path(".")) -> Path:
    """Populate ``root/dist`` with runtime sources and optional ``.venv`` / ``git.json``."""
    dist_dir = root / "dist"
    for rel in RUNTIME_DIRS:
        src = root / rel
        dst = dist_dir / rel
        _remove_path(dst)
        shutil.copytree(src, dst, symlinks=True)

    venv_src = root / ".venv"
    venv_dst = dist_dir / ".venv"
    _remove_path(venv_dst)
    if venv_src.is_dir():
        # Preserve interpreter symlinks instead of dereferencing system Python binaries.
        shutil.copytree(venv_src, venv_dst, symlinks=True)
    else:
        print("[BUILD] .venv not found; skipped (use `python -m build` for PyPI packages)")

    git_json_src = root / "git.json"
    git_json_dst = dist_dir / "git.json"
    if git_json_src.is_file():
        _remove_path(git_json_dst)
        shutil.copy2(git_json_src, git_json_dst)
    else:
        _remove_path(git_json_dst)

    return dist_dir


if __name__ == "__main__":
    build_dist()
