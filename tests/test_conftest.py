"""Tests verifying tests/conftest.py resets global singletons and state between tests."""

from __future__ import annotations

import time

from pypepper.common import log as log_mod
from pypepper.common import system
from pypepper.common.config import config
from pypepper.common.version import version
from pypepper.helper.db import mongodb
from pypepper.network.http.sse.connection import connection_manager
from pypepper.network.http.sse.security import sse_security
from tests.conftest import _reset_all_registries


def test_reset_all_registries_restores_clean_global_state(monkeypatch):
    def _fake_clock() -> float:
        return 123.0

    def _noop() -> None:
        return None

    closed_aliases: list[str] = []
    orig_close = mongodb.close

    def _tracked_close(alias: str = "default") -> None:
        closed_aliases.append(alias)
        orig_close(alias)

    monkeypatch.setattr(mongodb, "close", _tracked_close)

    connection_manager.MAX_CONNECTIONS = 1
    connection_manager.MAX_CONNECTIONS_PER_IP = 1
    sse_security._clock = _fake_clock
    with sse_security._rate_limit_lock:
        sse_security._rate_limit_buckets["test"] = (123.0, 1)
    with config._lock:
        config._setting = {"stale": True}
        config._deferred_durable_job_store_backend = "memory"
    version._version_info = {"version": "stale"}
    version._cached_filename = "stale.json"
    log_mod.log.set_log_level("ERROR")
    log_mod.log.set_colorize(False)
    system.on_shutdown(_noop)

    assert connection_manager.MAX_CONNECTIONS == 1
    assert sse_security._clock is _fake_clock
    assert config.get_yml_config() == {"stale": True}
    assert system._atexit_registered is True

    _reset_all_registries()

    assert "_max_connections_override" not in connection_manager.__dict__
    assert "_max_connections_per_ip_override" not in connection_manager.__dict__
    assert connection_manager.MAX_CONNECTIONS == connection_manager.DEFAULT_MAX_CONNECTIONS
    assert sse_security._clock is time.monotonic
    assert sse_security._rate_limit_buckets == {}
    assert config.get_yml_config() is None
    assert config._deferred_durable_job_store_backend is None
    assert version._version_info is None
    assert version._cached_filename is None
    assert closed_aliases == ["default"]
    assert str(log_mod.default_log_filter.level) == "TRACE"
    assert bool(log_mod.config["handlers"][0]["colorize"]) is True
    assert system._atexit_registered is False
