"""External TLS termination, end to end.

The documented topology is client -> TLS-terminating reverse proxy
-> plain HTTP uvicorn -> app (docs/deployment.md "Transport,
sessions and TLS"). This test runs that stack for real: a CA and
server certificate generated in-test, an L4 TLS terminator in front
of a live uvicorn, and an HTTPS client that verifies against the
test CA. It proves the claims the doc makes:

- the app serves correctly behind a proxy that terminates TLS
- the SPA session cookie keeps Secure/HttpOnly/SameSite=Strict
- X-Forwarded-For from a trusted (loopback) peer reaches the login
  rate limiter, so per-client limits survive the proxy hop
- redirects stay relative: no http:// absolute URL leaks the
  internal scheme to the browser
"""
import socket
import ssl
import threading
import time
from datetime import UTC, datetime, timedelta
from types import SimpleNamespace

import httpx
import pytest
import uvicorn
from cryptography import x509
from cryptography.hazmat.primitives import hashes, serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from cryptography.x509.oid import ExtendedKeyUsageOID, NameOID

from services.app import make_app
from vexinter.core.store import InMemoryEventStore
from vexinter.demo import BillingAdapter, CrmAdapter

ADMIN = "admin-token-1234"
ANA_TOKEN = "ana-token-123456"


def _key():
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


def _name(cn: str) -> x509.Name:
    return x509.Name([x509.NameAttribute(NameOID.COMMON_NAME, cn)])


def _write_certs(tmp_path):
    """Test CA + a server cert for localhost/127.0.0.1."""
    now = datetime.now(UTC)
    ca_key = _key()
    ca_cert = (
        x509.CertificateBuilder()
        .subject_name(_name("vexinter-test-ca"))
        .issuer_name(_name("vexinter-test-ca"))
        .public_key(ca_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(x509.BasicConstraints(ca=True, path_length=None),
                       critical=True)
        .add_extension(
            x509.KeyUsage(digital_signature=False, content_commitment=False,
                          key_encipherment=False, data_encipherment=False,
                          key_agreement=False, key_cert_sign=True,
                          crl_sign=True, encipher_only=False,
                          decipher_only=False),
            critical=True)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(ca_key.public_key()),
            critical=False)
        .sign(ca_key, hashes.SHA256()))

    server_key = _key()
    server_cert = (
        x509.CertificateBuilder()
        .subject_name(_name("localhost"))
        .issuer_name(ca_cert.subject)
        .public_key(server_key.public_key())
        .serial_number(x509.random_serial_number())
        .not_valid_before(now - timedelta(days=1))
        .not_valid_after(now + timedelta(days=1))
        .add_extension(
            x509.SubjectAlternativeName([
                x509.DNSName("localhost"),
                x509.IPAddress(__import__("ipaddress").ip_address("127.0.0.1")),
            ]), critical=False)
        .add_extension(x509.BasicConstraints(ca=False, path_length=None),
                       critical=True)
        .add_extension(
            x509.KeyUsage(digital_signature=True, content_commitment=False,
                          key_encipherment=True, data_encipherment=False,
                          key_agreement=False, key_cert_sign=False,
                          crl_sign=False, encipher_only=False,
                          decipher_only=False),
            critical=True)
        .add_extension(
            x509.ExtendedKeyUsage([ExtendedKeyUsageOID.SERVER_AUTH]),
            critical=False)
        .add_extension(
            x509.AuthorityKeyIdentifier.from_issuer_public_key(
                ca_key.public_key()), critical=False)
        .add_extension(
            x509.SubjectKeyIdentifier.from_public_key(
                server_key.public_key()), critical=False)
        .sign(ca_key, hashes.SHA256()))

    ca_pem = tmp_path / "ca.pem"
    cert_pem = tmp_path / "server.pem"
    key_pem = tmp_path / "server.key"
    ca_pem.write_bytes(ca_cert.public_bytes(serialization.Encoding.PEM))
    cert_pem.write_bytes(server_cert.public_bytes(
        serialization.Encoding.PEM))
    key_pem.write_bytes(server_key.private_bytes(
        serialization.Encoding.PEM,
        serialization.PrivateFormat.TraditionalOpenSSL,
        serialization.NoEncryption()))
    return ca_pem, cert_pem, key_pem


def _pipe(src, dst):
    try:
        while True:
            data = src.recv(65536)
            if not data:
                break
            dst.sendall(data)
    except OSError:
        pass
    finally:
        try:
            dst.shutdown(socket.SHUT_WR)
        except OSError:
            pass


class _TLSTerminator:
    """L4 TLS terminator: TLS on a local port, plain TCP to target.

    Like Caddy/Nginx in TLS mode it only moves bytes; the app sees a
    plain HTTP connection from a loopback peer, which is exactly the
    trusted-proxy case client_ip() is designed for.
    """

    def __init__(self, certfile, keyfile, target_port):
        self._target = target_port
        self._ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        self._ctx.load_cert_chain(str(certfile), str(keyfile))
        self._srv = socket.socket()
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind(("127.0.0.1", 0))
        self._srv.listen(64)
        self._srv.settimeout(0.2)
        self.port = self._srv.getsockname()[1]
        self._stop = False
        self._thread = threading.Thread(target=self._accept_loop,
                                        daemon=True)

    def start(self):
        self._thread.start()

    def stop(self):
        self._stop = True
        self._thread.join(timeout=5)
        self._srv.close()

    def _accept_loop(self):
        while not self._stop:
            try:
                conn, _ = self._srv.accept()
            except TimeoutError:
                continue
            except OSError:
                return
            threading.Thread(target=self._handle, args=(conn,),
                             daemon=True).start()

    def _handle(self, conn):
        up = None
        try:
            tls = self._ctx.wrap_socket(conn, server_side=True)
            up = socket.create_connection(("127.0.0.1", self._target))
        except OSError:
            conn.close()
            if up is not None:
                up.close()
            return
        t1 = threading.Thread(target=_pipe, args=(tls, up), daemon=True)
        t2 = threading.Thread(target=_pipe, args=(up, tls), daemon=True)
        t1.start()
        t2.start()
        t1.join()
        t2.join()
        for s in (tls, up):
            try:
                s.close()
            except OSError:
                pass


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


@pytest.fixture
def tls_stack(tmp_path, monkeypatch):
    # The documented HTTPS deployment keeps VEXINTER_COOKIE_SECURE=1;
    # conftest defaults it to 0 for plain-HTTP TestClient tests.
    monkeypatch.setenv("VEXINTER_COOKIE_SECURE", "1")
    app = make_app(store=InMemoryEventStore(),
                   adapters=[CrmAdapter(), BillingAdapter()],
                   dev_mode=False, admin_token=ADMIN,
                   operators={"ana": ANA_TOKEN})
    port = _free_port()
    server = uvicorn.Server(uvicorn.Config(
        app, host="127.0.0.1", port=port, log_level="error"))
    th = threading.Thread(target=server.run, daemon=True)
    th.start()
    for _ in range(200):
        if server.started:
            break
        time.sleep(0.05)
    assert server.started

    ca_pem, cert_pem, key_pem = _write_certs(tmp_path)
    proxy = _TLSTerminator(cert_pem, key_pem, port)
    proxy.start()

    ctx = ssl.create_default_context(cafile=str(ca_pem))
    client = httpx.Client(verify=ctx, base_url=(
        f"https://localhost:{proxy.port}"), timeout=10)
    try:
        yield SimpleNamespace(client=client, proxy=proxy)
    finally:
        client.close()
        proxy.stop()
        server.should_exit = True
        th.join(timeout=10)


def test_app_serves_behind_tls_termination(tls_stack):
    r = tls_stack.client.get("/health")
    assert r.status_code == 200


def test_redirects_stay_relative_no_internal_scheme_leaks(tls_stack):
    r = tls_stack.client.get("/", follow_redirects=False)
    assert r.status_code in (307, 308)
    assert r.headers["location"].startswith("/")


def test_session_cookie_keeps_secure_flags_through_the_proxy(tls_stack):
    r = tls_stack.client.post("/v1/auth/login",
                              json={"token": ANA_TOKEN})
    assert r.status_code == 204
    cookie = r.headers["set-cookie"]
    assert "Secure" in cookie
    assert "HttpOnly" in cookie
    assert "samesite=strict" in cookie.lower()


def test_xff_reaches_the_login_limiter_per_client(tls_stack):
    """The proxy peer is loopback, so client_ip() trusts XFF: failed
    logins bucket per forwarded IP, not per proxy address."""
    client = tls_stack.client
    for _ in range(5):
        r = client.post("/v1/auth/login",
                        json={"token": "wrong-token-1234"},
                        headers={"X-Forwarded-For": "203.0.113.10"})
        assert r.status_code == 403
    # locked for that origin even with the right token
    r = client.post("/v1/auth/login", json={"token": ANA_TOKEN},
                    headers={"X-Forwarded-For": "203.0.113.10"})
    assert r.status_code == 429
    # a different forwarded IP is a different bucket
    r = client.post("/v1/auth/login",
                    json={"token": "wrong-token-1234"},
                    headers={"X-Forwarded-For": "203.0.113.11"})
    assert r.status_code == 403
