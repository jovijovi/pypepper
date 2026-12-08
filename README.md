<div align="center">
  <img src="https://raw.githubusercontent.com/jovijovi/pypepper/main/docs/logo/logo.svg" alt="PyPepper" width="112" />

  <h1>PyPepper</h1>

  <p>
    <strong>Composable building blocks for Python microservices.</strong><br />
    <sub>Build faster. Live more.</sub>
  </p>

  <p>
    <a href="https://pypi.org/project/pypepper/"><img src="https://img.shields.io/pypi/v/pypepper?style=flat-square&labelColor=0F172A&color=DC2626&logo=pypi&logoColor=white&label=PyPI" alt="PyPI" /></a>
    <a href="https://www.python.org/"><img src="https://img.shields.io/badge/python-3.11%E2%80%933.14-3776AB?style=flat-square&labelColor=0F172A&logo=python&logoColor=white" alt="Python 3.11–3.14" /></a>
    <a href="https://github.com/jovijovi/pypepper/actions/workflows/test.yaml"><img src="https://img.shields.io/github/actions/workflow/status/jovijovi/pypepper/test.yaml?branch=main&style=flat-square&labelColor=0F172A&label=CI&logo=githubactions&logoColor=white" alt="CI" /></a>
    <a href="https://codecov.io/gh/jovijovi/pypepper"><img src="https://img.shields.io/codecov/c/github/jovijovi/pypepper?style=flat-square&labelColor=0F172A&logo=codecov&logoColor=white" alt="Coverage" /></a>
    <a href="https://jovijovi.github.io/pypepper/"><img src="https://img.shields.io/badge/docs-online-0D9488?style=flat-square&labelColor=0F172A&logo=materialformkdocs&logoColor=white" alt="Docs" /></a>
    <a href="https://github.com/jovijovi/pypepper/blob/main/LICENSE"><img src="https://img.shields.io/badge/license-MIT-64748B?style=flat-square&labelColor=0F172A" alt="MIT License" /></a>
  </p>

  <p>
    <a href="https://jovijovi.github.io/pypepper/getting-started/">Getting Started</a>
    &nbsp;·&nbsp;
    <a href="https://jovijovi.github.io/pypepper/architecture/">Architecture</a>
    &nbsp;·&nbsp;
    <a href="https://jovijovi.github.io/pypepper/guides/common/">Guides</a>
    &nbsp;·&nbsp;
    <a href="https://jovijovi.github.io/pypepper/reference/">API Reference</a>
    &nbsp;·&nbsp;
    <a href="https://github.com/jovijovi/pypepper/blob/main/CHANGELOG.md">Changelog</a>
  </p>
</div>

<p align="center"><em>In memory of my father, who passed away in 2023 from COVID-19.</em></p>

---

PyPepper is a small, typed toolkit — not a full framework — for wiring Python services. Start from a
**five-dependency core** (config, logging, crypto, signed events, state machines, and an in-memory
workflow scheduler), then opt into **HTTP / SSE**, **SQL**, **MongoDB**, or **OpenTelemetry** only when
you need them.

## Architecture

<p align="center">
  <picture>
    <source media="(prefers-color-scheme: dark)" srcset="https://raw.githubusercontent.com/jovijovi/pypepper/main/docs/assets/architecture-dark.svg" />
    <source media="(prefers-color-scheme: light)" srcset="https://raw.githubusercontent.com/jovijovi/pypepper/main/docs/assets/architecture-light.svg" />
    <img src="https://raw.githubusercontent.com/jovijovi/pypepper/main/docs/assets/architecture-light.svg" alt="PyPepper modular architecture: network, scheduler, and helper domains depending on optional extras and the core event, fsm, and common layers" width="920" />
  </picture>
</p>

Optional domains load lazily (PEP 562). Accessing an optional domain export without its extra raises an
`ImportError` that names the exact `pip install` command to run.

## Installation

```shell
pip install pypepper                 # core: common, event, fsm, in-memory scheduler
pip install "pypepper[http]"         # + FastAPI HTTP server & SSE
pip install "pypepper[sql]"          # + SQLAlchemy, PostgreSQL (psycopg), MySQL (pymysql)
pip install "pypepper[mongo]"        # + MongoDB (mongoengine / pymongo)
pip install "pypepper[tracing]"      # + OpenTelemetry SDK & OTLP HTTP exporter
pip install "pypepper[all]"          # everything above
```

## Quick example

A one-task workflow through the scheduler pipeline (`Job → Channel → Worker → Workflow`). It runs on
the core install, with no extras:

```python
import asyncio

from pypepper.common.context import Context
from pypepper.scheduler import CallableExecutor, Job, Task, Worker, Workflow, manager


def greet(task: Task, context: Context | None) -> str:
    return f"hello from {task.name}"


workflow = Workflow()
workflow.add_task(
    Task(
        channel_id="demo",
        dag_id="dag-1",
        fingerprint="fp-1",
        name="greet",
        category="demo",
        description="",
        tags=[],
        executor=CallableExecutor(greet),
    )
)

job = Job(category="demo", channel_id="demo")
job.workflows.append(workflow)
job.scheduled()  # INIT → SCHEDULE → enqueue on the "demo" channel

asyncio.run(Worker(manager.available("demo")).run_once())
print(job.status)  # Completed
```

More end-to-end samples live in [`example/`](https://github.com/jovijovi/pypepper/tree/main/example):
HTTP handlers, SSE streams, and a config-driven scheduler.

## Capabilities

| Domain | Package | What you get |
|:--|:--|:--|
| **Scheduler** | `pypepper.scheduler` | Rounds, soft timeouts, retries, cooperative cancel, OCC job stores (memory / SQL / Mongo) with pagination · [guide](https://jovijovi.github.io/pypepper/guides/scheduler/) |
| **Event & FSM** | `pypepper.event` · `pypepper.fsm` | Canonical JSON events with ECDSA sign / verify and `unmarshal`; state machines with handler rollback · [guide](https://jovijovi.github.io/pypepper/guides/event-fsm/) |
| **Network** | `pypepper.network` | FastAPI HTTP + SSE, API-key auth, rate limits, scoped `Last-Event-ID` replay · [guide](https://jovijovi.github.io/pypepper/guides/network-sse/) |
| **Tracing** | `pypepper.common.tracing` | Opt-in OpenTelemetry (console / OTLP batch) with W3C `traceparent`; lightweight NoOp fallback when absent · [guide](https://jovijovi.github.io/pypepper/guides/tracing/) |
| **Data** | `pypepper.helper` | Thin PostgreSQL / MySQL / MongoDB connectors (SQL `SELECT 1` health probes) · [guide](https://jovijovi.github.io/pypepper/guides/helper-db/) |
| **Kernel** | `pypepper.common` | YAML config, Loguru logging, context, TTL cache, crypto, graceful shutdown hooks · [guide](https://jovijovi.github.io/pypepper/guides/common/) |

**Quality:** PEP 561 `py.typed` · ruff + mypy in CI · line and branch coverage ≥ 90% · `pip-audit` on
`requirements.txt` and `uv.lock` · Python 3.11–3.14 test matrix.

## Development

Requires Python 3.11–3.14 and [uv](https://github.com/astral-sh/uv).

```shell
make build-prepare   # uv sync --locked --all-extras --dev
make test            # ruff + mypy + pytest (coverage ≥ 90%)
```

<details>
<summary><strong>More commands and examples</strong></summary>

```shell
make lint     # ruff + mypy on pypepper/, scripts/, example/
make check    # lint + mutable class-attribute guard
make docs     # mkdocs build --strict (preview: make docs-serve)
make audit    # pip-audit on requirements.txt and the locked uv.lock graph
make docker   # build a local image
```

```shell
docker compose -f devenv/ci.yaml up -d --wait   # PostgreSQL, MySQL, MongoDB for DB-backed tests

export PYPEPPER_SSE_API_KEY=your-local-key
python example/sse/app.py                                    # SSE (auth on by default)
python example/server/app.py --config ./conf/app.config.yaml # HTTP
python example/scheduler/app.py                              # scheduler end to end
```

</details>

## Contributing

Issues and pull requests are welcome. See
[`CONTRIBUTING.md`](https://github.com/jovijovi/pypepper/blob/main/CONTRIBUTING.md) for setup,
Conventional Commits, and review expectations, and the
[release guide](https://jovijovi.github.io/pypepper/guides/release/) for tagging.

## Security

Report vulnerabilities privately as described in
[`SECURITY.md`](https://github.com/jovijovi/pypepper/blob/main/SECURITY.md). The library rejects SSE with
authentication turned off (HTTP 503) unless `PYPEPPER_SSE_ALLOW_AUTH_OFF` is set explicitly.

## License

[MIT](https://github.com/jovijovi/pypepper/blob/main/LICENSE) © jovijovi
