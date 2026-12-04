# Tracing

PyPepper ships optional [OpenTelemetry](https://opentelemetry.io/) tracing. It is **off by default**.

When enabled, the library creates:

- One **SERVER** span per HTTP request (`TracingMiddleware`), extracting incoming W3C `traceparent`/`tracestate` headers and attaching `request_id` when set by `RequestIdMiddleware`
- Query strings (`url.query`) are **not** recorded by default (set `tracing.recordQuery: true` or `TracingMiddleware(..., record_query=True)` to opt in)
- One span around `Workflow.run` (`scheduler.workflow.run`)

FastAPI 0.142 also emits a SERVER span when a tracer provider is set, and names it `METHOD path` — the same name as `TracingMiddleware`. Registering PyPepper HTTP middleware turns that native HTTP tracing off (`app` telemetry `tracing: false`) so a request still produces one SERVER span. FastAPI metrics and logs are left as configured.

`Context.trace(index)` in `pypepper.common.context` is unrelated — it walks the local context chain.

## Configuration

Add a `tracing` section to YAML (see `conf/app.config.yaml`):

```yaml
tracing:
  enabled: false
  serviceName: pypepper   # falls back to serviceInfo.serviceName
  console: false          # print spans to the terminal
  recordQuery: false      # opt in to record url.query on HTTP SERVER spans
  otlp:
    enabled: false
    endpoint: http://127.0.0.1:4318   # Jaeger / OTLP HTTP base URL
    batch: true                       # BatchSpanProcessor by default; set false for SimpleSpanProcessor
```

| Setting | Effect |
|---------|--------|
| `enabled: false` | No-op provider; no exporters |
| `enabled: true` + `console: true` | `ConsoleSpanExporter` (`SimpleSpanProcessor`) → terminal |
| `enabled: true` + `otlp.enabled: true` | OTLP HTTP (`BatchSpanProcessor` when `batch: true`, `SimpleSpanProcessor` when `batch: false`) → `{endpoint}/v1/traces` |
| `recordQuery: true` | Attach `url.query` attribute to HTTP SERVER spans (default `false`) |
| Both console and otlp | Spans go to terminal **and** collector |

`config.load_config()` calls tracing `setup_from_config()` automatically. It does **not**
configure the scheduler job store (call `scheduler.store.setup_from_config` separately).

## Console (logs)

```yaml
tracing:
  enabled: true
  serviceName: pypepper
  console: true
  otlp:
    enabled: false
    endpoint: http://127.0.0.1:4318
```

Run an example and hit an endpoint; span JSON appears on stdout.

## Jaeger UI (local / devenv only)

Jaeger is provided for **development and manual verification**, not CI or production.

Start the pinned all-in-one image:

```shell
docker compose -f devenv/dev.yaml up -d jaeger
# or:
docker run --rm --name jaeger \
  -p 16686:16686 -p 4317:4317 -p 4318:4318 \
  jaegertracing/all-in-one:1.76.0
```

Enable OTLP (and optionally console):

```yaml
tracing:
  enabled: true
  serviceName: pypepper
  console: true
  otlp:
    enabled: true
    endpoint: http://127.0.0.1:4318
```

```shell
python example/server/app.py
curl -s http://127.0.0.1:55550/health
```

Open http://localhost:16686 → search service **pypepper**.

## Correlation with request_id

HTTP access logs still use `X-Request-ID` / `log.request_id()`. The same value is set as span attribute `request_id` so you can join logs and traces.

See also: [API Reference / Common](../reference/common.md) (tracing section).
