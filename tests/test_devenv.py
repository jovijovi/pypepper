"""Regression checks for devenv Compose configs and helper shell scripts."""

from __future__ import annotations

import subprocess
from pathlib import Path

import yaml

_ROOT = Path(__file__).resolve().parents[1]
_DEVENV = _ROOT / "devenv"


def test_app_sh_syntax_and_help_from_arbitrary_cwd(tmp_path: Path) -> None:
    app_sh = _DEVENV / "app.sh"
    content = app_sh.read_text(encoding="utf-8")
    assert "SCRIPT_DIR" in content
    assert "detectComposeCmd" in content

    syntax = subprocess.run(["bash", "-n", str(app_sh)], capture_output=True, text=True, check=False)
    assert syntax.returncode == 0, syntax.stderr

    help_run = subprocess.run(
        [str(app_sh)],
        cwd=tmp_path,
        capture_output=True,
        text=True,
        check=False,
    )
    assert help_run.returncode == 1
    assert "Usage:" in help_run.stdout
    assert "app.sh up" in help_run.stdout


def test_dev_yaml_binds_loopback_ports_and_gates_mongo_express() -> None:
    data = yaml.safe_load((_DEVENV / "dev.yaml").read_text(encoding="utf-8"))
    services = data["services"]
    for name, svc in services.items():
        for mapping in svc.get("ports", []):
            assert str(mapping).startswith("127.0.0.1:"), f"{name}: port {mapping!r} must bind 127.0.0.1"

    mongo_express = services["mongo-express"]
    assert "ui" in mongo_express.get("profiles", [])
    env = mongo_express["environment"]
    assert env.get("ME_CONFIG_BASICAUTH") == "true"
    assert "ME_CONFIG_BASICAUTH_USERNAME" in env
    assert "ME_CONFIG_BASICAUTH_PASSWORD" in env
