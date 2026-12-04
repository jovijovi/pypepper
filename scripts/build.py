"""Copy runtime source trees and optional .venv/git.json into dist/."""

from __future__ import annotations

import shutil
from pathlib import Path

RUNTIME_DIRS = ("conf", "pypepper", "example")


def build_dist(root: Path = Path(".")) -> Path:
    """Populate ``root/dist`` with runtime sources and optional ``.venv`` / ``git.json``."""
    dist_dir = root / "dist"
    for rel in RUNTIME_DIRS:
        src = root / rel
        dst = dist_dir / rel
        if dst.exists():
            shutil.rmtree(dst)
        shutil.copytree(src, dst)

    venv_src = root / ".venv"
    venv_dst = dist_dir / ".venv"
    if venv_src.is_dir():
        if venv_dst.exists():
            shutil.rmtree(venv_dst)
        shutil.copytree(venv_src, venv_dst)
    else:
        if venv_dst.exists():
            shutil.rmtree(venv_dst)
        print("[BUILD] .venv not found; skipped (use `python -m build` for PyPI packages)")

    git_json_src = root / "git.json"
    git_json_dst = dist_dir / "git.json"
    if git_json_src.is_file():
        shutil.copy2(git_json_src, git_json_dst)
    elif git_json_dst.exists() or git_json_dst.is_symlink():
        git_json_dst.unlink()

    return dist_dir


if __name__ == "__main__":
    build_dist()
