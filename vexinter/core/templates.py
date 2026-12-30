"""Operator-managed verification condition templates.

An agent that is not trusted to author its own verification DSL can be
constrained to reference a registered template instead of sending free
form JSON. The operator owns the condition structure (which systems are
queried, which fields are asserted, which values are expected); the
agent only supplies ``input`` values that the template reads through
``$ref``.

Templates are event-sourced like the rest of the operator config: every
registration/removal is appended to the store and rebuilt on startup, so
the registry survives restarts and stays inside the audit trail.
"""

from __future__ import annotations

import logging
import os
from datetime import UTC, datetime
from typing import Any

import jsonschema  # type: ignore[import-untyped]

from .conditions import (
    ConditionError,
    lint_condition,
    validate_condition,
)
from .events import EventDraft, EventType
from .store import EventQuery

_log = logging.getLogger("vexinter.templates")

_TEMPLATE_EVENT = "condition_template"
_STREAM = "templates"

TEMPLATE_STATUSES = ("draft", "approved")


class ConditionTemplateError(Exception):
    """Raised when a template reference cannot be resolved or is not
    permitted for the calling agent."""


def _env_flag(name: str) -> bool:
    return os.environ.get(name) in ("1", "true", "True")


def _templates_only() -> bool:
    """Deployment flag: when set, free-form conditions are rejected
    for every caller and tasks must reference a registered template.
    Fail-closed like VEXINTER_ALLOW_VOLATILE_KEYS: unset means
    free-form stays allowed."""
    return _env_flag("VEXINTER_CONDITIONS_TEMPLATES_ONLY")


def _allow_draft_templates() -> bool:
    """Dev escape hatch: when set, draft templates may be referenced
    by tasks. Production deployments leave it unset so only operator-
    approved templates resolve."""
    return _env_flag("VEXINTER_ALLOW_DRAFT_TEMPLATES")


def _lint_strict() -> bool:
    """When set, lint warnings reject registration instead of only
    being reported. Off by default so existing flows keep working."""
    return _env_flag("VEXINTER_CONDITION_LINT_STRICT")


class ConditionTemplateService:
    """Registry of operator-approved verification conditions."""

    def __init__(self, store=None) -> None:
        self._store = store
        self._templates: dict[str, dict[str, Any]] = {}
        self._restore()

    # -- persistence -------------------------------------------------
    def _log(self, op: str, template_id: str,
             condition: dict | None = None, description: str = "",
             input_schema: dict | None = None, actor: str | None = None,
             status: str | None = None) -> None:
        if self._store is None:
            return
        payload: dict[str, Any] = {
            "event": _TEMPLATE_EVENT, "op": op, "template_id": template_id,
            "ts": datetime.now(UTC).isoformat()}
        if condition is not None:
            payload["condition"] = condition
        if description:
            payload["description"] = description
        if input_schema is not None:
            payload["input_schema"] = input_schema
        if actor:
            payload["actor"] = actor
        if status is not None:
            payload["status"] = status
        try:
            self._store.append(
                EventDraft(type=EventType.SYSTEM_CHECKPOINT, payload=payload),
                stream=_STREAM)
        except Exception as e:  # noqa: BLE001 - index event is best-effort
            _log.warning("could not persist condition template: %s", e)

    def _restore(self) -> None:
        """Rebuilds the registry from the store (last event per id wins)."""
        if self._store is None:
            return
        try:
            evs = self._store.query(EventQuery(
                types={EventType.SYSTEM_CHECKPOINT},
                payload_eq={"event": _TEMPLATE_EVENT},
                limit=1_000_000))
        except Exception as e:  # noqa: BLE001 - restore is best-effort
            _log.warning("could not restore condition templates: %s", e)
            return
        for ev in evs:
            p = ev.payload or {}
            tid = p.get("template_id")
            if not isinstance(tid, str) or not tid:
                continue
            op = p.get("op")
            if op == "remove":
                self._templates.pop(tid, None)
                continue
            if op == "set_status":
                entry = self._templates.get(tid)
                if entry is not None and p.get("status") in TEMPLATE_STATUSES:
                    entry["status"] = p["status"]
                    entry["updated_at"] = p.get("ts") or entry.get("updated_at")
                    if p["status"] == "approved":
                        entry["approved_by"] = p.get("actor") or entry.get(
                            "approved_by")
                    elif p.get("actor"):
                        entry["updated_by"] = p["actor"]
                continue
            if op == "set" and isinstance(p.get("condition"), dict):
                ts = p.get("ts")
                prev = self._templates.get(tid) or {}
                status = p.get("status") or "approved"
                self._templates[tid] = {
                    "template_id": tid,
                    "condition": p["condition"],
                    "description": p.get("description", ""),
                    "input_schema": p.get("input_schema"),
                    # Events predating the lifecycle carry no status:
                    # they were operator-registered and thus approved.
                    "status": status,
                    "created_by": prev.get("created_by") or p.get("actor"),
                    "updated_by": p.get("actor"),
                    "approved_by": (p.get("actor") if status == "approved"
                                    else prev.get("approved_by")),
                    "created_at": prev.get("created_at") or ts,
                    "updated_at": ts,
                }

    # -- registry ----------------------------------------------------
    def register(self, template_id: str, condition: dict,
                 description: str = "",
                 input_schema: dict | None = None,
                 status: str = "approved",
                 actor: str | None = None,
                 strict: bool | None = None) -> dict:
        """Registers (or replaces) a template. The condition must be valid
        DSL; it is stored verbatim and may use ``$ref`` to read ``input``.
        ``input_schema`` is an optional JSON Schema the task's ``input``
        is validated against at creation time, bounding what the agent
        may supply to declared parameters.

        ``status`` is ``"approved"`` (usable by tasks immediately) or
        ``"draft"`` (registered but not resolvable until approved via
        :meth:`set_status`, unless VEXINTER_ALLOW_DRAFT_TEMPLATES is
        set). ``actor`` records which operator performed the write.
        ``strict`` (or the VEXINTER_CONDITION_LINT_STRICT deployment
        flag) turns lint warnings into a rejection."""
        if not isinstance(template_id, str) or not template_id.strip():
            raise ConditionTemplateError("template_id must be a non-empty string")
        if not isinstance(condition, dict):
            raise ConditionTemplateError("condition must be an object")
        if input_schema is not None and not isinstance(input_schema, dict):
            raise ConditionTemplateError("input_schema must be an object")
        if status not in TEMPLATE_STATUSES:
            raise ConditionTemplateError(
                f"status must be one of {TEMPLATE_STATUSES}")
        try:
            validate_condition(condition)
        except ConditionError as e:
            raise ConditionTemplateError(f"invalid condition: {e}")
        warnings = lint_condition(condition)
        enforce_strict = _lint_strict() if strict is None else strict
        if enforce_strict and warnings:
            raise ConditionTemplateError(
                "condition failed lint: " + "; ".join(warnings))
        template_id = template_id.strip()
        now = datetime.now(UTC).isoformat()
        prev = self._templates.get(template_id) or {}
        entry = {"template_id": template_id, "condition": condition,
                 "description": description or "",
                 "input_schema": input_schema,
                 "warnings": warnings,
                 "status": status,
                 "created_by": prev.get("created_by") or actor,
                 "updated_by": actor,
                 "approved_by": (actor if status == "approved"
                                 else prev.get("approved_by")),
                 "created_at": prev.get("created_at") or now,
                 "updated_at": now}
        self._templates[template_id] = entry
        self._log("set", template_id, condition=condition,
                  description=description, input_schema=input_schema,
                  actor=actor, status=status)
        return entry

    def set_status(self, template_id: str, status: str,
                   actor: str | None = None) -> dict:
        """Moves a template between ``draft`` and ``approved`` without
        touching its condition. Approval is what makes a draft
        resolvable by tasks (see :meth:`effective_condition`)."""
        if status not in TEMPLATE_STATUSES:
            raise ConditionTemplateError(
                f"status must be one of {TEMPLATE_STATUSES}")
        entry = self._templates.get(template_id)
        if entry is None:
            raise ConditionTemplateError(
                f"unknown condition template: {template_id}")
        now = datetime.now(UTC).isoformat()
        entry["status"] = status
        entry["updated_at"] = now
        if actor:
            entry["updated_by"] = actor
        if status == "approved":
            entry["approved_by"] = actor or entry.get("approved_by")
        self._log("set_status", template_id, actor=actor, status=status)
        return self._with_warnings(entry)

    @staticmethod
    def _with_warnings(entry: dict) -> dict:
        """Restored entries predate the warnings field; lint is cheap
        and derived, so recompute it on read."""
        if "warnings" not in entry:
            entry = {**entry,
                     "warnings": lint_condition(entry["condition"])}
        return entry

    def get(self, template_id: str) -> dict | None:
        entry = self._templates.get(template_id)
        return self._with_warnings(entry) if entry else None

    def condition(self, template_id: str) -> dict | None:
        entry = self._templates.get(template_id)
        return entry["condition"] if entry else None

    def remove(self, template_id: str) -> bool:
        if template_id not in self._templates:
            return False
        del self._templates[template_id]
        self._log("remove", template_id)
        return True

    def list(self) -> list[dict]:
        return [
            {"template_id": t["template_id"],
             "description": t.get("description", ""),
             "condition": t["condition"],
             "input_schema": t.get("input_schema"),
             "warnings": t.get("warnings",
                              lint_condition(t["condition"])),
             "status": t.get("status", "approved"),
             "created_by": t.get("created_by"),
             "updated_by": t.get("updated_by"),
             "approved_by": t.get("approved_by"),
             "created_at": t.get("created_at"),
             "updated_at": t.get("updated_at")}
            for t in self._templates.values()
        ]

    # -- task resolution ----------------------------------------------
    def resolve_condition(self, agent, condition: dict | None,
                          template_ref, input: dict | None = None,
                          tenant_policy: dict | None = None,
                          inherited_policy: dict | None = None
                          ) -> tuple[dict | None, dict]:
        """Resolves the concrete condition a task will be verified
        against, plus its provenance.

        ``tenant_policy`` is the tenant's ``condition_policy`` settings
        dict (see TenantService.set_condition_policy); its rules only
        tighten the agent's own policy, never loosen it.
        ``inherited_policy`` carries restrictions delegated down from a
        parent task/subtask (same dict shape); combined with the agent
        and tenant policies it can only tighten, never loosen, so a
        sub-task cannot drop restrictions its parent enforced.

        Returns ``(condition, provenance)`` where provenance is
        ``{"source": "template", "template_id": ..., "template_status":
        ..., "author": ...}`` for template references and
        ``{"source": "freeform", "author": ...}`` otherwise. See
        :meth:`effective_condition` for the policy rules.
        """
        cond, prov = self._resolve(agent, condition, template_ref, input,
                                   tenant_policy, inherited_policy)
        return cond, prov

    def effective_condition(self, agent, condition: dict | None,
                            template_ref, input: dict | None = None,
                            tenant_policy: dict | None = None,
                            inherited_policy: dict | None = None
                            ) -> dict | None:
        """Resolves the concrete condition a task will be verified against.

        ``agent`` is the caller's AgentIdentity (``None`` for an
        unenrolled/dev caller). ``template_ref`` is a template id
        (``str``) or ``None``. ``input`` is the task input, validated
        against the template's ``input_schema`` when one is declared.

        Returns the resolved condition dict, or ``None`` when neither a
        free-form condition nor a template was supplied. Raises
        ConditionTemplateError when both are supplied, when the reference
        is unknown, when the template is still a draft and drafts are
        not allowed for this caller, when the agent's condition policy
        forbids the chosen path, when the input violates the template's
        schema, or when VEXINTER_CONDITIONS_TEMPLATES_ONLY rejects
        free-form conditions deployment-wide.
        """
        return self._resolve(agent, condition, template_ref, input,
                             tenant_policy, inherited_policy)[0]

    @staticmethod
    def _policy_flags(agent, tenant_policy: dict | None,
                      inherited_policy: dict | None = None) -> dict:
        """Effective condition policy for a caller: the agent's own
        flags OR-ed with the tenant's ``condition_policy`` and any
        policy inherited through delegation (monotone tightening: each
        source can require more, never less; template whitelists
        intersect across every source that declares one)."""
        tp = tenant_policy or {}
        ip = inherited_policy or {}
        whitelists = []
        agent_allowed = (getattr(agent, "allowed_condition_templates",
                                 None) if agent is not None else None)
        if agent_allowed is not None:
            whitelists.append(set(agent_allowed))
        for pol in (tp, ip):
            w = pol.get("allowed_condition_templates")
            if w is not None:
                whitelists.append(set(w))
        allowed = None
        if whitelists:
            allowed = whitelists[0]
            for w in whitelists[1:]:
                allowed &= w
        return {
            "templates_only": any((
                tp.get("condition_templates_only"),
                ip.get("condition_templates_only"),
                getattr(agent, "condition_templates_only", False))),
            "approved_only": any((
                tp.get("require_approved_templates"),
                ip.get("require_approved_templates"),
                getattr(agent, "require_approved_templates", False))),
            "allowed": allowed,
        }

    @staticmethod
    def policy_tightens(base: dict, candidate: dict) -> bool:
        """Order check for the delegation policy lattice.

        ``candidate`` is at least as restrictive as ``base`` iff every
        compared dimension only tightened:

        - ``condition_templates_only`` and
          ``require_approved_templates`` may flip False -> True but
          never True -> False;
        - ``allowed_condition_templates`` may only shrink: the
          candidate's whitelist must be a subset of the base's.
          ``None`` means unrestricted, the loosest element, so a base
          with no whitelist accepts any candidate whitelist (or none),
          while a base WITH a whitelist requires the candidate to keep
          one that is a subset.

        Dimensions NOT compared (see docs): the condition DSL content
        or its quality, the objective text, inputs, and every
        non-condition policy (tool allowlists, budgets, recipients).
        """
        for key in ("condition_templates_only",
                    "require_approved_templates"):
            if base.get(key) and not candidate.get(key):
                return False
        base_w = base.get("allowed_condition_templates")
        cand_w = candidate.get("allowed_condition_templates")
        if base_w is not None:
            if cand_w is None:
                return False
            if not set(cand_w) <= set(base_w):
                return False
        return True

    @classmethod
    def policy_dict(cls, agent, tenant_policy: dict | None = None,
                    inherited_policy: dict | None = None) -> dict:
        """Materializes the effective condition policy as a plain dict
        (same shape as a tenant ``condition_policy``), so it can be
        stored on a task/subtask and passed down the delegation chain
        as that child's ``inherited_policy``."""
        flags = cls._policy_flags(agent, tenant_policy, inherited_policy)
        return {
            "condition_templates_only": flags["templates_only"],
            "require_approved_templates": flags["approved_only"],
            "allowed_condition_templates": (
                sorted(flags["allowed"])
                if flags["allowed"] is not None else None),
        }

    def _resolve(self, agent, condition: dict | None,
                 template_ref, input: dict | None,
                 tenant_policy: dict | None = None,
                 inherited_policy: dict | None = None
                 ) -> tuple[dict | None, dict]:
        author = getattr(agent, "agent_id", None) or "operator"
        flags = self._policy_flags(agent, tenant_policy, inherited_policy)
        if condition is not None and template_ref is not None:
            raise ConditionTemplateError(
                "provide either 'condition' or 'condition_template', "
                "not both")
        if template_ref is not None:
            tid = (template_ref if isinstance(template_ref, str)
                   else template_ref.get("template_id"))
            if not isinstance(tid, str) or not tid:
                raise ConditionTemplateError(
                    "condition_template must be a template id string")
            entry = self._templates.get(tid)
            if entry is None:
                raise ConditionTemplateError(
                    f"unknown condition template: {tid}")
            allowed = flags["allowed"]
            if allowed is not None and tid not in allowed:
                who = (getattr(agent, "agent_id", None)
                       or "caller")
                raise ConditionTemplateError(
                    f"{who} may not use condition template '{tid}'")
            status = entry.get("status", "approved")
            if (status != "approved"
                    and (flags["approved_only"]
                         or not _allow_draft_templates())):
                raise ConditionTemplateError(
                    f"condition template '{tid}' is '{status}': only "
                    "operator-approved templates may be referenced")
            schema = entry.get("input_schema")
            if schema is not None:
                try:
                    jsonschema.validate(
                        instance=input if input is not None else {},
                        schema=schema)
                except jsonschema.ValidationError as e:
                    raise ConditionTemplateError(
                        f"input does not match template '{tid}' "
                        f"schema: {e.message}")
            return entry["condition"], {
                "source": "template", "template_id": tid,
                "template_status": status, "author": author}

        # Free-form path: deployment flag first, then caller policies.
        if condition is not None and _templates_only():
            raise ConditionTemplateError(
                "VEXINTER_CONDITIONS_TEMPLATES_ONLY is set: tasks must "
                "reference a registered condition_template")
        if condition is not None and (
                flags["templates_only"] or flags["allowed"] is not None):
            who = getattr(agent, "agent_id", None) or "caller"
            raise ConditionTemplateError(
                f"{who} must create tasks with a registered "
                "condition_template, not a free-form condition")
        return condition, {"source": "freeform", "author": author}
