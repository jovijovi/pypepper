"""
SSE (Server-Sent Events) Example Application

This example demonstrates how to use PyPepper's SSE module to create
a real-time event streaming server.

Features:
- API Key authentication
- Rate limiting
- Multiple SSE endpoints (echo, counter, clock)
- Connection statistics

Usage:
    export PYPEPPER_SSE_API_KEY=your-local-key
    python example/sse/app.py

Then connect with:
    curl -N -H "X-API-Key: $PYPEPPER_SSE_API_KEY" http://localhost:55550/sse/echo
"""

import os
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import StreamingResponse

from pypepper.common import system
from pypepper.common.config import config
from pypepper.common.log import log
from pypepper.logo import logo
from pypepper.network.http import server as http_server
from pypepper.network.http.sse.connection import connection_manager
from pypepper.network.http.sse.handlers import CounterSSEHandler, EchoSSEHandler
from pypepper.network.http.sse.interfaces import ISSEConnection, ISSEEvent, ISSEHandler
from pypepper.network.http.sse.security import require_sse_api_key
from pypepper.network.http.sse.stream import sse_response
from pypepper.scheduler.store import setup_from_config as setup_job_store_from_config


@asynccontextmanager
async def _lifespan(_application: FastAPI) -> AsyncIterator[None]:
    try:
        yield
    finally:
        await connection_manager.disconnect_all()


app = FastAPI(title="PyPepper SSE Example", lifespan=_lifespan)


# Custom SSE Handler: Clock
class ClockSSEHandler(ISSEHandler):
    """Clock handler that sends current time every second"""

    async def on_connect(self, connection: ISSEConnection) -> None:
        """Send welcome message on connect"""
        from pypepper.network.http.sse.event import SSEEvent

        await connection.send(
            SSEEvent(
                data={"message": "Clock started", "connection_id": connection.connection_id},
                event="connect",
            ),
            record=False,
        )

    async def on_disconnect(self, connection: ISSEConnection) -> None:
        """Log disconnect"""
        log.info(f"Clock disconnected: {connection.connection_id}")

    async def generate_events(self, connection: ISSEConnection) -> AsyncIterator[ISSEEvent]:
        """Generate time events"""
        import asyncio
        from datetime import datetime

        from pypepper.network.http.sse.event import SSEEvent

        counter = 0
        while True:
            await asyncio.sleep(1.0)
            counter += 1
            yield SSEEvent(
                data={
                    "time": datetime.now().isoformat(),
                    "counter": counter,
                },
                event="tick",
                id=f"tick-{counter}",
            )


# SSE Endpoints
@app.get("/sse/echo")
@require_sse_api_key
async def sse_echo(request: Request) -> StreamingResponse:
    """
    Echo SSE endpoint - sends predefined messages

    Example:
        curl -N -H "X-API-Key: $PYPEPPER_SSE_API_KEY" http://localhost:55550/sse/echo
    """
    handler = EchoSSEHandler(
        messages=["Hello", "World", "from", "PyPepper", "SSE!"],
        interval=1.0,
    )
    return await sse_response(request, handler)


@app.get("/sse/counter")
@require_sse_api_key
async def sse_counter(request: Request) -> StreamingResponse:
    """
    Counter SSE endpoint - counts from 0 to 100

    Example:
        curl -N -H "X-API-Key: $PYPEPPER_SSE_API_KEY" http://localhost:55550/sse/counter
    """
    handler = CounterSSEHandler(start=0, end=100, interval=1.0)
    return await sse_response(request, handler)


@app.get("/sse/clock")
@require_sse_api_key
async def sse_clock(request: Request) -> StreamingResponse:
    """
    Clock SSE endpoint - sends current time every second

    Example:
        curl -N -H "X-API-Key: $PYPEPPER_SSE_API_KEY" http://localhost:55550/sse/clock
    """
    handler = ClockSSEHandler()
    return await sse_response(request, handler)


# Utility Endpoints
@app.get("/sse/stats")
@require_sse_api_key
async def sse_stats(request: Request) -> dict[str, Any]:
    """
    Get SSE connection statistics (auth required)

    Example:
        curl -H "X-API-Key: $PYPEPPER_SSE_API_KEY" http://localhost:55550/sse/stats
    """
    return connection_manager.get_stats()


@app.get("/health")
async def health() -> dict[str, str]:
    """Health check endpoint"""
    return {"status": "healthy", "service": "pypepper-sse-example"}


@app.get("/")
async def root() -> dict[str, Any]:
    """Root endpoint with usage instructions"""
    return {
        "service": "PyPepper SSE Example",
        "endpoints": {
            "/sse/echo": "Echo predefined messages",
            "/sse/counter": "Count from 0 to 100",
            "/sse/clock": "Current time every second",
            "/sse/stats": "Connection statistics (auth required)",
        },
        "authentication": "Use X-API-Key or Authorization: Bearer header",
        "example": 'curl -N -H "X-API-Key: $PYPEPPER_SSE_API_KEY" http://localhost:55550/sse/echo',
    }


def _inject_demo_api_key_from_env() -> str | None:
    """Load demo API key from env into runtime config (never commit real keys)."""
    api_key = os.environ.get("PYPEPPER_SSE_API_KEY")
    if not api_key:
        return None
    yml = config.get_yml_config()
    if yml is None:
        return None
    sse = yml.sse
    keys = list(sse.authentication.validKeys or [])
    if api_key not in keys:
        keys.append(api_key)
        sse.authentication.validKeys = keys
    return api_key


def main() -> None:
    """Main entry point"""
    # Print logo and version
    log.logo(logo)

    # Handle system signals
    system.handle_signals()

    # Load configuration
    config.load_config()
    yml = config.require_yml_config()
    setup_job_store_from_config(yml)
    demo_key = _inject_demo_api_key_from_env()

    # Log SSE configuration
    sse_config = yml.sse
    log.info(f"Max connections: {sse_config.maxTotalConnections}")
    log.info(f"Authentication: {sse_config.authentication.enabled}")
    if not demo_key and sse_config.authentication.enabled:
        log.warn("No PYPEPPER_SSE_API_KEY set; validKeys is empty — SSE auth will reject requests")

    # Get HTTP server configuration
    network_conf = yml.network
    port = network_conf.httpServer.port

    log.info(f"Starting SSE example server on port {port}")
    log.info("Available endpoints:")
    log.info(f"  - http://localhost:{port}/sse/echo")
    log.info(f"  - http://localhost:{port}/sse/counter")
    log.info(f"  - http://localhost:{port}/sse/clock")
    log.info(f"  - http://localhost:{port}/sse/stats")
    log.info("")
    log.info("Example usage:")
    log.info("  export PYPEPPER_SSE_API_KEY=your-local-key")
    log.info(f'  curl -N -H "X-API-Key: $PYPEPPER_SSE_API_KEY" http://localhost:{port}/sse/echo')

    # Run server through PyPepper's graceful SSE shutdown wrapper
    host = getattr(network_conf, "ip", None) or "0.0.0.0"
    http_server.serve_app(app, host=host, port=port)


if __name__ == "__main__":
    main()
