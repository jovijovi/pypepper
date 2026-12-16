# Repository Guidelines

## Project Structure & Module Organization
- Core library code lives in `pypepper/`, grouped by domain: `common/`, `event/`, `fsm/`, `helper/`, `network/`, and `scheduler/`.
- Tests mirror package structure under `tests/` (for example, `pypepper/scheduler/workflow.py` -> `tests/scheduler/test_workflow.py`).
- Runtime/config assets are in `conf/`; local and CI service definitions are in `devenv/`; container build files are in `docker/`.
- Examples are in `example/`, and utility/build scripts are in `scripts/`.

## Build, Test, and Development Commands
- `make build-prepare`: clean output and sync locked runtime, optional extras, and dev dependencies into `.venv` (`uv sync --locked --all-extras --dev`).
- `make lint`: run `ruff check` and `ruff format --check` on `pypepper/`, `scripts/`, `example/`, and `tests/`, and `mypy` on `pypepper/`, `scripts/`, and `example/`.
- `make check`: run `make lint` plus `scripts/check_mutable_class_attrs.py`.
- `make test`: run `make check` then `pytest --cov=pypepper tests/` with cache cleared (default local validation).
- `make docs` / `make docs-serve`: build or preview the MkDocs Material site (`mkdocs build --strict`). Published at https://jovijovi.github.io/pypepper/ (GitHub Pages from `main`).
- `make build`: run `build-prepare`, `scripts/build.py`, and emit `dist/git.json` version metadata.
- `make docker`: build and tag a local Docker image (`pypepper:latest` plus versioned tag).
- `make clean`: remove `dist/`, `site/`, `git.json`, `coverage.xml`, `.pytest_cache`, and `.coverage`.
- CI runs a dedicated lint/docs job first; the test matrix uses `docker compose -f devenv/ci.yaml up -d` for service-backed cases.

## Coding Style & Naming Conventions
- Target Python `>=3.11, <3.15`; use 4-space indentation and PEP 8 style.
- Prefer explicit type hints and concise docstrings for public classes/functions.
- Use `snake_case` for modules, functions, and test files; `PascalCase` for classes; constants in `UPPER_SNAKE_CASE`.
- Keep imports package-qualified (for example, `from pypepper.common...`).
- **Do not** declare mutable instance state as class attributes (`_store = {}`, `_lock = Lock()`). Initialize dicts/lists/locks in `__init__` or `__new__`.
- Global registries (`dispatcher`, `connection_manager`, `loader`, channel `manager`, `executor_registry`) must be **explicit singletons** (module-level instance and/or `__new__`), never accidental shared class dicts.
- Run `python scripts/check_mutable_class_attrs.py` (also via `make check` / `make test`) before opening a PR.

## Scheduler persistence semantics
Job snapshots (`JobRecord`) are metadata-only by default (workflows/executors are not serialized unless every task has an ``executor_id`` and ``payload`` is written). Treat side effects as the source of truth when deciding rollback vs keep-terminal.

``Job.status`` follows the FSM after ``apply_event`` / ``restore_lifecycle``. Durable ``JobRecord.status`` may lag. ``save()`` failure or skip does **not** rewind the FSM or ``Job.status``.

| Stage | Persist failure | Required behavior |
|-------|-----------------|-------------------|
| Pre-execution (`INIT`/`SCHEDULE` in `dispatch`) | `INIT`/`SCHEDULE` fails before enqueue | **Roll back** FSM/`Job.status` so `scheduled()` can retry |
| Pre-execution (channel enqueue) | Enqueue fails before job lands on channel | **Roll back** FSM/`Job.status`, **no store write**, re-raise. After successful `send`, persist Scheduled (dispatch retries `save()` a few times). If that `save()` still fails, do **not** roll back (committed enqueue; store may lack Scheduled until Worker heals / RUN `save`). |
| Worker heal (missing Scheduled) | Store has no row when the job is dequeued | Persist current FSM (Scheduled) **before** `RUN`. If that still fails, follow the Start (`RUN`) persist-failure path (Failed / restore / re-enqueue). Do **not** treat it as “nothing queued” or call `scheduled()` rollback. |
| Start (`RUN`) | Running snapshot fails **or** `put` returns `False` | Do **not** run workflows. If skip because durable is `Cancelled`, sync local FSM to Cancelled and retry Cancelled persist. If durable is already `InProgress` or another terminal, follow durable and do **not** run. Otherwise prefer persist `Failed`. If that also fails and FSM is already `Cancelled`, keep Cancelled and retry `save()` only — do **not** restore pre-`RUN`. Otherwise restore pre-`RUN` and **re-enqueue** on the channel when possible. On successful re-enqueue raise `JobRequeuedError` so `run_forever` **re-raises** (avoids persist-failure busy-spin; job stays queued for a later consumer; supervisors see non-success). **WONTFIX:** do not `continue` after `JobRequeuedError` to drain other jobs — that busy-spins the same persist-failing job. If re-enqueue fails because the channel is **full** or **stopped**, persist `Failed`, set `JobRedeliveryError.job`, and raise. `full` stops `run_forever` immediately. `stopped`: finish draining leftover queued jobs, then **re-raise**. |
| Cancel (`Job.cancel()`) | Cancel snapshot fails | Validate and apply `CANCEL` under `Job._lock` **before** setting the cancel `Event` (invalid state raises without polluting the cancel token). **Keep** Cancelled FSM; retry `job.save()` only. On cooperative cancel exits Worker does not apply `CANCEL` (syncing or retrying Cancelled persist if the store lags); on external `asyncio.CancelledError` in `Worker._process()`, Worker shields non-terminal `CANCEL` + cancel-Event notification, bounded-joins any in-flight workflow thread, and re-raises `CancelledError`. Worker offloads sync store I/O via `asyncio.to_thread` so slow DBs do not block the event loop |
| Terminal success (`COMPLETE`) | Work already finished | **Keep** Completed FSM; retry `job.save()` only — **never** re-run workflows because the terminal write failed |
| Terminal failure (`FAIL`) | Work already failed | **Keep** Failed FSM; retry `job.save()` only |
| `Job.save()` field updates | `put()` raises or returns `False` (fence / OCC skip) | Do **not** mutate in-memory `updated` (or `version`) until `put` returns `True` (or `persist_snapshot_with_occ_refresh` confirms the durable store already holds the desired status). Do **not** rewind `Job.status` / FSM to the durable snapshot. |
| `Job.to_record()` | — | Status comes from the **FSM** (authoritative view); may lead last durable `JobRecord.status` after a failed or skipped `save` |
| `IJobStore.put` | Upsert by `id` | Returns `True` if inserted/updated, `False` if skipped. Must **not** overwrite existing ``created``. Must **not** replace a durable status with an earlier lifecycle (Scheduled cannot overwrite InProgress/Completed/Failed/Cancelled). Distinct terminals (Failed/Completed/Cancelled) must **not** overwrite each other. Same status may update other fields. Updates require ``record.version`` to equal the durable version (then the stored version is incremented). First insert keeps the incoming version. |
| SQL/Mongo job store config | Missing `uri` and discrete fields | Raise `ValueError` with a clear message (not bare `assert`). Helper Mongo `connect` uses the same rule. |
| FSM transitions | Invalid event / transition | Raise; do not `save()` or run workflows |
| `round_timeout` / `round_timeout_join` | Hung `execute` | Per-task in-flight Future with automatic `add_done_callback` cleanup; do not overlapping-`submit` the same task. `round_timeout_join` bounds the join after timeout (`0` = wait forever, compatible). Join timeout: this attempt fails, the Future may remain on the 32-thread pool until done; later attempts skip until it completes. Retry delays wait on the cancel Event when present so cancelled jobs exit promptly. |
| Cancel token | Cooperative cancel | `Job.cancel()` sets `threading.Event` in `Job.context` (`CANCEL_EVENT_KEY`). Worker copies that same Event onto each `Task.context` before `execute`. `IExecutor.execute` signature is unchanged; poll `context`. `CallableExecutor` does not wrap user callables. |
| Rehydrate | `Job.from_record` | Default snapshots stay metadata-only. `payload` is written only when every task has `executor_id`. Resolve via `executor_registry` (no serialized callables). Missing id raises `ValueError`. `from_record` rebuilds workflows and leaves the FSM at Unknown so `scheduled()` can run again. |

Schedule and pre-channel enqueue failures are retry-safe. A raised error **after** successful channel `send` is a committed enqueue plus secondary failure — do **not** treat it as “nothing queued,” and do **not** blindly re-`scheduled()` the same job. After work finishes (or fails), store lag means retry `save` only — not automatic redelivery. Prefer idempotent executors if callers manually re-dispatch in-flight jobs after a crash. `Channel.send` returns ``ok`` / ``full`` / ``stopped`` under the same lock as `request_stop` (do not classify from `channel.stop` after a failed send).

## Testing Guidelines
- Test framework: `pytest` with `pytest-cov` (`pytest.ini` enforces `testpaths = tests` and `python_files = test_*.py`).
- Place tests in the matching domain folder and name files/functions descriptively (`test_<unit>_<behavior>`).
- Add regression coverage for every bug fix and include edge-case assertions.
- Run `make test` before opening a PR.

## Commit & Pull Request Guidelines
- Commit messages MUST follow Conventional Commits 1.0.0: `https://www.conventionalcommits.org/en/v1.0.0/`.
- Do not create non-conforming commit messages; use types such as `feat`, `fix`, `docs`, `build`, `test`, with optional scope (for example, `feat(network/http): add sse`).
- Keep subjects imperative and scoped (example: `feat(network/http): add sse`).
- Use `.github/pull_request_template.md`: provide problem/fix summary, scope, linked issue, security impact, repro steps, and evidence.
- Include human verification notes and clearly state any unverified areas.
