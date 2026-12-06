"""Fail-closed compliance configuration and the posture endpoint.

Compliance features must never silently degrade: a misconfigured
deployment either refuses to start, disables the affected endpoints,
or reports the degraded state on /v1/compliance/posture.
"""
import pytest
from fastapi.testclient import TestClient

from services.app import make_app
from vexinter.core.store import InMemoryEventStore


def _app(**kw):
    kw.setdefault("store", InMemoryEventStore())
    kw.setdefault("adapters", [])
    kw.setdefault("dev_mode", False)
    kw.setdefault("admin_token", "tok")
    return make_app(**kw)


def _client(app) -> TestClient:
    return TestClient(app)


def _admin() -> dict:
    return {"x-vex-admin": "tok"}


def _paid_license():
    """Same stub as test_distributed: registers paid tiers so the
    test does not depend on the private vexinter-pro package."""
    from vexinter.core.tiers import (
        TIER_DEFINITIONS,
        Tier,
        TierLimits,
        register_tier_limits,
    )
    for tier in (Tier.PROFESSIONAL, Tier.BUSINESS):
        if tier not in TIER_DEFINITIONS:
            register_tier_limits(TierLimits(
                name=tier, monthly_task_limit=None, hard_block=True,
                overage_per_1k_usd=0.0, monthly_price_usd=0.0,
                max_agents=-1, max_mcp_connectors=-1,
                persistent_keyring=True))

    class _License:
        def get_plan(self):
            return "business"

    return _License()


def test_keyring_dir_fails_closed_without_paid_plan(
        monkeypatch, tmp_path):
    """VEXINTER_KEYRING_DIR asks for persistence: silently falling back
    to volatile keys would crypto-shred the store on restart."""
    monkeypatch.setenv("VEXINTER_KEYRING_DIR", str(tmp_path))
    monkeypatch.delenv("VEXINTER_ALLOW_VOLATILE_KEYS", raising=False)
    with pytest.raises(RuntimeError, match="persistent keyring"):
        _app()


def test_keyring_dir_volatile_opt_in(monkeypatch, tmp_path):
    """The unsafe downgrade is still possible, but only explicitly."""
    monkeypatch.setenv("VEXINTER_KEYRING_DIR", str(tmp_path))
    monkeypatch.setenv("VEXINTER_ALLOW_VOLATILE_KEYS", "1")
    app = _app()
    posture = _client(app).get(
        "/v1/compliance/posture", headers=_admin()).json()
    assert posture["keyring"] == "volatile"


def test_posture_reports_memory_store():
    posture = _client(_app()).get(
        "/v1/compliance/posture", headers=_admin()).json()
    assert posture["store_backend"] == "memory"
    assert posture["keyring"] == "none"
    assert posture["budget_guardrails"] == "per-process"
    assert posture["anti_replay"] == "per-process"
    assert posture["plan"] == "community"


def test_posture_requires_admin():
    resp = _client(_app()).get("/v1/compliance/posture")
    assert resp.status_code in (401, 403)


def test_gdpr_disabled_without_index_path(monkeypatch):
    """With vexinter-pro installed but no shared index path, GDPR
    endpoints refuse to serve non-durable compliance state."""
    pytest.importorskip("vexinter_pro.gdpr_erasure")
    monkeypatch.delenv("VEXINTER_GDPR_INDEX_PATH", raising=False)
    monkeypatch.delenv("VEXINTER_ALLOW_VOLATILE_GDPR_INDEX",
                       raising=False)
    client = _client(_app(license_client=_paid_license()))
    resp = client.get("/v1/gdpr/persons/person-1", headers=_admin())
    assert resp.status_code == 403
    assert "GDPR_INDEX_PATH" in resp.json()["detail"]
    posture = client.get(
        "/v1/compliance/posture", headers=_admin()).json()
    assert posture["gdpr_erasure"] == "disabled:missing-index-path"


def test_gdpr_durable_index_with_path(monkeypatch, tmp_path):
    """An explicit index path always wins: the posture reports durable
    regardless of the volatile-index flag."""
    pytest.importorskip("vexinter_pro.gdpr_erasure")
    monkeypatch.setenv("VEXINTER_ALLOW_VOLATILE_GDPR_INDEX", "1")
    monkeypatch.setenv("VEXINTER_GDPR_INDEX_PATH", str(tmp_path))
    client = _client(_app(license_client=_paid_license()))
    posture = client.get(
        "/v1/compliance/posture", headers=_admin()).json()
    assert posture["gdpr_erasure"] == "durable"


def test_gdpr_volatile_index_flag_without_path(monkeypatch):
    pytest.importorskip("vexinter_pro.gdpr_erasure")
    monkeypatch.delenv("VEXINTER_GDPR_INDEX_PATH", raising=False)
    monkeypatch.setenv("VEXINTER_ALLOW_VOLATILE_GDPR_INDEX", "1")
    client = _client(_app(license_client=_paid_license()))
    posture = client.get(
        "/v1/compliance/posture", headers=_admin()).json()
    assert posture["gdpr_erasure"] == "volatile-index"
    resp = client.get("/v1/gdpr/persons/person-1", headers=_admin())
    assert resp.status_code == 404  # enabled; unknown person
