# Network and SSE

HTTP server is FastAPI + uvicorn. SSE adds connection management, auth, and rate limiting.

## HTTP server

Implement `ITaskHandler` and call `server.run`:

```python
from fastapi import FastAPI

from pypepper.common.config import config
from pypepper.network.http import server
from pypepper.network.http.interfaces import ITaskHandler


class AppHandlers(ITaskHandler):
    def register_handlers(self, app: FastAPI):
        @app.get("/hello")
        def hello():
            return {"msg": "ok"}

    def use_middleware(self, app: FastAPI):
        pass


config.load_config("./conf/app.config.yaml")
server.run(AppHandlers())
```

`server.run` / `run_without_tls` / `run_with_tls` build fresh apps via `create_app` (which
wires `BaseHandlers`, tracing/request-id middleware, an SSE-aware FastAPI `lifespan` calling
`connection_manager.disconnect_all()`, and optional `network.maxBodySizeBytes` HTTP `413`
protection) and serve them with `_GracefulSSEServer`, disconnecting all active SSE streams at
the start of `Server.shutdown()` **before** Uvicorn waits on `timeout_graceful_shutdown`
(`network.gracefulShutdownTimeoutSeconds`, default `10`s). `server.serve_app` wraps an
existing FastAPI `app` in the same `_GracefulSSEServer`. Optional proxy and limit settings
include `network.proxyHeaders` (default `true`; logs a warning once at server startup when
`forwardedAllowIps` includes `'*'`), `network.limitConcurrency`,
`network.h11MaxIncompleteEventSize`, and `network.maxBodySizeBytes`.
Prefer `create_app` in tests instead of re-registering on the module-level `server.app`.
`server.run` raises if both `httpServer.enable` and `httpsServer.enable` are true
(enable only one; 0.7.0 breaking vs 0.6.6, which let HTTP win silently).
`build_response` stays HTTP 200 by default; pass `status_code`
explicitly (business `code` is not mapped to HTTP). `response.error(exc, code=...)` returns
`"Internal server error"` by default (`expose_detail=False`) while logging the real exception.

Built-in routes from `BaseHandlers`: `/health`, `/ping`, `/metrics` (uses `time.monotonic()` for
`uptime_seconds`; enabled by default for compatibility, configurable via `network.metrics.enabled`
and `network.metrics.requireAuth` + `validKeys`).
Pure-ASGI `RequestIdMiddleware` validates/injects `X-Request-ID` (`[A-Za-z0-9._:/-]{1,128}`,
replacing invalid headers with a fresh UUID) and escapes control characters in access logs;
pure-ASGI `TracingMiddleware` emits one `SERVER` span named from `http.route` across the
full request/streaming lifetime and distinguishes `ClientDisconnect` / `asyncio.CancelledError`
from HTTP `500` errors.

TLS uses `network.httpsServer` (`certFile` / `keyFile`, optional `keyfilePassword` and `ciphers`)
and enforces TLSv1.2+ as minimum protocol version via `ssl_context_factory`. When `mutualTLS` is
enabled, `caFile` is **required** and the server sets `ssl_cert_reqs=ssl.CERT_REQUIRED`
(uvicorn would otherwise default to `CERT_NONE` even with `ssl_ca_certs`).

## SSE handler

```python
from collections.abc import AsyncIterator

from fastapi import Depends, FastAPI, Request

from pypepper.network.http.sse.event import SSEEvent
from pypepper.network.http.sse.interfaces import ISSEConnection, ISSEEvent, ISSEHandler
from pypepper.network.http.sse.security import require_sse_api_key, verify_sse_api_key
from pypepper.network.http.sse.stream import sse_response


class ClockSSEHandler(ISSEHandler):
    async def on_connect(self, connection: ISSEConnection) -> None:
        await connection.send(
            SSEEvent(data={"status": "connected"}, event="connect"),
            record=False,
        )

    async def on_disconnect(self, connection: ISSEConnection) -> None:
        return

    async def generate_events(self, connection: ISSEConnection) -> AsyncIterator[ISSEEvent]:
        yield SSEEvent(data={"tick": 1}, event="tick", id="1")


app = FastAPI()


@app.get("/sse/clock")
@require_sse_api_key
async def clock(request: Request):
    return await sse_response(request, ClockSSEHandler())


@app.get("/sse/clock/{topic}", dependencies=[Depends(verify_sse_api_key)])
async def clock_by_topic(topic: str, request: Request):
    return await sse_response(request, ClockSSEHandler(), replay_scope=topic)
```

`sse_response(...)` checks `maxTotalConnections` (HTTP `503`) and `maxConnectionsPerIP`
(HTTP `429`) **before** flushing HTTP `200` headers, sets `Cache-Control: no-cache` and
`X-Accel-Buffering: no`, and shields async disconnect hooks under ASGI 2.3 cancellation.

## Auth and limits

- Headers only: `X-API-Key` or `Authorization: Bearer <key>`
- Query-string `api_key` is rejected
- Keys come from YAML `sse.authentication.validKeys` (default empty — inject via deployment)
- Rate limit: `sse.rateLimit.maxRequestsPerMinute` (monotonic 60s fixed window; hits do not extend the window; call `sse_security.reset_rate_limits()` in tests)
- Connection caps: `maxTotalConnections`, `maxConnectionsPerIP` (replacing an existing `connection_id` does not double-count against caps; requests with `client_ip=None` share a fallback per-IP cap bucket rather than bypassing limits); non-positive `maxQueueSize` / `streamTimeoutSeconds` fall back with a warning to prevent unbounded queues or tight ping loops; unconfigured YAML or missing `sse` sections fail closed with HTTP **503** on SSE endpoints.
- Frame safety: single-line SSE fields (`event`, `id`, `comment`) reject CR/LF (`\r`, `\n`), and `id` additionally rejects NUL (`\x00`), with `ValueError` to prevent frame injection
- Reconnect: `Last-Event-ID` replay is **opt-in and isolated by `replay_scope`** (`None` by default disables shared replay). Pass `replay_scope="topic"` to `sse_response(...)` / `sse_stream(...)` / `connect(...)` / `broadcast(..., replay_scope="topic")` so events with an `id` are buffered per scope (up to 128 events per scope, 256 scopes LRU) without leaking across tenants or routes. Private `connect` welcome events omit `id` and are never recorded.
- Disconnect cleanup: closing the stream (`aclose()` / client disconnect) always cancels the background `generate_events` task and releases the connection slot even if `on_disconnect` raises; server-initiated `connection_manager.disconnect(id)` wakes the stream loop promptly.

### Security notes

- **Production:** keep `sse.authentication.enabled: true` and inject `validKeys` (do not commit real keys).
- **Auth off is blocked by default.** Setting `authentication.enabled: false` rejects requests with **503** unless you explicitly export `PYPEPPER_SSE_ALLOW_AUTH_OFF=1` (or `true` / `yes` / `on`). With that escape set, any **non-empty** API key is accepted and the library logs a **one-shot** warning (once per process).
- **Rate limiting buckets by client IP when auth is off.** Even with `PYPEPPER_SSE_ALLOW_AUTH_OFF=1`, request rate limits bucket by client IP rather than the arbitrary presented key string, preventing bucket eviction via key rotation; rate-limit counters live on the process-wide `sse_security` singleton.

See the full working app in [`example/sse/app.py`](https://github.com/jovijovi/pypepper/blob/main/example/sse/app.py).

```shell
export PYPEPPER_SSE_API_KEY=your-local-key
python example/sse/app.py
curl -N -H "X-API-Key: $PYPEPPER_SSE_API_KEY" http://localhost:55550/sse/echo
```

See also: [API Reference / Network and SSE](../reference/network.md).
