import pytest

from pypepper.network.http import server
from pypepper.network.http.interfaces import ITaskHandler


class _EmptyHandlers(ITaskHandler):
    def register_handlers(self, app):
        pass

    def use_middleware(self, app):
        pass


def test_run_with_tls_requires_cert_and_key(monkeypatch):
    class _Https:
        certFile = ""
        keyFile = ""
        caFile = ""
        mutualTLS = False

    class _Network:
        httpsServer = _Https()

    class _Cfg:
        network = _Network()

    monkeypatch.setattr(
        "pypepper.network.http.server.config.get_yml_config",
        lambda: _Cfg(),
    )

    with pytest.raises(ValueError, match="certFile/keyFile"):
        server.run_with_tls(443, _EmptyHandlers())


def test_run_with_tls_passes_ssl_args_to_uvicorn(monkeypatch):
    import ssl

    class _Https:
        certFile = "/tmp/cert.pem"
        keyFile = "/tmp/key.pem"
        caFile = "/tmp/ca.pem"
        mutualTLS = True

    class _Network:
        httpsServer = _Https()

    class _Cfg:
        network = _Network()

    monkeypatch.setattr(
        "pypepper.network.http.server.config.get_yml_config",
        lambda: _Cfg(),
    )

    captured = {}

    def fake_run(application, **kwargs):
        captured["app"] = application
        captured.update(kwargs)

    monkeypatch.setattr(server.uvicorn, "run", fake_run)

    server.run_with_tls(55650, _EmptyHandlers(), host="127.0.0.1")

    assert captured["app"] is not server.app
    assert captured["ssl_certfile"] == "/tmp/cert.pem"
    assert captured["ssl_keyfile"] == "/tmp/key.pem"
    assert captured["ssl_ca_certs"] == "/tmp/ca.pem"
    assert captured["ssl_cert_reqs"] == ssl.CERT_REQUIRED
    assert captured["port"] == 55650
    assert captured["host"] == "127.0.0.1"


def test_run_with_tls_requires_ca_when_mutual_tls(monkeypatch):
    class _Https:
        certFile = "/tmp/cert.pem"
        keyFile = "/tmp/key.pem"
        caFile = ""
        mutualTLS = True

    class _Network:
        httpsServer = _Https()

    class _Cfg:
        network = _Network()

    monkeypatch.setattr(
        "pypepper.network.http.server.config.get_yml_config",
        lambda: _Cfg(),
    )

    with pytest.raises(ValueError, match="caFile"):
        server.run_with_tls(443, _EmptyHandlers())


def test_run_requires_http_or_https_enabled(monkeypatch):
    class _Server:
        enable = False
        port = 80

    class _Network:
        ip = "127.0.0.1"
        httpServer = _Server()
        httpsServer = _Server()

    class _Cfg:
        network = _Network()

    monkeypatch.setattr(
        "pypepper.network.http.server.config.get_yml_config",
        lambda: _Cfg(),
    )

    with pytest.raises(RuntimeError, match="Neither httpServer nor httpsServer"):
        server.run()


def test_run_raises_when_http_and_https_enabled(monkeypatch):
    class _Server:
        enable = True
        port = 80

    class _Network:
        ip = "127.0.0.1"
        httpServer = _Server()
        httpsServer = _Server()

    class _Cfg:
        network = _Network()

    monkeypatch.setattr(
        "pypepper.network.http.server.config.get_yml_config",
        lambda: _Cfg(),
    )

    with pytest.raises(RuntimeError, match="Both httpServer and httpsServer"):
        server.run()


def test_run_uses_http_when_enabled(monkeypatch):
    class _Http:
        enable = True
        port = 18080

    class _Https:
        enable = False
        port = 443

    class _Network:
        ip = "127.0.0.1"
        httpServer = _Http()
        httpsServer = _Https()

    class _Cfg:
        network = _Network()

    monkeypatch.setattr(
        "pypepper.network.http.server.config.get_yml_config",
        lambda: _Cfg(),
    )
    captured: dict = {}

    def fake_run(application, **kwargs):
        captured["app"] = application
        captured.update(kwargs)

    monkeypatch.setattr(server.uvicorn, "run", fake_run)
    server.run(_EmptyHandlers())
    assert captured["port"] == 18080
    assert captured["host"] == "127.0.0.1"
    assert "ssl_certfile" not in captured
    assert captured["app"] is not server.app


def test_run_with_tls_omits_ca_when_mutual_tls_false(monkeypatch):
    class _Https:
        certFile = "/tmp/cert.pem"
        keyFile = "/tmp/key.pem"
        caFile = "/tmp/ca.pem"
        mutualTLS = False

    class _Network:
        httpsServer = _Https()

    class _Cfg:
        network = _Network()

    monkeypatch.setattr(
        "pypepper.network.http.server.config.get_yml_config",
        lambda: _Cfg(),
    )

    captured = {}

    def fake_run(application, **kwargs):
        captured.update(kwargs)

    monkeypatch.setattr(server.uvicorn, "run", fake_run)

    server.run_with_tls(55651, _EmptyHandlers(), host="127.0.0.1")

    assert "ssl_ca_certs" not in captured
    assert "ssl_cert_reqs" not in captured
    assert captured["ssl_certfile"] == "/tmp/cert.pem"
    assert captured["timeout_graceful_shutdown"] == 10
    assert "forwarded_allow_ips" not in captured


def test_run_with_tls_forwards_shutdown_timeout_and_proxy_allowlist(monkeypatch):
    class _Https:
        certFile = "/tmp/cert.pem"
        keyFile = "/tmp/key.pem"
        caFile = ""
        mutualTLS = False

    class _Network:
        gracefulShutdownTimeoutSeconds = 15
        forwardedAllowIps = "10.0.0.0/8"
        httpsServer = _Https()

    class _Cfg:
        network = _Network()

    monkeypatch.setattr(
        "pypepper.network.http.server.config.get_yml_config",
        lambda: _Cfg(),
    )

    captured = {}
    monkeypatch.setattr(server.uvicorn, "run", lambda _app, **kwargs: captured.update(kwargs))

    server.run_with_tls(55652, _EmptyHandlers(), host="127.0.0.1")
    assert captured["timeout_graceful_shutdown"] == 15
    assert captured["forwarded_allow_ips"] == "10.0.0.0/8"


def test_server_run_raises_runtime_error_when_config_unloaded(monkeypatch):
    monkeypatch.setattr("pypepper.network.http.server.config.get_yml_config", lambda: None)
    with pytest.raises(RuntimeError, match="not loaded"):
        server.run(_EmptyHandlers())
    with pytest.raises(RuntimeError, match="not loaded"):
        server.run_with_tls(55653, _EmptyHandlers(), host="127.0.0.1")


def test_run_routes_to_tls_and_enforces_tlsv12_minimum_version(monkeypatch, tmp_path):
    import datetime
    import ipaddress
    import ssl

    import uvicorn
    from cryptography import x509
    from cryptography.hazmat.primitives import hashes, serialization
    from cryptography.hazmat.primitives.asymmetric import rsa
    from cryptography.x509.oid import NameOID

    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    subject = issuer = x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, "127.0.0.1")])
    now = datetime.datetime.now(datetime.UTC)
    cert = (
        x509.CertificateBuilder()
        .subject_name(subject)
        .issuer_name(issuer)
        .public_key(key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - datetime.timedelta(minutes=1))
        .not_valid_after(now + datetime.timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([x509.IPAddress(ipaddress.IPv4Address("127.0.0.1"))]),
            critical=False,
        )
        .sign(key, hashes.SHA256())
    )
    cert_path = tmp_path / "cert.pem"
    key_path = tmp_path / "key.pem"
    cert_path.write_bytes(cert.public_bytes(serialization.Encoding.PEM))
    key_path.write_bytes(
        key.private_bytes(
            encoding=serialization.Encoding.PEM,
            format=serialization.PrivateFormat.PKCS8,
            encryption_algorithm=serialization.BestAvailableEncryption(b"keypass"),
        )
    )

    class _Http:
        enable = False
        port = 8080

    class _Https:
        enable = True
        port = 55654
        certFile = str(cert_path)
        keyFile = str(key_path)
        caFile = ""
        mutualTLS = False
        keyfilePassword = "keypass"
        ciphers = "HIGH:!aNULL"

    class _Network:
        ip = "127.0.0.1"
        httpServer = _Http()
        httpsServer = _Https()

    class _Cfg:
        network = _Network()

    monkeypatch.setattr("pypepper.network.http.server.config.get_yml_config", lambda: _Cfg())
    captured: dict = {}
    monkeypatch.setattr(server.uvicorn, "run", lambda app, **kwargs: captured.update({"app": app, **kwargs}))

    server.run(_EmptyHandlers())
    assert captured["port"] == 55654
    assert captured["ssl_version"] == ssl.PROTOCOL_TLS_SERVER
    assert captured["ssl_keyfile_password"] == "keypass"
    assert captured["ssl_ciphers"] == "HIGH:!aNULL"
    factory = captured["ssl_context_factory"]
    assert factory is server._tls12_ssl_context_factory

    # Real Uvicorn Config.load() builds an SSLContext whose minimum_version >= TLSv1.2.
    uv_cfg = uvicorn.Config(
        captured["app"],
        host="127.0.0.1",
        port=55654,
        ssl_certfile=captured["ssl_certfile"],
        ssl_keyfile=captured["ssl_keyfile"],
        ssl_keyfile_password=captured["ssl_keyfile_password"],
        ssl_version=captured["ssl_version"],
        ssl_ciphers=captured["ssl_ciphers"],
        ssl_context_factory=factory,
    )
    uv_cfg.load()
    assert uv_cfg.ssl is not None
    assert uv_cfg.ssl.minimum_version >= ssl.TLSVersion.TLSv1_2

    # Explicitly verify factory raises low minimum_version contexts up to TLSv1_2.
    low_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
    low_ctx.minimum_version = ssl.TLSVersion.MINIMUM_SUPPORTED
    clamped = factory(uv_cfg, lambda: low_ctx)
    assert clamped.minimum_version == ssl.TLSVersion.TLSv1_2
