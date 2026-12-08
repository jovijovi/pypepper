# PyPepper

PyPepper is a microservice toolkit for Python (`>=3.11, <3.15`).
It provides reusable building blocks rather than a full application framework.

Package version **0.8.0**. It requires Python 3.11 or newer (`>=3.11, <3.15`). The container image, `Makefile` `PYTHON_VER`, and `.python-version` pin CPython **3.13.18**. Breaking changes in 0.8.0 are summarized in [CHANGELOG 0.8.0](https://github.com/jovijovi/pypepper/blob/main/CHANGELOG.md#080) and [Getting Started](getting-started.md#upgrading-from-07x).

Published docs: <https://jovijovi.github.io/pypepper/>

## Domains

| Domain | Package | Role |
|--------|---------|------|
| Common | `pypepper.common` | Config, logging, context, cache, crypto, utilities |
| Event | `pypepper.event` | Signed domain events with canonical JSON marshal/unmarshal |
| FSM | `pypepper.fsm` | Event-triggered finite state machine with rollback |
| Scheduler | `pypepper.scheduler` | Job → Channel → Worker → Workflow pipeline |
| Network | `pypepper.network` | FastAPI HTTP server and SSE subsystem |
| Helper | `pypepper.helper` | Thin MySQL / PostgreSQL / MongoDB connectors |

## Where to start

1. [Getting Started](getting-started.md) — install, test, run examples
2. [Tutorial: First service](tutorials/first-service.md) — one path to COMPLETE (and optional SSE)
3. [Architecture](architecture.md) — layering, extension points, singletons
4. Domain guides under **Guides** for copy-paste snippets
5. [API Reference](reference/index.md) — generated signatures and docstrings

## Examples

- `example/server/app.py` — minimal HTTP handlers
- `example/scheduler/app.py` — Job → Worker through COMPLETE
- `example/sse/app.py` — SSE with API key auth and rate limiting

```shell
export PYPEPPER_SSE_API_KEY=your-local-key
python example/sse/app.py
```
