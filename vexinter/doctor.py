"""`vexinter doctor`: local pre-deploy validation.

Runs read-only checks against the environment the service would see:
env var sanity, keyring/license plan coherence, Postgres reachability,
clock skew and license validity. No state is mutated; the only writes
are optional probe files inside configured directories.
"""

from __future__ import annotations

import os
import sys
import tempfile
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

OK, WARN, FAIL, SKIP = "OK", "WARN", "FAIL", "SKIP"


@dataclass
class Check:
    status: str
    name: str
    detail: str = ""


def _env(name: str) -> str | None:
    v = os.environ.get(name)
    return v if v not in (None, "") else None


def _pro_client():
    try:
        import vexinter_pro
    except ImportError:
        return None, None
    try:
        return vexinter_pro, vexinter_pro.client_from_env()
    except Exception:  # noqa: BLE001 - optional plugin, never break doctor
        return vexinter_pro, None


def _instance_plan(license_client, dev_mode: bool) -> str:
    if license_client is not None:
        try:
            return license_client.get_plan() or "community"
        except Exception:  # noqa: BLE001
            return "community"
    if dev_mode:
        return _env("VEXINTER_DEFAULT_PLAN") or "community"
    return "community"


def _plan_limits(plan: str):
    from vexinter.core.tiers import TierManager

    mgr = TierManager()
    return mgr.get_limits(mgr.get_tier_from_plan(plan))


def _writable(path: str) -> bool:
    try:
        p = Path(path)
        p.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=p, delete=True):
            pass
        return True
    except OSError:
        return False


def _looks_like_backup(path: str) -> bool:
    parts = {p.lower() for p in Path(path).parts}
    return bool(parts & {"backup", "backups", "dump", "dumps", "snapshots"})


def run_checks(*, offline: bool = False) -> list[Check]:
    checks: list[Check] = []
    dev_mode = _env("VEXINTER_DEV_MODE") == "1"

    # --- runtime -----------------------------------------------------
    v = sys.version_info
    checks.append(Check(
        OK if v >= (3, 11) else FAIL, "python",
        f"{v.major}.{v.minor}.{v.micro} (requires >= 3.11)"))

    try:
        import vexinter

        checks.append(Check(OK, "vexinter", f"version {getattr(vexinter, '__version__', 'unknown')}"))
    except ImportError:
        checks.append(Check(FAIL, "vexinter", "package not importable"))
        return checks

    pro, license_client = _pro_client()
    plan = _instance_plan(license_client, dev_mode)
    checks.append(Check(
        OK, "plan",
        f"{plan}" + (" (vexinter-pro installed)" if pro else " (community, vexinter-pro not installed)")))

    # --- env var sanity ----------------------------------------------
    dsn = _env("VEXINTER_PG_DSN")
    if dsn is not None and not dsn.startswith(("postgres://", "postgresql://")):
        checks.append(Check(FAIL, "VEXINTER_PG_DSN", "must start with postgresql://"))
    else:
        checks.append(Check(OK if dsn else SKIP, "VEXINTER_PG_DSN",
                            "set" if dsn else "unset (in-memory store)"))

    for name in ("VEXINTER_RATE_LIMIT_RPS", "VEXINTER_RATE_LIMIT_BURST"):
        raw = _env(name)
        if raw is None:
            continue
        try:
            int(raw)
            checks.append(Check(OK, name, raw))
        except ValueError:
            checks.append(Check(FAIL, name, f"not an integer: {raw!r}"))

    samesite = _env("VEXINTER_COOKIE_SAMESITE")
    if samesite is not None and samesite.lower() not in ("strict", "lax", "none"):
        checks.append(Check(FAIL, "VEXINTER_COOKIE_SAMESITE",
                            f"must be strict|lax|none, got {samesite!r}"))

    for name in ("VEXINTER_KEYRING_DIR", "VEXINTER_GDPR_INDEX_PATH",
                 "VEXINTER_LICENSE_CACHE"):
        raw = _env(name)
        if raw is not None and not Path(raw).is_absolute():
            checks.append(Check(WARN, name, f"relative path {raw!r} resolves against the working directory"))

    lic_vars = {n: _env(n) for n in (
        "VEXINTER_LICENSE_BASE_URL", "VEXINTER_LICENSE_ID", "VEXINTER_LICENSE_TOKEN")}
    if any(lic_vars.values()) and not all(lic_vars.values()):
        missing = [n for n, v in lic_vars.items() if not v]
        checks.append(Check(WARN, "license env", f"incomplete: missing {', '.join(missing)}"))

    # --- keyring vs plan (mirrors services/app.py fail-closed logic) --
    keyring_dir = _env("VEXINTER_KEYRING_DIR")
    if keyring_dir is None:
        checks.append(Check(SKIP, "keyring", "VEXINTER_KEYRING_DIR unset"))
    else:
        try:
            limits = _plan_limits(plan)
        except Exception as e:  # noqa: BLE001
            checks.append(Check(FAIL, "keyring", f"cannot resolve plan limits: {e}"))
            limits = None
        if limits is not None:
            if limits.persistent_keyring:
                if pro is None:
                    checks.append(Check(FAIL, "keyring",
                                        f"{plan} plan requires a persistent keyring but vexinter-pro is not installed"))
                elif not _writable(keyring_dir):
                    checks.append(Check(FAIL, "keyring", f"{keyring_dir} is not writable"))
                elif _looks_like_backup(keyring_dir):
                    checks.append(Check(WARN, "keyring",
                                        f"{keyring_dir} looks like a backup path; keys must stay outside backups"))
                else:
                    checks.append(Check(OK, "keyring", f"persistent keyring dir {keyring_dir} writable"))
            elif _env("VEXINTER_ALLOW_VOLATILE_KEYS") == "1":
                checks.append(Check(WARN, "keyring",
                                    f"{plan} plan has no persistent keyring; volatile in-memory keys accepted explicitly (lost on restart)"))
            else:
                checks.append(Check(FAIL, "keyring",
                                    f"{plan} plan does not include a persistent keyring; the service refuses to start with this configuration"))

    # --- GDPR index ----------------------------------------------------
    gdpr_path = _env("VEXINTER_GDPR_INDEX_PATH")
    if pro is None:
        checks.append(Check(SKIP, "gdpr index", "vexinter-pro not installed"))
    elif gdpr_path is None:
        checks.append(Check(WARN, "gdpr index",
                            "VEXINTER_GDPR_INDEX_PATH unset: /v1/gdpr/* endpoints are disabled"))
    elif not _writable(gdpr_path):
        checks.append(Check(FAIL, "gdpr index", f"{gdpr_path} is not writable"))
    else:
        checks.append(Check(OK, "gdpr index", f"{gdpr_path} writable"))

    # --- Postgres -------------------------------------------------------
    if dsn is None:
        checks.append(Check(SKIP, "postgres", "no VEXINTER_PG_DSN (in-memory store)"))
    else:
        try:
            import psycopg
        except ImportError:
            checks.append(Check(SKIP, "postgres", "psycopg not installed (pip install 'vexinter[server]')"))
        else:
            try:
                with psycopg.connect(dsn, connect_timeout=5) as conn:
                    conn.execute("SELECT 1")
                checks.append(Check(OK, "postgres", "reachable"))
            except Exception as e:  # noqa: BLE001
                checks.append(Check(FAIL, "postgres", f"unreachable: {e}"))

    # --- web console ----------------------------------------------------
    ui_dist = Path(os.environ.get("VEXINTER_UI_DIST", "")) if _env("VEXINTER_UI_DIST") else (
        Path(vexinter.__file__).resolve().parent / "app" / "dist")
    if ui_dist.is_dir() and (ui_dist / "index.html").exists():
        checks.append(Check(OK, "web console", str(ui_dist)))
    else:
        checks.append(Check(WARN, "web console",
                            "vexinter/app/dist not found; build vexinter/app or set VEXINTER_UI_DIST"))

    # --- network checks (skipped with --offline) -------------------------
    if offline:
        checks.append(Check(SKIP, "clock skew", "--offline"))
        checks.append(Check(SKIP, "license", "--offline"))
    else:
        try:
            req = urllib.request.Request(
                "https://vexinter.com/",
                headers={"User-Agent": "vexinter-doctor/0.7 (+https://vexinter.com)"})
            with urllib.request.urlopen(req, timeout=5) as resp:
                resp.read(256)
                date_hdr = resp.headers.get("Date")
            if date_hdr:
                from email.utils import parsedate_to_datetime

                skew = abs(time.time() - parsedate_to_datetime(date_hdr).timestamp())
                checks.append(Check(
                    OK if skew < 60 else WARN, "clock skew",
                    f"{skew:.0f}s vs server clock" + (" (license signature checks need < 60s)" if skew >= 60 else "")))
        except Exception as e:  # noqa: BLE001
            checks.append(Check(SKIP, "clock skew", f"could not reach reference host: {e}"))

        if license_client is None:
            checks.append(Check(SKIP, "license", "no VEXINTER_LICENSE_* configured"))
        else:
            try:
                plan_now = license_client.get_plan()
                payload = license_client.get_payload() or {}
                status = payload.get("status", "unknown")
                checks.append(Check(
                    OK if plan_now and plan_now != "community" else WARN,
                    "license",
                    f"plan={plan_now or 'unreachable'} status={status}"))
            except Exception as e:  # noqa: BLE001
                checks.append(Check(WARN, "license", f"could not verify: {e}"))

    return checks


def main(argv: list[str] | None = None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    offline = "--offline" in args
    quiet = "-q" in args or "--quiet" in args

    checks = run_checks(offline=offline)
    shown = checks if not quiet else [c for c in checks if c.status in (WARN, FAIL)]
    for c in shown:
        print(f"[{c.status:<4}] {c.name:<16} {c.detail}")
    counts = {s: sum(1 for c in checks if c.status == s) for s in (OK, WARN, FAIL, SKIP)}
    print(f"\n{counts[OK]} ok, {counts[WARN]} warnings, {counts[FAIL]} failures, {counts[SKIP]} skipped")
    return 1 if counts[FAIL] else 0
