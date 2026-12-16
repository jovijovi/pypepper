"""YAML config loading and typed configuration models."""

from __future__ import annotations

import argparse
import os.path
from threading import RLock
from typing import Any, cast

import yaml
from box import Box

from pypepper.common.log import log


class ConfHTTPServer:
    enable: bool
    port: int


class ConfHTTPSServer:
    enable: bool
    port: int
    mutualTLS: bool
    certFile: str = ""
    keyFile: str = ""
    caFile: str = ""
    keyfilePassword: str | None = None
    ciphers: str | None = None


class ConfNetworkMetrics:
    enabled: bool = True
    requireAuth: bool = False
    validKeys: list[str]


class ConfNetwork:
    ip: str
    gracefulShutdownTimeoutSeconds: int = 10
    proxyHeaders: bool = True
    forwardedAllowIps: str | list[str] | None = None
    limitConcurrency: int | None = None
    h11MaxIncompleteEventSize: int | None = None
    maxBodySizeBytes: int | None = None
    metrics: ConfNetworkMetrics
    httpServer: ConfHTTPServer
    httpsServer: ConfHTTPSServer


class ConfServiceInfo:
    version: str
    hostName: str
    serviceName: str
    processName: str
    ip: str
    port: int
    tags: list[str]
    id: str


class ConfLog:
    level: str
    colorize: bool


class ConfSSEAuthentication:
    enabled: bool
    validKeys: list


class ConfSSERateLimit:
    enabled: bool
    maxRequestsPerMinute: int


class ConfSSE:
    maxTotalConnections: int
    maxConnectionsPerIP: int
    maxQueueSize: int
    streamTimeoutSeconds: int
    authentication: ConfSSEAuthentication
    rateLimit: ConfSSERateLimit


class ConfTracingOTLP:
    enabled: bool
    endpoint: str
    batch: bool = True


class ConfTracing:
    enabled: bool
    serviceName: str
    console: bool
    recordQuery: bool = False
    otlp: ConfTracingOTLP


class ConfSchedulerJobStore:
    backend: str
    uri: str | None
    host: str | None
    port: int | None
    username: str | None
    password: str | None
    db: str | None
    sslmode: str | None
    charset: str | None
    auth_source: str | None


class ConfScheduler:
    jobStore: ConfSchedulerJobStore


class YmlConfig:
    network: ConfNetwork
    serviceInfo: ConfServiceInfo
    log: ConfLog
    sse: ConfSSE
    tracing: ConfTracing
    scheduler: ConfScheduler
    custom: Any


class Config:
    _default_config_path = "./conf/"
    _default_config_filename = "app.config.yaml"
    _default_config_filepath = os.path.join(_default_config_path, _default_config_filename)

    def __init__(self) -> None:
        self._lock = RLock()
        self._load_lock = RLock()
        self._setting: Any = None
        self._deferred_durable_job_store_backend: str | None = None

    def reset(self) -> None:
        """Clear loaded YAML settings and deferred backend state."""
        with self._load_lock, self._lock:
            self._setting = None
            self._deferred_durable_job_store_backend = None

    def _get_parser(self) -> argparse.ArgumentParser:
        parser = argparse.ArgumentParser(add_help=False)
        parser.add_argument(
            "-c",
            "--config",
            type=str,
            default=os.path.join(self._default_config_filepath),
            nargs="?",
            help="config filename & path",
        )
        return parser

    def load_config(self, filename: str | None = None) -> None:
        if filename:
            service_config_filename = os.path.abspath(filename)
        else:
            parser = self._get_parser()
            args, unknown = parser.parse_known_args()
            if unknown:
                log.warn(f"Ignoring unknown CLI arguments: {unknown}")
            # Bare ``-c`` yields None (nargs=? without const); fall back to default path.
            service_config_filename = os.path.abspath(args.config or self._default_config_filepath)

        with open(service_config_filename, encoding="utf-8") as fd:
            data = fd.read()
        raw_loaded = yaml.safe_load(data)
        if raw_loaded is None:
            raw_loaded = {}
        if not isinstance(raw_loaded, dict):
            raise ValueError(f"Config YAML root must be a mapping, got {type(raw_loaded).__name__}")
        setting = Box(raw_loaded)

        with self._load_lock:
            from pypepper.common.tracing import setup as tracing_setup

            # Configure tracing before mutating in-memory config/log state so
            # missing [tracing] extras or setup errors never leave partial writes,
            # and slow OTLP flushes do not block concurrent get_yml_config() reads.
            tracing_setup.setup_from_config(setting)

            log_cfg = getattr(setting, "log", None)
            if log_cfg is not None:
                level = getattr(log_cfg, "level", None)
                if level is not None:
                    log.set_log_level(str(level))
                colorize = getattr(log_cfg, "colorize", None)
                if colorize is not None:
                    log.set_colorize(bool(colorize))

            deferred_backend = self._declared_durable_job_store_backend(setting)
            with self._lock:
                self._setting = setting
                self._deferred_durable_job_store_backend = deferred_backend

    @staticmethod
    def _declared_durable_job_store_backend(yml: Any) -> str | None:
        if yml is None or not hasattr(yml, "scheduler") or yml.scheduler is None:
            return None
        job_store = getattr(yml.scheduler, "jobStore", None)
        if job_store is None:
            return None
        backend = getattr(job_store, "backend", None)
        if backend is None:
            return None
        name = str(backend).strip().lower()
        if name in ("", "memory"):
            return None
        return str(backend)

    def refresh_scheduler_job_store_deferred(self) -> None:
        """
        Re-read durable ``scheduler.jobStore`` from the current YAML into the deferred flag.

        Counterpart to :meth:`mark_scheduler_job_store_applied` (used by ``reset_job_store``
        and ``load_config``). Memory / missing backends clear the flag.
        """
        with self._lock:
            self._deferred_durable_job_store_backend = self._declared_durable_job_store_backend(self._setting)

    def mark_scheduler_job_store_applied(self) -> None:
        """Clear the deferred durable jobStore flag (called after setup/configure)."""
        with self._lock:
            self._deferred_durable_job_store_backend = None

    def ensure_scheduler_job_store_applied(self, *, using_default_memory_store: bool = True) -> None:
        """
        Raise if YAML declared a durable jobStore that has not been applied yet.

        When a non-memory store is already installed (``using_default_memory_store=False``),
        treat the deferred declaration as satisfied so configure-before-load and reload
        after setup do not false-positive.
        """
        with self._lock:
            backend = self._deferred_durable_job_store_backend
            if backend is None:
                return
            if not using_default_memory_store:
                self._deferred_durable_job_store_backend = None
                return
        raise ValueError(
            f"scheduler.jobStore.backend={backend!r} is present in YAML but not applied by "
            "load_config; call pypepper.scheduler.store.setup_from_config(...) after load "
            "before persisting jobs"
        )

    def get_yml_config(self) -> YmlConfig | None:
        """Return the active loaded YAML configuration tree, or ``None`` if unloaded."""
        with self._lock:
            # Runtime holds a populated Box after load_config(), else None.
            return cast(YmlConfig | None, self._setting)

    def require_yml_config(self) -> YmlConfig:
        """Return the active loaded YAML configuration tree or raise ``RuntimeError``."""
        yml = self.get_yml_config()
        if yml is None:
            raise RuntimeError("YAML configuration is not loaded")
        return yml


config = Config()
