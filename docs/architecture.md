# Architecture

PyPepper is a layered toolkit. Domains stay mostly independent; the main composition path is **scheduler → event + fsm + common + helper**. Network depends only on common.

## Layering

```mermaid
flowchart TB
  common[common]
  event[event]
  fsm[fsm]
  scheduler[scheduler]
  network[network]
  helper[helper]

  event --> common
  fsm --> event
  fsm --> common
  scheduler --> event
  scheduler --> fsm
  scheduler --> common
  scheduler --> helper
  network --> common
```

| Package | Depends on | Notes |
|---------|------------|-------|
| `common` | (none of other domains) | Shared kernel; does not import `scheduler` |
| `event` | `common` | Signed events |
| `fsm` | `event`, `errors` | Generic state machine |
| `scheduler` | `common`, `event`, `fsm`, `helper` | Job pipeline; job store wired via `setup_from_config` / `configure_job_store` (not by `config.load_config`). SQL/Mongo stores use `helper.db` connectors |
| `network` | `common` | HTTP + SSE; no scheduler coupling |
| `helper` | (standalone) | DB connect helpers only |

## Extension points

Implement an interface and register it:

| Interface | Location | Use |
|-----------|----------|-----|
| `ITaskHandler` | `pypepper.network.http.interfaces` | Add HTTP routes / middleware |
| `ISSEHandler` | `pypepper.network.http.sse.interfaces` | Custom SSE streams |
| `IExecutor` / `CallableExecutor` | `pypepper.scheduler.executor` | Task work units |
| `fsm.Options` + `Transition` | `pypepper.fsm.fsm` | Custom machines |
| `Loader.register` / `load` | `pypepper.loader` | Named init hooks |

## Explicit singletons

Process-wide registries must be intentional, not accidental shared class dicts:

| Symbol | Module |
|--------|--------|
| `config` | `pypepper.common.config` |
| `log` | `pypepper.common.log` |
| `loader` | `pypepper.loader` |
| `dispatcher` | `pypepper.scheduler.job` |
| `manager` | `pypepper.scheduler.channel` |
| `executor_registry` | `pypepper.scheduler.executor` |
| `connection_manager` | `pypepper.network.http.sse.connection` |

Mutable instance state belongs in `__init__` / `__new__`, not as class attributes.
CI enforces this via `scripts/check_mutable_class_attrs.py` (`make check`).

## Scheduler call chain

```mermaid
sequenceDiagram
  participant Job
  participant Dispatcher
  participant Channel
  participant Worker
  participant Workflow

  Job->>Dispatcher: scheduled()
  Dispatcher->>Job: FSM INIT then SCHEDULE
  Dispatcher->>Channel: send(job)
  Dispatcher->>Job: save() Scheduled
  Worker->>Channel: receive()
  Worker->>Job: FSM RUN
  Worker->>Workflow: run()
  Worker->>Job: FSM COMPLETE or FAIL
```

## Config surface

Runtime YAML lives in `conf/app.config.yaml`. Models vs runtime:

| Area | Status |
|------|--------|
| `network.httpServer` / `httpsServer` (`enable`, `port`, TLS files) | Live |
| `log.level` / `log.colorize` | Live |
| `sse` auth, rate limit, connection caps, `streamTimeoutSeconds`, `maxQueueSize` | Live (read at request/stream time) |
| `tracing.*` | Live via `load_config` → tracing `setup_from_config` |
| `scheduler.jobStore` | Live only after explicit `scheduler.store.setup_from_config` (not `load_config`). Durable backends are deferred until setup/configure/set; `Job.save` / `get_saved` raise until applied. `reset_job_store` re-arms deferred from current YAML. |
| `custom` | App-defined |

## Observability

Optional OpenTelemetry tracing is configured under `tracing` (default off). See [Tracing](guides/tracing.md).
HTTP requests and `Workflow.run` emit spans when enabled; Jaeger all-in-one is available via `devenv/dev.yaml` for local UI only.

## Type checking

`make lint` runs `ruff` on `pypepper/`, `scripts/`, `example/`, and `tests/`, and `mypy` on `pypepper/`, `scripts/`, and `example/`. Global settings in `pyproject.toml` enable `disallow_untyped_defs`, `warn_return_any`, `check_untyped_defs`, `no_implicit_optional`, and `ignore_missing_imports = false` across all `pypepper/` modules (only untyped third-party `mongoengine.*` keeps `ignore_missing_imports = true`). Lazy PEP 562 packages guard `__getattr__` / `__dir__` inside the `else:` branch of `if TYPE_CHECKING:` so static callers retain strict attribute checking while runtime imports stay lazy.
