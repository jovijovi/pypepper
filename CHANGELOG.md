# Changelog

## Unreleased

## 0.9.0

### Breaking
- **Single dependency source (`uv`)**: removed `requirements.txt`, `requirements-dev.txt`, `scripts/publish.sh`, and `scripts/publish_test.sh`. Local setup and CI workflows standardize exclusively on `pyproject.toml` + `uv.lock` (`uv sync --locked --all-extras --dev` or `--no-dev`), and `make audit` / `scripts/pip_audit.py` audit only the locked `uv.lock` export graph (`uv export --locked`).
- **Crypto allowlist & explicit unencrypted PEM export**: `pypepper.common.security.crypto.digest` replaces its two-entry weak-hash denylist with `ALLOWED_DIGEST_ALGS` (`sha224`, `sha256`, `sha384`, `sha512`, `sha3_224`, `sha3_256`, `sha3_384`, `sha3_512`, `blake2b`, `blake2s`) and strict string checks (blocking aliases/OIDs such as `sha-1`, `ssl3-md5`, `1.3.14.3.2.26`, `ripemd160`); `ECDSA.get_private_key_pem()` rejects empty or non-`bytes` passphrases (pass `passphrase=None` explicitly for `NoEncryption()`); `algorithm.hash_algorithms` is now an immutable `MappingProxyType`.
- **DB URI encoding, Mongo alias isolation, & rehydration guard**: `pypepper.helper.db.uri` uses RFC 3986 `quote(..., safe="")` + `urlencode` query parameters, brackets IPv6 hosts cleanly, and rejects control characters or malformed hosts/ports/query parameters; `MongoJobStore` refuses opening a duplicate active store on the same `alias` until closed; `Job.from_record()` blocks `scheduled()` / `async_scheduled()` when hydrated from an `InProgress` or terminal snapshot.
- **PEP 562 static attribute checks**: the 6 lazy packages (`pypepper.helper`, `pypepper.helper.db`, `pypepper.network`, `pypepper.network.http`, `pypepper.network.http.sse`, `pypepper.common.tracing`) gate runtime `__getattr__` / `__dir__` inside the `else:` branch of `if TYPE_CHECKING:` so static unknown-attribute accesses fail `mypy`; internal `pypepper.*` and core `ModuleNotFoundError`s propagate unwrapped instead of turning into missing-extra errors.
- **HTTP, SSE, Event, & Context input boundaries**: `RequestIdMiddleware` restricts `X-Request-ID` to `[A-Za-z0-9._:/-]{1,128}` and escapes control characters in logs; `response.error()` defaults to `expose_detail=False`; `@require_sse_api_key` handles arbitrary parameter ordering and rejects callables without a `Request` argument (`TypeError`); `SSEEvent` validates `retry`, `id`, and mutually exclusive `data`/`raw_data` eagerly; `pypepper.common.context.born()` rejects invalid `parent.index` (`> length - 1`) with `ValueError`; `Event.unmarshal()` enforces `max_bytes` (`DEFAULT_MAX_EVENT_BYTES`) and `Event.add_payload(..., hash_alg=None)` clears stale `digest`.
- **Windows timezone dependency**: core dependencies add `"tzdata>=2024.1; sys_platform == 'win32'"` for stdlib `zoneinfo` support on Windows.

### Migration Guide (0.8.0 → 0.9.0)
1. **Install & audit**: switch `pip install -r requirements*.txt` to `uv sync --locked --all-extras --dev` (or `--no-dev` for runtime), and replace legacy `scripts/publish*.sh` with `make publish` / `make publish-test`.
2. **Crypto callers**: audit callers of `ECDSA.get_private_key_pem()` so unencrypted exports explicitly pass `passphrase=None` (empty `b""` now raises `ValueError`), and verify digest algorithms are in `ALLOWED_DIGEST_ALGS`.
3. **Async scheduling & stores**: call `await job.async_scheduled()` from coroutines; call `close()` / `dispose()` (or pass distinct `alias`) before reusing a `MongoJobStore` alias; and pass `auth_source="test"` when connecting to the local `devenv` MongoDB user via discrete `mongodb.Config` fields.

### Added
- **Async scheduling**: added `await job.async_scheduled()` and `await dispatcher.async_dispatch(job)` alongside `Job.from_record()` status fencing and OCC snapshot helpers (`persist_snapshot_with_occ_refresh`).
- **HTTP/SSE lifecycle & dependencies**: added `verify_sse_api_key` FastAPI `Depends(...)` dependency (`pypepper.network.http.sse`), pre-header `_ManagedEventSourceResponse` (`sse_response`) enforcing connection limits (`503`/`429`) before flushing HTTP `200`, and `Cache-Control: no-cache` + `X-Accel-Buffering: no` headers.
- **Job stores & helpers**: added `ensure_schema: bool = True` and MySQL `LONGTEXT` payload support to `SqlJobStore`, composite list indexes on `SqlJobStore` `(channel_id, created, id)` and `MongoJobStore` `(channel_id, created, _id)`, `MongoJobStore.close()`/`dispose()` context manager support, `mongodb.ping()` health check + `uri.validate_uri()` explicit-URI scheme/control-char validation, and `atexit`/pooled `Engine` lifecycle management (`mysql.dispose()`, `postgres.dispose()`, `dispose_all_sql()`).
- **Test reset & lazy loader utilities**: added `make_lazy_accessors` (module `__dict__` caching + `__dir__`), `Loader.reset()`, `Config.reset()`, `Logger.reset()`, `SSEConnectionManager.reset()`, `SSESecurityManager.reset()`, `Version.clear_cache()`, `shutdown_soft_timeout_pool()`, and expanded `tests/conftest.py` isolation coverage.
- **CI, Dependabot & Docs**: added `.github/actions/setup-uv-env/action.yml`, CI `docker` smoke job (`test.yaml` with ephemeral port/container naming and image `HEALTHCHECK` verification), `EXPOSE 55550` + `/health` `HEALTHCHECK` in `docker/Dockerfile`, `twine check --strict` pre-upload validation, `dev` branch CI coverage across `push`/`pull_request` + 40-char commit SHA pinning on all external GitHub Actions, Dependabot `uv` ecosystem (`target-branch: dev`, Docker `python >=3.15.0-0` ignore), and three-branch workflow docs (`dev` → `dev-ci` → `main` in `CONTRIBUTING.md` and `docs/guides/release.md`).

### Fixed
- **Signal shutdown & tracing isolation (#116)**: replaced lock-acquiring `Event.set()` inside POSIX signal handlers with `_SignalSafeEvent`, prioritized `atexit` user hooks ahead of `tracing_shutdown()` / `log.close()` even across `BaseException`, and preserved host `TracerProvider`s when `tracing.enabled: false`.
- **SSE ASGI 2.3 cancellation, Uvicorn graceful drain & pure ASGI tracing (#117, PEP-24)**: shielded `sse_stream()` disconnect cleanup via `anyio.CancelScope(shield=True)`, wired SSE disconnect into `_GracefulSSEServer.shutdown()` ahead of `timeout_graceful_shutdown` (as well as FastAPI `lifespan`), added `server.create_server()` / `server.serve_app()` (adopted in `example/sse/app.py`), added `network.metrics.enabled` / `requireAuth` / `validKeys` toggles with `time.monotonic()` uptime, `network.proxyHeaders` toggle + wildcard `forwardedAllowIps='*'` warning, optional `limitConcurrency` / `h11MaxIncompleteEventSize` / `maxBodySizeBytes` (`413` guard), TLSv1.2+ floor (`ssl_context_factory`) with optional `ciphers`/`keyfilePassword`, fail-closed HTTP `503` when YAML/`sse` config is missing, positive `maxQueueSize` & `streamTimeoutSeconds` DoS guards, `client_ip=None` & `auth-off` rate-limit bucketing fixes, replaced `BaseHTTPMiddleware` with pure ASGI `TracingMiddleware` (cleanly handling `ClientDisconnect` & `asyncio.CancelledError`) and `RequestIdMiddleware`, fixed non-ASCII `compare_digest`, switched rate limiting to O(1) `OrderedDict`, and eliminated replay duplicate/gap races across `connect()` / `broadcast()`.
- **Scheduler cross-loop, worker cancel & DB store hardening (#118, PEP-25)**: prevented orphaned `get_task` cancellation swallows in `Channel.receive()`, rebound loop-bound `Queue`/`Event` primitives safely across sequential `asyncio.run()` loops, propagated `stop_task` exceptions, guarded active multi-loop `receive()` from clobbering `_loop`, avoided busy-polling paused consumer loops via FIFO `_deferred_puts`, marshaled foreign-loop `send()` / `send_nowait()` / `request_stop()` cleanly via `call_soon_threadsafe`, made `ChannelManager.remove()` idempotent, added shielded `job.cancel()` + bounded workflow join on external `Worker._process()` `asyncio.CancelledError`, eliminated `is_cancelled()` TOCTOU races in `Worker` & `Job.cancel()`, serialized `Workflow._execute_once()` `_inflight` claims atomically, synced `persist_snapshot_with_occ_refresh()` version/updated fields on durable status matches, avoided MySQL `REPEATABLE READ` `X,GAP`/`S->X` deadlocks in `SqlJobStore.put()` (and added PG `ON CONFLICT ... RETURNING`, `idx_scheduler_jobs_created_id`, and legacy MySQL `TEXT` → `LONGTEXT` migration), added `MongoJobStore` global sort index + pre-close config validation, and fixed `devenv/app.sh` `SCRIPT_DIR` / `dev.yaml` loopback ports, `pytest.ini` loop-scope config, `conftest.py` (`version.clear_cache()` / `mongodb.close()`), and live-DB helper test cleanup.
- **Container logging, concurrency & DB pools (#119, #120, PEP-23)**: avoided import-time `getpass.getuser()` / global `logger.remove()` crashes in minimal containers, locked `Cache` / `Config` / `Loader` / `Version`, prevented `Config.load_config` torn partial writes and slow OTLP flush lock contention (`get_yml_config() -> YmlConfig | None`, `require_yml_config()`, `_get_parser(add_help=False)`), added 50ms signal-wait slicing on `_SignalSafeEvent.wait(timeout=...)` and locked `reset_shutdown_state()`, kept host `trace.set_tracer_provider()` unblocked after `tracing.shutdown()` with bounded `force_flush()`, normalized `log.set_log_level()` (`WARN` + case-insensitive) with dynamic `stdout` proxy and zero-init `request_id()`, tightened `retry.run()` callable typing (`Callable[[], T]`), `get_hash_algorithm()` type validation, `uri._format_host()` mid-host bracket/`%zone`/query space checks, converted recursive `Context.trace()` and `context.born()` to iterative loops, switched `rand_int_seed` to `secrets.randbelow`, extended `custom_uuid(length)` cleanly, closed `CursorResult` cleanly in `ping_connection`, pooled SQL engines without leaks, scoped `mongodb.close(alias=...)`, daemonized `Workflow`'s timeout pool, rolled back `FSM._transition` on `BaseException`, and added slot-safe value equality on `Event`/`State`.
- **Strict typing, lint, Docker, Makefile & docs (#121, #122, #123)**: enabled global `disallow_untyped_defs` / `warn_return_any` in `mypy` and `tests/` `ruff` checks, tightened `scripts/check_mutable_class_attrs.py`, fixed `-O` helper compatibility & `_FailPutProxy.close()` cleanup leak in DB tests, built `/opt/app/.venv` directly in `docker/Dockerfile` while preserving symlinks in `scripts/build.py`, excluded `.git`/`.ruff_cache/`/`.tmp/` in `.dockerignore`, sanitized slashed branch names in `Makefile` Docker tags & expanded `make clean`, fixed `devenv/app.sh down`, removed the opaque `#fdfcfc` background in `docs/logo/logo.svg`, and added `auth_source="test"` in `docs/guides/helper-db.md`.

### Changed
- **Production and optional extra dependencies (#115)**: `fastapi` `0.165.1` → `0.165.2`, `uvicorn` `0.55.0` → `0.56.0`, `sqlalchemy` `2.1.9` → `2.1.10`, `opentelemetry-api` / `opentelemetry-sdk` / `opentelemetry-exporter-otlp-proto-http` `1.45.3` → `1.46.1` (with coupled transitive OpenTelemetry packages `0.66b3` → `0.67b1` and `1.45.3` → `1.46.1`).
- **Build & CI tooling**: pinned CI `uv` (`0.13.13`) across workflows matching `docker/Dockerfile`; scoped `publish.yml` `id-token: write` to the `publish` job only; capped `mkdocs-material>=9.8.2,<10` pending future Zensical migration.

## 0.8.0

### Breaking
- **Graceful signal shutdown**: `pypepper.common.system.shutdown()` and `handler()` no longer call `os.abort()` (exit code 134); first signal sets the shutdown flag and raises `SystemExit(0)` so `finally` blocks and `atexit` hooks flush tracing and close logs cleanly outside the signal frame (second signal forces `os._exit(128 + sig)`).
- **HTTP tracing privacy & OTLP batching**: `TracingMiddleware` no longer records `url.query` by default (opt in via `tracing.recordQuery: true` or `TracingMiddleware(..., record_query=True)`), and OTLP HTTP export now uses `BatchSpanProcessor` by default (set `tracing.otlp.batch: false` for `SimpleSpanProcessor`).
- **Optional dependency extras**: `pip install pypepper` now installs only minimal core dependencies (`cachetools`, `cryptography`, `loguru`, `python-box`, `pyyaml`). Install domain extras as needed: `pypepper[http]`, `pypepper[sql]`, `pypepper[mongo]`, `pypepper[tracing]`, or `pypepper[all]`.
- **SSE replay isolation**: `Last-Event-ID` replay is now opt-in and isolated by `replay_scope` (`None` by default disables shared replay). Pass `replay_scope` to `sse_stream(...)`, `SSEConnectionManager.connect(...)`, and `SSEConnectionManager.broadcast(..., replay_scope=...)`. Private `BaseSSEHandler.on_connect` welcome events are no longer recorded in replay buffers.
- **SSE frame validation**: `SSEEvent` and `_serialize_sse_event` now reject CR/LF (`\r`/`\n`) in `event`, `id`, and `comment` with `ValueError` to prevent SSE frame injection.
- **SSE rate limiter reset**: `SSESecurityManager` replaces `TTLCache` with a monotonic 60s fixed-window counter; tests should call `sse_security.reset_rate_limits()` instead of replacing `_rate_limit_cache`.

### Added
- `pypepper.common.system`: `on_shutdown()`, `run_shutdown_hooks()`, `is_shutting_down()`, `get_shutdown_event()`, and `reset_shutdown_state()`.
- `TracingMiddleware`: extracts incoming W3C `traceparent`/`tracestate` headers via `opentelemetry.propagate.extract`.
- `SSEConnectionManager.clear_replay_log(scope=None)` and `SSESecurityManager.reset_rate_limits()`.
- `pypepper.event`: `Event.unmarshal(raw)` / `event.unmarshal(raw)` symmetric JSON deserialization preserving binary payload/digest and signature verification.
- `IJobStore.list(channel_id=None, *, limit=None, offset=0)`: backward-compatible deterministic `(created, id)` pagination across `InMemoryJobStore`, `SqlJobStore`, and `MongoJobStore`.
- `SqlJobStore.dispose()` / `close()` and context manager support, `pool_pre_ping=True`, and `idx_scheduler_jobs_channel_id` index creation (including legacy schema migration).
- `pypepper.common.tracing.is_tracing_available()` and zero-dependency NoOp tracer fallback so core `common`, `event`, `fsm`, and `scheduler` modules run without `[tracing]` or `[http]` installed.
- `pypepper.__version__`: package-level version attribute backed by `importlib.metadata` with source-checkout fallback matching `pyproject.toml`.

### Fixed
- **SSE stream cleanup**: `sse_stream()` now cancels the background `generate_events` task inside `finally` (fixing background task leaks on client `aclose()`), isolates `on_disconnect` failures from `connection_manager.disconnect()`, wakes blocked streams immediately on server-side `disconnect()`, preserves empty `raw_data=""` lines, avoids double-counting replaced `connection_id`s against connection limits, and guards disconnect removal by connection identity so replaced streams cannot evict their replacement.
- **SSE rate limiting**: fixed-window counter no longer extends the 60s window on every request hit, preventing steady low-rate clients from hitting 429 lockouts.
- **Scheduler concurrency & persistence**: `Worker` offloads synchronous job-store I/O via `asyncio.to_thread`; `Job` guards FSM/state transitions with an instance `RLock` (never held across store I/O), validates `CANCEL` before setting `_cancel_event`, and skips redundant post-update `store.get()` round-trips (including after `Job.from_record`); `MongoJobStore` uses instance-local thread-safe PyMongo Collection handles instead of `mongoengine.switch_db` and forwards `uuid_representation`; `Workflow._inflight` auto-cleans late-finishing Futures via `add_done_callback` and interrupts `retry_delay` promptly on cancel.
- **Event & FSM**: added `__slots__ = ()` on `Header`, `Payload`, `Data`, and `Event` (rejecting unknown `Payload` dict keys with `ValueError`); replaced JSON string keys in `FSM` with immutable tuples and fixed `FSM._transition` to check `context is not None` so empty `{}` contexts are passed through instead of dropped.
- **DB helper & SQL schema sync**: `mysql.ping()` and `postgres.ping()` now run a real `SELECT 1` probe (returning `False` on closed/broken connections without leaving dangling autobegin transactions); `pypepper.helper.db.mongodb.connect()` forwards `cfg.uuid_representation`; `devenv/init/{mysql,postgres}/scheduler_jobs.sql` now include the `payload` column.
- **Examples & Docker packaging**: fixed `example/scheduler/app.py` to pass `Tag` objects instead of strings and replaced `assert` checks with explicit runtime errors; updated `docker/Dockerfile` to sync with `--all-extras` (for `example/server/app.py` after the optional-extras split) and build cleanly without a pre-generated root `git.json`.
- **Local dev environment sync**: included `pypepper[all]` in `[dependency-groups] dev` so default `uv sync` and `uv run` retain all optional extras for `mypy` and full tests; updated `Makefile` so `make build-prepare` runs `uv sync --locked --all-extras --dev` and Python/CLI `make` targets (`lint`, `check`, `test`, `docs`, `docs-serve`, `audit`, `build`, `publish*`) auto-resolve `VIRTUAL_ENV` or `.venv/bin` while preserving `PATH` fallback for CI.

### Changed
- Production and optional extra dependencies: `cachetools` 7.2.5 → 8.0.5, `cryptography` 50.0.2 → 51.0.1, `fastapi` 0.162.0 → 0.165.1, `uvicorn` 0.54.0 → 0.55.0, `loguru` 0.7.3 → 0.8.0, `python-box` 7.4.1 → 8.1.0, `pymysql` 1.2.3 → 1.2.4, `psycopg` 3.3.6 → 3.3.9, `pyyaml` 6.0.3 → 6.0.4, `sqlalchemy` 2.1.6 → 2.1.9, and OpenTelemetry API/SDK/OTLP HTTP exporter 1.45.1 → 1.45.3.
- Development dependencies: `coverage` 7.17.0 → 7.18.0, `httpx2` `>=2.16.0` → `>=2.18.1`, `mkdocs-material` `>=9.8.0` → `>=9.8.2`, `mypy` 2.4.0 → 2.4.1, `packaging` 26.3 → 26.4, `pip` `~=26.2.2` → `~=26.3`, `pytest` 9.1.1 → 9.2.0, `pytest-asyncio` 1.4.1 → 1.5.0, `ruff` `~=0.17.2` → `~=0.17.6`, and `types-PyYAML` `>=6.0` → `>=6.0.12.20261206`.
- Transitive `dnspython` 2.8.0 → 2.9.2 (uv floor `dnspython>=2.9.2`; 2.9.0 does not close CVE-2026-128089). Closes CVE-2026-114605 and CVE-2026-128089. `pymongo` stays 4.18.3.
- Transitive `filelock` 4.2.4 → 4.3.3 (uv floor `filelock>=4.3.0`; closes CVE-2026-144333..144405). `cachecontrol` stays 0.14.4.
- Replaced `arrow` in `pypepper/common/utils/time.py` with Python 3.11+ stdlib `datetime` + `zoneinfo`, removing `arrow` and `python-dateutil` from runtime dependencies.
- Expanded `make lint` (`ruff` and `mypy`) to cover `scripts/` and `example/`, trimmed redundant `apt` packages from the `docker/Dockerfile` builder stage, and added `scripts/pip_audit.py` + `scripts/check_core_imports.py` checks to `.github/workflows/publish.yml`.
- Docker image Python 3.13.16 → 3.13.18 (`Makefile` `PYTHON_VER`, `.python-version`, and `FROM python:3.13.18-slim-trixie`); Dockerfile syntax 1.28.0 → 1.29.0; Docker uv image 0.13.5 → 0.13.13; devenv Postgres image bumped to 18.7.

## 0.7.3

### Changed
- Production dependencies: `cachetools` 7.2.1 → 7.2.5, `fastapi` 0.143.0 → 0.162.0, and `sqlalchemy` 2.1.4 → 2.1.6.
- Development dependencies: `coverage` 7.16.2 → 7.17.0, `httpx2` `>=2.0.0` → `>=2.16.0`, `mkdocs-material` `>=9.7.7` → `>=9.8.0`, `mkdocstrings` `>=1.0.6` → `>=1.0.8`, `pip` 26.2.1 → 26.2.2, `pytest-asyncio` 1.4.0 → 1.4.1, and `ruff` 0.16.10 → 0.17.2.
- Transitive `certifi` 2026.1.4 → 2026.10.19 (uv floor `certifi>=2026.10.19`; closes PYSEC-2026-4320). `requests` stays 2.33.1.
- Transitive `filelock` 3.31.1 → 4.2.4 (uv floor `filelock>=4.2.1`; closes CVE-2026-112940 / 112913 / 112907). `cachecontrol` stays 0.14.4.
- Docker uv image 0.12.24 → 0.13.5. The Python image pin stays 3.13.16.

## 0.7.2

### Changed
- Production dependencies: `cachetools` 7.2.0 → 7.2.1, `cryptography` 50.0.1 → 50.0.2, `fastapi` 0.142.1 → 0.143.0, `sqlalchemy` 2.1.1 → 2.1.4, and OpenTelemetry API/SDK/OTLP HTTP exporter 1.45.0 → 1.45.1.
- Development dependencies: `coverage` 7.16.1 → 7.16.2, `mypy` 2.3.1 → 2.4.0, and `ruff` 0.16.9 → 0.16.10.
- Docker image Python 3.13.15 → 3.13.16 (`Makefile` `PYTHON_VER`, `.python-version`, and `FROM python:3.13.16-slim-trixie`). Dockerfile syntax 1.27.0 → 1.28.0; uv image 0.12.21 → 0.12.24.
- Transitive `pymongo` 4.16.0 → 4.18.3 (uv floor `pymongo>=4.18.2`; 4.18.1 does not close CVE-2026-88029 / 96747 / 96749 / 96748). `mongoengine` stays 0.29.3.

## 0.7.1

### Breaking
- `requires-python` is `>=3.11, <3.15`. CPython 3.10 is no longer supported. The CI test matrix is Python 3.11–3.14. The tag publish pretest samples 3.11 and 3.14.

### Changed
- Production dependencies: `fastapi` 0.141.1 → 0.142.1, `uvicorn` 0.53.0 → 0.54.0, `psycopg` 3.3.5 → 3.3.6, `sqlalchemy` 2.0.54 → 2.1.1, and OpenTelemetry API/SDK/OTLP HTTP exporter 1.44.0 → 1.45.0.
- Development dependency `httpx` replaced with `httpx2` (`>=2.0.0`). Starlette 1.6 `TestClient` warns when only `httpx` is installed.
- HTTP middleware disables FastAPI 0.142 native server spans. `TracingMiddleware` stays the one SERVER span per request (with `request_id`).
- Devenv images: Postgres `18.4` → `18.6`; MySQL `8.0.45` → `8.4.11`. Dropped `--default-authentication-plugin=mysql_native_password` (removed in 8.4). New MySQL accounts use `caching_sha2_password`.
- Docker: Dockerfile syntax 1.26.0 → 1.27.0; uv image 0.12.16 → 0.12.21.
- `LogLevel` and `Status` inherit `enum.StrEnum`. SSE stream handles builtin `TimeoutError` (Ruff `target-version` `py311`).
- Development dependency `ruff` 0.16.7 → 0.16.9 (`uv.lock` matches `requirements-dev.txt`).

## 0.7.0

### Breaking
- `Channel.send` returns `"ok"` / `"full"` / `"stopped"` (not `bool`). The reason is decided under the same lock as `request_stop`. Callers must compare to `"ok"`; do not wrap a bool compatibility layer.
- `IJobStore.put` returns `bool` (`True` applied, `False` skipped by lifecycle fence or OCC version mismatch). Updates require `record.version` to equal the durable version; the store then writes `version+1`.
- `server.run` raises if both `httpServer.enable` and `httpsServer.enable` are true (previously HTTP won silently).
- Optional `JobRecord.payload` / `Job.from_record` / `executor_registry`: snapshots stay metadata-only unless every task has `executor_id`.
- `Channel.send` and `request_stop` are serialized: a successful enqueue and a stop-reject are mutually exclusive (no TOCTOU put after stop).
- `Worker.run_once` / `run_forever` drain queued jobs after stop (stop is still not cancel). `run_forever` exits when the channel is stopped **and** empty. If a RUN-start restore cannot re-enqueue because the channel is already stopped (`JobRedeliveryError.reason == "stopped"`), leftovers are still drained; the error is re-raised after the queue is empty.
- `Job.scheduled()` persists Scheduled **after** a successful channel send. Enqueue failure rolls back in memory only (no store row, no cleanup delete). A `save()` failure after send does not roll back; the job stays on the channel.
- `round_timeout`: started execute is joined before retry or `Workflow.run()` return. Hung execute with `round_timeout_join=0` (default) blocks the workflow / Worker. No orphan overlap on the shared timeout pool.
- `IJobStore.put` skips a snapshot whose status is earlier than the durable row (Scheduled cannot overwrite InProgress/terminal; Failed/Completed/Cancelled do not overwrite each other). `Job.save()` does not rewind in-memory `status`/`updated` when the write is skipped.
- `Processor.run` / `Job.scheduled()` RuntimeError for async callers: apply `INIT`→`SCHEDULE`, `await Channel.send` (check `"ok"` / `"full"` / `"stopped"`), then `job.save()` (not save-then-send).

### Added
- Worker heals a missing Scheduled snapshot before `RUN`. Heal persist failure follows the RUN path (prefer Failed, else restore and re-enqueue). `put` False on RUN follows durable Cancelled/InProgress/terminals (does not run workflows). Failed persist `save()` False is treated as persist failure (restore/re-enqueue unless Cancelled).
- `JobRedeliveryError.job` and Failed persist when re-enqueue is impossible.
- `Task.round_timeout_join`, `Task.executor_id`, `Job.context` cancel `Event` (`CANCEL_EVENT_KEY`). Worker copies that Event onto each `Task.context` before `execute`.
- `build_response(..., status_code=)` (default HTTP 200; business `code` is not mapped to HTTP).
- SSE Last-Event-ID replay from a bounded in-process ring of events that have an `id`.

### Changed
- Lock-graph floor `anyio>=4.14.2` (CVE-2026-63374, CVE-2026-64847 on 4.12.1).
- `apply_event` keeps `Job.status` aligned with the FSM.
- Mongo `put` is update-then-insert-if-absent (no fence-bypassing upsert). SQL `put` uses a gated `UPDATE` then insert (MySQL skip is `False`, not FOUND_ROWS no-op). Helper Mongo `connect` raises `ValueError` without `uri` or discrete fields.
- Dispatch retries Scheduled `save()` on exceptions and on `False`; exhausted skip still does not roll back the enqueue.
- mypy `disallow_untyped_defs` includes `scheduler.channel` / `executor`, `network.http.response` / `sse.event`, plus `event` / `fsm` and selected `common` modules.
- `pypepper.scheduler` exports `manager`, `CallableExecutor`, `executor_registry`, `JobRecord`, `IJobStore`.

## 0.6.6

### Changed
- Production dependencies: `cachetools` 7.1.7 → 7.2.0, `cryptography` 50.0.0 → 50.0.1, `uvicorn` 0.52.1 → 0.53.0, `pymysql` 1.2.0 → 1.2.3, `psycopg` 3.3.4 → 3.3.5, and `sqlalchemy` 2.0.52 → 2.0.54.
- Development dependencies: `build` 1.6.0, `coverage` 7.16.0, `mkdocs-material` 9.7.7, `mypy` 2.3.1, `packaging` 26.3, `pip` 26.2.1, and `ruff` 0.16.6.
- Docker image Python 3.13.14 → 3.13.15; uv image 0.12.3 → 0.12.16.
- AGENTS/CLAUDE coding-style Python range is `>=3.10, <3.15` (aligned with `requires-python`).
- Lock-graph transitives: `starlette` 0.46.2 → 1.6.0 (FastAPI 0.141.1 allows `starlette>=0.46.0`; uv floor `starlette>=1.3.1` closes GHSA-jp82-gr82-jpxm and GHSA-82w8-x6qw-7x6p — `>=1.1.0` is not enough), `urllib3` 2.6.3 → 2.8.0, `idna` 3.11 → 3.20, `Pygments` 2.19.2 → 2.21.0, `click` 8.3.1 → 8.5.0. Floors are set in `[tool.uv]` constraint-dependencies.
- `make audit` / CI pip-audit scan production `requirements.txt` and the locked `uv.lock` graph (`uv export --locked --all-groups`, `--disable-pip --no-deps --strict`; environment markers stripped so the host interpreter does not drop lock entries). Do not list those advisories in `.pip-audit-ignore.txt`.
- `ChannelManager.put` / `get` / `remove` / `new`, `Dispatcher._put_processor` / `_get_processor`, and `Event.add_payload` raise `ValueError` instead of `assert` (still raised under `python -O`). Channel and processor checks use `is None`. Callers that caught `AssertionError` on these paths must catch `ValueError`.
- mypy `disallow_untyped_defs` now includes `pypepper.scheduler.store`, `pypepper.network.http.sse.security`, and `pypepper.helper.db`.
- DB integration tests skip when localhost Postgres (5432) / MySQL (3306) / MongoDB (27017) are unreachable (`docker compose -f devenv/ci.yaml up -d --wait`). CI sets `PYPEPPER_REQUIRE_DEVENV=1` so a down devenv fails instead of skip.

## 0.6.5

### Changed
- Updated production dependencies: `cachetools` 7.1.4 → 7.1.7, `cryptography` 49.0.0 → 50.0.0, `fastapi` 0.139.2 → 0.141.1, `uvicorn` 0.51.0 → 0.52.1, and `sqlalchemy` 2.0.51 → 2.0.52.
- Refreshed development dependencies, including `coverage` 7.15.3, `mkdocs-material` 9.7.6, `mkdocstrings` 1.0.6, `pip` 26.2, `ruff` 0.16.1, and `twine` 7.0.0.
- Updated GitHub Actions workflows from `actions/setup-python@v6` to `@v7`.
- Updated the Dockerfile frontend from 1.25.0 to 1.26.0 and the uv image from 0.11.30 to 0.12.3.

## 0.6.4

### Breaking
- `Channel.stop` is **read-only**; use `Channel.request_stop()` to stop (assignment `Channel.stop = True` no longer works).
- `ChannelStoppedError` is a **sibling** of `ChannelFullError` (not a subclass). Code that only catches `ChannelFullError` no longer treats channel-stopped as full/backpressure.
- `Worker.run_forever` **re-raises** `JobRequeuedError` after a successful RUN-restore re-enqueue (non-success exit for supervisors; job stays queued). Previously the loop returned after logging.

### Added
- `Channel.request_stop()`: set `stop` and wake a blocked `receive()` via `asyncio.Event` (does not consume queue capacity). `send` returns `False` while stopped.
- `ChannelEnqueueError` base with sibling `ChannelFullError` / `ChannelStoppedError` (stopped is **not** a subclass of full). Messages `channel full:...` vs `channel stopped:...`. Prefer catching `ChannelEnqueueError` or stopped explicitly for retries.
- `JobRedeliveryError`: raised when RUN-start restore cannot re-enqueue (channel full **or** stopped); `.reason` is `"full"` or `"stopped"`; `Worker.run_forever` re-raises and stops.
- `JobRequeuedError`: raised after successful re-enqueue following RUN persist restore; `run_forever` re-raises (job stays queued) to avoid persist-failure busy-spin.
- `network.http.server.create_app()`: build a FastAPI app with handlers/middleware registered once; `run` / `run_without_tls` / `run_with_tls` use it instead of re-registering on the module-level `app` (module `app` stays unregistered).

### Changed
- Packaging: runtime dependencies in `pyproject.toml` use compatible-release pins (`~=x.y.z`); exact pins remain in `requirements.txt` / `uv.lock`. Dropped unused runtime `pip` (still in the `dev` dependency group). `requires-python` is now `>=3.10, <3.15` so CPython 3.14.x patches remain installable. `.pypirc` is excluded from Docker build context via `.dockerignore`.
- `Worker.run_forever` logs job errors and continues; exits when `run_once` returns `None` (channel stopped or stop wake), not on an idle/empty queue alone. After RUN-start restore it re-enqueues when possible (`JobRequeuedError` re-raised); `JobRedeliveryError` (full or stopped) stops the loop.
- `MongoJobStore.put` uses atomic upsert with `$setOnInsert` for `created` (aligned with SQL stores); retries `$set`-only on concurrent first-insert `DuplicateKeyError`, and raises if that retry matches no document (preserves DKE cause chain).
- `Config.load_config()` uses `parse_known_args()` for `-c/--config` (unknown host argv logged and ignored); bare `-c` no longer becomes `True`.
- `run_with_tls` raises when `mutualTLS` is set without `caFile`, and sets `ssl_cert_reqs=ssl.CERT_REQUIRED` (uvicorn defaults to `CERT_NONE` even with `ssl_ca_certs`).
- `scripts/check_mutable_class_attrs.py` also flags annotated class attributes (`AnnAssign`).

### Fixed
- `Cache.get` no longer treats falsy keys (`0`, `""`, `False`) as missing (`False` and `0` remain the same dict key).
- `context.born(length)` raises `ValueError` when `length < 1` (was `RecursionError` for `0`).

## 0.6.3

### Breaking
- SSE: `sse.authentication.enabled: false` no longer accepts any non-empty API key by default. Requests are rejected (decorator: HTTP 503) unless `PYPEPPER_SSE_ALLOW_AUTH_OFF=1` (or `true`/`yes`/`on`) is set for local experiments.

### Added
- `ChannelManager.new` / `available` accept optional `maxsize` (default `0` = unbounded); applies only on first create for that key.
- `Task.retry_until_max` (default 1000): per-round attempt cap when `retry_until_completed=True` and `retry_count==0`.
- `Task` rejects negative `retry_count` / `retry_delay`.
- Scheduler: one-shot warn when YAML declares a durable `scheduler.jobStore.backend` but `set_job_store` / `configure_job_store` installs an in-memory store (deferred fail-fast unchanged). `reset_job_store` clears the one-shot so a later explicit memory install can warn again.
- Tests: deferred durable jobStore fail-fast regressions on `Job.scheduled()` / dispatch and Worker RUN persist paths.

### Changed
- Soft `round_timeout` uses a process-wide shared thread pool (max 32 pool threads): caps concurrent soft-timeout executes (including orphans); further work queues (short timeout may fire before start). Queued work cancelled on pre-start timeout when possible; started orphans log failures via done-callback (with task id/name). Does not eliminate queued Futures under heavy retry.
- `SSESecurityManager` is an explicit singleton (`sse_security`) with instance rate-limit state (mutable class attrs removed). Tests must reset `sse_security._rate_limit_cache` (class-level assignment no longer affects the live singleton).
- `CacheSet` synchronizes `new` / `get` / `clear`; `Config._setting` is instance state.
- `Workflow` now honors `round_times`, `round_timeout` (soft per-execute timeout in seconds; orphaned work may overlap retries), and `retry_until_completed` with `retry_count` / `retry_until_max`. Previously these fields were stored but unused.
- CI: root `codecov.yml` pins Codecov project/patch status to `target: auto` with `threshold: 1%` (relative to PR base), aligned with pytest `branch = true` uploads.
- CI: tag publish `pretest` samples Python 3.10 and 3.14 (lint/docs and build/upload remain on 3.13).

### Fixed
- Soft `round_timeout`: if the worker finishes successfully in the wait-timeout race window, return its result instead of re-raising `TimeoutError`.

## 0.6.2

### Breaking
- `digest.get` / `get_hex_str` reject `md5` / `sha1` with `ValueError` (one-shot warn removed).
- ECDSA `HashAlgorithmName.MD5` / `SHA1` removed from the enum (`AttributeError` on access); constructing those digests raises `InternalException`.
- `config.load_config()` records a deferred durable `scheduler.jobStore.backend`; `Job.save` / `Job.get_saved` raise `ValueError` until `setup_from_config` / `configure_job_store` / `set_job_store` is called (was a warning only). Deferred is cleared when a non-memory store is already installed (configure-before-load / reload). `reset_job_store` re-arms deferred from the current YAML so memory cannot silently replace a YAML-declared but unapplied durable backend.

### Added
- Public `FSM.restore(state)` for lifecycle rollback; `Job.restore_lifecycle` uses it (no `_fsm._current` writes).
- `Job.cancel()` for Scheduled/InProgress jobs; Worker skips cancelled jobs and does not COMPLETE after cancel at workflow boundaries.
- Scheduler E2E example (`example/scheduler/app.py`).
- Tag publish workflow runs lint + pytest before PyPI upload.
- Dependabot Docker updates for `docker/` (literal `FROM python:3.13.14-slim-trixie` pins, aligned with Makefile).
- CI / `make audit` run `pip-audit==2.10.1` on production `requirements.txt` (ignores via `.pip-audit-ignore.txt`; auditor pinned in `requirements-dev`).
- Tutorial: [First service](docs/tutorials/first-service.md) (scheduler COMPLETE + optional SSE).
- `CONTRIBUTING.md` and GitHub issue templates.

### Removed
- Unused ghost config types/keys: `cluster`, `heartbeat`, `network.jsonRPCProxy`, HTTP(S) `timeout`, `log.mode`, `sse.enabled`, `sse.heartbeatIntervalSeconds`.

### Changed
- Scheduler `CANCEL` FSM transition accepts Scheduled and InProgress.
- Worker retries Cancelled persist on cancel exits and does not restore pre-RUN over a winning cancel; cancel persist failures are surfaced.
- Docs: architecture config table drops ghost keys; scheduler guide / CLAUDE / AGENTS Start(`RUN`) note cancel-won skip-restore; Cancel persist rules separated from Worker COMPLETE/FAIL.
- Coverage measurement includes branch coverage (`branch = true`); `fail_under` remains 90.

## 0.6.1

### Added
- Pluggable scheduler `Job.save` store with `memory` (default), `postgres`, `mysql`, and `mongodb` backends.
- Curated domain re-exports (for example `from pypepper.scheduler import Job`); `common.config` / `common.log` stay submodule imports to avoid shadowing.
- `SECURITY.md` vulnerability reporting policy.

### Changed
- `config.load_config()` no longer configures the scheduler job store; apps call `scheduler.store.setup_from_config` explicitly after load.
- `config.load_config()` warns when YAML declares a non-`memory` `scheduler.jobStore.backend` that has not been applied.
- `Job.scheduled()` / `Processor.run` raise `RuntimeError` when an event loop is already running; async callers must `INIT`→`SCHEDULE`, `save()`, then `await Channel.send` + `Worker`.
- Helper DB connectors raise `ValueError` (not `assert`) for falsy config / incomplete SQL discrete fields (Mongo only rejects falsy `cfg`); discrete SQL URIs use `quote_plus` for credentials.
- SSE warns once when authentication is disabled; guide documents auth-off / rate-limit footguns.

### Fixed
- Scheduler persist-failure semantics: roll back pre-execution schedule failures; keep terminal COMPLETE/FAIL when snapshot write fails (retry `save` only).
- SQL job store raises `ValueError` for incomplete connection config instead of `AssertionError`.
- Harden FSM transition checks; preserve `created` on upsert across memory/SQL/Mongo; validate Mongo config.
- Roll back on enqueue failure (channel full or other) with best-effort delete (ghost possible); do not roll back after successful channel send.
- Document post-enqueue raise as committed enqueue (job may still run); Mongo disconnect hard-fails on non-benign errors.
- `Job.to_record()` uses FSM status.

## 0.6.0

### Fixed
- Isolate FSM transition tables per instance; `close()` only clears the current machine.
- Roll back FSM state when a transition or caller handler raises.
- Isolate `CacheSet` storage and per-`Cache` locks across instances.
- Make `Channel.stop` per-instance; enforce explicit singletons for `Dispatcher`, `ChannelManager`, `SSEConnectionManager`, and `Loader`.
- Give each scheduler `Job` its own FSM via `build_scheduler_fsm()`.
- Stop mutating the global logger in `log.request_id()` (returns a bound logger).
- Atomic SSE rate-limit increments; constant-time API key comparison.
- SSE connection limit checks run under the same lock as registration.

### Security
- Remove committed default SSE API keys from `conf/app.config.yaml` (inject via deployment / `PYPEPPER_SSE_API_KEY` for the example).
- Reject query-string `api_key` for SSE (headers only: `X-API-Key` / `Authorization: Bearer`).
- Protect example `/sse/stats` with API key auth.

### Changed
- README refreshed as the project landing page (domains, highlights, quick start; details stay in MkDocs).
- Event `sign`/`verify` use stable JSON canonical bytes instead of `pickle` (existing pickle signatures will not verify).
- SSE connection/queue/stream limits read from YAML `sse.*` with hardcoded fallbacks.
- HTTP server registers default request-id middleware and supports TLS via `certFile`/`keyFile`/`caFile`.
- Tighten mypy on TOP3 static paths (`crypto`, HTTP/SSE skeleton, scheduler structure) with `disallow_untyped_defs` + `warn_return_any` (scoped overrides; dynamic/third-party modules unchanged).

### Added
- Tag-triggered PyPI publish workflow (`.github/workflows/publish.yml`) via Trusted Publisher when `v*` matches `pyproject.toml`.
- Coverage gate: `fail_under = 90` / `--cov-fail-under=90` on local `make test` and CI.
- Dependabot weekly updates for pip (`requirements*.txt` / `pyproject.toml`) and GitHub Actions (not Docker images).
- MkDocs API Reference via `mkdocstrings` (`docs/reference/`, curated public modules).
- OpenTelemetry tracing (opt-in via `tracing` YAML): console exporter and OTLP HTTP to local Jaeger; HTTP + `Workflow.run` spans.
- `py.typed` PEP 561 marker and `Typing :: Typed` classifier (typed package for consumers after next PyPI release).
- `Event.marshal()` JSON envelope.
- Scheduler `CallableExecutor`, sequential `Workflow.run` with retries/optional tasks, and `Worker` channel consumer.
- Structured `/metrics` payload (uptime + optional SSE stats).
- `scripts/check_mutable_class_attrs.py` CI guard; isolation/rollback regression tests.
- MkDocs Material documentation site (`docs/`, `mkdocs.yml`) with architecture and domain guides.
- `ruff` + `mypy` lint gate (`make lint` / CI lint job) and `make docs` (`mkdocs build --strict`).
- GitHub Pages documentation site at https://jovijovi.github.io/pypepper/ (deployed from `main` via `.github/workflows/docs.yml`).
