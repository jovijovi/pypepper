# Getting Started

## Requirements

- Python `3.11`–`3.14`
- [uv](https://github.com/astral-sh/uv) `>= 0.13.13` (recommended for local installs)
- Docker (optional; required for DB helper integration tests)

## Install

Install the minimal core package or opt into domain extras:

```shell
pip install pypepper                 # core: common, event, fsm, in-memory scheduler
pip install "pypepper[http]"         # + FastAPI HTTP server & SSE
pip install "pypepper[sql]"          # + SQLAlchemy, PostgreSQL (psycopg), MySQL (pymysql)
pip install "pypepper[mongo]"        # + MongoDB (mongoengine / pymongo)
pip install "pypepper[tracing]"      # + OpenTelemetry SDK & OTLP HTTP exporter
pip install "pypepper[all]"          # all optional extras
```

For local repository development:

```shell
make build-prepare
```

This cleans build output and runs `uv sync --locked --all-extras --dev` into `.venv`. Because the `dev` dependency group includes `pypepper[all]`, plain `uv sync` and `uv run` also retain all optional extras for linting, type checking, and tests.

For the full locked runtime environment without dev tools:

```shell
uv sync --locked --all-extras --no-dev
```

## Upgrading from 0.8.x

**0.9.0** includes security, concurrency, typing, and single-source dependency (`uv`) hardening. Full notes and migration steps: [CHANGELOG 0.9.0](https://github.com/jovijovi/pypepper/blob/main/CHANGELOG.md#090). Callers and contributors upgrading from 0.8.0 must at least:

- Replace `pip install -r requirements*.txt` and `scripts/publish*.sh` with `uv sync --locked --all-extras --dev` (or `--no-dev`) and `make publish` / `make publish-test`; `make audit` (`scripts/pip_audit.py`) now audits only the locked `uv.lock` export graph.
- Pass `passphrase=None` explicitly to `ECDSA.get_private_key_pem()` if unencrypted output is intended (`passphrase=b""` now raises), and ensure digest callers use strong allowlisted algorithms (`sha224`–`sha512`, `sha3_*`, `blake2b`, `blake2s`; MD5/SHA-1 aliases and OIDs are rejected).
- Call `close()`/`dispose()` or pass distinct `alias` values when opening multiple `MongoJobStore` instances, avoid calling `scheduled()` / `async_scheduled()` on `Job.from_record()` snapshots whose durable status is already `InProgress` or terminal, and use `await job.async_scheduled()` inside `async` contexts.
- Respect strict HTTP/SSE validation (`X-Request-ID` matching `[A-Za-z0-9._:/-]{1,128}`, eager `SSEEvent` validation, `response.error(..., expose_detail=False)` by default, and static attribute typing across PEP 562 lazy packages under `mypy`).

## Upgrading from 0.7.x

**0.8.0** is a breaking release. Full notes: [CHANGELOG 0.8.0](https://github.com/jovijovi/pypepper/blob/main/CHANGELOG.md#080). Callers upgrading from 0.7.x must at least:

- Install optional extras explicitly (`pip install "pypepper[all]"` or domain extras `[http]`, `[sql]`, `[mongo]`, `[tracing]`); bare `pip install pypepper` now installs only core dependencies (`cachetools`, `cryptography`, `loguru`, `python-box`, `pyyaml`, plus `tzdata` on Windows) and replaces `arrow` with stdlib `datetime` + `zoneinfo`.
- Pass an explicit `replay_scope` to `sse_stream(...)` / `SSEConnectionManager.connect(...)` / `broadcast(...)` if you rely on `Last-Event-ID` replay (`None` disables shared replay by default), avoid CR/LF in SSE `event`/`id`/`comment` fields, and call `sse_security.reset_rate_limits()` in tests instead of replacing `_rate_limit_cache`.
- Expect graceful signal shutdown (`SystemExit(0)` + `on_shutdown()` hooks instead of `os.abort()`), `TracingMiddleware` omitting `url.query` by default (`tracing.recordQuery: true` to opt in), and `BatchSpanProcessor` by default for OTLP HTTP export (`tracing.otlp.batch: false` for synchronous export).
- Avoid ad-hoc attributes on `Event`/`Header`/`Payload`/`Data` (`__slots__` enforced; unknown `Payload` dict keys raise `ValueError`) and note that `FSM._transition` now passes empty `{}` contexts to handlers instead of omitting them.

The Docker image, `Makefile` `PYTHON_VER`, and `.python-version` use CPython **3.13.18** (Docker uv image **0.13.13**; lock-graph floors include `dnspython>=2.9.2` and `filelock>=4.3.0`).

## Upgrading from 0.7.2

**0.7.3** keeps the 0.7.2 API. Dependency and lock-graph floors moved (`certifi` 2026.10.19, `filelock` 4.2.4). The Docker uv image is 0.13.5. The Python image pin stays **3.13.16**, and the supported range is still Python 3.11–3.14. Full notes: [CHANGELOG 0.7.3](https://github.com/jovijovi/pypepper/blob/main/CHANGELOG.md#073).

## Upgrading from 0.7.1

**0.7.2** keeps the 0.7.1 API. The Docker image, `Makefile` `PYTHON_VER`, and `.python-version` use CPython **3.13.16**. The supported range is still Python 3.11–3.14. Full notes: [CHANGELOG 0.7.2](https://github.com/jovijovi/pypepper/blob/main/CHANGELOG.md#072).

## Upgrading from 0.7.0

**0.7.1** drops Python 3.10 (`requires-python` is `>=3.11, <3.15`). Callers already on 3.11–3.14 keep the 0.7.0 scheduler and HTTP contracts. Full notes: [CHANGELOG 0.7.1](https://github.com/jovijovi/pypepper/blob/main/CHANGELOG.md#071).

## Upgrading from 0.6.x

**0.7.0** is a breaking release. Full notes: [CHANGELOG 0.7.0](https://github.com/jovijovi/pypepper/blob/main/CHANGELOG.md#070). Callers of 0.6.6 must at least:

- Compare `Channel.send` to `"ok"` (not treat the result as `bool`; `"full"` / `"stopped"` are truthy).
- Treat `IJobStore.put` and `Job.save` as returning `bool` (`False` means skipped, not applied).
- Enable only one of `httpServer` / `httpsServer`; `server.run` raises if both are true.
- From an already-running event loop, do not call `Job.scheduled()`; apply `INIT`→`SCHEDULE`, `await Channel.send`, then `job.save()`.

Scheduler and HTTP details: [Scheduler](guides/scheduler.md), [Network and SSE](guides/network-sse.md).

## Validate locally

```shell
make lint    # ruff (pypepper/, scripts/, example/, tests/) + mypy
make check   # lint + mutable class-attr guard
make test    # check + pytest with coverage (>= 90%; branch coverage enabled)
```

Local and CI upload branch coverage (`branch = true`). Codecov project compares overall coverage vs the PR base; patch compares changed lines vs an auto target; both allow a 1% threshold.

DB-backed helper tests expect services from `devenv/ci.yaml` on localhost.
If those ports are down, the marked tests skip (coverage is not a CI backstop).
CI sets `PYPEPPER_REQUIRE_DEVENV=1` so a missing devenv fails the job.

```shell
docker compose -f devenv/ci.yaml up -d --wait
make test
```

## Run examples

Prefer curated domain imports in application code:

```python
from pypepper.common.config import config
from pypepper.scheduler import Job, setup_from_config

config.load_config("./conf/app.config.yaml")
# Durable scheduler.jobStore backends are not applied by load_config alone:
setup_from_config(config.get_yml_config())
```

For a guided walkthrough (expected COMPLETE output and common pitfalls), see
[Tutorial: First service](tutorials/first-service.md).

### HTTP server

```shell
python example/server/app.py --config ./conf/app.config.yaml
```

Default HTTP port comes from `conf/app.config.yaml` (`network.httpServer.port`, typically `55550`).
The example calls `setup_from_config` after `load_config`.

### Scheduler example

```shell
python example/scheduler/app.py
```

Runs `load_config` → `setup_from_config` → `Job.scheduled` → `Worker` through COMPLETE.
See [Scheduler](guides/scheduler.md).

### SSE example

Inject a local API key (config ships with empty `validKeys`):

```shell
export PYPEPPER_SSE_API_KEY=your-local-key
python example/sse/app.py
```

Connect:

```shell
curl -N -H "X-API-Key: $PYPEPPER_SSE_API_KEY" http://localhost:55550/sse/echo
```

Keep `sse.authentication.enabled: true` for anything beyond local experiments.
To temporarily allow auth-off locally, export `PYPEPPER_SSE_ALLOW_AUTH_OFF=1`
(see [SSE security notes](guides/network-sse.md#security-notes)).

## Documentation site

Online: <https://jovijovi.github.io/pypepper/>

Local preview (same content as the published site):

```shell
make docs        # mkdocs build --strict
make docs-serve  # local preview
```

Push to `main` deploys the site via GitHub Pages (`.github/workflows/docs.yml`).

## Release

Tag-triggered PyPI publishing: see [Release](guides/release.md).

Summary: bump `version` in `pyproject.toml`, merge to `main`, then `git tag vX.Y.Z && git push origin vX.Y.Z` (tag must match the pyproject version). Configure PyPI Trusted Publisher once as described in that guide.

## Next steps

- Read [Architecture](architecture.md) for module boundaries
- Follow a domain guide under **Guides**
- Browse the [API Reference](reference/index.md) for signatures and types
- Optional: enable [Tracing](guides/tracing.md) (console and/or local Jaeger)
- Maintainers: [Release](guides/release.md) to PyPI via Git tag
