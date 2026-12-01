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
from typing import Any

from .conditions import ConditionError, validate_condition
from .events import EventDraft, EventType
from .store import EventQuery

_log = logging.getLogger("vexinter.templates")

_TEMPLATE_EVENT = "condition_template"
_STREAM = "templates"


class ConditionTemplateError(Exception):
    """Raised when a template reference cannot be resolved or is not
    permitted for the calling agent."""


class ConditionTemplateService:
    """Registry of operator-approved verification conditions."""

    def __init__(self, store=None) -> None:
        self._store = store
        self._templates: dict[str, dict[str, Any]] = {}
        self._restore()

    # -- persistence -------------------------------------------------
    def _log(self, op: str, template_id: str,
             condition: dict | None = None, description: str = "") -> None:
        if self._store is None:
            return
        payload: dict[str, Any] = {
            "event": _TEMPLATE_EVENT, "op": op, "template_id": template_id}
        if condition is not None:
            payload["condition"] = condition
        if description:
            payload["description"] = description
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
            if p.get("op") == "remove":
                self._templates.pop(tid, None)
                continue
            if p.get("op") == "set" and isinstance(p.get("condition"), dict):
                self._templates[tid] = {
                    "template_id": tid,
                    "condition": p["condition"],
                    "description": p.get("description", ""),
                }

    # -- registry ----------------------------------------------------
    def register(self, template_id: str, condition: dict,
                 description: str = "") -> dict:
        """Registers (or replaces) a template. The condition must be valid
        DSL; it is stored verbatim and may use ``$ref`` to read ``input``."""
        if not isinstance(template_id, str) or not template_id.strip():
            raise ConditionTemplateError("template_id must be a non-empty string")
        if not isinstance(condition, dict):
            raise ConditionTemplateError("condition must be an object")
        try:
            validate_condition(condition)
        except ConditionError as e:
            raise ConditionTemplateError(f"invalid condition: {e}")
        template_id = template_id.strip()
        entry = {"template_id": template_id, "condition": condition,
                 "description": description or ""}
        self._templates[template_id] = entry
        self._log("set", template_id, condition=condition,
                  description=description)
        return entry

    def get(self, template_id: str) -> dict | None:
        return self._templates.get(template_id)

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
             "condition": t["condition"]}
            for t in self._templates.values()
        ]

    # -- task resolution ----------------------------------------------
    def effective_condition(self, agent, condition: dict | None,
                            template_ref) -> dict | None:
        """Resolves the concrete condition a task will be verified against.

        ``agent`` is the caller's AgentIdentity (``None`` for an
        unenrolled/dev caller, which is treated as unrestricted).
        ``template_ref`` is a template id (``str``) or ``None``.

        Returns the resolved condition dict, or ``None`` when neither a
        free-form condition nor a template was supplied. Raises
        ConditionTemplateError when both are supplied, when the reference
        is unknown, or when the agent's condition policy forbids the
        chosen path.
        """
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
            if agent is not None:
                allowed = getattr(agent, "allowed_condition_templates", None)
                if allowed is not None and tid not in allowed:
                    raise ConditionTemplateError(
                        f"agent '{agent.agent_id}' may not use condition "
                        f"template '{tid}'")
            return entry["condition"]

        # Free-form path: only allowed when the agent is not constrained
        # to operator-approved templates.
        if agent is not None and (
                getattr(agent, "condition_templates_only", False)
                or getattr(agent, "allowed_condition_templates", None)
                is not None):
            raise ConditionTemplateError(
                f"agent '{agent.agent_id}' must create tasks with a "
                "registered condition_template, not a free-form condition")
        return condition
