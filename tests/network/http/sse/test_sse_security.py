from types import SimpleNamespace

import pytest
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.testclient import TestClient

from pypepper.common.config import config
from pypepper.network.http.sse.security import (
    AUTH_OFF_BLOCKED_DETAIL,
    SSESecurityManager,
    require_sse_api_key,
    reset_auth_disabled_warning,
    sse_security,
    verify_sse_api_key,
)


def _build_sse_config(
    auth_enabled: bool = True,
    valid_keys: list[str] | None = None,
    rate_enabled: bool = True,
    max_requests: int = 60,
):
    return SimpleNamespace(
        sse=SimpleNamespace(
            authentication=SimpleNamespace(
                enabled=auth_enabled,
                validKeys=valid_keys or ["test-key"],
            ),
            rateLimit=SimpleNamespace(
                enabled=rate_enabled,
                maxRequestsPerMinute=max_requests,
            ),
        )
    )


def _mock_request(
    headers: dict | None = None,
    query_params: dict | None = None,
    client_host: str = "127.0.0.1",
):
    return SimpleNamespace(
        headers=headers or {},
        query_params=query_params or {},
        state=SimpleNamespace(),
        client=SimpleNamespace(host=client_host),
    )


@pytest.fixture(autouse=True)
def _reset_rate_limit_cache(monkeypatch):
    sse_security.reset_rate_limits()
    reset_auth_disabled_warning()
    monkeypatch.delenv("PYPEPPER_SSE_ALLOW_AUTH_OFF", raising=False)


def test_sse_security_manager_is_singleton():
    assert SSESecurityManager() is sse_security
    assert SSESecurityManager() is SSESecurityManager()


def test_sse_security_singleton_shares_rate_limit_cache(monkeypatch):
    monkeypatch.setattr(config, "get_yml_config", lambda: _build_sse_config(max_requests=1))
    assert SSESecurityManager() is sse_security
    assert SSESecurityManager.check_rate_limit("shared-client") is True
    # Second check via a freshly constructed manager must hit the same instance cache.
    assert SSESecurityManager().check_rate_limit("shared-client") is False
    assert sse_security.check_rate_limit("shared-client") is False


def test_validate_api_key_returns_false_for_empty_key(monkeypatch):
    monkeypatch.setattr(config, "get_yml_config", lambda: _build_sse_config())
    assert SSESecurityManager.validate_api_key(None) is False
    assert SSESecurityManager.validate_api_key("") is False


def test_auth_disabled_empty_key_does_not_warn(monkeypatch):
    from pypepper.common.log import log
    from pypepper.network.http.sse import security as sse_security

    warns: list[str] = []
    monkeypatch.setattr(log, "warn", lambda msg, *a, **k: warns.append(str(msg)))
    monkeypatch.setattr(
        config,
        "get_yml_config",
        lambda: _build_sse_config(auth_enabled=False),
    )
    sse_security.reset_auth_disabled_warning()
    assert SSESecurityManager.validate_api_key(None) is False
    assert SSESecurityManager.validate_api_key("") is False
    assert warns == []


def test_validate_api_key_rejects_when_auth_disabled_without_escape(monkeypatch):
    from pypepper.common.log import log
    from pypepper.network.http.sse import security as sse_security

    warns: list[str] = []
    monkeypatch.setattr(log, "warn", lambda msg, *a, **k: warns.append(str(msg)))
    monkeypatch.setattr(
        config,
        "get_yml_config",
        lambda: _build_sse_config(auth_enabled=False),
    )
    sse_security.reset_auth_disabled_warning()
    assert SSESecurityManager.validate_api_key("any-key") is False
    assert any("PYPEPPER_SSE_ALLOW_AUTH_OFF" in w for w in warns)
    # Second call does not spam another warn.
    warns.clear()
    assert SSESecurityManager.validate_api_key("other-key") is False
    assert warns == []


def test_validate_api_key_allows_any_key_when_auth_disabled_with_escape(monkeypatch):
    from pypepper.common.log import log
    from pypepper.network.http.sse import security as sse_security

    warns: list[str] = []
    monkeypatch.setattr(log, "warn", lambda msg, *a, **k: warns.append(str(msg)))
    monkeypatch.setenv("PYPEPPER_SSE_ALLOW_AUTH_OFF", "1")
    monkeypatch.setattr(
        config,
        "get_yml_config",
        lambda: _build_sse_config(auth_enabled=False),
    )
    sse_security.reset_auth_disabled_warning()
    assert SSESecurityManager.validate_api_key("any-key") is True
    assert any("authentication.enabled is false" in w for w in warns)
    # Second call does not spam another warn.
    warns.clear()
    assert SSESecurityManager.validate_api_key("other-key") is True
    assert warns == []


@pytest.mark.parametrize("escape_value", ["true", "YES", "On"])
def test_auth_off_escape_env_truthy_values(monkeypatch, escape_value):
    monkeypatch.setenv("PYPEPPER_SSE_ALLOW_AUTH_OFF", escape_value)
    monkeypatch.setattr(
        config,
        "get_yml_config",
        lambda: _build_sse_config(auth_enabled=False),
    )
    assert SSESecurityManager.validate_api_key("k") is True


def test_validate_api_key_checks_allow_list_when_auth_enabled(monkeypatch):
    monkeypatch.setattr(
        config,
        "get_yml_config",
        lambda: _build_sse_config(auth_enabled=True, valid_keys=["k1", "k2"]),
    )
    assert SSESecurityManager.validate_api_key("k1") is True
    assert SSESecurityManager.validate_api_key("invalid") is False


def test_check_rate_limit_allows_all_when_disabled(monkeypatch):
    monkeypatch.setattr(
        config,
        "get_yml_config",
        lambda: _build_sse_config(rate_enabled=False),
    )
    assert SSESecurityManager.check_rate_limit("client-a") is True
    assert SSESecurityManager.check_rate_limit("client-a") is True


def test_check_rate_limit_blocks_requests_over_limit(monkeypatch):
    monkeypatch.setattr(
        config,
        "get_yml_config",
        lambda: _build_sse_config(rate_enabled=True, max_requests=2),
    )
    assert SSESecurityManager.check_rate_limit("client-a") is True
    assert SSESecurityManager.check_rate_limit("client-a") is True
    assert SSESecurityManager.check_rate_limit("client-a") is False
    assert SSESecurityManager.check_rate_limit("client-b") is True


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("headers", "expected_key"),
    [
        ({"X-API-Key": "header-key"}, "header-key"),
        ({"Authorization": "Bearer bearer-key"}, "bearer-key"),
    ],
)
async def test_require_sse_api_key_accepts_header_sources(
    monkeypatch,
    headers,
    expected_key,
):
    monkeypatch.setattr(
        config,
        "get_yml_config",
        lambda: _build_sse_config(valid_keys=["header-key", "bearer-key"]),
    )

    @require_sse_api_key
    async def handler(request, value):
        return {"ok": True, "value": value}

    request = _mock_request(headers=headers, client_host="10.0.0.1")
    result = await handler(request, 42)

    assert result == {"ok": True, "value": 42}
    assert request.state.api_key == expected_key
    assert request.state.client_ip == "10.0.0.1"


@pytest.mark.asyncio
async def test_require_sse_api_key_rejects_query_string_key(monkeypatch):
    monkeypatch.setattr(
        config,
        "get_yml_config",
        lambda: _build_sse_config(valid_keys=["query-key"]),
    )

    @require_sse_api_key
    async def handler(request):
        return {"ok": True}

    with pytest.raises(HTTPException) as exc_info:
        await handler(_mock_request(query_params={"api_key": "query-key"}))

    assert exc_info.value.status_code == 401


@pytest.mark.asyncio
async def test_require_sse_api_key_raises_401_for_invalid_or_missing_key(monkeypatch):
    monkeypatch.setattr(
        config,
        "get_yml_config",
        lambda: _build_sse_config(valid_keys=["valid-key"]),
    )

    @require_sse_api_key
    async def handler(request):
        return {"ok": True}

    with pytest.raises(HTTPException) as exc_info:
        await handler(_mock_request(headers={}))

    assert exc_info.value.status_code == 401
    assert exc_info.value.detail == "Invalid or missing API key"
    assert exc_info.value.headers == {"WWW-Authenticate": "Bearer"}


@pytest.mark.asyncio
async def test_require_sse_api_key_raises_503_when_auth_off_without_escape(monkeypatch):
    monkeypatch.setattr(
        config,
        "get_yml_config",
        lambda: _build_sse_config(auth_enabled=False),
    )

    @require_sse_api_key
    async def handler(request):
        return {"ok": True}

    with pytest.raises(HTTPException) as exc_info:
        await handler(_mock_request(headers={"X-API-Key": "any-key"}))

    assert exc_info.value.status_code == 503
    assert exc_info.value.detail == AUTH_OFF_BLOCKED_DETAIL


@pytest.mark.asyncio
async def test_require_sse_api_key_allows_auth_off_with_escape(monkeypatch):
    monkeypatch.setenv("PYPEPPER_SSE_ALLOW_AUTH_OFF", "1")
    monkeypatch.setattr(
        config,
        "get_yml_config",
        lambda: _build_sse_config(auth_enabled=False),
    )

    @require_sse_api_key
    async def handler(request):
        return {"ok": True}

    request = _mock_request(headers={"X-API-Key": "any-key"})
    assert await handler(request) == {"ok": True}
    assert request.state.api_key == "any-key"


@pytest.mark.asyncio
async def test_require_sse_api_key_raises_429_when_rate_limit_exceeded(monkeypatch):
    monkeypatch.setattr(
        config,
        "get_yml_config",
        lambda: _build_sse_config(valid_keys=["limited-key"], max_requests=1),
    )

    @require_sse_api_key
    async def handler(request):
        return {"ok": True}

    request = _mock_request(headers={"X-API-Key": "limited-key"})
    first = await handler(request)
    assert first == {"ok": True}

    with pytest.raises(HTTPException) as exc_info:
        await handler(request)

    assert exc_info.value.status_code == 429
    assert exc_info.value.detail == "Rate limit exceeded (max 1 requests/minute)"


def test_fixed_window_rate_limit_resets_without_sliding_extension(monkeypatch):
    now = [100.0]
    monkeypatch.setattr(sse_security, "_clock", lambda: now[0])
    monkeypatch.setattr(
        config,
        "get_yml_config",
        lambda: _build_sse_config(rate_enabled=True, max_requests=2),
    )

    assert SSESecurityManager.check_rate_limit("steady-client") is True
    now[0] = 130.0
    assert SSESecurityManager.check_rate_limit("steady-client") is True
    now[0] = 159.0
    assert SSESecurityManager.check_rate_limit("steady-client") is False
    # 60s after window start (100.0), NOT after last hit (130.0): window must reset.
    now[0] = 160.1
    assert SSESecurityManager.check_rate_limit("steady-client") is True


def test_fixed_window_rate_limit_purges_expired_and_evicts_oldest(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(sse_security, "_clock", lambda: now[0])
    monkeypatch.setattr(sse_security, "RATE_LIMIT_MAX_BUCKETS", 2)
    monkeypatch.setattr(
        config,
        "get_yml_config",
        lambda: _build_sse_config(rate_enabled=True, max_requests=5),
    )

    assert SSESecurityManager.check_rate_limit("c1") is True
    now[0] = 10.0
    assert SSESecurityManager.check_rate_limit("c2") is True
    # At t=20 neither expired -> evicts oldest (c1)
    now[0] = 20.0
    assert SSESecurityManager.check_rate_limit("c3") is True
    assert "rate_limit:c1" not in sse_security._rate_limit_buckets
    # At t=90 both c2 and c3 expired -> purge clears them before inserting c4
    now[0] = 90.0
    assert SSESecurityManager.check_rate_limit("c4") is True
    assert list(sse_security._rate_limit_buckets.keys()) == ["rate_limit:c4"]


def test_fixed_window_rate_limit_rejects_non_positive_limit(monkeypatch):
    monkeypatch.setattr(
        config,
        "get_yml_config",
        lambda: _build_sse_config(rate_enabled=True, max_requests=0),
    )
    assert SSESecurityManager.check_rate_limit("zero-client") is False


@pytest.mark.asyncio
async def test_validate_api_key_handles_non_ascii_safely(monkeypatch):
    monkeypatch.setattr(
        config,
        "get_yml_config",
        lambda: _build_sse_config(auth_enabled=True, valid_keys=["secret-key"]),
    )
    assert SSESecurityManager.validate_api_key("\xe9\x80") is False
    assert SSESecurityManager.validate_api_key("密钥") is False

    app = FastAPI()

    @app.get("/sse-test")
    @require_sse_api_key
    async def endpoint(request: Request):
        return {"ok": True}

    scope = {
        "type": "http",
        "asgi": {"version": "3.0", "spec_version": "2.3"},
        "method": "GET",
        "path": "/sse-test",
        "raw_path": b"/sse-test",
        "query_string": b"",
        "headers": [(b"x-api-key", b"\xe9")],
        "client": ("127.0.0.1", 12345),
        "server": ("127.0.0.1", 80),
        "scheme": "http",
    }
    sent: list[dict] = []

    async def receive():
        return {"type": "http.request", "body": b"", "more_body": False}

    async def send(msg: dict) -> None:
        sent.append(msg)

    await app(scope, receive, send)
    start = next(m for m in sent if m["type"] == "http.response.start")
    assert start["status"] == 401


def test_require_sse_api_key_and_verify_dependency_support_path_and_query_params(monkeypatch):
    monkeypatch.setattr(
        config,
        "get_yml_config",
        lambda: _build_sse_config(valid_keys=["k-topic"]),
    )
    app = FastAPI()

    @app.get("/sse/topics/{topic}")
    @require_sse_api_key
    async def sse_topic(topic: str, request: Request, limit: int = 5):
        return {"topic": topic, "limit": limit, "key": request.state.api_key}

    @app.get("/sse/renamed/{topic}")
    @require_sse_api_key
    async def sse_renamed(topic: str, req: Request):
        return {"topic": topic, "key": req.state.api_key}

    @app.get("/sse/dep/{topic}", dependencies=[Depends(verify_sse_api_key)])
    async def sse_dep(topic: str, request: Request):
        return {"topic": topic, "key": request.state.api_key}

    @app.get("/sse/shadow")
    @require_sse_api_key
    async def sse_shadow(request: str, req: Request):
        return {"query_request": request, "key": req.state.api_key}

    client = TestClient(app)
    r1 = client.get("/sse/topics/news?limit=9", headers={"X-API-Key": "k-topic"})
    assert r1.status_code == 200
    assert r1.json() == {"topic": "news", "limit": 9, "key": "k-topic"}

    r2 = client.get("/sse/renamed/tech", headers={"Authorization": "Bearer k-topic"})
    assert r2.status_code == 200
    assert r2.json() == {"topic": "tech", "key": "k-topic"}

    r3 = client.get("/sse/dep/ops", headers={"X-API-Key": "k-topic"})
    assert r3.status_code == 200
    assert r3.json() == {"topic": "ops", "key": "k-topic"}

    r4 = client.get("/sse/shadow?request=hello", headers={"X-API-Key": "k-topic"})
    assert r4.status_code == 200
    assert r4.json() == {"query_request": "hello", "key": "k-topic"}

    assert client.get("/sse/topics/news").status_code == 401


@pytest.mark.asyncio
async def test_require_sse_api_key_raises_typeerror_when_no_request_arg():
    @require_sse_api_key
    async def no_req(value: int):
        return value

    with pytest.raises(TypeError, match="must accept a Request"):
        await no_req(1)


def test_fixed_window_rate_limit_in_window_hit_does_not_reorder_oldest_window(monkeypatch):
    now = [0.0]
    monkeypatch.setattr(sse_security, "_clock", lambda: now[0])
    monkeypatch.setattr(sse_security, "RATE_LIMIT_MAX_BUCKETS", 2)
    monkeypatch.setattr(
        config,
        "get_yml_config",
        lambda: _build_sse_config(rate_enabled=True, max_requests=5),
    )

    assert SSESecurityManager.check_rate_limit("c1") is True
    now[0] = 10.0
    assert SSESecurityManager.check_rate_limit("c2") is True
    now[0] = 20.0
    # In-window hit for c1 must preserve its t=0.0 window_start and oldest position.
    assert SSESecurityManager.check_rate_limit("c1") is True
    now[0] = 30.0
    assert SSESecurityManager.check_rate_limit("c3") is True
    assert list(sse_security._rate_limit_buckets.keys()) == ["rate_limit:c2", "rate_limit:c3"]


def test_sse_security_raises_runtime_error_when_config_unloaded(monkeypatch):
    monkeypatch.setattr(config, "get_yml_config", lambda: None)
    with pytest.raises(RuntimeError, match="not loaded"):
        SSESecurityManager.validate_api_key("any-key")
    with pytest.raises(RuntimeError, match="not loaded"):
        SSESecurityManager.check_rate_limit("any-client")

    monkeypatch.setattr(config, "get_yml_config", lambda: SimpleNamespace())
    with pytest.raises(RuntimeError, match="missing"):
        SSESecurityManager.validate_api_key("any-key")
    with pytest.raises(RuntimeError, match="missing"):
        SSESecurityManager.check_rate_limit("any-client")

    monkeypatch.setattr(config, "get_yml_config", lambda: SimpleNamespace(sse=SimpleNamespace()))
    with pytest.raises(RuntimeError, match="authentication configuration is missing"):
        SSESecurityManager.validate_api_key("any-key")
    with pytest.raises(RuntimeError, match="rateLimit configuration is missing"):
        SSESecurityManager.check_rate_limit("any-client")


def test_sse_endpoints_fail_closed_503_when_config_or_sse_section_missing(monkeypatch):
    app = FastAPI()

    @app.get("/sse/decorated")
    @require_sse_api_key
    async def decorated(request: Request):
        return {"ok": True}

    @app.get("/sse/depends", dependencies=[Depends(verify_sse_api_key)])
    async def depended(request: Request):
        return {"ok": True}

    client = TestClient(app)

    # Unloaded YAML, missing sse section, or missing/None/incomplete auth/rateLimit sub-sections return HTTP 503.
    for fake_cfg in (
        None,
        SimpleNamespace(),
        SimpleNamespace(sse=SimpleNamespace()),
        SimpleNamespace(sse=SimpleNamespace(authentication=None, rateLimit=SimpleNamespace(enabled=False))),
        SimpleNamespace(
            sse=SimpleNamespace(authentication=SimpleNamespace(enabled=True, validKeys=["k"]), rateLimit=None)
        ),
        SimpleNamespace(
            sse=SimpleNamespace(authentication=SimpleNamespace(), rateLimit=SimpleNamespace(enabled=False))
        ),
        SimpleNamespace(sse=SimpleNamespace(authentication=SimpleNamespace(enabled=True, validKeys=["k"]))),
        SimpleNamespace(
            sse=SimpleNamespace(
                authentication=SimpleNamespace(enabled=True, validKeys=["k"]),
                rateLimit=SimpleNamespace(),
            )
        ),
        SimpleNamespace(
            sse=SimpleNamespace(
                authentication=SimpleNamespace(enabled=True, validKeys=["k"]),
                rateLimit=SimpleNamespace(enabled=True),
            )
        ),
    ):
        monkeypatch.setattr(config, "get_yml_config", lambda cfg=fake_cfg: cfg)
        for path in ("/sse/decorated", "/sse/depends"):
            resp = client.get(path, headers={"X-API-Key": "k"})
            assert resp.status_code == 503


@pytest.mark.asyncio
async def test_auth_off_rate_limits_by_client_ip_preventing_key_rotation_eviction(monkeypatch):
    monkeypatch.setenv("PYPEPPER_SSE_ALLOW_AUTH_OFF", "1")
    monkeypatch.setattr(
        config,
        "get_yml_config",
        lambda: _build_sse_config(auth_enabled=False, rate_enabled=True, max_requests=2),
    )

    @require_sse_api_key
    async def endpoint(request: Request):
        return {"ok": True}

    # Attacker rotating dummy X-API-Key headers from the same IP shares 1 IP bucket (no 10k bucket eviction).
    for idx in range(2):
        req = _mock_request(headers={"X-API-Key": f"rotated-key-{idx}"}, client_host="10.0.0.99")
        assert await endpoint(req) == {"ok": True}

    with pytest.raises(HTTPException) as exc_info:
        await endpoint(_mock_request(headers={"X-API-Key": "rotated-key-2"}, client_host="10.0.0.99"))
    assert exc_info.value.status_code == 429
    assert list(sse_security._rate_limit_buckets.keys()) == ["rate_limit:10.0.0.99"]

    # Client=None (e.g. UDS) shares fallback bucket "__unknown__" cleanly.
    req_no_client_1 = SimpleNamespace(
        headers={"X-API-Key": "k1"}, query_params={}, state=SimpleNamespace(), client=None
    )
    req_no_client_2 = SimpleNamespace(
        headers={"X-API-Key": "k2"}, query_params={}, state=SimpleNamespace(), client=None
    )
    req_no_client_3 = SimpleNamespace(
        headers={"X-API-Key": "k3"}, query_params={}, state=SimpleNamespace(), client=None
    )
    assert await endpoint(req_no_client_1) == {"ok": True}
    assert await endpoint(req_no_client_2) == {"ok": True}
    with pytest.raises(HTTPException) as uds_exc:
        await endpoint(req_no_client_3)
    assert uds_exc.value.status_code == 429
    assert "rate_limit:__unknown__" in sse_security._rate_limit_buckets


def test_rate_limit_rejects_boolean_or_infinite_limit(monkeypatch):
    for bad_limit in (True, float("inf")):
        monkeypatch.setattr(
            config,
            "get_yml_config",
            lambda limit=bad_limit: _build_sse_config(rate_enabled=True, max_requests=limit),  # type: ignore[arg-type]
        )
        assert SSESecurityManager.check_rate_limit("bad-limit-client") is False


def test_auth_normalize_valid_keys_ignores_empty_and_non_string(monkeypatch):
    from pypepper.network.http._auth import normalize_valid_keys

    assert normalize_valid_keys(["", 123, "k"]) == ["k"]
    assert normalize_valid_keys("scalar") == []
    assert normalize_valid_keys(123) == []

    monkeypatch.setattr(
        config,
        "get_yml_config",
        lambda: _build_sse_config(auth_enabled=True, valid_keys=["", 123, "k"]),  # type: ignore[list-item]
    )
    assert SSESecurityManager.validate_api_key("") is False
    assert SSESecurityManager.validate_api_key("k") is True
