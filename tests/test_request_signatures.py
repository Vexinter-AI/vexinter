"""Algorithm-tagged request signatures (X-Vex-Signatures).

The data plane historically authenticated with a single Ed25519
signature in X-Vex-Signature. Hybrid credentials now also send a JSON
map {alg: signature} covering EVERY signing algorithm the credential
advertises; the server verifies all of them. The legacy header remains
for backward compatibility, and paid tiers can require the PQC map
(pqc_only).
"""
import asyncio
import hashlib
import json

import httpx
import pytest
from cryptography.exceptions import InvalidSignature
from httpx import BaseTransport, ByteStream, Request, Response

from examples.demo_identity import COND
from services.app import make_app
from vexinter import Vexinter
from vexinter.core.crypto import canonical_json
from vexinter.core.store import InMemoryEventStore
from vexinter.core.tiers import (
    TIER_DEFINITIONS,
    Tier,
    TierLimits,
    TierManager,
    register_tier_limits,
    set_tier_manager,
)
from vexinter.demo import BillingSystem, CrmSystem
from vexinter.identity import AgentKeyMaterial
from vexinter.identity.pqc import (
    has_pqc_signing,
    verify_signature_map,
)
from vexinter.remote import RemoteError


class SyncASGITransport(BaseTransport):
    def __init__(self, app):
        self._transport = httpx.ASGITransport(app=app)

    def handle_request(self, request: Request) -> Response:
        async def send():
            res = await self._transport.handle_async_request(request)
            body = await res.aread()
            return res.status_code, res.headers.raw, body

        status_code, headers, body = asyncio.run(send())
        return Response(status_code=status_code, headers=headers,
                        stream=ByteStream(body), request=request)


def _transport(app):
    return SyncASGITransport(app=app)


def _register_paid_pqc_tier():
    register_tier_limits(TierLimits(
        name=Tier.BUSINESS, monthly_task_limit=None, hard_block=True,
        overage_per_1k_usd=0.0, monthly_price_usd=0.0,
        max_agents=-1, max_mcp_connectors=-1,
        persistent_keyring=True, pqc_only=True))


def _paid_license():
    class _License:
        def get_plan(self):
            return "business"

        def get_payload(self):
            return None

    return _License()


@pytest.fixture
def pqc_only_tier(monkeypatch):
    """Registers a BUSINESS tier with the pqc_only capability, sets
    VEXINTER_PQC_ONLY=1 and restores the global registry afterwards so
    the flag cannot leak into other tests."""
    saved = TIER_DEFINITIONS.get(Tier.BUSINESS)
    _register_paid_pqc_tier()
    monkeypatch.setenv("VEXINTER_PQC_ONLY", "1")
    yield
    if saved is None:
        TIER_DEFINITIONS.pop(Tier.BUSINESS, None)
    else:
        TIER_DEFINITIONS[Tier.BUSINESS] = saved


def _app(pqc_only=False, **kw):
    store = InMemoryEventStore()
    set_tier_manager(TierManager(store=store))
    return make_app(store=store,
                    adapters=[CrmSystem(), BillingSystem()],
                    dev_mode=False, admin_token="tok",
                    license_client=_paid_license() if pqc_only else None,
                    **kw)


def _enrolled(app, pqc=True):
    adm = Vexinter(endpoint="http://localhost", admin_token="tok",
                   transport=_transport(app))
    adm.remote.enroll_agent("a", allowed_tools={
        "crm.create_customer", "billing.create_invoice"})
    keys = AgentKeyMaterial(pqc=pqc)
    inst = adm.remote.spawn_instance("a")
    rc = adm.remote.issue_credential(inst["instance_id"], keys)
    return adm, keys, rc


def _signed_headers(keys, rc, method, path, body: bytes):
    import time
    ts = time.time()
    seq = int(ts * 1000)
    material = (f"{method}|{path}|"
                f"{hashlib.sha256(body).hexdigest()}|{ts}|{seq}")
    sigs = keys.sign_all(material.encode())
    return {
        "Content-Type": "application/json",
        "X-Vex-Credential": rc.credential_id,
        "X-Vex-Timestamp": str(ts),
        "X-Vex-Sequence": str(seq),
        "X-Vex-Signature": sigs["ed25519"],
        "X-Vex-Signatures": json.dumps(sigs, separators=(",", ":")),
    }


def _task_body():
    return canonical_json({
        "agent": "a", "objective": "o", "condition": COND,
        "input": {"email": "ana@example.com"}}).encode()


# ---------- unit: signature map ----------

def test_verify_signature_map_accepts_full_hybrid_set():
    keys = AgentKeyMaterial()
    sigs = keys.sign_all(b"material")
    verify_signature_map(keys.signing_pub_b64, sigs, b"material")


def test_verify_signature_map_rejects_missing_and_tampered():
    keys = AgentKeyMaterial()
    sigs = keys.sign_all(b"material")
    with pytest.raises((InvalidSignature, ValueError)):
        verify_signature_map(keys.signing_pub_b64,
                             {"ed25519": sigs["ed25519"]}, b"material")
    bad = dict(sigs)
    bad["mldsa65"] = sigs["ed25519"]          # valid b64, wrong algorithm
    with pytest.raises((InvalidSignature, ValueError)):
        verify_signature_map(keys.signing_pub_b64, bad, b"material")


def test_has_pqc_signing():
    assert has_pqc_signing(AgentKeyMaterial().signing_pub_b64)
    assert not has_pqc_signing(AgentKeyMaterial(pqc=False).signing_pub_b64)


# ---------- integration: hybrid request auth ----------

def test_hybrid_credential_verifies_all_advertised_algs():
    app = _app()
    _adm, keys, rc = _enrolled(app)
    raw = httpx.Client(transport=_transport(app),
                       base_url="http://localhost")
    body = _task_body()

    # Full map: both signatures verify.
    r = raw.post("/v1/tasks", content=body,
                 headers=_signed_headers(keys, rc, "POST", "/v1/tasks", body))
    assert r.status_code == 200, r.text

    # Map missing the PQC signature: rejected even though Ed25519 is fine.
    ts_headers = _signed_headers(keys, rc, "POST", "/v1/tasks", body)
    import time as _t
    ts = _t.time()
    seq = int(ts * 1000)
    material = (f"POST|/v1/tasks|{hashlib.sha256(body).hexdigest()}"
                f"|{ts}|{seq}")
    partial = {"ed25519": keys.sign_all(material.encode())["ed25519"]}
    h = dict(ts_headers)
    h.update({
        "X-Vex-Timestamp": str(ts),
        "X-Vex-Sequence": str(seq),
        "X-Vex-Signature": partial["ed25519"],
        "X-Vex-Signatures": json.dumps(partial),
    })
    r2 = raw.post("/v1/tasks", content=body, headers=h)
    assert r2.status_code == 401


def test_legacy_ed25519_header_still_accepted():
    """Clients that predate X-Vex-Signatures keep working on Community."""
    app = _app()
    _adm, keys, rc = _enrolled(app)
    raw = httpx.Client(transport=_transport(app),
                       base_url="http://localhost")
    body = _task_body()
    import time as _t
    ts = _t.time()
    seq = int(ts * 1000)
    material = (f"POST|/v1/tasks|{hashlib.sha256(body).hexdigest()}"
                f"|{ts}|{seq}")
    headers = {
        "Content-Type": "application/json",
        "X-Vex-Credential": rc.credential_id,
        "X-Vex-Timestamp": str(ts),
        "X-Vex-Sequence": str(seq),
        "X-Vex-Signature": keys.sign(material.encode()),
    }
    r = raw.post("/v1/tasks", content=body, headers=headers)
    assert r.status_code == 200, r.text


# ---------- pqc_only (paid tier) ----------

def test_pqc_only_rejects_classical_credential_enrollment(pqc_only_tier):
    app = _app(pqc_only=True)
    adm = Vexinter(endpoint="http://localhost", admin_token="tok",
                   transport=_transport(app))
    adm.remote.enroll_agent("a", allowed_tools={
        "crm.create_customer", "billing.create_invoice"})
    inst = adm.remote.spawn_instance("a")
    classical = AgentKeyMaterial(pqc=False)
    with pytest.raises(RemoteError):
        adm.remote.issue_credential(inst["instance_id"], classical)


def test_pqc_only_requires_signature_map_and_pqc_credential(pqc_only_tier):
    app = _app(pqc_only=True)
    _adm, keys, rc = _enrolled(app)
    raw = httpx.Client(transport=_transport(app),
                       base_url="http://localhost")
    body = _task_body()
    import time as _t

    # Legacy Ed25519-only header: rejected under pqc_only.
    ts = _t.time()
    seq = int(ts * 1000)
    material = (f"POST|/v1/tasks|{hashlib.sha256(body).hexdigest()}"
                f"|{ts}|{seq}")
    headers = {
        "Content-Type": "application/json",
        "X-Vex-Credential": rc.credential_id,
        "X-Vex-Timestamp": str(ts),
        "X-Vex-Sequence": str(seq),
        "X-Vex-Signature": keys.sign(material.encode()),
    }
    r = raw.post("/v1/tasks", content=body, headers=headers)
    assert r.status_code == 401

    # Full hybrid map: accepted.
    r2 = raw.post("/v1/tasks", content=body,
                  headers=_signed_headers(keys, rc, "POST",
                                          "/v1/tasks", body))
    assert r2.status_code == 200, r2.text


def test_pqc_only_env_fails_closed_on_community_plan(monkeypatch):
    """VEXINTER_PQC_ONLY=1 without a paid plan refuses to start."""
    monkeypatch.setenv("VEXINTER_PQC_ONLY", "1")
    store = InMemoryEventStore()
    set_tier_manager(TierManager(store=store))
    with pytest.raises(RuntimeError, match="post-quantum-only"):
        make_app(store=store, adapters=[CrmSystem(), BillingSystem()],
                 dev_mode=False, admin_token="tok", license_client=None)
