"""Tests for `vexinter doctor` environment checks."""

from __future__ import annotations

import pytest

from vexinter import doctor


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    for name in (
        "VEXINTER_PG_DSN", "VEXINTER_KEYRING_DIR", "VEXINTER_GDPR_INDEX_PATH",
        "VEXINTER_DEV_MODE", "VEXINTER_ALLOW_VOLATILE_KEYS",
        "VEXINTER_RATE_LIMIT_RPS", "VEXINTER_RATE_LIMIT_BURST",
        "VEXINTER_COOKIE_SAMESITE", "VEXINTER_UI_DIST",
        "VEXINTER_LICENSE_BASE_URL", "VEXINTER_LICENSE_ID",
        "VEXINTER_LICENSE_TOKEN", "VEXINTER_LICENSE_CACHE",
    ):
        monkeypatch.delenv(name, raising=False)


def _by_name(checks):
    return {c.name: c for c in checks}


def test_minimal_env_passes():
    checks = doctor.run_checks(offline=True)
    assert not any(c.status == doctor.FAIL for c in checks)


def test_bad_pg_dsn_fails(monkeypatch):
    monkeypatch.setenv("VEXINTER_PG_DSN", "not-a-dsn")
    checks = _by_name(doctor.run_checks(offline=True))
    assert checks["VEXINTER_PG_DSN"].status == doctor.FAIL


def test_bad_rate_limit_fails(monkeypatch):
    monkeypatch.setenv("VEXINTER_RATE_LIMIT_RPS", "abc")
    checks = _by_name(doctor.run_checks(offline=True))
    assert checks["VEXINTER_RATE_LIMIT_RPS"].status == doctor.FAIL


def test_bad_samesite_fails(monkeypatch):
    monkeypatch.setenv("VEXINTER_COOKIE_SAMESITE", "invalid")
    checks = _by_name(doctor.run_checks(offline=True))
    assert checks["VEXINTER_COOKIE_SAMESITE"].status == doctor.FAIL


def test_keyring_community_plan_fails_closed(monkeypatch, tmp_path):
    monkeypatch.setenv("VEXINTER_KEYRING_DIR", str(tmp_path))
    monkeypatch.setenv("VEXINTER_DEV_MODE", "")
    checks = _by_name(doctor.run_checks(offline=True))
    # community plan (no license) has no persistent keyring
    assert checks["keyring"].status == doctor.FAIL


def test_keyring_volatile_opt_in_warns(monkeypatch, tmp_path):
    monkeypatch.setenv("VEXINTER_KEYRING_DIR", str(tmp_path))
    monkeypatch.setenv("VEXINTER_ALLOW_VOLATILE_KEYS", "1")
    checks = _by_name(doctor.run_checks(offline=True))
    assert checks["keyring"].status == doctor.WARN


def test_keyring_unwritable_fails(monkeypatch, tmp_path):
    monkeypatch.setenv("VEXINTER_KEYRING_DIR", "/proc/definitely-not-writable")
    # force a paid plan so the persistent-keyring branch is evaluated
    monkeypatch.setattr(doctor, "_plan_limits", lambda plan: type(
        "L", (), {"persistent_keyring": True})())
    checks = _by_name(doctor.run_checks(offline=True))
    assert checks["keyring"].status == doctor.FAIL


def test_main_exit_code(monkeypatch):
    monkeypatch.setenv("VEXINTER_PG_DSN", "bad")
    assert doctor.main(["--offline"]) == 1
    monkeypatch.delenv("VEXINTER_PG_DSN")
    assert doctor.main(["--offline", "-q"]) == 0
