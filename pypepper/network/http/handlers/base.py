"""Built-in health, ping, and metrics handlers."""

from __future__ import annotations

import time
from typing import Any, cast

from fastapi import HTTPException, Request, status
from starlette.responses import JSONResponse

from pypepper.common.config import config
from pypepper.common.log import Logger, log
from pypepper.common.version import version
from pypepper.network.http import response
from pypepper.network.http._auth import extract_bearer_or_api_key, matches_valid_key, normalize_valid_keys

_PROCESS_START = time.monotonic()


def _request_log(request: Request) -> Logger:
    req_id = getattr(request.state, "request_id", None)
    return cast(Logger, log.request_id(req_id) if req_id is not None else log.request_id())


def _read_metrics_settings() -> tuple[bool, bool, list[str]]:
    """Return ``(enabled, require_auth, valid_keys)`` with backwards-compatible defaults."""
    yml = config.get_yml_config()
    network_conf = getattr(yml, "network", None) if yml is not None else None
    metrics_conf = getattr(network_conf, "metrics", None) if network_conf is not None else None
    if metrics_conf is None:
        return True, False, []

    raw_enabled = getattr(metrics_conf, "enabled", None)
    enabled = True if raw_enabled is None else bool(raw_enabled)

    raw_require_auth = getattr(metrics_conf, "requireAuth", None)
    require_auth = False if raw_require_auth is None else bool(raw_require_auth)

    raw_keys: Any = getattr(metrics_conf, "validKeys", None)
    valid_keys = normalize_valid_keys(raw_keys)
    return enabled, require_auth, valid_keys


def _enforce_metrics_access(request: Request) -> None:
    enabled, require_auth, valid_keys = _read_metrics_settings()
    if not enabled:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Not Found")
    if not require_auth:
        return
    if not valid_keys:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail="Metrics authentication is enabled without configured validKeys",
        )
    api_key = extract_bearer_or_api_key(request.headers)
    if not isinstance(api_key, str) or not api_key or not matches_valid_key(api_key, valid_keys):
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Invalid or missing API key",
            headers={"WWW-Authenticate": "Bearer"},
        )


async def health(request: Request) -> JSONResponse:
    _request_log(request).trace("Receive HealthCheck. URL.Path={}", request.url.path)
    return response.build_response(code="200", data=version.get_version_info(), msg="OK")


async def ping() -> str:
    log.request_id().debug("pong")
    return "pong"


async def metrics(request: Request) -> JSONResponse:
    _enforce_metrics_access(request)
    _request_log(request).info("Receive MetricsCheck. URL.Path={}", request.url.path)
    data = {
        "uptime_seconds": max(0.0, round(time.monotonic() - _PROCESS_START, 3)),
        "version": version.get_version_info(),
    }
    try:
        from pypepper.network.http.sse.connection import connection_manager

        stats = connection_manager.get_stats()
        data["sse"] = {
            "total_connections": stats.get("total_connections", 0),
            "active_connections": stats.get("active_connections", 0),
            "total_dropped_events": stats.get("total_dropped_events", 0),
        }
    except Exception:
        pass
    return response.build_response(code="200", data=data, msg="OK")
