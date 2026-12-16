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
    data = tomllib.loads(_PYPROJECT.read_text(encoding="utf-8"))
    expected = data["project"]["version"]
    assert pypepper.__version__ == expected
    assert expected == pypepper._FALLBACK_VERSION
    assert any("tzdata" in dep and "win32" in dep for dep in data["project"]["dependencies"])


def test_version_caches_missing_git_json_and_falls_back_to_pkg_version(monkeypatch, tmp_path):
    import builtins
    import json
    import platform

    from pypepper.common.version import Version

    missing_path = str(tmp_path / "missing-git.json")
    v = Version()
    v._version_info_filename = missing_path

    open_calls = {"n": 0}
    real_open = builtins.open

    def counting_open(file, *args, **kwargs):
        if str(file) == missing_path or str(file).endswith("custom-git.json"):
            open_calls["n"] += 1
        return real_open(file, *args, **kwargs)

    monkeypatch.setattr(builtins, "open", counting_open)

    first = v.get_version_info()
    second = v.get_version_info()
    assert open_calls["n"] == 1
    assert first["version"] == pypepper.__version__
    assert first["pythonVersion"] == platform.python_version()
    assert second == first

    # Returning a fresh dict prevents caller mutations from tainting the cache.
    first["version"] = "mutated"
    assert v.get_version_info()["version"] == pypepper.__version__

    # Changing filename or clearing cache reloads cleanly.
    custom = tmp_path / "custom-git.json"
    custom.write_text(json.dumps({"version": "1.2.3", "gitCommit": "abc1234"}), encoding="utf-8")
    v._version_info_filename = str(custom)
    loaded = v.get_version_info()
    assert loaded == {"version": "1.2.3", "gitCommit": "abc1234"}
    assert open_calls["n"] == 2
    assert v.get_version_info() == {"version": "1.2.3", "gitCommit": "abc1234"}
    assert open_calls["n"] == 2

    v.clear_cache()
    assert v.get_version_info() == {"version": "1.2.3", "gitCommit": "abc1234"}
    assert open_calls["n"] == 3

    non_dict = tmp_path / "array-git.json"
    non_dict.write_text("[1, 2, 3]", encoding="utf-8")
    v._version_info_filename = str(non_dict)
    v.clear_cache()
    fallback = v.get_version_info()
    assert fallback["version"] == pypepper.__version__


if __name__ == "__main__":
    pytest.main()
