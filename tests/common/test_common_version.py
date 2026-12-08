import tomllib
from pathlib import Path

import pytest

import pypepper
from pypepper.common.version import version

_PYPROJECT = Path(__file__).resolve().parents[2] / "pyproject.toml"


def test_get_version_info():
    ver = version.get_version_info()
    print("Version=", ver)
    assert ver is not None


def test_package_version_matches_pyproject():
    expected = tomllib.loads(_PYPROJECT.read_text(encoding="utf-8"))["project"]["version"]
    assert pypepper.__version__ == expected
    assert pypepper._FALLBACK_VERSION == expected


if __name__ == "__main__":
    pytest.main()
