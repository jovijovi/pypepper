"""FastAPI HTTP server run helpers (plain and TLS)."""

from __future__ import annotations

import ssl
from collections.abc import AsyncIterator, Mapping
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from typing import Any, cast

import uvicorn
from fastapi import FastAPI
from starlette.types import Lifespan

from pypepper.common.config import config
from pypepper.network.http.handlers import handlers
from pypepper.network.http.interfaces import ITaskHandler

DEFAULT_GRACEFUL_SHUTDOWN_TIMEOUT = 10

# Compatibility shell only — never registered. Prefer :func:`create_app`.
# ``run`` / ``run_without_tls`` / ``run_with_tls`` ignore this object.
app = FastAPI()


async def _disconnect_all_sse() -> None:
    from pypepper.network.http.sse.connection import connection_manager

    await connection_manager.disconnect_all()


@asynccontextmanager
async def _default_lifespan(_application: FastAPI) -> AsyncIterator[None]:
    """Close active SSE streams cleanly during FastAPI lifespan shutdown."""
    try:
        yield
    finally:
        await _disconnect_all_sse()


def _compose_lifespan(user_lifespan: Lifespan[FastAPI]) -> Lifespan[FastAPI]:
    @asynccontextmanager
    async def _lifespan(application: FastAPI) -> AsyncIterator[Mapping[str, Any]]:
        cm = cast(AbstractAsyncContextManager[Mapping[str, Any]], user_lifespan(application))
        async with cm as state:
            try:
                yield state
            finally:
                # Disconnect SSE streams before user lifespan tears down shared resources.
                await _disconnect_all_sse()

    return _lifespan


def _read_uvicorn_network_options() -> tuple[int, Any | None]:
    """Read optional Uvicorn shutdown timeout and proxy forwarding config safely."""
    timeout_graceful = DEFAULT_GRACEFUL_SHUTDOWN_TIMEOUT
    forwarded_allow_ips: Any | None = None
    try:
        network_conf = config.require_yml_config().network
    except Exception:
        return timeout_graceful, forwarded_allow_ips

    raw_timeout = getattr(network_conf, "gracefulShutdownTimeoutSeconds", None)
    if raw_timeout is not None and not isinstance(raw_timeout, bool):
        try:
            parsed = int(raw_timeout)
            if parsed >= 0:
                timeout_graceful = parsed
        except (TypeError, ValueError):
            pass

    raw_forwarded = getattr(network_conf, "forwardedAllowIps", None)
    if raw_forwarded is not None and raw_forwarded != "":
        forwarded_allow_ips = raw_forwarded
    return timeout_graceful, forwarded_allow_ips


def _build_uvicorn_run_kwargs(host: str, port: int, **extra: Any) -> dict[str, Any]:
    timeout_graceful, forwarded_allow_ips = _read_uvicorn_network_options()
    run_kwargs: dict[str, Any] = {
        "host": host,
        "port": port,
        "timeout_keep_alive": 30,
        "timeout_graceful_shutdown": timeout_graceful,
    }
    if forwarded_allow_ips is not None:
        run_kwargs["forwarded_allow_ips"] = forwarded_allow_ips
    run_kwargs.update(extra)
    return run_kwargs


def create_app(
    handlers_: ITaskHandler | None = None,
    *,
    lifespan: Lifespan[FastAPI] | None = None,
) -> FastAPI:
    """Build a new FastAPI app with handlers, middleware, and SSE-aware shutdown lifespan."""
    app_lifespan = _compose_lifespan(lifespan) if lifespan is not None else _default_lifespan
    application = FastAPI(lifespan=app_lifespan)
    handlers.register_handlers(application, handlers_)
    handlers.use_middleware(application, handlers_)
    return application


def run_without_tls(port: int, handlers_: ITaskHandler | None, host: str = "0.0.0.0") -> None:
    application = create_app(handlers_)
    run_kwargs = _build_uvicorn_run_kwargs(host, port)
    uvicorn.run(application, **run_kwargs)


def run_with_tls(port: int, handlers_: ITaskHandler | None, host: str = "0.0.0.0") -> None:
    network_conf = config.require_yml_config().network
    https = network_conf.httpsServer
    cert_file = getattr(https, "certFile", None) or ""
    key_file = getattr(https, "keyFile", None) or ""
    ca_file = getattr(https, "caFile", None) or ""

    if not cert_file or not key_file:
        raise ValueError("HTTPS enabled but certFile/keyFile missing in network.httpsServer config")

    mutual_tls = bool(getattr(https, "mutualTLS", False))
    if mutual_tls and not ca_file:
        raise ValueError("HTTPS mutualTLS enabled but caFile missing in network.httpsServer config")

    application = create_app(handlers_)
    tls_kwargs: dict[str, Any] = {
        "ssl_certfile": cert_file,
        "ssl_keyfile": key_file,
    }
    if mutual_tls:
        # CERT_REQUIRED: uvicorn defaults to CERT_NONE even when ca certs are set.
        tls_kwargs["ssl_ca_certs"] = ca_file
        tls_kwargs["ssl_cert_reqs"] = ssl.CERT_REQUIRED
    run_kwargs = _build_uvicorn_run_kwargs(host, port, **tls_kwargs)
    uvicorn.run(application, **run_kwargs)


def run(handlers_: ITaskHandler | None = None) -> None:
    network_conf = config.require_yml_config().network
    host = getattr(network_conf, "ip", None) or "0.0.0.0"
    if network_conf.httpServer.enable and network_conf.httpsServer.enable:
        raise RuntimeError("Both httpServer and httpsServer are enabled; enable only one")
    if network_conf.httpServer.enable:
        run_without_tls(network_conf.httpServer.port, handlers_, host=host)
    elif network_conf.httpsServer.enable:
        run_with_tls(network_conf.httpsServer.port, handlers_, host=host)
    else:
        raise RuntimeError("Neither httpServer nor httpsServer is enabled in config")
