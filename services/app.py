"""Vexinter service: (self-hosted) and (managed).

DATA plane, signed by agent credential (applied to
transport): tasks, invocations, verification, messages.

CONTROL plane, admin token or dev mode (the
future console): identity, queues, revisions, checkpoints, metrics.

Environment configuration:
  VEXINTER_PG_DSN         PostgreSQL DSN (if absent, in-memory store)
  VEXINTER_AUTO_MIGRATE   "1" (default) applies the schema on startup
  VEXINTER_ADAPTERS       "pkg.module:Class,other:factory"
  VEXINTER_ADMIN_TOKEN    control plane token (without it: dev mode)
  VEXINTER_DEV_MODE       "1" disables authentication (DEV ONLY)
"""

from __future__ import annotations

import asyncio
import hashlib
import hmac
import importlib
import json
import logging
import os
import re
import threading
import time
from contextlib import asynccontextmanager, nullcontext
from datetime import UTC, datetime
from pathlib import Path
from typing import Any, Literal, cast

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from pydantic import BaseModel, Field

from vexinter.core.conditions import (
    ConditionError,
    EvalContext,
    snapshot_key,
    substitute_refs,
    validate_condition,
)
from vexinter.core.crypto import canonical_json, sha256_hex
from vexinter.core.events import (
    EventDraft,
    EventType,
    new_id,
)
from vexinter.core.graph import execution_graph
from vexinter.core.metrics import approval_fatigue, compute_metrics
from vexinter.core.multiagent import SubTaskLimitError
from vexinter.core.observability import (
    HealthStatus,
    get_correlation_id,
    log_audit_event,
    set_correlation_id,
)
from vexinter.core.policy import PolicyDecision, PolicyRule
from vexinter.core.reconstruct import ServerRuntime
from vexinter.core.recovery import StateError
from vexinter.core.statemachine import (
    ExecutionState,
    StateTransitionError,
    state_from_verdict,
)
from vexinter.core.store import EventQuery, InMemoryEventStore
from vexinter.core.taskrun import TaskRun
from vexinter.core.templates import ConditionTemplateError
from vexinter.core.tools import (
    AmbiguousInvocationError,
    AuthorizationError,
    CallContext,
    ExecutionLimitError,
    IndeterminateOutcome,
    SourceUnavailable,
    UnknownToolError,
)
from vexinter.core.verifier import VerdictResult
from vexinter.identity import OperatorRole, Rejection, b64d
from vexinter.models.budget import BudgetExceededError

MAX_SKEW_S = 300.0


class TaskBody(BaseModel):
    agent: str | None = None
    objective: str
    # Exactly one of `condition` (free-form DSL) or `condition_template`
    # (an operator-registered template id) must be provided. Agents
    # enrolled with condition_templates_only must use the latter.
    condition: dict | None = None
    condition_template: str | None = None
    input: dict = Field(default_factory=dict)
    snapshot: list[dict] = Field(default_factory=list)
    # Queries expected NOT to change during the task: each entry is
    # {"system", "query", "ignore"?} and is snapshotted at creation;
    # the verifier re-reads them after execution and a diff fails the
    # verdict as an undeclared side effect. Complements `snapshot`,
    # which only feeds snapshot_changed conditions written explicitly.
    untouched: list[dict] = Field(default_factory=list)
    # Idempotent creation: a client retrying after a network cut reuses
    # the same key and gets the SAME task back, no double quota.
    idempotency_key: str | None = Field(default=None, max_length=200)
    # Delegation: when this task executes a delegated sub-task, its id.
    # The sub-task's inherited condition policy is enforced on top of
    # the caller's own (monotone: a delegated task can tighten, never
    # loosen, what its ancestors required) and the delegation chain is
    # recorded in TASK_CREATED.
    subtask_id: str | None = Field(default=None, max_length=200)
    # FinOps: per-task budget and execution limits. max_steps/deadline_s
    # override the conservative service defaults (VEXINTER_MAX_STEPS,
    # VEXINTER_TASK_DEADLINE_S) explicitly per task.
    max_tokens: int | None = None
    max_usd: float | None = None
    model_pricing: dict[str, dict[str, float]] = Field(default_factory=dict)
    max_steps: int | None = None
    deadline_s: float | None = None
    loop_threshold: int | None = None
    cycle_threshold: int | None = None
    no_progress_window: int | None = None


class InvokeBody(BaseModel):
    tool: str
    args: dict = Field(default_factory=dict)
    agent: str | None = None
    depends_on: list[str] = Field(default_factory=list)
    idempotency_key: str | None = Field(default=None, max_length=200)


class RecoverBody(BaseModel):
    failed_tool: str | None = None
    invoked_event: str | None = None


class HITLDecideBody(BaseModel):
    """Human decision for an HITL case."""

    case_id: str
    action: str  # "retry" | "compensate" | "reverify" | "close"
    operator: str | None = None


class CompleteBody(BaseModel):
    exception: bool = False
    last_status: str | None = None


class PlanBody(BaseModel):
    plan: dict


class BoundBody(BaseModel):
    staleness_bound_s: float | None = None


class EventBody(BaseModel):
    type: str
    payload: dict | None = None
    task_id: str | None = None
    execution_id: str | None = None
    agent_id: str | None = None
    operation_id: str | None = None
    caused_by: str | None = None
    depends_on: list[str] = Field(default_factory=list)


class EnvelopeBody(BaseModel):
    envelope: dict


class AckBody(BaseModel):
    message_id: str
    body_hash: str


class EnrollBody(BaseModel):
    agent_id: str
    display_name: str = ""
    allowed_tools: list[str] | None = None
    allowed_recipients: list[str] | None = None
    # When True the agent must verify tasks against a registered
    # condition_template instead of authoring free-form conditions.
    condition_templates_only: bool = False
    # Optional whitelist of template ids the agent may use; setting it
    # also forces template-only task creation.
    allowed_condition_templates: list[str] | None = None
    # When True the agent may only reference templates whose status is
    # "approved"; draft templates are rejected for it.
    require_approved_templates: bool = False
    # Delegation governance: False forbids the agent from creating
    # sub-tasks; delegate_allowlist (when set) restricts which agent_ids
    # it may delegate to.
    can_delegate: bool = True
    delegate_allowlist: list[str] | None = None


class InstanceBody(BaseModel):
    agent_id: str


class CredIssueBody(BaseModel):
    instance_id: str
    signing_pub: str
    encryption_pub: str


class RotateBody(BaseModel):
    signing_pub: str
    encryption_pub: str


class RevokeBody(BaseModel):
    reason: str = ""


class DecideBody(BaseModel):
    action: str
    operator: str = "operator"


class EraseBody(BaseModel):
    execution_ids: list[str] = Field(min_length=1, max_length=500)
    reason: str = ""


class GdprErasureBody(BaseModel):
    person_id: str = Field(min_length=1, max_length=200)
    requested_by: str = Field(min_length=1, max_length=200)
    reason: str = Field(min_length=1, max_length=2000)


class GdprVerifyBody(BaseModel):
    verification_token: str = Field(min_length=1, max_length=200)


class TenantBody(BaseModel):
    name: str = Field(min_length=1, max_length=200)
    tier: str = "free"
    owner_user_id: str | None = None


class TenantMemberBody(BaseModel):
    user_id: str = Field(min_length=1, max_length=200)
    roles: list[str] = Field(default_factory=lambda: ["viewer"])


class TenantAgentBody(BaseModel):
    agent_id: str = Field(min_length=1, max_length=200)


class TenantConditionPolicyBody(BaseModel):
    # Tenant-level condition audit policy; each field is optional and
    # only tightens what agents already require (monotone).
    condition_templates_only: bool | None = None
    require_approved_templates: bool | None = None
    allowed_condition_templates: list[str] | None = None


class CollaboratorBody(BaseModel):
    agent: str


class MCPInvokeBody(BaseModel):
    system: str
    tool: str
    args: dict = Field(default_factory=dict)


class PolicyRuleBody(BaseModel):
    id: str
    name: str
    description: str
    effect: str  # "allow", "deny", "require_approval"
    conditions: dict = Field(default_factory=dict)
    priority: int = 0


class RedTeamRunBody(BaseModel):
    scenario: str
    system: str
    tool: str
    args: dict = Field(default_factory=dict)


class AuthLoginBody(BaseModel):
    token: str
    args: dict = Field(default_factory=dict)


class RedTeamSuiteBody(BaseModel):
    system: str
    tool: str
    args: dict = Field(default_factory=dict)
    critical_only: bool = False


class MemoryLessonsBody(BaseModel):
    tags: dict | None = None
    min_confidence: float | None = None


class MemorySearchBody(BaseModel):
    query: str
    top_k: int = 10
    min_score: float = 0.1


class SubTaskDelegateBody(BaseModel):
    agent_id: str
    objective: str
    condition: dict | None = None
    condition_template: str | None = None
    input: dict | None = None


class AgentMessageBody(BaseModel):
    to_agent: str
    content: dict
    message_type: str = "notification"


class SequentialDelegationBody(BaseModel):
    steps: list[dict]


class ParallelDelegationBody(BaseModel):
    steps: list[dict]


class NotifyAgentsBody(BaseModel):
    to_agents: list[str]
    content: dict
    message_type: str = "notification"


class ConditionTemplateBody(BaseModel):
    template_id: str
    condition: dict
    description: str = ""
    input_schema: dict | None = None
    # "approved" templates are usable by tasks immediately; "draft"
    # templates are registered but not resolvable until approved.
    status: Literal["draft", "approved"] = "approved"
    # When True, lint warnings reject the registration; when None the
    # VEXINTER_CONDITION_LINT_STRICT deployment flag decides.
    strict: bool | None = None


class ConditionTemplateStatusBody(BaseModel):
    status: Literal["draft", "approved"]


def _adapter_allowed_prefixes() -> tuple[str, ...]:
    """First-party namespaces plus any extra prefixes the operator
    explicitly allows via VEXINTER_ADAPTER_PREFIXES (comma-separated).
    A compromised VEXINTER_ADAPTERS alone cannot load arbitrary modules."""
    extra = os.environ.get("VEXINTER_ADAPTER_PREFIXES", "")
    prefixes = ["vexinter.", "examples."]
    prefixes += [x.strip() for x in extra.split(",") if x.strip()]
    return tuple(prefixes)


def _instance_plan(license_client, dev_mode: bool) -> str:
    """Plan this deployment resolves to, ignoring per-tenant overrides.
    The license document is the only source of paid plans; env defaults
    apply only in dev mode (same rule as _resolve_subscriber)."""
    if license_client is not None:
        return license_client.get_plan() or "community"
    if dev_mode:
        return os.environ.get("VEXINTER_DEFAULT_PLAN", "community")
    return "community"


def _plan_limits(license_client, dev_mode: bool):
    """TierLimits for the instance plan (feature gates: agents, MCP
    connectors, persistent keyring). Uses a private TierManager: the
    global one is store-bound for quota accounting and must not be
    initialized store-less here."""
    from vexinter.core.tiers import TierManager

    mgr = TierManager()
    return mgr.get_limits(mgr.get_tier_from_plan(
        _instance_plan(license_client, dev_mode)))


def _load_adapters(spec: str | None):
    """ "pkg.mod:Class" or "pkg.mod:factory" (returns adapter or list)."""
    if not spec:
        return []
    out = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        mod_name, _, attr = part.partition(":")
        mod_name = mod_name.strip()
        allowed = _adapter_allowed_prefixes()
        if not mod_name.startswith(allowed):
            raise ValueError(
                f"adapter module '{mod_name}' not allowed; "
                f"must start with one of {allowed} "
                "(extend via VEXINTER_ADAPTER_PREFIXES)"
            )
        obj = getattr(importlib.import_module(mod_name), attr.strip())
        produced = obj()
        out.extend(produced if isinstance(produced, list) else [produced])
    return out


_OPERATOR_NAME_RE = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


def _check_operators(ops: dict[str, dict]) -> dict[str, dict]:
    """Validates operator tokens and returns dict with metadata."""
    seen: set[str] = set()
    for op_name, meta in ops.items():
        if not _OPERATOR_NAME_RE.match(op_name or ""):
            raise ValueError(f"invalid operator name: {op_name!r}")
        if op_name == "admin":
            raise ValueError(
                "the 'admin' name is reserved for the admin token"
            )

        token = meta["token"]
        if len(token or "") < 12:
            raise ValueError(
                f"token for {op_name} is too short (minimum 12 characters)"
            )
        if token in seen:
            raise ValueError("two operators cannot share the same token")
        seen.add(token)

        # Validate expiration (accepts datetime or ISO8601 str)
        expires_at = meta.get("expires_at")
        if isinstance(expires_at, str):
            try:
                expires_at = datetime.fromisoformat(expires_at)
            except ValueError:
                raise ValueError(
                    f"invalid expiration date for operator '{op_name}'"
                )
        # A naive ISO timestamp is assumed UTC, comparing it against an
        # aware datetime would raise TypeError on every request.
        if isinstance(expires_at, datetime) and expires_at.tzinfo is None:
            expires_at = expires_at.replace(tzinfo=UTC)
        if expires_at is not None and expires_at < datetime.now(UTC):
            raise ValueError(f"token for operator '{op_name}' has already expired")

    return dict(ops)


def _parse_operators(spec: str | None) -> dict[str, dict]:
    """
    Parses operators with extended format:
    'ana:token1:viewer:2025-12-31T23:59:59Z,luis:token2:operator'

    Format: name:token[:role[:expires_at]]
    - role: viewer | console_admin | operator | admin (default: operator)
    - expires_at: ISO8601 UTC (default: no expiration)

    Returns dict[name] = {token, role, expires_at}
    """
    from vexinter.identity import OperatorRole

    ops: dict[str, dict] = {}
    for parte in (spec or "").split(","):
        parte = parte.strip()
        if not parte:
            continue

        # maxsplit=3: expires_at is ISO8601 and contains ':' (23:59:59)
        parts = parte.split(":", 3)
        if len(parts) < 2:
            raise ValueError(
                "malformed operator (expected name:token[:role[:expires]])"
            )

        op_name = parts[0].strip()
        token = parts[1].strip()
        role = parts[2].strip() if len(parts) > 2 else "operator"
        expires_at = parts[3].strip() if len(parts) > 3 else None

        try:
            role_enum = OperatorRole(role)
        except ValueError:
            raise ValueError(
                f"invalid role '{role}' for operator '{op_name}': "
                f"allowed values: {[r.value for r in OperatorRole]}"
            )

        expires_dt = None
        if expires_at:
            try:
                expires_dt = datetime.fromisoformat(expires_at)
            except ValueError:
                raise ValueError(
                    f"invalid expiration date '{expires_at}' for operator '{op_name}'"
                )
            if expires_dt.tzinfo is None:
                expires_dt = expires_dt.replace(tzinfo=UTC)

        if op_name in ops:
            raise ValueError(f"duplicate operator: {op_name}")

        ops[op_name] = {"token": token, "role": role_enum, "expires_at": expires_dt}

    return _check_operators(ops)


def _pkg_version() -> str:
    try:
        from importlib.metadata import PackageNotFoundError
        from importlib.metadata import version as _v
        return _v("vexinter")
    except PackageNotFoundError:
        return "dev"


_LICENSE_CLIENT_UNSET = object()


def make_app(
    *,
    store=None,
    adapters=None,
    dev_mode=None,
    admin_token=None,
    checkpoint_signer=None,
    followup_delay_s: float = 30.0,
    operators: dict[str, str | dict] | None = None,
    license_client=_LICENSE_CLIENT_UNSET,
) -> FastAPI:
    dev_mode = (
        os.environ.get("VEXINTER_DEV_MODE") == "1" if dev_mode is None else dev_mode
    )
    admin_token = admin_token or os.environ.get("VEXINTER_ADMIN_TOKEN")

    # Normalize operators to new format: dict[str, dict] with token, role, expires_at
    if operators is not None:
        normalized: dict[str, dict] = {}
        for name, value in operators.items():
            if isinstance(value, str):
                # Old format: convert to new format
                normalized[name] = {
                    "token": value,
                    "role": OperatorRole.OPERATOR,
                    "expires_at": None,
                }
            elif isinstance(value, dict):
                # Already new format
                normalized[name] = value
            else:
                raise TypeError(f"invalid format for operator '{name}'")
        norm_ops = _check_operators(normalized)
    else:
        norm_ops = _parse_operators(os.environ.get("VEXINTER_OPERATOR_TOKENS"))
    if admin_token:
        # Check against token values in operators dict (which has structure name -> {token, role, expires_at})
        if admin_token in [meta["token"] for meta in norm_ops.values()]:
            raise ValueError(
                "the admin token cannot be repeated among the operators"
            )
        norm_ops = {
            **norm_ops,
            "admin": {
                "token": admin_token,
                "role": OperatorRole.ADMIN,
                "expires_at": None,
            },
        }
    if store is None:
        dsn = os.environ.get("VEXINTER_PG_DSN")
        if dsn:
            from vexinter.store_pg import PostgresEventStore, init_schema

            store = PostgresEventStore(dsn)
            if os.environ.get("VEXINTER_AUTO_MIGRATE", "1") == "1":
                init_schema(store)
        else:
            store = InMemoryEventStore()

    # Paid-tier plugin: vexinter-pro (private package) registers the
    # paid tiers and provides the license client. Community Edition
    # runs identically without it, paid plans simply degrade to
    # community limits. Initialized before the keyring block because
    # the plan decides whether a persistent keyring is allowed.
    # Tests may inject a stub via the license_client kwarg.
    if license_client is _LICENSE_CLIENT_UNSET:
        license_client = None
        try:
            import vexinter_pro
            license_client = vexinter_pro.client_from_env()
        except ImportError:
            pass

    # Post-quantum-only request auth is a paid-tier capability
    # (TierLimits.pqc_only, registered by vexinter-pro) activated by the
    # operator with VEXINTER_PQC_ONLY=1. When set, every credential must
    # advertise a non-classical signing algorithm and every request
    # must carry the X-Vex-Signatures map covering all of them; the
    # legacy Ed25519-only header path is rejected. Fail-closed: the env
    # flag on a plan without the feature refuses to start, same rule as
    # VEXINTER_KEYRING_DIR.
    _pqc_only = os.environ.get("VEXINTER_PQC_ONLY") == "1"
    if _pqc_only and not getattr(
            _plan_limits(license_client, dev_mode), "pqc_only", False):
        raise RuntimeError(
            "VEXINTER_PQC_ONLY=1 requires a plan with post-quantum-only "
            "authentication (Professional or Business). Refusing to "
            "fall back to classical-only request signatures.")

    _keyring_state = "none"
    keyring_dir = os.environ.get("VEXINTER_KEYRING_DIR")
    if keyring_dir:
        from vexinter.privacy import InMemoryKeyRing, PrivacyStore

        if not isinstance(store, PrivacyStore):
            _limits = _plan_limits(license_client, dev_mode)
            if _limits.persistent_keyring:
                # FileKeyRing lives in the paid vexinter-pro package.
                try:
                    from vexinter_pro.privacy import FileKeyRing
                except ImportError as e:
                    raise RuntimeError(
                        "persistent keyring requires the vexinter-pro "
                        "package to be installed") from e
                store = PrivacyStore(store, FileKeyRing(keyring_dir))
            elif os.environ.get("VEXINTER_ALLOW_VOLATILE_KEYS") == "1":
                logging.getLogger(__name__).warning(
                    "VEXINTER_KEYRING_DIR set but the %s plan does not "
                    "include a persistent keyring: "
                    "VEXINTER_ALLOW_VOLATILE_KEYS=1 accepted volatile "
                    "in-memory keys (they are lost on restart, "
                    "effectively crypto-shredding the store).",
                    _instance_plan(license_client, dev_mode))
                store = PrivacyStore(store, InMemoryKeyRing())
            else:
                raise RuntimeError(
                    "VEXINTER_KEYRING_DIR is set but the "
                    f"{_instance_plan(license_client, dev_mode)} plan "
                    "does not include a persistent keyring. Refusing "
                    "to fall back to volatile in-memory keys (they are "
                    "lost on restart, effectively crypto-shredding "
                    "the store). Upgrade to a plan with persistent "
                    "keyrings, or set VEXINTER_ALLOW_VOLATILE_KEYS=1 "
                    "to accept volatile keys explicitly.")
    _ring = getattr(store, "_ring", None)
    if _ring is not None:
        _keyring_state = (
            "persistent"
            if _ring.__class__.__module__.startswith("vexinter_pro")
            else "volatile")
    from vexinter.core.multitenancy import TenantContext, TenantService

    # Outbound notifications: noteworthy store events are fanned out to
    # webhook channels (Slack incoming webhooks work as-is). Delivery is
    # async/best-effort and never blocks the append path.
    notify_dispatcher = None
    _notify_url = os.environ.get("VEXINTER_NOTIFY_WEBHOOK_URL")
    if _notify_url:
        from vexinter.core.notify import (
            NotificationDispatcher,
            WebhookChannel,
        )
        _ntypes = None
        _nev = os.environ.get("VEXINTER_NOTIFY_EVENTS")
        if _nev:
            from vexinter.core.events import EventType as _ET
            _ntypes = {_ET[t.strip()] if t.strip() in _ET.__members__
                       else _ET(t.strip())
                       for t in _nev.split(",") if t.strip()}
        notify_dispatcher = NotificationDispatcher(
            [WebhookChannel(_notify_url)], event_types=_ntypes)
        _orig_append = store.append

        def _append_and_notify(draft, stream, _orig=_orig_append,
                               _disp=notify_dispatcher):
            ev = _orig(draft, stream)
            try:
                _disp.on_event(ev)
            except Exception:
                logging.getLogger(__name__).exception(
                    "notify hook failed")
            return ev

        store.append = _append_and_notify  # type: ignore[method-assign]
        logging.getLogger(__name__).info(
            "notifications enabled -> %s", _notify_url.split("?")[0])

    tenant_svc = TenantService(store)
    seq_guard = InMemorySequenceGuard_safe(store)
    try:
        from vexinter.store_pg import PostgresEventStore as _PGStore
    except ImportError:
        _is_pg = False
    else:
        _is_pg = isinstance(store, _PGStore)
    if not _is_pg:
        if os.environ.get("VEXINTER_REQUIRE_PG") == "1":
            raise RuntimeError(
                "VEXINTER_REQUIRE_PG=1 but the event store is not "
                "Postgres: in-memory anti-replay is per-process and "
                "unsafe with multiple workers")
        logging.getLogger(__name__).warning(
            "in-memory sequence guard: anti-replay is per-process; "
            "run a single worker or use PostgresEventStore for "
            "multi-worker deployments"
        )
    resolved_adapters = (adapters if adapters is not None
                         else _load_adapters(os.environ.get("VEXINTER_ADAPTERS")))

    # Plan gate: MCP connectors are a paid scaling feature. The count
    # is static deployment config, so validate once at startup and
    # fail fast rather than letting an over-cap instance run.
    from vexinter.core.mcp_gateway import MCPAdapter
    _mcp_count = sum(1 for a in resolved_adapters
                     if isinstance(a, MCPAdapter))
    _mcp_cap = _plan_limits(license_client, dev_mode).max_mcp_connectors
    if _mcp_cap >= 0 and _mcp_count > _mcp_cap:
        raise RuntimeError(
            f"the {_instance_plan(license_client, dev_mode)} plan allows "
            f"at most {_mcp_cap} MCP connector(s) but "
            f"{_mcp_count} are configured via VEXINTER_ADAPTERS; "
            "remove connectors or upgrade the plan")

    rt = ServerRuntime(
        resolved_adapters,
        store,
        followup_delay_s=followup_delay_s,
        authenticated=not dev_mode,
        credential_ttl_s=float(os.environ.get("VEXINTER_CREDENTIAL_TTL_S", "3600")),
        rotation_grace_s=float(os.environ.get("VEXINTER_ROTATION_GRACE_S", "900")),
    )

    app = FastAPI(
        title="Vexinter", version=_pkg_version(), debug=os.environ.get("VEXINTER_DEBUG") == "1"
    )
    app.state.runtime = rt
    from .session import LoginLimiter
    app.state.login_limiter = LoginLimiter(
        max_fails=int(os.environ.get("VEXINTER_LOGIN_MAX_FAILS", "5")),
        lock_s=float(os.environ.get("VEXINTER_LOGIN_LOCK_S", "900")))

    # Phase 8: Production Hardening - Health checks
    @app.get("/", include_in_schema=False)
    def root():
        """API root: no content here, send browsers to the app."""
        from fastapi.responses import RedirectResponse
        return RedirectResponse("/vexinter")

    @app.get("/health")
    def health():
        """Liveness probe - process is alive."""
        return {"status": "healthy", "service": "vexinter",
                "version": _pkg_version()}

    @app.get("/ready")
    def ready():
        """Readiness probe - ready to receive traffic."""
        hc = rt.health_checker.check_readiness()
        status_code = 200 if hc.status == HealthStatus.HEALTHY else 503
        return Response(
            content=json.dumps(
                {
                    "status": hc.status.value,
                    "message": hc.message,
                    "checks": [
                        {
                            "name": c.name,
                            "status": c.status.value,
                            "message": c.message,
                            "latency_ms": c.latency_ms,
                        }
                        for c in [hc]
                    ],
                }
            ),
            status_code=status_code,
            media_type="application/json",
        )

    @app.get("/live")
    def live():
        """Startup probe - initialization completed."""
        hc = rt.health_checker.check_liveness()
        return {"status": hc.status.value, "message": hc.message}

    @app.get("/health/full")
    def full_health():
        """Full health check with all components."""
        health = rt.health_checker.full_health()
        status_code = 200 if health.status == HealthStatus.HEALTHY else 503
        return Response(
            content=json.dumps(
                {
                    "status": health.status.value,
                    "version": health.version,
                    "timestamp": health.timestamp.isoformat(),
                    "uptime_seconds": health.uptime_seconds,
                    "checks": [
                        {
                            "name": c.name,
                            "status": c.status.value,
                            "message": c.message,
                            "latency_ms": c.latency_ms,
                            "details": c.details,
                        }
                        for c in health.checks
                    ],
                }
            ),
            status_code=status_code,
            media_type="application/json",
        )

    # Phase 8: Request tracing middleware
    @app.middleware("http")
    async def add_correlation_id(request: Request, call_next):
        correlation_id = request.headers.get("X-Correlation-ID", get_correlation_id())
        set_correlation_id(correlation_id)
        response = await call_next(request)
        response.headers["X-Correlation-ID"] = correlation_id
        return response

    # Phase 8: Rate limiting middleware
    @app.middleware("http")
    async def rate_limit_middleware(request: Request, call_next):
        # Skip rate limiting for health checks
        if request.url.path in {
            "/health",
            "/ready",
            "/live",
            "/health/full",
            "/metrics",
        }:
            return await call_next(request)

        # Get client identifier
        client_id = request.headers.get("X-Vex-Credential", "anonymous")
        allowed, info = rt.rate_limiter.allow(client_id)

        if not allowed:
            log_audit_event(
                "rate_limit_exceeded",
                client_id,
                "api",
                "request",
                "rejected",
                {"retry_after": info["retry_after"]},
                get_correlation_id(),
            )
            return Response(
                content=json.dumps(
                    {"error": "rate limit exceeded", "retry_after": info["retry_after"]}
                ),
                status_code=429,
                media_type="application/json",
                headers={"Retry-After": str(int(info["retry_after"]))},
            )

        response = await call_next(request)
        response.headers["X-RateLimit-Remaining"] = str(info["remaining"])
        if info["retry_after"] > 0:
            response.headers["Retry-After"] = str(int(info["retry_after"]))
        return response

    async def principal(request: Request):
        if dev_mode:
            return None
        cred_id = request.headers.get("X-Vex-Credential")
        ts_h = request.headers.get("X-Vex-Timestamp")
        seq_h = request.headers.get("X-Vex-Sequence")
        sig = request.headers.get("X-Vex-Signature")
        if not all([cred_id, ts_h, seq_h, sig]):
            raise HTTPException(401, "missing authentication headers")
        try:
            cred = rt.identity.assert_credential_valid(cred_id)
        except Exception as e:  # noqa: BLE001 - error boundary: converted to result/log
            raise HTTPException(401, f"invalid credential: {e}")

        # Tenant enforcement: agents bound to a tenant inherit its status.
        tenant = tenant_svc.tenant_of_agent(cred.agent_id)
        if tenant is not None:
            if not tenant.is_active:
                raise HTTPException(403, "tenant is suspended or expired")
            TenantContext.set(TenantContext(tenant))

        body = await request.body()

        async def receive():
            return {"type": "http.request", "body": body, "more_body": False}

        request._receive = receive

        material = (
            f"{request.method}|{request.url.path}|"
            f"{hashlib.sha256(body).hexdigest()}|{ts_h}|{seq_h}"
        )
        try:
            from vexinter.identity.pqc import (
                decode_key_blob,
                verify_signature_map,
            )
            _sign_pubs = decode_key_blob(cred.signing_pub or "", "signing")
            sig_map_h = request.headers.get("X-Vex-Signatures")
            if sig_map_h is not None:
                sig_map = json.loads(sig_map_h)
                if not isinstance(sig_map, dict):
                    raise ValueError("malformed signature map")
                verify_signature_map(
                    cred.signing_pub or "", sig_map, material.encode())
            else:
                if _pqc_only:
                    raise HTTPException(
                        401, "post-quantum request signatures required")
                Ed25519PublicKey.from_public_bytes(
                    _sign_pubs["ed25519"]).verify(
                    b64d(sig or ""), material.encode()
                )
        except (InvalidSignature, ValueError, KeyError):
            raise HTTPException(401, "invalid signature")
        if _pqc_only:
            from vexinter.identity.pqc import has_pqc_signing as _has_pqc
            if not _has_pqc(cred.signing_pub or ""):
                raise HTTPException(
                    403, "credential lacks post-quantum signing keys")
        try:
            if abs(time.time() - float(ts_h or "")) > MAX_SKEW_S:
                raise HTTPException(401, "timestamp outside window")
            if not seq_guard.check_and_advance(cred_id, int(seq_h or "")):
                raise HTTPException(401, "replay or non-increasing sequence")
        except ValueError:
            raise HTTPException(401, "invalid numeric headers")
        return cred

    # SPA session via HttpOnly cookie (signed session cookie)
    from .session import SESSION_TTL_S as _SESSION_TTL_S
    from .session import _issue as _issue_spa_cookie
    from .session import _session as _spa_session
    from .session import client_ip as _client_ip

    SPA_COOKIE = "vex_spa"
    # Secure by default (TLS deployments); set VEXINTER_COOKIE_SECURE=0
    # only for local development over plain HTTP.
    _cookie_secure = os.environ.get("VEXINTER_COOKIE_SECURE", "1") != "0"
    _samesite_raw = os.environ.get("VEXINTER_COOKIE_SAMESITE", "strict").lower()
    _cookie_samesite = cast(
        "Literal['strict', 'lax', 'none']",
        _samesite_raw if _samesite_raw in ("strict", "lax", "none")
        else "strict")

    def _spa_tokens() -> dict[str, str]:
        """name -> token of current operators (excluding expired ones)."""
        now = datetime.now(UTC)
        return {
            n: m["token"] for n, m in norm_ops.items()
            if not (m.get("expires_at") and m["expires_at"] < now)
        }

    def require_admin(request: Request, x_vex_admin: str | None = Header(None)):
        """Returns the name of the operator that presented the token (None in
        dev mode). Accepts the X-Vex-Admin header or the SPA's HttpOnly
        session cookie. Compares against all tokens without short-circuiting
        on the first match, so the timing does not reveal which one matched."""
        if dev_mode:
            return None
        name = _spa_session(_spa_tokens(), request.cookies.get(SPA_COOKIE))
        if name is not None:
            return name
        given = (x_vex_admin or "").encode()
        chosen = None
        for op_name, meta in norm_ops.items():
            token = meta["token"]
            expires_at = meta.get("expires_at")
            if expires_at and expires_at < datetime.now(UTC):
                continue  # Expired token, skip
            if hmac.compare_digest(given, token.encode()):
                chosen = op_name
        if chosen is None:
            raise HTTPException(403, "admin token required")
        return chosen

    @app.post("/v1/auth/login", status_code=204)
    async def spa_login(request: Request, b: AuthLoginBody):
        """Exchanges the operator token for an HttpOnly session cookie.

        The token does not return to the browser as a reusable credential:
        the cookie only carries name.expiry.HMAC signature,
        so an XSS cannot steal the token itself.
        """
        if dev_mode:
            resp = Response(status_code=204)
            resp.set_cookie(SPA_COOKIE, _issue_spa_cookie("dev", "dev"),
                            httponly=True, samesite=_cookie_samesite,
                            secure=_cookie_secure, max_age=_SESSION_TTL_S)
            return resp
        limiter = getattr(request.app.state, "login_limiter", None)
        origen = _client_ip(request)
        if limiter is not None:
            wait_s = limiter.blocked(origen)
            if wait_s > 0:
                raise HTTPException(
                    429, f"too many attempts: try again in {int(wait_s) + 1} s")
        tokens = _spa_tokens()
        given = b.token.encode()
        chosen = None
        for n, t in tokens.items():
            if hmac.compare_digest(given, t.encode()):
                chosen = chosen or n  # no short-circuit: constant-time across all tokens
        if chosen is None:
            if limiter is not None:
                limiter.failure(origen)
            raise HTTPException(403, "invalid token")
        if limiter is not None:
            limiter.success(origen)
        resp = Response(status_code=204)
        resp.set_cookie(SPA_COOKIE, _issue_spa_cookie(tokens[chosen], chosen),
                        httponly=True, samesite=_cookie_samesite,
                        secure=_cookie_secure, max_age=_SESSION_TTL_S)
        return resp

    @app.get("/v1/auth/session")
    def spa_session(request: Request):
        """SPA session state (for frontend startup)."""
        if dev_mode:
            return {"authenticated": True, "operator": "dev"}
        name = _spa_session(_spa_tokens(), request.cookies.get(SPA_COOKIE))
        return {"authenticated": name is not None, "operator": name}

    @app.delete("/v1/auth/logout", status_code=204)
    def spa_logout():
        resp = Response(status_code=204)
        resp.delete_cookie(
            SPA_COOKIE, path="/", httponly=True,
            samesite=_cookie_samesite, secure=_cookie_secure,
        )
        return resp

    def _run_or_404(task_id: str) -> TaskRun:
        run = rt.runs.get(task_id)
        if run is not None:
            return run
        # Multi-worker / late-join: the task may have been created by
        # another worker after this process restored its run cache.
        # Rebuild a minimal TaskRun from the TASK_CREATED event, the
        # log is the source of truth.
        for e in rt.store.query(EventQuery(
                task_id=task_id,
                types={EventType.TASK_CREATED}, limit=1)):
            p = e.payload or {}
            if p.get("_redacted") or p.get("_redactado"):
                break
            run = TaskRun(task_id=e.task_id, execution_id=e.execution_id,
                      agent_id=e.agent_id or "",
                      objective=p.get("objective", ""),
                      condition=p.get("condition") or {},
                      input=p.get("input") or {},
                      condition_source=p.get("condition_source", ""),
                      condition_template_id=(
                          p.get("condition_template")
                          if p.get("condition_source") == "template"
                          else None),
                      condition_template_status=(
                          p.get("condition_template_status")),
                      delegated_from_subtask=p.get(
                          "delegated_from_subtask"),
                      delegation_chain=p.get("delegation_chain") or [],
                      condition_policy_inherited=
                          p.get("condition_policy_inherited") or {},
                      instance_id=p.get("instance_id"),
                      credential_id=p.get("credential_id"))
            rt.runs[run.task_id] = run
            # Same restore as reconstruct._restore_runs: a completed
            # execution must not look active to this worker.
            for ce in rt.store.query(EventQuery(
                    execution_id=e.execution_id,
                    types={EventType.EXECUTION_COMPLETED}, limit=1)):
                run.completed = True
                break
            return run
        raise HTTPException(404, f"unknown task: {task_id}")

    def _require_owner(cred, run) -> None:
        if cred is not None and cred.agent_id != run.agent_id:
            raise HTTPException(403, "task belongs to another agent")

    def _do_verify(run: TaskRun) -> VerdictResult:
        """Exact replica of Task.verify (with its state machine)."""
        # Concurrent verifies are legitimate: the verdict is a pure read
        # of the log. State transitions are bookkeeping, if another
        # request already moved the execution, we still return OUR
        # verdict instead of failing with a 500.
        try:
            if rt.tracker.can(run.execution_id, ExecutionState.PENDING_VERIFICATION):
                rt.tracker.transition(
                    run, ExecutionState.PENDING_VERIFICATION,
                    "verification requested",
                )
        except StateTransitionError:
            pass
        v = rt.verifier.verify(run)
        rt.last_verdicts[run.execution_id] = v
        try:
            rt.tracker.transition(
                run, state_from_verdict(v.status, v.provisional),
                f"verdict: {v.status}",
            )
        except StateTransitionError:
            logging.getLogger(__name__).warning(
                "verify(%s): state already advanced; verdict %s still valid",
                run.execution_id, v.status,
            )
        if v.status == "inconclusive" or v.followup_required:
            rt.scheduler.schedule(
                run,
                rt.followup_delay_s,
                "inconclusive or provisional result",
                deadline=v.confirm_deadline,
            )
        return v

    # Tenant tier -> billing plan, for per-tenant quota buckets on
    # multi-tenant deployments. STARTER/FREE map to community: the
    # tenant quotas (executions/day, agents) already differentiate
    # them, and the monthly task bucket follows the billing plan.
    _TENANT_TIER_TO_PLAN = {
        "free": "community", "starter": "community",
        "professional": "professional", "enterprise": "business",
    }

    def _resolve_subscriber(_p):
        """Subscriber identity + plan, shared by quota and ceilings."""
        email = getattr(_p, "email", None) or os.environ.get(
            "VEXINTER_DEFAULT_SUBSCRIBER_EMAIL", "community@vexinter.com"
        )
        # A configured license is the ONLY source of paid plans: an
        # env var must never grant a paid tier without a verified
        # signed document. Env defaults apply only in dev mode.
        if license_client is not None:
            plan = license_client.get_plan() or "community"
        else:
            plan = (os.environ.get("VEXINTER_DEFAULT_PLAN", "community")
                    if dev_mode else "community")
        # Per-tenant override: an agent bound to a tenant inherits the
        # tenant's tier, and the tenant id keys the usage bucket -
        # hosted deployments get per-customer quotas instead of one
        # shared bucket for every request.
        agent_id = getattr(_p, "agent_id", None)
        tenant = (tenant_svc.tenant_of_agent(agent_id)
                  if agent_id else None)
        if tenant is not None:
            email = tenant.tenant_id
            plan = _TENANT_TIER_TO_PLAN.get(tenant.tier.value, "community")
        return email, plan

    def _license_max_instances():
        """Instance cap from the verified license payload, or None when
        unlimited / no license configured. Binds a paid plan to a
        bounded fleet instead of letting one seat stretch across
        unlimited deployments."""
        if license_client is None:
            return None
        try:
            from vexinter_pro.licensing import effective_plan
            payload = license_client.get_payload()
        except Exception:  # noqa: BLE001 - licencia opcional: cualquier fallo degrada a community
            return None
        if not payload or effective_plan(payload) == "community":
            return None
        cap = payload.get("max_instances")
        return int(cap) if cap and int(cap) > 0 else None

    def _consume_task_quota(email: str, plan: str):
        """Atomically checks + records one task unit. Raises 403 over
        quota. Called ONLY for accepted tasks: anything rejected during
        validation, idempotent replay or tenant checks returns before
        this point and never consumes quota."""
        from vexinter.core.tiers import get_tier_manager

        tier_mgr = get_tier_manager(store)
        allowed, denial_reason = tier_mgr.consume_task(email, plan)
        if not allowed:
            raise HTTPException(403, detail=denial_reason)

    def _env_limit(name: str, default: int) -> int:
        try:
            return max(1, int(os.environ.get(name, str(default))))
        except ValueError:
            return default

    task_create_lock = threading.Lock()

    # In-process dedup for quota-threshold audit events: one event per
    # subscriber per billing period per 10% band at/above 80%. A restart
    # may re-emit, acceptable for a warning signal.
    _quota_warned: set[tuple[str, str, str, int]] = set()

    def _emit_quota_threshold(email: str, plan: str, summary: dict,
                              used: int, limit: int) -> None:
        pct = used / limit * 100
        period = summary.get("period_start", "")
        for band in (80, 90, 100):
            if pct < band:
                continue
            key = (email, plan, str(period), band)
            if key in _quota_warned:
                continue
            _quota_warned.add(key)
            log_audit_event(
                "quota_threshold",
                email, "billing", "quota_check", "warning",
                {"plan": plan, "tasks_used": used, "task_limit": limit,
                 "percent": round(pct, 1), "band": band,
                 "period_start": period},
                get_correlation_id())

    @app.post("/v1/tasks")
    def create_task(b: TaskBody, _p=Depends(principal)):
        if len(b.model_dump_json()) > 262_144:
            raise HTTPException(422, "task payload too large (256 KiB max)")
        agent = _p.agent_id if _p is not None else b.agent
        if agent is None:
            raise HTTPException(400, "agent or credential required")

        # Delegated execution: when the task claims a sub-task, only the
        # delegatee agent may run it, and the ancestors' condition policy
        # is enforced on top of the caller's own (monotone tightening).
        delegated_sub = None
        if b.subtask_id:
            delegated_sub = rt.subtasks.get_subtask(b.subtask_id)
            if delegated_sub is None:
                raise HTTPException(404, "subtask not found")
            if agent != delegated_sub.agent_id:
                raise HTTPException(
                    403, "subtask belongs to another agent")

        # Resolve the verification condition: agents enrolled with a
        # condition-template policy must reference an operator-registered
        # template instead of authoring free-form DSL.
        try:
            agent_ident = rt.identity.identity(agent)
        except Exception:  # noqa: BLE001 - unenrolled/dev caller: no policy
            agent_ident = None
        tenant = tenant_svc.tenant_of_agent(agent)
        tenant_policy = (tenant.settings.get("condition_policy")
                         if tenant is not None else None)
        inherited_policy = (delegated_sub.inherited_policy
                            if delegated_sub is not None else None)
        try:
            resolved, provenance = (
                rt.condition_templates.resolve_condition(
                    agent_ident, b.condition, b.condition_template,
                    input=b.input, tenant_policy=tenant_policy,
                    inherited_policy=inherited_policy))
            b.condition = resolved
        except ConditionTemplateError as e:
            raise HTTPException(403, str(e))
        if b.condition is None:
            raise HTTPException(
                422, "provide 'condition' or 'condition_template'")
        try:
            validate_condition(b.condition)
        except ConditionError as e:
            raise HTTPException(422, f"invalid condition: {e}")

        # Serialized so two concurrent retries of the same
        # idempotency_key cannot both pass the dedup check. The thread
        # lock covers this process; the store dedup guard extends the
        # same guarantee across replicas (advisory lock on Postgres).
        with task_create_lock:
            if b.idempotency_key:
                _dg = getattr(rt.store, "dedup_guard", None)
                _scope = sha256_hex(f"{agent}|{b.idempotency_key}")
                with (_dg(f"taskcreate|{_scope}")
                      if _dg is not None else nullcontext()):
                    return _create_task(b, _p, agent, provenance,
                                        subtask=delegated_sub)
            return _create_task(b, _p, agent, provenance,
                                subtask=delegated_sub)

    def _create_task(b: TaskBody, _p, agent: str, provenance: dict,
                     subtask=None):
        subscriber_email, subscriber_plan = _resolve_subscriber(_p)

        # Idempotent creation: a client retrying after a network cut
        # reuses idempotency_key and gets the SAME task back, the quota
        # unit was already consumed by the first accepted request.
        idem_scope = request_hash = None
        if b.idempotency_key:
            idem_scope = sha256_hex(f"{agent}|{b.idempotency_key}")
            request_hash = sha256_hex(canonical_json(
                b.model_dump(mode="json",
                             exclude={"idempotency_key"})))
            prior = rt.store.query(EventQuery(
                types={EventType.TASK_CREATED},
                payload_eq={"idem_scope": idem_scope}, limit=1))
            if prior:
                prev = prior[0].payload or {}
                if prev.get("request_hash") == request_hash:
                    return {"task_id": prior[0].task_id,
                            "execution_id": prior[0].execution_id,
                            "deduplicated": True}
                raise HTTPException(
                    409, "idempotency_key already used with a different "
                         "task payload")

        # Tenant quota first: a task rejected here must not consume the
        # subscriber's monthly task quota either.
        tenant = tenant_svc.tenant_of_agent(agent)
        if tenant is not None and not tenant_svc.try_record_execution(tenant.tenant_id):
            raise HTTPException(429, "daily execution quota exceeded for tenant")

        _consume_task_quota(subscriber_email, subscriber_plan)

        # Quota visibility: warn early (>=80%) so operators can upgrade
        # or throttle before the hard block rejects new tasks. Tasks
        # already running are unaffected, the block only applies to
        # NEW task creation.
        warnings_quota = None
        try:
            from vexinter.core.tiers import get_tier_manager as _gtm
            _summary = _gtm(store).get_usage_summary(
                subscriber_email, subscriber_plan)
            _used, _limit = (_summary["tasks_used"],
                             _summary["task_limit"])
            if _limit and _used / _limit >= 0.8:
                warnings_quota = (
                    f"monthly quota {_used}/{_limit} tasks used "
                    f"({round(_used / _limit * 100)}%), new tasks are "
                    "rejected with QUOTA_EXCEEDED once the limit is "
                    "reached; running tasks are unaffected")
                _emit_quota_threshold(subscriber_email, subscriber_plan,
                                      _summary, _used, _limit)
        except Exception:  # noqa: BLE001 - warnings de cuota son best-effort
            warnings_quota = None

        # Per-task budget + execution limits. max_tokens is the primary
        # bound (max_usd depends on client-supplied model_pricing and is
        # only as reliable as that table). Community gets a hard ceiling;
        # other plans fall back to the service default when unset.
        from decimal import Decimal

        from vexinter.models.budget import Budget

        warnings: list[str] = []
        if warnings_quota:
            warnings.append(warnings_quota)
        default_max_tokens = _env_limit("VEXINTER_DEFAULT_MAX_TOKENS",
                                        100000)
        has_client_budget = any((
            b.max_tokens is not None, b.max_usd is not None,
            bool(b.model_pricing), b.max_steps is not None,
            b.deadline_s is not None, b.loop_threshold is not None,
            b.cycle_threshold is not None,
            b.no_progress_window is not None))
        if subscriber_plan == "community":
            ceiling = _env_limit("VEXINTER_COMMUNITY_MAX_TOKENS", 50000)
            requested = (b.max_tokens if b.max_tokens is not None
                         else ceiling)
            eff_max_tokens = min(requested, ceiling)
            if b.max_tokens is not None and b.max_tokens > ceiling:
                warnings.append(
                    f"max_tokens capped at the Community ceiling "
                    f"({ceiling}); self-host for higher limits")
        else:
            eff_max_tokens = (b.max_tokens if b.max_tokens is not None
                              else default_max_tokens)
        if not has_client_budget:
            warnings.append(
                "no explicit budget: service defaults apply "
                f"(max_tokens={eff_max_tokens}, "
                f"max_steps={_env_limit('VEXINTER_MAX_STEPS', 100)}, "
                f"deadline_s={float(os.environ.get('VEXINTER_TASK_DEADLINE_S', '1800'))})")
        budget = Budget(
            max_tokens=eff_max_tokens,
            max_usd=Decimal(str(b.max_usd)) if b.max_usd else None,
            model_pricing={m: {k: Decimal(str(v)) for k, v in p.items()}
                           for m, p in b.model_pricing.items()},
            max_steps=b.max_steps,
            deadline_s=b.deadline_s,
            loop_threshold=b.loop_threshold,
            cycle_threshold=b.cycle_threshold,
            no_progress_window=b.no_progress_window,
        )
        # Effective policy now governing this task (agent + tenant +
        # whatever the delegation ancestors imposed); stored so a later
        # delegation FROM this task inherits it monotonically.
        try:
            _ident = rt.identity.identity(agent)
        except Exception:  # noqa: BLE001
            _ident = None
        _tenant = tenant_svc.tenant_of_agent(agent)
        condition_policy_inherited = rt.condition_templates.policy_dict(
            _ident,
            _tenant.settings.get("condition_policy")
            if _tenant is not None else None,
            (subtask.inherited_policy
             if subtask is not None else None))
        delegation_chain = []
        if subtask is not None:
            delegation_chain = list(subtask.delegation_chain) + [{
                "ref": subtask.id, "kind": "subtask",
                "agent_id": subtask.agent_id,
                "objective": subtask.objective}]
        run = TaskRun(
            task_id=new_id("task"),
            execution_id=new_id("exec"),
            agent_id=agent,
            objective=b.objective,
            condition=cast(dict, b.condition),
            input=b.input,
            condition_source=provenance.get("source", ""),
            condition_template_id=provenance.get("template_id"),
            condition_template_status=provenance.get("template_status"),
            delegated_from_subtask=(subtask.id if subtask is not None
                                    else None),
            delegation_chain=delegation_chain,
            condition_policy_inherited=condition_policy_inherited,
            instance_id=_p.instance_id if _p else None,
            credential_id=_p.credential_id if _p else None,
            budget=budget,
        )
        rt.store.append(
            EventDraft(
                type=EventType.TASK_CREATED,
                task_id=run.task_id,
                execution_id=run.execution_id,
                agent_id=run.agent_id,
                payload={
                    "objective": run.objective,
                    "condition": run.condition,
                    "condition_template": b.condition_template,
                    "condition_source": run.condition_source,
                    "condition_template_status":
                        run.condition_template_status,
                    "condition_author": provenance.get("author"),
                    "delegated_from_subtask": run.delegated_from_subtask,
                    "delegation_chain": run.delegation_chain,
                    "condition_policy_inherited":
                        run.condition_policy_inherited,
                    "input": run.input,
                    "instance_id": run.instance_id,
                    "credential_id": run.credential_id,
                    "budget": run.budget.model_dump() if run.budget else None,
                    "idem_scope": idem_scope,
                    "request_hash": request_hash,
                    "warnings": warnings,
                },
            ),
            stream=run.stream,
        )
        rt.store.append(
            EventDraft(
                type=EventType.EXECUTION_STARTED,
                task_id=run.task_id,
                execution_id=run.execution_id,
            ),
            stream=run.stream,
        )
        ectx = EvalContext(run.input, {})
        for s in b.snapshot:
            q = substitute_refs(s["query"], ectx)
            obs = rt.router.observe(s["system"], q)
            run.pre_snapshot[snapshot_key(s["system"], q)] = obs
            rt.store.append(
                EventDraft(
                    type=EventType.STATE_OBSERVED,
                    task_id=run.task_id,
                    execution_id=run.execution_id,
                    payload={
                        "tag": "pre",
                        "system": s["system"],
                        "query": q,
                        "observed": obs.data,
                        "consistency": obs.consistency,
                    },
                ),
                stream=run.stream,
            )
        for u in b.untouched:
            if (not isinstance(u, dict) or "system" not in u
                    or "query" not in u):
                raise HTTPException(
                    422, "untouched entries need 'system' and 'query'")
            q = substitute_refs(u["query"], ectx)
            entry = {"system": u["system"], "query": q}
            if u.get("ignore"):
                entry["ignore"] = list(u["ignore"])
            obs = rt.router.observe(u["system"], q)
            run.pre_snapshot[snapshot_key(u["system"], q)] = obs
            run.untouched.append(entry)
            rt.store.append(
                EventDraft(
                    type=EventType.STATE_OBSERVED,
                    task_id=run.task_id,
                    execution_id=run.execution_id,
                    payload={
                        "tag": "untouched_pre",
                        "system": u["system"],
                        "query": q,
                        "ignore": entry.get("ignore"),
                        "observed": obs.data,
                        "consistency": obs.consistency,
                    },
                ),
                stream=run.stream,
            )
        rt.runs[run.task_id] = run
        if subtask is not None:
            rt.subtasks.start_subtask(subtask.id, run.execution_id)
        resp: dict[str, Any] = {"task_id": run.task_id,
                                "execution_id": run.execution_id}
        if warnings:
            resp["warnings"] = warnings
        return resp

    @app.post("/v1/tasks/{task_id}/invoke")
    def invoke_tool(task_id: str, b: InvokeBody, _p=Depends(principal)):
        run = _run_or_404(task_id)
        if (
            _p is not None
            and _p.agent_id != run.agent_id
            and _p.agent_id not in run.collaborators
        ):
            raise HTTPException(
                403,
                "task belongs to another agent and its owner did not "
                "authorize it as a collaborator",
            )
        if run.completed:
            raise HTTPException(409, "execution already completed")
        agent = _p.agent_id if _p is not None else b.agent
        if agent is None:
            raise HTTPException(400, "agent or credential required")
        ctx = CallContext(
            agent_id=agent,
            instance_id=_p.instance_id if _p else None,
            credential_id=_p.credential_id if _p else None,
            task_id=run.task_id,
            execution_id=run.execution_id,
            stream=run.stream,
            budget=run.budget,
        )
        client_key = None
        if b.idempotency_key:
            client_key = sha256_hex(
                f"{run.execution_id}|{b.idempotency_key}|{b.tool}|"
                f"{canonical_json(b.args)}"
            )
        try:
            res = rt.intermediary.call(
                ctx, b.tool, b.args, depends_on=b.depends_on, client_key=client_key
            )
        except AuthorizationError as e:
            raise HTTPException(403, str(e))
        except UnknownToolError as e:
            raise HTTPException(404, str(e))
        except AmbiguousInvocationError as e:
            raise HTTPException(409, str(e))
        except IndeterminateOutcome as e:
            raise HTTPException(502, f"indeterminate outcome: {e}")
        except ExecutionLimitError as e:
            raise HTTPException(429, str(e))
        except BudgetExceededError as e:
            raise HTTPException(429, str(e))
        except Exception as e:  # noqa: BLE001 - error boundary: converted to result/log
            raise HTTPException(422, str(e))
        return {
            "ok": res.ok,
            "data": res.data,
            "error": res.error,
            "provenance": res.provenance.model_dump(),
        }

    @app.post("/v1/tasks/{task_id}/verify")
    def verify_task(task_id: str, _p=Depends(principal)):
        run = _run_or_404(task_id)
        _require_owner(_p, run)
        return _do_verify(run).model_dump(mode="json")

    @app.post("/v1/tasks/{task_id}/recover")
    def recover_task(task_id: str, b: RecoverBody, _p=Depends(principal)):
        run = _run_or_404(task_id)
        _require_owner(_p, run)
        v = rt.last_verdicts.get(run.execution_id) or _do_verify(run)
        try:
            case = rt.recovery.handle_discrepancy(
                run, v, failed_tool=b.failed_tool, invoked_event=b.invoked_event
            )
        except AuthorizationError as e:
            raise HTTPException(403, str(e))
        except IndeterminateOutcome as e:
            raise HTTPException(502, f"indeterminate outcome: {e}")
        return {"case": case.model_dump(mode="json") if case else None}

    @app.post("/v1/tasks/{task_id}/hitl/decide")
    def hitl_decide(
        task_id: str, b: HITLDecideBody, request: Request,
        x_vex_admin: str | None = Header(None),
        _p=Depends(principal),
    ):
        """Processes a human decision for an HITL case.

        The operator is the authenticated admin (SPA session or
        X-Vex-Admin), never the calling agent, an agent cannot approve
        its own human-in-the-loop decision. In dev_mode there is no admin
        auth, so b.operator / "operator" is accepted for local testing.
        """
        run = _run_or_404(task_id)
        _require_owner(_p, run)
        operator = require_admin(request, x_vex_admin)
        if operator is None:
            operator = b.operator or "operator"
        try:
            fresh = rt.human_queue.decide(b.case_id, b.action, operator)
        except KeyError:
            raise HTTPException(404, f"case not found: {b.case_id}")
        except StateError as e:
            raise HTTPException(409, str(e))

        # Emit HITL_RESOLVED event
        rt.store.append(
            EventDraft(
                type=EventType.HITL_RESOLVED,
                task_id=run.task_id,
                execution_id=run.execution_id,
                agent_id=_p.agent_id,
                payload={
                    "case_id": b.case_id,
                    "action": b.action,
                    "operator": operator,
                    "result": fresh.status,
                },
            ),
            stream=run.stream,
        )

        return {"verdict": fresh.model_dump(mode="json")}

    @app.get("/v1/tasks/{task_id}/hitl/pending")
    def hitl_pending(task_id: str, _p=Depends(principal)):
        """Lists HITL cases pending human decision."""
        run = _run_or_404(task_id)
        _require_owner(_p, run)
        pending = rt.human_queue.pending()
        return {"pending": [c.model_dump(mode="json") for c in pending]}

    @app.get("/v1/tasks/{task_id}/hitl/options/{case_id}")
    def hitl_options(task_id: str, case_id: str, _p=Depends(principal)):
        """Gets the available options for an HITL case."""
        run = _run_or_404(task_id)
        _require_owner(_p, run)
        options = rt.human_queue.options_for(case_id)
        if not options:
            raise HTTPException(404, f"case not found: {case_id}")
        return {"options": [o.model_dump(mode="json") for o in options]}

    # Phase 3: MCP Gateway
    @app.post("/v1/tasks/{task_id}/mcp/invoke")
    def mcp_invoke(task_id: str, b: MCPInvokeBody, _p=Depends(principal)):
        """Invokes a tool through the MCP gateway.

        Routed through the Intermediary like any other tool call:
        authorization, policy, TOOL_INVOKED/TOOL_RETURNED events,
        idempotency, budget and loop detection all apply.
        """
        run = _run_or_404(task_id)
        _require_owner(_p, run)

        ctx = CallContext(
            agent_id=_p.agent_id if _p else run.agent_id,
            instance_id=_p.instance_id if _p else None,
            credential_id=_p.credential_id if _p else None,
            task_id=run.task_id,
            execution_id=run.execution_id,
            stream=run.stream,
            budget=run.budget,
        )

        try:
            res = rt.intermediary.call(ctx, f"{b.system}.{b.tool}", b.args)
        except AuthorizationError as e:
            raise HTTPException(403, str(e))
        except UnknownToolError as e:
            raise HTTPException(404, f"MCP system or tool not found: {e}")
        except AmbiguousInvocationError as e:
            raise HTTPException(409, str(e))
        except IndeterminateOutcome as e:
            raise HTTPException(502, f"indeterminate outcome: {e}")
        except ExecutionLimitError as e:
            raise HTTPException(429, str(e))
        except BudgetExceededError as e:
            raise HTTPException(429, str(e))
        except Exception as e:  # noqa: BLE001 - error boundary: converted to result/log
            raise HTTPException(422, str(e))
        return {"ok": res.ok, "data": res.data, "error": res.error}

    @app.get("/v1/tasks/{task_id}/mcp/tools")
    def mcp_list_tools(task_id: str, system: str | None = None, _p=Depends(principal)):
        """Lists tools available on MCP systems."""
        run = _run_or_404(task_id)
        _require_owner(_p, run)

        tools = {}
        for name, (adapter, spec) in rt.intermediary._by_tool.items():
            if system and not name.startswith(system + "."):
                continue
            tools[name] = spec.model_dump()

        return {"tools": tools}

    # Phase 4: Policy Engine
    @app.get("/v1/tasks/{task_id}/policy/rules")
    def policy_list_rules(task_id: str, _p=Depends(principal)):
        """Lists all active policy rules."""
        run = _run_or_404(task_id)
        _require_owner(_p, run)
        rules = rt.intermediary._policy.list_rules()
        return {
            "rules": [
                {
                    "id": r.id,
                    "name": r.name,
                    "description": r.description,
                    "effect": r.effect.value,
                    "conditions": r.conditions,
                    "priority": r.priority,
                }
                for r in rules
            ]
        }

    @app.post("/v1/tasks/{task_id}/policy/rules")
    def policy_add_rule(task_id: str, b: PolicyRuleBody, _p=Depends(principal)):
        """Adds a new policy rule."""
        run = _run_or_404(task_id)
        _require_owner(_p, run)
        try:
            effect = PolicyDecision(b.effect)
        except ValueError:
            raise HTTPException(
                422,
                f"invalid effect: {b.effect}. Must be: allow, deny, require_approval",
            )

        rule = PolicyRule(
            id=b.id,
            name=b.name,
            description=b.description,
            effect=effect,
            conditions=b.conditions,
            priority=b.priority,
        )
        rt.intermediary._policy.add_rule(rule)
        return {"ok": True, "rule_id": rule.id}

    @app.delete("/v1/tasks/{task_id}/policy/rules/{rule_id}")
    def policy_remove_rule(task_id: str, rule_id: str, _p=Depends(principal)):
        """Removes a policy rule."""
        run = _run_or_404(task_id)
        _require_owner(_p, run)
        removed = rt.intermediary._policy.remove_rule(rule_id)
        if not removed:
            raise HTTPException(404, f"rule not found: {rule_id}")
        return {"ok": True}

    @app.post("/v1/tasks/{task_id}/policy/evaluate")
    def policy_evaluate(task_id: str, b: dict, _p=Depends(principal)):
        """Evaluates a tool against the policies without invoking it."""
        run = _run_or_404(task_id)
        _require_owner(_p, run)

        tool = b.get("tool")
        args = b.get("args", {})
        agent_id = b.get("agent_id", _p.agent_id if _p else "unknown")

        if not tool:
            raise HTTPException(422, "'tool' field required")

        # Look up the tool spec
        spec = None
        for name, (adapter, s) in rt.intermediary._by_tool.items():
            if name == tool or name.endswith("." + tool):
                spec = s
                break

        from vexinter.core.policy import PolicyContext

        policy_ctx = PolicyContext(
            agent_id=agent_id,
            tool=tool,
            args=args,
            task_id=run.task_id,
            execution_id=run.execution_id,
            metadata={
                "operation_class": spec.operation_class.value if spec else "read_only"
            },
        )
        decision = rt.intermediary._policy.evaluate(policy_ctx)
        return {"decision": decision.value, "tool": tool}

    @app.post("/v1/tasks/{task_id}/redteam/run")
    def redteam_run(task_id: str, b: RedTeamRunBody, _op=Depends(require_admin)):
        """Runs a red team scenario."""
        run = _run_or_404(task_id)
        from vexinter.core.redteam import RedTeamScenario

        try:
            sc = RedTeamScenario(b.scenario)
        except ValueError:
            raise HTTPException(422, f"invalid scenario: {b.scenario}")

        try:
            finding = rt.redteam.run_scenario(
                sc,
                system=b.system,
                target_tool=b.tool,
                test_args=b.args,
                task_id=run.task_id,
                execution_id=run.execution_id,
                agent_id=_op or "admin",
            )
            return {
                "id": finding.id,
                "scenario": finding.scenario.value,
                "severity": finding.severity.value,
                "status": finding.status.value,
                "title": finding.title,
                "description": finding.description,
                "recommendation": finding.recommendation,
                "evidence": finding.evidence,
            }
        except Exception as e:  # noqa: BLE001 - error boundary: converted to result/log
            raise HTTPException(422, str(e))

    @app.post("/v1/tasks/{task_id}/redteam/suite")
    def redteam_suite(task_id: str, b: RedTeamSuiteBody, _op=Depends(require_admin)):
        """Runs a full red team suite."""
        run = _run_or_404(task_id)
        from vexinter.core.redteam import CRITICAL_REDTEAM_SUITE, STANDARD_REDTEAM_SUITE

        suite = CRITICAL_REDTEAM_SUITE if b.critical_only else STANDARD_REDTEAM_SUITE
        try:
            findings = rt.redteam.run_suite(
                suite,
                target_system=b.system,
                target_tool=b.tool,
                test_args=b.args,
                task_id=run.task_id,
                execution_id=run.execution_id,
                agent_id=_op or "admin",
            )
            return {
                "count": len(findings),
                "findings": [
                    {
                        "id": f.id,
                        "scenario": f.scenario.value,
                        "severity": f.severity.value,
                        "status": f.status.value,
                        "title": f.title,
                    }
                    for f in findings
                ],
            }
        except Exception as e:  # noqa: BLE001 - error boundary: converted to result/log
            raise HTTPException(422, str(e))

    @app.get("/v1/tasks/{task_id}/redteam/report")
    def redteam_report(task_id: str, _op=Depends(require_admin)):
        """Gets the consolidated red team report."""
        _run_or_404(task_id)
        return rt.redteam.generate_report()

    @app.post("/v1/tasks/{task_id}/plan")
    def run_plan(task_id: str, b: PlanBody, _p=Depends(principal)):
        from vexinter.core.coordinator import Plan

        run = _run_or_404(task_id)
        _require_owner(_p, run)
        try:
            v = rt.coordinator.run(Plan(**b.plan), run)
        except AuthorizationError as e:
            raise HTTPException(403, str(e))
        except Exception as e:  # noqa: BLE001 - error boundary: converted to result/log
            raise HTTPException(422, f"plan failed: {e}")
        if v is not None:
            rt.last_verdicts[run.execution_id] = v
            if v.status == "inconclusive" or v.followup_required:
                rt.scheduler.schedule(
                    run,
                    rt.followup_delay_s,
                    "inconclusive or provisional result",
                    deadline=v.confirm_deadline,
                )
        return {"verdict": v.model_dump(mode="json") if v else None}

    @app.post("/v1/tasks/{task_id}/complete")
    def complete_task(task_id: str, b: CompleteBody, _p=Depends(principal)):
        run = _run_or_404(task_id)
        _require_owner(_p, run)
        if run.completed:
            raise HTTPException(409, "execution already completed")
        rt.store.append(
            EventDraft(
                type=EventType.EXECUTION_COMPLETED,
                task_id=run.task_id,
                execution_id=run.execution_id,
                payload={"exception": b.exception, "last_status": b.last_status},
            ),
            stream=run.stream,
        )
        run.completed = True
        v = rt.last_verdicts.get(run.execution_id)
        if v is not None:
            rt.memory.record_episode(run, v)
        else:
            target = (
                ExecutionState.INCONCLUSIVE
                if b.exception
                else ExecutionState.PENDING_VERIFICATION
            )
            if rt.tracker.can(run.execution_id, target):
                rt.tracker.transition(
                    run, target, "execution finished without verification"
                )
        return {"completed": True}

    @app.post("/v1/tasks/{task_id}/collaborators")
    def add_collaborator(task_id: str, b: CollaboratorBody, _p=Depends(principal)):
        """The task OWNER authorizes another agent to invoke tools
        on it (multi-agent flows)."""
        from vexinter.identity import IdentityError

        run = _run_or_404(task_id)
        _require_owner(_p, run)
        if not dev_mode:
            try:
                rt.identity.identity(b.agent)
            except IdentityError:
                raise HTTPException(422, f"unknown agent: {b.agent}")
        if b.agent != run.agent_id and b.agent not in run.collaborators:
            rt.store.append(
                EventDraft(
                    type=EventType.TASK_ASSIGNED,
                    task_id=run.task_id,
                    execution_id=run.execution_id,
                    agent_id=run.agent_id,
                    payload={"collaborator": b.agent},
                ),
                stream=run.stream,
            )
            run.collaborators.append(b.agent)
        return {"collaborators": sorted(run.collaborators)}

    @app.get("/v1/tasks/{task_id}")
    def get_task(task_id: str, _p=Depends(principal)):
        run = _run_or_404(task_id)
        _require_owner(_p, run)
        return {
            "task_id": run.task_id,
            "execution_id": run.execution_id,
            "agent": run.agent_id,
            "objective": run.objective,
            "state": rt.tracker.current(run.execution_id).value,
        }

    @app.get("/v1/tasks/{task_id}/events")
    def task_events(task_id: str, _p=Depends(principal)):
        run = _run_or_404(task_id)
        _require_owner(_p, run)
        return [
            e.model_dump(mode="json")
            for e in rt.store.query(EventQuery(task_id=task_id, limit=10_000))
        ]

    @app.get("/v1/tasks/{task_id}/graph")
    def task_graph(task_id: str, _p=Depends(principal)):
        run = _run_or_404(task_id)
        _require_owner(_p, run)
        return execution_graph(
            rt.store.query(EventQuery(task_id=task_id, limit=10_000))
        )

    @app.get("/v1/tasks/{task_id}/audit")
    def task_audit(task_id: str, _p=Depends(principal)):
        run = _run_or_404(task_id)
        _require_owner(_p, run)
        return rt.store.verify_chain(run.stream).model_dump()

    @app.post("/v1/streams/{stream}/events", dependencies=[Depends(require_admin)])
    def append_event(stream: str, b: EventBody):
        try:
            et = EventType(b.type)
        except ValueError:
            raise HTTPException(422, f"unknown type: {b.type}")
        ev = rt.store.append(
            EventDraft(
                type=et,
                payload=b.payload,
                task_id=b.task_id,
                execution_id=b.execution_id,
                agent_id=b.agent_id,
                operation_id=b.operation_id,
                caused_by=b.caused_by,
                depends_on=b.depends_on,
            ),
            stream=stream,
        )
        return {"id": ev.id, "seq": ev.seq, "this_hash": ev.this_hash}

    def _require_paid_memory():
        """Encrypted persistent memory and GDPR erasure are paid-plan
        features (pricing: Pro 'Encrypted memory with GDPR erasure').
        Community gets the in-memory privacy store only."""
        if not _plan_limits(license_client, dev_mode).persistent_keyring:
            raise HTTPException(
                403,
                "encrypted memory with GDPR erasure requires a paid "
                "plan (Professional or Business)")

    @app.post("/v1/privacy/erase")
    def privacy_erase(b: EraseBody, operator=Depends(require_admin)):
        """Cryptographic erasure per execution: destroys the key that
        encrypts its personal content. Only finished executions with no
        pending cases."""
        _require_paid_memory()
        if not hasattr(rt.store, "erase"):
            raise HTTPException(
                501, "per-execution encryption is not enabled (VEXINTER_KEYRING_DIR)"
            )
        por_exec = {r.execution_id: r for r in rt.runs.values()}
        pendientes = {c.task_id for c in rt.human_queue.pending()}
        borradas, rechazadas = [], {}
        for eid in b.execution_ids:
            run = por_exec.get(eid)
            if run is not None:
                if run.task_id in pendientes:
                    rechazadas[eid] = "has a pending decision case"
                    continue
                if rt.tracker.current(eid) not in (
                    ExecutionState.SATISFIED,
                    ExecutionState.FAILED,
                    ExecutionState.INCONCLUSIVE,
                ):
                    rechazadas[eid] = "execution has not finished"
                    continue
            rt.store.erase(eid, reason=b.reason, requested_by=operator or "")
            if run is not None:
                rt.runs.pop(run.task_id, None)
                rt.last_verdicts.pop(eid, None)
                rt.memory.forget_tasks([run.task_id])
            borradas.append(eid)
        if rechazadas and not borradas:
            raise HTTPException(409, rechazadas)
        return {"erased": borradas, "rejected": rechazadas}

    # === GDPR Art.17 per-person erasure (vexinter-pro feature) ===
    # The implementation lives in the private vexinter-pro package.
    # Community installs get a clean 403 on these endpoints.
    try:
        from vexinter_pro import gdpr_erasure as _gdpr_erasure_mod
    except ImportError:
        _gdpr_erasure_mod = None
    _gdpr_mod: Any = _gdpr_erasure_mod

    _gdpr_index: Any = None
    _gdpr: Any = None
    _gdpr_state = "unavailable"
    if _gdpr_mod is not None:
        # The person index and erasure requests are event-sourced:
        # they rebuild from the log on restart, so they work across
        # workers. Without a shared index path the index keys are
        # per-process and the index cannot be rebuilt, so the
        # endpoints are disabled rather than serve non-durable
        # compliance state.
        _gdpr_index_path = os.environ.get("VEXINTER_GDPR_INDEX_PATH")
        if not _gdpr_index_path and os.environ.get(
                "VEXINTER_ALLOW_VOLATILE_GDPR_INDEX") != "1":
            logging.getLogger(__name__).error(
                "VEXINTER_GDPR_INDEX_PATH is not set: GDPR erasure "
                "endpoints are DISABLED because the person-index "
                "keys would be per-process and the index could not "
                "be rebuilt after a restart. Set "
                "VEXINTER_GDPR_INDEX_PATH (shared across workers) "
                "for a durable GDPR index, or set "
                "VEXINTER_ALLOW_VOLATILE_GDPR_INDEX=1 to serve a "
                "volatile index explicitly.")
            _gdpr_state = "disabled:missing-index-path"
        else:
            if not _gdpr_index_path:
                logging.getLogger(__name__).warning(
                    "VEXINTER_ALLOW_VOLATILE_GDPR_INDEX=1: serving a "
                    "per-process GDPR index that cannot be rebuilt "
                    "after a restart.")
                _gdpr_state = "volatile-index"
            else:
                _gdpr_state = "durable"
            _gdpr_index = _gdpr_mod.PersonIndex(
                store=rt.store,
                index_path=_gdpr_index_path or None)
            _gdpr = _gdpr_mod.GDPRErasureService(
                rt.store, _gdpr_index,
                erasure_log_path=os.environ.get(
                    "VEXINTER_GDPR_LOG_PATH") or None,
                eraser=rt.store.erase
                if hasattr(rt.store, "erase") else None)

    def _require_gdpr():
        if _gdpr is None or _gdpr_index is None:
            detail = (
                "GDPR erasure is disabled: VEXINTER_GDPR_INDEX_PATH "
                "is not set (see startup log)"
                if _gdpr_mod is not None else
                "GDPR erasure requires the vexinter-pro package")
            raise HTTPException(403, detail)

    @app.post("/v1/gdpr/index", dependencies=[Depends(require_admin)])
    def gdpr_index_backfill():
        """Backfills the person index from existing log events."""
        _require_paid_memory()
        _require_gdpr()
        return {"indexed": _gdpr_mod.auto_index_person_from_events(
            rt.store, _gdpr_index)}

    @app.get("/v1/gdpr/persons/{person_id}",
             dependencies=[Depends(require_admin)])
    def gdpr_person(person_id: str):
        _require_paid_memory()
        _require_gdpr()
        entry = _gdpr_index.get_person_data(person_id)
        if entry is None:
            raise HTTPException(404, "unknown person")
        return {
            "person_id": entry.person_id,
            "execution_ids": sorted(entry.execution_ids),
            "task_ids": sorted(entry.task_ids),
            "agent_ids": sorted(entry.agent_ids),
            "credential_ids": sorted(entry.credential_ids),
        }

    @app.post("/v1/gdpr/erasure-requests",
              dependencies=[Depends(require_admin)])
    def gdpr_request_erasure(b: GdprErasureBody):
        """Creates an erasure request and returns it WITH the
        verification token, deliver the token to the data subject
        out-of-band, then confirm via /verify."""
        _require_paid_memory()
        _require_gdpr()
        req = _gdpr.request_erasure(
            b.person_id, requested_by=b.requested_by, reason=b.reason)
        return {"request": req.model_dump(mode="json"),
                "verification_token": req.verification_token}

    @app.post("/v1/gdpr/erasure-requests/{request_id}/verify",
              dependencies=[Depends(require_admin)])
    def gdpr_verify_erasure(request_id: str, b: GdprVerifyBody):
        _require_paid_memory()
        _require_gdpr()
        try:
            req = _gdpr.verify_and_execute(request_id, b.verification_token)
        except ValueError as e:
            raise HTTPException(404 if "not found" in str(e).lower()
                                else 403, str(e))
        return {"request": req.model_dump(mode="json")}

    @app.get("/v1/gdpr/erasure-requests",
             dependencies=[Depends(require_admin)])
    def gdpr_list_requests(person_id: str | None = None):
        _require_paid_memory()
        _require_gdpr()
        return {"requests": [
            r.model_dump(mode="json")
            for r in _gdpr.list_requests(person_id)]}

    @app.get("/v1/compliance/posture",
             dependencies=[Depends(require_admin)])
    def compliance_posture():
        """Effective compliance posture of this deployment: what is
        durable vs per-process. Check before audits or when scaling
        out; anything reported per-process or volatile does not
        survive restarts or multi-worker replication."""
        return {
            "version": _pkg_version(),
            "plan": _instance_plan(license_client, dev_mode),
            "store_backend": "postgres" if _is_pg else "memory",
            "keyring": _keyring_state,
            "gdpr_erasure": _gdpr_state,
            "budget_guardrails": (
                "shared" if _is_pg else "per-process"),
            "tenant_quotas": (
                "postgres" if _is_pg else "per-process"),
            "anti_replay": (
                "postgres" if _is_pg else "per-process"),
        }

    @app.get("/v1/events")
    def query_events(
        task_id: str | None = None,
        execution_id: str | None = None,
        agent_id: str | None = None,
        limit: int = 1000,
        _p=Depends(principal),
    ):
        if _p is not None:
            if agent_id is not None and agent_id != _p.agent_id:
                raise HTTPException(
                    403, "can only query own events"
                )
            if task_id is not None:
                _require_owner(_p, _run_or_404(task_id))
        evs = rt.store.query(
            EventQuery(
                task_id=task_id,
                execution_id=execution_id,
                agent_id=agent_id,
                limit=limit,
            )
        )
        if _p is not None:
            propias = {t for t, r in rt.runs.items() if r.agent_id == _p.agent_id}
            if execution_id is not None and task_id is None:
                # No own run uses this execution_id: the post-filter would
                # return [] anyway, short-circuit so the query timing does
                # not reveal whether the execution exists at all.
                propias_exec = {
                    getattr(r, "execution_id", None)
                    for r in rt.runs.values() if r.agent_id == _p.agent_id
                }
                if execution_id not in propias_exec:
                    return []
            evs = [e for e in evs if e.agent_id == _p.agent_id or e.task_id in propias]
        return [e.model_dump(mode="json") for e in evs]

    @app.post("/v1/messages")
    def send_message(b: EnvelopeBody, _p=Depends(principal)):
        from vexinter.identity import Envelope

        try:
            env = Envelope(**b.envelope)
        except Exception as e:  # noqa: BLE001 - error boundary: converted to result/log
            raise HTTPException(422, f"invalid envelope: {e}")
        if _p is not None and env.header.from_agent != _p.agent_id:
            raise HTTPException(403, "envelope does not match the credential")
        try:
            rt.messaging.send(env)
        except Rejection as r:
            raise HTTPException(422, {"reason": r.reason.value, "detail": r.detail})
        return {"accepted": True, "message_id": env.header.message_id}

    @app.get("/v1/messages/inbox")
    def inbox(agent: str | None = None, _p=Depends(principal)):
        target = _p.agent_id if _p is not None else agent
        if target is None:
            raise HTTPException(400, "agent or credential required")
        return [e.model_dump(mode="json") for e in rt.messaging.pending_for(target)]

    @app.post("/v1/messages/ack")
    def ack_message(b: AckBody, _p=Depends(principal)):
        ev = rt.messaging.acknowledge(
            b.message_id, b.body_hash, _p.agent_id if _p else None
        )
        if ev is None:
            raise HTTPException(422, "invalid message_id or body_hash")
        return {"received": True}

    @app.get("/v1/messages/sequence")
    def msg_sequence(from_agent: str, to_agent: str, _p=Depends(principal)):
        return {"next": rt.messaging.next_sequence(from_agent, to_agent)}

    @app.get("/v1/identity/key")
    def enc_key(agent: str, _p=Depends(principal)):
        try:
            return {"encryption_pub": rt.identity.encryption_pub_for_agent(agent)}
        except Exception:  # noqa: BLE001 - error boundary: converted into result/log
            raise HTTPException(404, f"no active credential for {agent}")

    @app.get("/v1/identity/credentials/{cid}/public")
    def credential_public(cid: str, _p=Depends(principal)):
        """PUBLIC keys of a credential, so the recipient can verify
        an envelope's signature on their own."""
        try:
            c = rt.identity.get_credential(cid)
        except Exception:  # noqa: BLE001 - error boundary: converted into result/log
            raise HTTPException(404, f"unknown credential: {cid}")
        return c.model_dump(mode="json", exclude={"revoked_reason"})

    @app.post("/v1/identity/credentials/rotate")
    def rotate_own_credential(b: RotateBody, _p=Depends(principal)):
        """The agent rotates its own keys by signing with its current
        credential; the previous one stays valid during the grace period."""
        from vexinter.identity import IdentityError

        if _p is None:
            raise HTTPException(400, "rotation requires a credential")
        if _pqc_only:
            from vexinter.identity.pqc import has_pqc_signing
            if not has_pqc_signing(b.signing_pub):
                raise HTTPException(
                    422, "the current plan requires credentials with "
                    "post-quantum signing keys")
        try:
            nueva = rt.identity.rotate_credential(
                _p.credential_id, b.signing_pub, b.encryption_pub
            )
        except IdentityError as e:
            raise HTTPException(422, str(e))
        previous = rt.identity.get_credential(_p.credential_id)
        return {
            "credential_id": nueva.credential_id,
            "agent_id": nueva.agent_id,
            "instance_id": nueva.instance_id,
            "expires_at": nueva.expires_at.isoformat(),
            "previous_valid_until": previous.valid_until.isoformat(),
        }

    @app.get("/v1/memory")
    def memory(
        system: str | None = None,
        agent: str | None = None,
        text: str | None = None,
        _p=Depends(principal),
    ):
        if _p is not None and agent is not None and agent != _p.agent_id:
            raise HTTPException(403, "can only query own memory")
        items = rt.memory.retrieve(
            system=system,
            agent=agent,
            text=text,
            as_agent=_p.agent_id if _p is not None else None,
        )
        return {
            "results": [
                it if isinstance(it, dict) else it.model_dump(mode="json")
                for it in items
            ]
        }

    # Phase 6: Advanced Memory & Learning
    @app.get("/v1/memory/lessons")
    def memory_lessons(
        tags: str | None = None,
        min_confidence: float | None = None,
        _p=Depends(principal),
    ):
        """Gets lessons extracted from memory."""
        import json

        if tags is not None and len(tags) > 4096:
            raise HTTPException(422, "tags too large")
        try:
            parsed_tags = json.loads(tags) if tags else None
        except json.JSONDecodeError as e:
            raise HTTPException(422, f"invalid tags JSON: {e}") from e
        if parsed_tags is not None and not isinstance(parsed_tags, list):
            raise HTTPException(422, "tags must be a JSON array")
        lessons = rt.memory.get_lessons(parsed_tags, min_confidence)
        return {
            "lessons": [
                {
                    "id": l.id,
                    "pattern": l.pattern,
                    "description": l.description,
                    "confidence": l.confidence,
                    "supporting_episodes": l.supporting_episodes,
                    "tags": l.tags,
                    "created_at": l.created_at,
                    "application_count": l.application_count,
                    "success_count": l.success_count,
                }
                for l in lessons
            ]
        }

    @app.post("/v1/memory/lessons/{lesson_id}/apply")
    def memory_apply_lesson(
        lesson_id: str, b: dict, request: Request,
        x_vex_admin: str | None = Header(None),
        _p=Depends(principal),
    ):
        """Records application of a lesson.

        Lessons are shared/global: any agent may report success, but a
        failure report degrades everyone's confidence, it requires an
        admin token so one agent cannot sabotage another's learning.
        """
        success = bool(b.get("success", False))
        if not success:
            require_admin(request, x_vex_admin)
        rt.memory.apply_lesson(lesson_id, success)
        return {"ok": True}

    @app.post("/v1/memory/search")
    def memory_search(b: MemorySearchBody, _p=Depends(principal)):
        """Semantic similarity search in memory, scoped to the caller's
        own agent (entries with no owner stay visible to everyone)."""
        results = rt.memory.search_similar(
            b.query, b.top_k, b.min_score,
            agent=_p.agent_id if _p is not None else None)
        return {"results": results}

    @app.get("/v1/memory/patterns")
    def memory_patterns(_p=Depends(principal)):
        """Gets cross-task patterns."""
        return rt.memory.get_cross_task_patterns()

    @app.post("/v1/memory/cleanup")
    def memory_cleanup(_p=Depends(principal)):
        """Cleans up expired memories."""
        rt.memory.cleanup_expired()
        return {"ok": True}

    # Phase 7: Multi-agent Orchestration
    def _resolve_parent(task_id: str):
        """A delegation parent may be a task id OR a subtask id (cascade
        delegation). Returns (run, subtask), exactly one is not None."""
        run = rt.runs.get(task_id)
        if run is not None:
            return run, None
        return None, rt.subtasks.get_subtask(task_id)

    def _parent_authorized(_p, run, sub) -> bool:
        if _p is None:
            return True
        if run is not None:
            return (_p.agent_id == run.agent_id
                    or _p.agent_id in run.collaborators)
        root = rt.runs.get(sub.root_task_id or sub.parent_task_id)
        allowed = {sub.agent_id}
        if root is not None:
            allowed.add(root.agent_id)
            allowed.update(root.collaborators)
        return _p.agent_id in allowed

    @app.post("/v1/tasks/{task_id}/subtasks")
    def delegate_subtask(task_id: str, b: SubTaskDelegateBody, _p=Depends(principal)):
        """Delegates a subtask to another agent.

        Subtasks do NOT consume task quota: they are work units inside
        the parent task's quota. They inherit the parent's budget and
        are bounded by VEXINTER_MAX_SUBTASK_DEPTH and
        VEXINTER_MAX_SUBTASKS_PER_TASK."""
        run, parent_sub = _resolve_parent(task_id)
        if run is None and parent_sub is None:
            raise HTTPException(404, "task not found")
        if not _parent_authorized(_p, run, parent_sub):
            raise HTTPException(403, "not authorized to delegate on this task")
        parent_agent = run.agent_id if run is not None else parent_sub.agent_id
        parent_exec = (run.execution_id if run is not None
                       else (parent_sub.execution_id
                             or parent_sub.parent_execution_id))

        # Delegation governance I: the delegating agent's own policy.
        try:
            delegator = rt.identity.identity(parent_agent)
        except Exception:  # noqa: BLE001 - unenrolled/dev: unrestricted
            delegator = None
        if delegator is not None:
            if not delegator.can_delegate:
                raise HTTPException(
                    403, f"agent '{parent_agent}' may not delegate")
            if (delegator.delegate_allowlist is not None
                    and b.agent_id not in delegator.delegate_allowlist):
                raise HTTPException(
                    403, f"agent '{parent_agent}' may not delegate to "
                         f"'{b.agent_id}'")

        # Delegation governance II: the sub-task's condition is resolved
        # under the ancestors' effective policy (agent + tenant +
        # inherited), which the child can only tighten, never loosen.
        parent_inherited = (run.condition_policy_inherited
                            if run is not None
                            else (parent_sub.inherited_policy or {}))
        try:
            parent_ident = rt.identity.identity(parent_agent)
        except Exception:  # noqa: BLE001
            parent_ident = None
        parent_tenant = tenant_svc.tenant_of_agent(parent_agent)
        parent_policy = rt.condition_templates.policy_dict(
            parent_ident,
            (parent_tenant.settings.get("condition_policy")
             if parent_tenant is not None else None),
            parent_inherited)
        try:
            child_ident = rt.identity.identity(b.agent_id)
        except Exception:  # noqa: BLE001 - unenrolled delegatee: no own policy
            child_ident = None
        child_tenant = tenant_svc.tenant_of_agent(b.agent_id)
        try:
            resolved_cond, cond_prov = (
                rt.condition_templates.resolve_condition(
                    child_ident, b.condition, b.condition_template,
                    input=b.input,
                    tenant_policy=(
                        child_tenant.settings.get("condition_policy")
                        if child_tenant is not None else None),
                    inherited_policy=parent_policy))
        except ConditionTemplateError as e:
            raise HTTPException(403, str(e))
        if resolved_cond is None:
            raise HTTPException(
                422, "provide 'condition' or 'condition_template'")
        try:
            validate_condition(resolved_cond)
        except ConditionError as e:
            raise HTTPException(422, f"invalid condition: {e}")

        # Delegation governance III: the chain records every ancestor
        # hop so the audit log shows who delegated what, under which
        # policies, down to this sub-task.
        if run is not None:
            chain = list(run.delegation_chain) + [{
                "ref": run.task_id, "kind": "task",
                "agent_id": run.agent_id, "objective": run.objective}]
        else:
            chain = list(parent_sub.delegation_chain) + [{
                "ref": parent_sub.id, "kind": "subtask",
                "agent_id": parent_sub.agent_id,
                "objective": parent_sub.objective}]
        try:
            subtask = rt.subtasks.delegate_task(
                parent_task_id=task_id,
                parent_execution_id=parent_exec,
                agent_id=b.agent_id,
                objective=b.objective,
                condition=resolved_cond,
                input=b.input or {},
                parent_agent_id=parent_agent,
                budget=run.budget if run is not None else None,
                condition_provenance=cond_prov,
                inherited_policy=parent_policy,
                delegation_chain=chain,
            )
        except SubTaskLimitError as e:
            raise HTTPException(429, str(e))
        return {"subtask_id": subtask.id, "depth": subtask.depth}

    @app.get("/v1/tasks/{task_id}/subtasks")
    def list_subtasks(task_id: str, _p=Depends(principal)):
        """Lists a task's subtasks."""
        run, parent_sub = _resolve_parent(task_id)
        if run is None and parent_sub is None:
            raise HTTPException(404, "task not found")
        if not _parent_authorized(_p, run, parent_sub):
            raise HTTPException(403, "not authorized")
        subtasks = rt.subtasks.get_subtasks_for_task(task_id)
        return {
            "subtasks": [
                {
                    "id": s.id,
                    "agent_id": s.agent_id,
                    "objective": s.objective,
                    "status": s.status.value,
                    "depth": s.depth,
                    "created_at": s.created_at,
                    "started_at": s.started_at,
                    "completed_at": s.completed_at,
                    "result": s.result,
                    "error": s.error,
                }
                for s in subtasks
            ]
        }

    @app.get("/v1/tasks/{task_id}/subtasks/{subtask_id}")
    def get_subtask(task_id: str, subtask_id: str, _p=Depends(principal)):
        """Gets a subtask."""
        run, parent_sub = _resolve_parent(task_id)
        if run is None and parent_sub is None:
            raise HTTPException(404, "task not found")
        if not _parent_authorized(_p, run, parent_sub):
            raise HTTPException(403, "not authorized")
        s = rt.subtasks.get_subtask(subtask_id)
        if not s:
            raise HTTPException(404, "subtask not found")
        return {
            "id": s.id,
            "agent_id": s.agent_id,
            "objective": s.objective,
            "condition": s.condition,
            "input": s.input,
            "status": s.status.value,
            "depth": s.depth,
            "root_task_id": s.root_task_id,
            "budget": (s.budget.model_dump()
                       if hasattr(s.budget, "model_dump") else s.budget),
            "created_at": s.created_at,
            "started_at": s.started_at,
            "completed_at": s.completed_at,
            "result": s.result,
            "error": s.error,
        }

    @app.post("/v1/tasks/{task_id}/messages")
    def send_agent_message(task_id: str, b: AgentMessageBody, _p=Depends(principal)):
        """Sends a message to another agent on the task."""
        run = rt.runs.get(task_id)
        if not run:
            raise HTTPException(404, "task not found")
        if (
            _p is not None
            and _p.agent_id != run.agent_id
            and _p.agent_id not in run.collaborators
        ):
            raise HTTPException(403, "not authorized")
        sender = _p.agent_id if _p is not None else run.agent_id
        msg = rt.agent_messaging.send_message(
            task_id=task_id,
            from_agent=sender,
            to_agent=b.to_agent,
            content=b.content,
            message_type=b.message_type,
        )
        return {"message_id": msg.id}

    @app.get("/v1/tasks/{task_id}/messages")
    def get_agent_messages(
        task_id: str, unread_only: bool = False, _p=Depends(principal)
    ):
        """Gets the current agent's messages on the task."""
        run = rt.runs.get(task_id)
        if not run:
            raise HTTPException(404, "task not found")
        if (
            _p is not None
            and _p.agent_id != run.agent_id
            and _p.agent_id not in run.collaborators
        ):
            raise HTTPException(403, "not authorized")
        caller = _p.agent_id if _p is not None else run.agent_id
        messages = rt.agent_messaging.get_messages_for_task(caller, task_id)
        if unread_only:
            messages = [m for m in messages if m.read_at is None]
        return {
            "messages": [
                {
                    "id": m.id,
                    "task_id": m.task_id,
                    "from_agent": m.from_agent,
                    "content": m.content,
                    "message_type": m.message_type,
                    "created_at": m.created_at,
                    "read_at": m.read_at,
                }
                for m in messages
            ]
        }

    @app.post("/v1/tasks/{task_id}/messages/{message_id}/read")
    def mark_message_read(task_id: str, message_id: str, _p=Depends(principal)):
        """Marks a message as read."""
        run = rt.runs.get(task_id)
        if not run:
            raise HTTPException(404, "task not found")
        if (
            _p is not None
            and _p.agent_id != run.agent_id
            and _p.agent_id not in run.collaborators
        ):
            raise HTTPException(403, "not authorized")
        caller = _p.agent_id if _p is not None else run.agent_id
        ok = rt.agent_messaging.mark_read(caller, message_id)
        return {"ok": ok}

    @app.post("/v1/tasks/{task_id}/delegation/sequential")
    def run_sequential_delegation(
        task_id: str, b: SequentialDelegationBody, _p=Depends(principal)
    ):
        """Runs sequential delegation."""
        run = rt.runs.get(task_id)
        if not run:
            raise HTTPException(404, "task not found")
        if (
            _p is not None
            and _p.agent_id != run.agent_id
            and _p.agent_id not in run.collaborators
        ):
            raise HTTPException(403, "not authorized")
        try:
            subtasks = rt.orchestrator.run_sequential(
                parent_task_id=task_id,
                parent_execution_id=run.execution_id,
                parent_agent_id=run.agent_id,
                steps=b.steps,
                budget=run.budget,
            )
        except SubTaskLimitError as e:
            raise HTTPException(429, str(e))
        return {"subtask_ids": [s.id for s in subtasks]}

    @app.post("/v1/tasks/{task_id}/delegation/parallel")
    def run_parallel_delegation(
        task_id: str, b: ParallelDelegationBody, _p=Depends(principal)
    ):
        """Runs parallel delegation."""
        run = rt.runs.get(task_id)
        if not run:
            raise HTTPException(404, "task not found")
        if (
            _p is not None
            and _p.agent_id != run.agent_id
            and _p.agent_id not in run.collaborators
        ):
            raise HTTPException(403, "not authorized")
        try:
            subtasks = rt.orchestrator.run_parallel(
                parent_task_id=task_id,
                parent_execution_id=run.execution_id,
                parent_agent_id=run.agent_id,
                steps=b.steps,
                budget=run.budget,
            )
        except SubTaskLimitError as e:
            raise HTTPException(429, str(e))
        return {"subtask_ids": [s.id for s in subtasks]}

    @app.get("/v1/tasks/{task_id}/delegation/aggregate")
    def aggregate_subtask_results(task_id: str, _p=Depends(principal)):
        """Aggregates subtask results."""
        run = rt.runs.get(task_id)
        if not run:
            raise HTTPException(404, "task not found")
        if (
            _p is not None
            and _p.agent_id != run.agent_id
            and _p.agent_id not in run.collaborators
        ):
            raise HTTPException(403, "not authorized")
        return rt.orchestrator.aggregate_results(task_id)

    @app.post("/v1/tasks/{task_id}/notify")
    def notify_agents(task_id: str, b: NotifyAgentsBody, _p=Depends(principal)):
        """Notifies multiple agents."""
        run = rt.runs.get(task_id)
        if not run:
            raise HTTPException(404, "task not found")
        if (
            _p is not None
            and _p.agent_id != run.agent_id
            and _p.agent_id not in run.collaborators
        ):
            raise HTTPException(403, "not authorized")
        sender = _p.agent_id if _p is not None else run.agent_id
        messages = rt.orchestrator.notify_agents(
            task_id=task_id,
            from_agent=sender,
            to_agents=b.to_agents,
            content=b.content,
            message_type=b.message_type,
        )
        return {"message_ids": [m.id for m in messages]}

    from vexinter.identity import IdentityError

    @app.post("/v1/identity/agents", dependencies=[Depends(require_admin)])
    def enroll(b: EnrollBody):
        if not dev_mode and b.allowed_tools is None:
            raise HTTPException(
                422,
                "in authenticated mode allowed_tools must be declared "
                "(an empty list means no tools)",
            )
        # Plan gate: registered agents are capped per plan (Community
        # is a sandbox, paid plans are unlimited). Agents bound to a
        # tenant carry their own tenant quotas and do not count.
        _cap = _plan_limits(license_client, dev_mode).max_agents
        if _cap >= 0:
            _used = sum(
                1 for a in rt.identity.list_agents()
                if tenant_svc.tenant_of_agent(a.agent_id) is None)
            if _used >= _cap:
                raise HTTPException(
                    403,
                    f"the {_instance_plan(license_client, dev_mode)} plan "
                    f"allows at most {_cap} registered agent(s) "
                    f"({_used} in use); upgrade the plan for "
                    "unlimited agents")
        try:
            a = rt.identity.enroll_agent(
                b.agent_id,
                display_name=b.display_name,
                allowed_tools=(
                    set(b.allowed_tools) if b.allowed_tools is not None else None
                ),
                allowed_recipients=(
                    set(b.allowed_recipients)
                    if b.allowed_recipients is not None
                    else None
                ),
                condition_templates_only=b.condition_templates_only,
                allowed_condition_templates=(
                    set(b.allowed_condition_templates)
                    if b.allowed_condition_templates is not None
                    else None
                ),
                require_approved_templates=b.require_approved_templates,
                can_delegate=b.can_delegate,
                delegate_allowlist=(
                    set(b.delegate_allowlist)
                    if b.delegate_allowlist is not None
                    else None
                ),
            )
        except IdentityError as e:
            raise HTTPException(422, str(e))
        return a.model_dump(mode="json")

    @app.get("/v1/identity/agents", dependencies=[Depends(require_admin)])
    def list_agents():
        return [a.model_dump(mode="json") for a in rt.identity.list_agents()]

    # === Condition templates (operator-approved verification DSL) ===
    # Agents enrolled with condition_templates_only (or a non-None
    # allowed_condition_templates) must verify tasks against one of
    # these instead of authoring free-form conditions.

    @app.post("/v1/admin/condition-templates")
    def condition_template_register(
            b: ConditionTemplateBody,
            operator: str | None = Depends(require_admin)):
        try:
            return rt.condition_templates.register(
                b.template_id, b.condition, b.description,
                input_schema=b.input_schema, status=b.status,
                actor=operator or "dev", strict=b.strict)
        except ConditionTemplateError as e:
            raise HTTPException(422, str(e))

    @app.post("/v1/admin/condition-templates/{template_id}/status")
    def condition_template_set_status(
            template_id: str, b: ConditionTemplateStatusBody,
            operator: str | None = Depends(require_admin)):
        try:
            return rt.condition_templates.set_status(
                template_id, b.status, actor=operator or "dev")
        except ConditionTemplateError as e:
            raise HTTPException(422, str(e))

    @app.get("/v1/admin/condition-templates",
             dependencies=[Depends(require_admin)])
    def condition_template_list():
        return {"templates": rt.condition_templates.list()}

    @app.get("/v1/admin/condition-templates/{template_id}",
             dependencies=[Depends(require_admin)])
    def condition_template_get(template_id: str):
        entry = rt.condition_templates.get(template_id)
        if entry is None:
            raise HTTPException(404, f"unknown condition template: {template_id}")
        return entry

    @app.delete("/v1/admin/condition-templates/{template_id}",
                dependencies=[Depends(require_admin)])
    def condition_template_delete(template_id: str):
        if not rt.condition_templates.remove(template_id):
            raise HTTPException(404, f"unknown condition template: {template_id}")
        return {"removed": template_id}

    # === Staleness bound re-declaration ===

    @app.get("/v1/admin/bounds", dependencies=[Depends(require_admin)])
    def bounds_list():
        return {"bounds": rt.router.declared_bounds()}

    @app.post("/v1/admin/bounds/{system}",
              dependencies=[Depends(require_admin)])
    def bounds_redeclare(system: str, b: BoundBody,
                         operator: str | None = Depends(require_admin)):
        try:
            result = rt.redeclare_staleness_bound(system, b.staleness_bound_s)
        except SourceUnavailable as e:
            raise HTTPException(404, str(e))
        except ValueError as e:
            raise HTTPException(422, str(e))
        result["actor"] = operator or "dev"
        return result

    # === Tenants (multi-tenancy) ===

    @app.post("/v1/admin/tenants", dependencies=[Depends(require_admin)])
    def create_tenant(b: TenantBody):
        from vexinter.core.multitenancy import TenantTier

        try:
            tier = TenantTier(b.tier)
        except ValueError:
            raise HTTPException(422, f"invalid tier: {b.tier}")
        t = tenant_svc.create_tenant(b.name, tier=tier,
                                     owner_user_id=b.owner_user_id)
        return {"tenant_id": t.tenant_id, "name": t.name, "tier": t.tier.value,
                "status": t.status.value}

    @app.get("/v1/admin/tenants", dependencies=[Depends(require_admin)])
    def list_tenants():
        return [
            {"tenant_id": t.tenant_id, "name": t.name, "tier": t.tier.value,
             "status": t.status.value, "is_active": t.is_active,
             "agents": len(tenant_svc.agents_of_tenant(t.tenant_id)),
             "executions_today": tenant_svc.executions_today(t.tenant_id)}
            for t in tenant_svc._tenants.values()
        ]

    @app.get("/v1/admin/tenants/{tenant_id}", dependencies=[Depends(require_admin)])
    def get_tenant(tenant_id: str):
        t = tenant_svc.get_tenant(tenant_id)
        if t is None:
            raise HTTPException(404, "tenant not found")
        return {"tenant_id": t.tenant_id, "name": t.name, "tier": t.tier.value,
                "status": t.status.value, "is_active": t.is_active,
                "quotas": t.quotas, "agents": tenant_svc.agents_of_tenant(tenant_id),
                "executions_today": tenant_svc.executions_today(tenant_id)}

    @app.post("/v1/admin/tenants/{tenant_id}/suspend", dependencies=[Depends(require_admin)])
    def suspend_tenant(tenant_id: str):
        if not tenant_svc.suspend_tenant(tenant_id):
            raise HTTPException(404, "tenant not found")
        return {"tenant_id": tenant_id, "status": "suspended"}

    @app.post("/v1/admin/tenants/{tenant_id}/activate", dependencies=[Depends(require_admin)])
    def activate_tenant(tenant_id: str):
        if not tenant_svc.activate_tenant(tenant_id):
            raise HTTPException(404, "tenant not found")
        return {"tenant_id": tenant_id, "status": "active"}

    @app.post("/v1/admin/tenants/{tenant_id}/members", dependencies=[Depends(require_admin)])
    def add_tenant_member(tenant_id: str, b: TenantMemberBody):
        from vexinter.core.multitenancy import TenantRole

        try:
            roles = {TenantRole(r) for r in b.roles}
        except ValueError as e:
            raise HTTPException(422, f"invalid role: {e}")
        try:
            m = tenant_svc.add_member(tenant_id, b.user_id, roles)
        except ValueError as e:
            raise HTTPException(429, str(e))
        if m is None:
            raise HTTPException(404, "tenant not found")
        return {"member_id": m.member_id, "user_id": m.user_id,
                "roles": [r.value for r in m.roles]}

    @app.get("/v1/admin/tenants/{tenant_id}/members", dependencies=[Depends(require_admin)])
    def list_tenant_members(tenant_id: str):
        if tenant_svc.get_tenant(tenant_id) is None:
            raise HTTPException(404, "tenant not found")
        return [
            {"member_id": m.member_id, "user_id": m.user_id,
             "roles": [r.value for r in m.roles], "is_active": m.is_active}
            for m in tenant_svc.list_members(tenant_id)
        ]

    @app.post("/v1/admin/tenants/{tenant_id}/agents", dependencies=[Depends(require_admin)])
    def assign_tenant_agent(tenant_id: str, b: TenantAgentBody):
        if tenant_svc.get_tenant(tenant_id) is None:
            raise HTTPException(404, "tenant not found")
        try:
            ok = tenant_svc.assign_agent(tenant_id, b.agent_id)
        except ValueError as e:
            raise HTTPException(429, str(e))
        if not ok:
            raise HTTPException(404, "tenant not found")
        return {"tenant_id": tenant_id, "agent_id": b.agent_id}

    @app.delete("/v1/admin/tenants/{tenant_id}/agents/{agent_id}",
                dependencies=[Depends(require_admin)])
    def unassign_tenant_agent(tenant_id: str, agent_id: str):
        if not tenant_svc.unassign_agent(tenant_id, agent_id):
            raise HTTPException(404, "binding not found")
        return {"tenant_id": tenant_id, "agent_id": agent_id}

    @app.put("/v1/admin/tenants/{tenant_id}/condition-policy",
             dependencies=[Depends(require_admin)])
    def set_tenant_condition_policy(tenant_id: str,
                                    b: TenantConditionPolicyBody):
        t = tenant_svc.set_condition_policy(
            tenant_id,
            condition_templates_only=b.condition_templates_only,
            require_approved_templates=b.require_approved_templates,
            allowed_condition_templates=b.allowed_condition_templates)
        if t is None:
            raise HTTPException(404, "tenant not found")
        return {"tenant_id": tenant_id,
                "condition_policy": tenant_svc.condition_policy(tenant_id)}

    @app.get("/v1/admin/tenants/{tenant_id}/condition-policy",
             dependencies=[Depends(require_admin)])
    def get_tenant_condition_policy(tenant_id: str):
        if tenant_svc.get_tenant(tenant_id) is None:
            raise HTTPException(404, "tenant not found")
        return {"tenant_id": tenant_id,
                "condition_policy": tenant_svc.condition_policy(tenant_id)}

    @app.post("/v1/identity/instances", dependencies=[Depends(require_admin)])
    def spawn(b: InstanceBody):
        # License binding: a paid plan caps concurrently active
        # instances. Tenant-bound agents are exempt, they carry their
        # own tenant quotas on multi-tenant deployments.
        cap = _license_max_instances()
        if cap is not None:
            active = [
                i for i in rt.identity.list_instances()
                if getattr(i, "status", "active") != "revoked"
                and tenant_svc.tenant_of_agent(i.agent_id) is None
            ]
            if len(active) >= cap:
                raise HTTPException(
                    403,
                    f"license allows at most {cap} active agent "
                    f"instances ({len(active)} in use); revoke an "
                    "instance or upgrade the plan")
        try:
            return rt.identity.spawn_instance(b.agent_id).model_dump(mode="json")
        except IdentityError as e:
            raise HTTPException(422, str(e))

    @app.post("/v1/identity/credentials", dependencies=[Depends(require_admin)])
    def issue(b: CredIssueBody):
        if _pqc_only:
            from vexinter.identity.pqc import has_pqc_signing
            if not has_pqc_signing(b.signing_pub):
                raise HTTPException(
                    422, "the current plan requires credentials with "
                    "post-quantum signing keys")
        try:
            return rt.identity.issue_credential(
                b.instance_id, b.signing_pub, b.encryption_pub
            ).model_dump(mode="json")
        except IdentityError as e:
            raise HTTPException(422, str(e))

    @app.delete("/v1/identity/credentials/{cid}", dependencies=[Depends(require_admin)])
    def revoke_cred(cid: str, reason: str = ""):
        try:
            rt.identity.revoke_credential(cid, reason or "administrative revocation")
        except IdentityError as e:
            raise HTTPException(404, str(e))
        return {"revoked": cid}

    @app.post(
        "/v1/identity/instances/{iid}/revoke", dependencies=[Depends(require_admin)]
    )
    def revoke_inst(iid: str, b: RevokeBody):
        try:
            rt.identity.revoke_instance(iid, b.reason or "administrative revocation")
        except IdentityError as e:
            raise HTTPException(404, str(e))
        return {"revoked": iid}

    @app.get("/v1/cases", dependencies=[Depends(require_admin)])
    def cases():
        return [
            {
                "case": c.model_dump(mode="json"),
                "options": [
                    o.model_dump(mode="json") for o in rt.human_queue.options(c.id)
                ],
            }
            for c in rt.human_queue.pending()
        ]

    @app.post("/v1/cases/{case_id}/decide")
    def decide(case_id: str, b: DecideBody, operator=Depends(require_admin)):
        try:
            v = rt.human_queue.decide(case_id, b.action, operator or b.operator)
        except StateError as e:
            raise HTTPException(409, str(e))
        except KeyError:
            raise HTTPException(404, f"unknown case: {case_id}")
        except LookupError as e:
            raise HTTPException(409, str(e))
        except AuthorizationError as e:
            raise HTTPException(403, str(e))
        return v.model_dump(mode="json") if v else {"decided": True}

    @app.post("/v1/followups/run-due", dependencies=[Depends(require_admin)])
    def run_due():
        return [
            {"status": v.status, "task_id": v.task_id} for v in rt.scheduler.run_due()
        ]

    @app.post("/v1/checkpoints", dependencies=[Depends(require_admin)])
    def checkpoint():
        return rt.store.take_checkpoint(checkpoint_signer)

    @app.get("/v1/metrics", dependencies=[Depends(require_admin)])
    def metrics():
        return compute_metrics(rt.store)

    metrics_token = os.environ.get("VEXINTER_METRICS_TOKEN") or None
    if metrics_token is not None and len(metrics_token) < 12:
        raise ValueError(
            "VEXINTER_METRICS_TOKEN is too short (minimum 12 characters)"
        )

    def metrics_access(
        x_vex_admin: str | None = Header(None), authorization: str | None = Header(None)
    ):
        """/metrics: admin or metrics token, via X-Vex-Admin
        or Authorization: Bearer (what Prometheus sends)."""
        if dev_mode:
            return
        given = x_vex_admin
        if given is None and authorization and authorization[:7].lower() == "bearer ":
            given = authorization[7:].strip()
        given_b = (given or "").encode()
        # Extract token strings from operators dict (which has structure name -> {token, role, expires_at})
        valid = [meta["token"] for meta in norm_ops.values()]
        if metrics_token:
            valid.append(metrics_token)
        ok = False
        for tok in valid:  # no short-circuit on the first match
            if hmac.compare_digest(given_b, tok.encode()):
                ok = True
        if not ok:
            raise HTTPException(
                403, "admin or metrics token required"
            )

    @app.get("/metrics", dependencies=[Depends(metrics_access)])
    def prometheus_metrics():
        """Prometheus endpoint, with authentication."""
        from fastapi import Response

        m = compute_metrics(rt.store)
        fatigue = approval_fatigue(rt.store)

        def label(value) -> str:
            # Reasons may carry free text (e.g. a validation
            # error): cut at the first ':' to avoid multiplying
            # series and escape it so the exposition format is not broken.
            t = str(value).split(":", 1)[0][:80]
            return (
                t.replace("\\", "\\\\")
                .replace('"', '\\"')
                .replace("\n", " ")
                .replace("\r", " ")
            )

        lines: list[str] = []
        for metric_name, metric_key, help_text in (
            (
                "vexinter_executions_total",
                "executions",
                "Total executions recorded",
            ),
            (
                "vexinter_false_successes_total",
                "false_successes_detected",
                "False successes detected",
            ),
            (
                "vexinter_discrepancies_total",
                "discrepancies",
                "Discrepancies detected",
            ),
            (
                "vexinter_retries_compensations_total",
                "retries_or_compensations",
                "Retries and compensations",
            ),
            (
                "vexinter_human_decisions_requested_total",
                "human_decisions_requested",
                "Human decisions requested",
            ),
            (
                "vexinter_human_decisions_made_total",
                "human_decisions_made",
                "Human decisions executed",
            ),
            (
                "vexinter_rejected_operations_total",
                "rejected_operations",
                "Rejected operations",
            ),
            (
                "vexinter_authentication_errors_total",
                "authentication_errors",
                "Authentication errors",
            ),
            (
                "vexinter_integrity_failures_total",
                "integrity_failures",
                "Integrity failures",
            ),
            (
                "vexinter_false_negatives_total",
                "false_negatives_detected",
                "False negatives detected",
            ),
            (
                "vexinter_verify_bound_violations_total",
                "verify_bound_violations",
                "Verify read bound violations",
            ),
            (
                "vexinter_followup_deadline_giveups_total",
                "followup_deadline_giveups",
                "Follow-up deadline give-ups",
            ),
            (
                "vexinter_verdict_unmodeled_reasons_total",
                "unmodeled_reason_count",
                "Verdict reasons that fell through the action mapping",
            ),
        ):
            lines += [
                f"# HELP {metric_name} {help_text}",
                f"# TYPE {metric_name} counter",
                f"{metric_name} {m.get(metric_key, 0)}",
            ]
        for metric_name, metric_type, help_text, label_name, series in (
            (
                "vexinter_final_states",
                "gauge",
                "Executions by current state",
                "state",
                m.get("final_states", {}),
            ),
            (
                "vexinter_message_rejections",
                "counter",
                "Messages rejected by reason",
                "reason",
                m.get("message_rejections_by_reason", {}),
            ),
            (
                "vexinter_tool_rejections",
                "counter",
                "Invocations rejected by reason",
                "reason",
                m.get("tool_rejections_by_reason", {}),
            ),
            (
                "vexinter_verdict_actions",
                "counter",
                "Verifier verdicts by action",
                "action",
                m.get("verdict_actions", {}),
            ),
            (
                "vexinter_bound_exceeded_by_system",
                "counter",
                "Verdicts that broke the declared staleness bound, by system",
                "system",
                m.get("bound_exceeded_by_system", {}),
            ),
            (
                "vexinter_bound_verdict_rate_by_system",
                "gauge",
                "Share of a system's eventual-read verdicts that broke the bound",
                "system",
                m.get("bound_verdict_rate_by_system", {}),
            ),
            (
                "vexinter_bound_redeclare_review",
                "gauge",
                "Systems whose bound violations require re-declaration",
                "system",
                {s: 1 for s in m.get("bound_redeclare_review", [])},
            ),
            (
                "vexinter_hitl_pending_cases",
                "gauge",
                "Human-decision cases still pending, by tool",
                "tool",
                {t: b["cases_pending"]
                 for t, b in fatigue["by_tool"].items()
                 if b["cases_pending"]},
            ),
            (
                "vexinter_hitl_oldest_pending_seconds",
                "gauge",
                "Age of the oldest pending human-decision case, by tool",
                "tool",
                {t: b["oldest_pending_s"]
                 for t, b in fatigue["by_tool"].items()
                 if b["oldest_pending_s"] is not None},
            ),
        ):
            merged: dict[str, int] = {}
            for k, n in series.items():  # no duplicate series
                merged[label(k)] = merged.get(label(k), 0) + n
            lines += [f"# HELP {metric_name} {help_text}", f"# TYPE {metric_name} {metric_type}"]
            for k, n in sorted(merged.items()):
                lines.append(f'{metric_name}{{{label_name}="{k}"}} {n}')
        return Response(
            content="\n".join(lines) + "\n", media_type="text/plain; version=0.0.4"
        )

    @app.get("/openapi.json", include_in_schema=False)
    def openapi_spec():
        """Service OpenAPI 3.1 specification."""
        return app.openapi()

    @app.get("/v1/chains/verify", dependencies=[Depends(require_admin)])
    def chains(stream: str | None = None):
        return rt.store.verify_chain(stream).model_dump()

    @app.get("/v1/tasks", dependencies=[Depends(require_admin)])
    def list_tasks(state: str | None = None, limit: int = 500):
        """Execution dashboard as data."""
        out = []
        for e in rt.store.query(
            EventQuery(types={EventType.TASK_CREATED}, limit=limit)
        ):
            st = rt.tracker.current(e.execution_id).value if e.execution_id else None
            if state and st != state:
                continue
            out.append(
                {
                    "task_id": e.task_id,
                    "execution_id": e.execution_id,
                    "agent": e.agent_id,
                    "objective": (e.payload or {}).get("objective", ""),
                    "created_at": e.ts,
                    "state": st,
                }
            )
        out.sort(key=lambda r: r["created_at"], reverse=True)
        return out

    @app.get("/v1/cases/{case_id}", dependencies=[Depends(require_admin)])
    def case_detail_json(case_id: str):
        case = rt.human_queue.get_case(case_id)
        if case is None:
            raise HTTPException(404, f"unknown case: {case_id}")
        evidence = []
        for hid in case.history:
            ev = rt.store.get(hid)
            if ev is not None:
                evidence.append(
                    {
                        "id": ev.id,
                        "type": ev.type.value,
                        "ts": ev.ts,
                        "payload": ev.payload,
                    }
                )
        run = rt.runs.get(case.task_id)
        return {
            "case": case.model_dump(mode="json"),
            "objective": run.objective if run else None,
            "options": [o.model_dump() for o in rt.human_queue.options_for(case_id)],
            "evidence": evidence,
        }

    @app.post("/v1/cases/{case_id}/preview", dependencies=[Depends(require_admin)])
    def case_preview_json(case_id: str):
        from .session import preview_case

        data = preview_case(rt, case_id)
        if data is None:
            raise HTTPException(404, f"unknown case: {case_id}")
        return data

    @app.get("/v1/admin/summary", dependencies=[Depends(require_admin)])
    def admin_summary():
        m = compute_metrics(rt.store)
        # Approver pool = non-expired operator tokens, the same set
        # require_admin accepts. In dev mode there is no registry:
        # pass None so the pool size reads as unknown, not zero.
        approvers = None if dev_mode else set(_spa_tokens())
        return {"metrics": m, "cases": len(rt.human_queue.pending()),
                "approval_fatigue": approval_fatigue(rt.store,
                                                      approvers=approvers)}

    @app.get("/v1/billing/usage", dependencies=[Depends(require_admin)])
    def billing_usage():
        """Monthly task-quota usage for this instance's subscriber, 
        the same counters that gate task creation (hard block)."""
        from vexinter.core.tiers import get_tier_manager

        email, plan = _resolve_subscriber(None)
        summary = get_tier_manager(store).get_usage_summary(email, plan)
        summary["billing_portal_url"] = os.environ.get(
            "VEXINTER_BILLING_PORTAL_URL",
            "https://polar.sh/vexinter/portal").strip() or None
        return summary

    @app.get("/v1/identity/credentials", dependencies=[Depends(require_admin)])
    def list_credentials(agent: str | None = None):
        return [c.model_dump(mode="json") for c in rt.identity.list_credentials(agent)]

    @app.get("/v1/identity/instances", dependencies=[Depends(require_admin)])
    def list_instances(agent: str | None = None):
        return [i.model_dump(mode="json") for i in rt.identity.list_instances(agent)]

    @app.get("/v1/admin/tasks/{task_id}", dependencies=[Depends(require_admin)])
    def admin_task(task_id: str):
        """Full detail for the console: everything the explorer
        page needs, in a single renderable JSON."""
        run = rt.runs.get(task_id)
        if run is None:
            raise HTTPException(404, f"unknown task: {task_id}")
        evs = rt.store.query(EventQuery(task_id=task_id, limit=10_000))
        state = rt.tracker.current(run.execution_id)
        verdicts = [
            {
                "ts": e.ts.isoformat(),
                "status": (e.payload or {}).get("status"),
                "provisional": (e.payload or {}).get("provisional", False),
                "scope": (e.payload or {}).get("scope", "task"),
            }
            for e in evs
            if e.type == EventType.VERIFIER_VERDICT and e.payload
        ]
        events = []
        for e in evs:
            p = e.payload or {}
            label = next(
                (
                    str(p[k])
                    for k in (
                        "tool",
                        "to",
                        "status",
                        "case_id",
                        "strategy",
                        "message_id",
                    )
                    if k in p
                ),
                "",
            )
            rels = []
            if e.caused_by:
                rels.append(f"← {e.caused_by[:10]}…")
            for dep in e.depends_on:
                rels.append(f"⚑ {dep[:10]}…")
            if e.compensates:
                rels.append(f"↩ compensates {e.compensates[:10]}…")
            events.append(
                {
                    "seq": e.seq,
                    "ts": e.ts.isoformat(),
                    "type": e.type.value,
                    "label": label,
                    "rels": " ".join(rels) or "-",
                    "payload": json.dumps(p, ensure_ascii=False, default=str)[:1200],
                }
            )
        return {
            "task_id": task_id,
            "execution_id": run.execution_id,
            "objective": run.objective,
            "agent": run.agent_id,
            "state": state.value,
            "insufficient": (
                state is ExecutionState.INCONCLUSIVE
                or any(v["status"] == "inconclusive" for v in verdicts)
            ),
            "verdicts": verdicts,
            "events": events,
            "graph": execution_graph(evs),
            "audit": rt.store.verify_chain(run.stream).model_dump(),
        }


    ui_dist = Path(
        os.environ.get("VEXINTER_UI_DIST")
        or (Path(__file__).resolve().parent.parent / "vexinter" / "app" / "dist")
    )
    if ui_dist.is_dir():
        from fastapi.staticfiles import StaticFiles
        from starlette.exceptions import HTTPException as _HTTPError

        class _SPAStatic(StaticFiles):
            """Serves the UI. A client route (no extension) that is not
            a file returns index.html, so reloading /vexinter/tasks/x
            works. A missing file is still a 404."""

            async def get_response(self, path, scope):
                try:
                    return await super().get_response(path, scope)
                except _HTTPError as e:
                    if e.status_code == 404 and "." not in path.rsplit("/", 1)[-1]:
                        return await super().get_response("index.html", scope)
                    raise

        # Serve the SPA shell at the bare /vexinter too. The Mount
        # below would otherwise 307-redirect to /vexinter/ first.
        # Asset URLs are absolute (/vexinter/assets/…), so the page
        # works identically from either path.
        @app.get("/vexinter", include_in_schema=False)
        def spa_index():
            from fastapi.responses import FileResponse
            return FileResponse(ui_dist / "index.html")

        app.mount("/vexinter", _SPAStatic(directory=str(ui_dist), html=True))

    # Phase 8: Startup/Shutdown (lifespan en vez de on_event deprecado)
    scheduler_interval = float(
        os.environ.get("VEXINTER_SCHEDULER_INTERVAL_S", "0") or 0)
    scheduler_sync_s = float(
        os.environ.get("VEXINTER_SCHEDULER_SYNC_S", "30") or 30)

    # Multi-replica coordination: with PostgresEventStore every worker
    # shares the same durable state. The messaging sequence guard makes
    # agent-to-agent anti-replay global (not per-process), and the
    # scheduler lease ensures only one replica runs due follow-ups.
    scheduler_lease = None
    scheduler_lease_ttl = 30.0
    if _is_pg:
        from vexinter.store_pg import (
            PostgresSchedulerLease,
            PostgresSequenceGuard,
        )
        # Scope the anti-replay sequence floor per tenant (sender's
        # tenant), so agent-id collisions across tenants can never
        # share a replay window. The tenant resolver MUST be installed
        # before the guard: the seq key embeds the tenant and the
        # guard is seeded from the log-restored floors under that key.
        def _seq_tenant(agent_id: str) -> str:
            t = tenant_svc.tenant_of_agent(agent_id)
            return t.tenant_id if t is not None else ""
        rt.messaging.set_seq_tenant_fn(_seq_tenant)
        rt.messaging.set_sequence_guard(PostgresSequenceGuard(store))
        scheduler_lease_ttl = max(
            15.0, scheduler_interval * 3 if scheduler_interval > 0
            else 30.0)
        scheduler_lease = PostgresSchedulerLease(
            store, ttl_s=scheduler_lease_ttl)

    @asynccontextmanager
    async def _lifespan(_app: FastAPI):
        log_audit_event("server_start", "system", "server", "startup", "success")
        if notify_dispatcher is not None:
            await notify_dispatcher.start()
        sched_task = None
        lease_task = None
        lease_leader = {"v": False}
        if scheduler_interval > 0:
            if scheduler_lease is not None:
                # Heartbeat: renews (or takes over an expired) lease on
                # its own cadence, independent of how long run_due
                # takes. check() fails closed, so a database error
                # flips the flag and scheduling stops rather than
                # continuing on a stale "leader" result.
                async def _lease_heartbeat() -> None:
                    period = max(1.0, scheduler_lease_ttl / 3.0)
                    while True:
                        await asyncio.sleep(period)
                        try:
                            lease_leader["v"] = await asyncio.to_thread(
                                scheduler_lease.check)
                        except Exception:  # noqa: BLE001 - fail closed
                            lease_leader["v"] = False
                lease_task = asyncio.create_task(_lease_heartbeat())

            async def _scheduler_loop() -> None:
                last_sync = 0.0
                while True:
                    await asyncio.sleep(scheduler_interval)
                    try:
                        if (scheduler_lease is not None
                                and not lease_leader["v"]):
                            continue  # another replica holds the lease
                        now_m = time.monotonic()
                        if now_m - last_sync >= scheduler_sync_s:
                            # Reconcile pendings with the log: picks up
                            # follow-ups scheduled by other replicas or
                            # before this worker booted.
                            await asyncio.to_thread(
                                rt.scheduler.sync_pending, rt.runs)
                            last_sync = now_m
                        await asyncio.to_thread(
                            rt.scheduler.run_due)
                        await asyncio.to_thread(
                            rt.memory.cleanup_expired)
                    except Exception:
                        logging.getLogger("vexinter").exception(
                            "scheduler tick failed")
            sched_task = asyncio.create_task(_scheduler_loop())
        try:
            yield
        finally:
            for t in (sched_task, lease_task):
                if t is not None:
                    t.cancel()
            if scheduler_lease is not None:
                # Fast failover: give the lease up on shutdown instead
                # of making standbys wait out the TTL.
                await asyncio.to_thread(scheduler_lease.release)
            if notify_dispatcher is not None:
                await notify_dispatcher.stop()
            log_audit_event("server_shutdown", "system", "server",
                            "shutdown", "success")
            await rt.shutdown.shutdown()

    app.router.lifespan_context = _lifespan

    return app


def InMemorySequenceGuard_safe(store):
    """Chooses the guard based on the store type, without requiring psycopg."""
    retention = 2 * MAX_SKEW_S + 60
    from vexinter.core.store import InMemorySequenceGuard

    if hasattr(store, "_pool"):
        from vexinter.store_pg import PostgresSequenceGuard

        return PostgresSequenceGuard(store, retention_s=retention)
    return InMemorySequenceGuard(retention_s=retention)


app = make_app()


def main() -> None:
    """`vexinter-server` console entry point."""
    import uvicorn

    uvicorn.run("services.app:app", host="0.0.0.0", port=8000)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run(app, host="0.0.0.0", port=8000)
