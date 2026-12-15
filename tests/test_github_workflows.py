"""Regression checks for GitHub Actions workflows, composite actions, and Dependabot."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import yaml

_ROOT = Path(__file__).resolve().parents[1]
_SHA_RE = re.compile(r"^[0-9a-f]{40}$")


def _action_and_workflow_files() -> list[Path]:
    files = sorted((_ROOT / ".github" / "workflows").glob("*.yml"))
    files.extend(sorted((_ROOT / ".github" / "workflows").glob("*.yaml")))
    files.extend(sorted((_ROOT / ".github" / "actions").glob("*/action.yml")))
    files.extend(sorted((_ROOT / ".github" / "actions").glob("*/action.yaml")))
    return files


def _iter_uses_refs(node: Any) -> list[str]:
    refs: list[str] = []
    if isinstance(node, dict):
        if "uses" in node and isinstance(node["uses"], str):
            refs.append(node["uses"])
        for value in node.values():
            refs.extend(_iter_uses_refs(value))
    elif isinstance(node, list):
        for item in node:
            refs.extend(_iter_uses_refs(item))
    return refs


def test_workflows_all_external_actions_pinned_to_sha() -> None:
    files = _action_and_workflow_files()
    assert files, "expected at least one workflow or composite action file"
    for path in files:
        data = yaml.safe_load(path.read_text(encoding="utf-8"))
        for ref in _iter_uses_refs(data):
            if ref.startswith("./"):
                continue
            assert "@" in ref, f"{path}: missing @ref in {ref!r}"
            _, rev = ref.rsplit("@", 1)
            assert _SHA_RE.fullmatch(rev), f"{path}: action {ref!r} must pin a 40-char commit SHA"


def test_test_workflow_triggers_on_dev_dev_ci_and_main() -> None:
    data = yaml.safe_load((_ROOT / ".github" / "workflows" / "test.yaml").read_text(encoding="utf-8"))
    # PyYAML 1.1 parses bare `on:` as boolean True.
    triggers = data.get("on") or data.get(True)
    assert isinstance(triggers, dict)
    for event_name in ("push", "pull_request"):
        event_cfg = triggers[event_name]
        assert "branches-ignore" not in event_cfg
        assert {"dev", "dev-ci", "main"} <= set(event_cfg["branches"])


def test_test_workflow_cancels_only_pull_requests() -> None:
    data = yaml.safe_load((_ROOT / ".github" / "workflows" / "test.yaml").read_text(encoding="utf-8"))
    assert data["concurrency"]["cancel-in-progress"] == "${{ github.event_name == 'pull_request' }}"


def test_publish_workflow_scopes_oidc_id_token() -> None:
    data = yaml.safe_load((_ROOT / ".github" / "workflows" / "publish.yml").read_text(encoding="utf-8"))
    assert data["permissions"] == {"contents": "read"}
    jobs = data["jobs"]
    for job_name, job_cfg in jobs.items():
        perms = job_cfg.get("permissions", {})
        assert isinstance(perms, dict), f"{job_name}: unexpected non-mapping permissions {perms!r}"
        if job_name == "publish":
            assert perms.get("id-token") == "write"
        else:
            assert "id-token" not in perms


def test_dependabot_targets_uv_dev_and_blocks_python_315_prereleases() -> None:
    data = yaml.safe_load((_ROOT / ".github" / "dependabot.yml").read_text(encoding="utf-8"))
    updates = {entry["package-ecosystem"]: entry for entry in data["updates"]}
    assert "pip" not in updates
    assert updates["uv"]["target-branch"] == "dev"
    assert updates["github-actions"]["target-branch"] == "dev"
    docker = updates["docker"]
    assert docker["target-branch"] == "dev"
    python_ignores = [item for item in docker["ignore"] if item["dependency-name"] == "python"]
    assert python_ignores and ">=3.15.0-0" in python_ignores[0]["versions"]
