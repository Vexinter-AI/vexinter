"""Condition governance: template lifecycle, authorship, lint gates and
the sensitive-operation approval policy.

Covers the P2 roadmap slice: draft/approved lifecycle with per-operator
authorship, strict lint at registration, per-agent
``require_approved_templates``, condition provenance on TaskRun, and the
verifier-side policy that refuses to trust a task which invoked a
sensitive operation class without an approved template.
"""

from datetime import UTC, datetime

import pytest

from vexinter import Vexinter
from vexinter.core.conditions import snapshot_key
from vexinter.core.events import EventDraft, EventType
from vexinter.core.store import InMemoryEventStore
from vexinter.core.taskrun import TaskRun
from vexinter.core.templates import (
    ConditionTemplateError,
    ConditionTemplateService,
)
from vexinter.core.tools import Observation, SourceRouter
from vexinter.core.verifier import Verifier
from vexinter.demo import BillingSystem, CrmSystem
from vexinter.identity.service import IdentityService

FREE_FORM = {"op": "exists", "system": "crm",
             "query": {"type": "customer"}}

TEMPLATE_COND = {"op": "all", "args": [
    {"op": "exists", "system": "crm",
     "query": {"type": "customer",
               "where": {"email": {"$ref": "input.email"}}},
     "as": "customer"},
    {"op": "field_equals", "from": "customer", "path": "email",
     "equals": {"$ref": "input.email"}}]}

WEAK_COND = {"op": "exists", "system": "crm",
             "query": {"type": "customer"}}


def _vex():
    return Vexinter(embedded=True, adapters=[CrmSystem(), BillingSystem()],
                    authenticated=True)


# === lifecycle + authorship =============================================


def test_register_defaults_to_approved_with_actor():
    vex = _vex()
    entry = vex.condition_templates.register(
        "t1", TEMPLATE_COND, actor="ops@corp")
    assert entry["status"] == "approved"
    assert entry["created_by"] == "ops@corp"
    assert entry["approved_by"] == "ops@corp"
    assert entry["created_at"] and entry["updated_at"]


def test_draft_template_not_resolvable_by_default():
    vex = _vex()
    vex.condition_templates.register("draft1", TEMPLATE_COND,
                                     status="draft", actor="ops")
    with pytest.raises(ConditionTemplateError, match="draft"):
        vex.condition_templates.effective_condition(None, None, "draft1")


def test_draft_resolvable_with_env_escape_hatch(monkeypatch):
    monkeypatch.setenv("VEXINTER_ALLOW_DRAFT_TEMPLATES", "1")
    vex = _vex()
    vex.condition_templates.register("draft1", TEMPLATE_COND,
                                     status="draft")
    assert vex.condition_templates.effective_condition(
        None, None, "draft1") == TEMPLATE_COND


def test_set_status_approves_and_records_approver():
    vex = _vex()
    vex.condition_templates.register("t1", TEMPLATE_COND, status="draft",
                                     actor="author")
    entry = vex.condition_templates.set_status("t1", "approved",
                                               actor="reviewer")
    assert entry["status"] == "approved"
    assert entry["approved_by"] == "reviewer"
    assert entry["created_by"] == "author"
    assert vex.condition_templates.effective_condition(
        None, None, "t1") == TEMPLATE_COND


def test_set_status_unknown_template_rejected():
    vex = _vex()
    with pytest.raises(ConditionTemplateError, match="unknown"):
        vex.condition_templates.set_status("nope", "approved")


def test_lifecycle_persists_across_restore():
    vex = _vex()
    vex.condition_templates.register("t1", TEMPLATE_COND, status="draft",
                                     actor="author")
    vex.condition_templates.set_status("t1", "approved", actor="reviewer")
    restored = ConditionTemplateService(vex._rt.store)
    entry = restored.get("t1")
    assert entry["status"] == "approved"
    assert entry["created_by"] == "author"
    assert entry["approved_by"] == "reviewer"


def test_list_exposes_lifecycle_fields():
    vex = _vex()
    vex.condition_templates.register("t1", TEMPLATE_COND, status="draft",
                                     actor="ops")
    listed = {t["template_id"]: t
              for t in vex.condition_templates.list()}
    assert listed["t1"]["status"] == "draft"
    assert listed["t1"]["created_by"] == "ops"


# === strict lint =========================================================


def test_strict_lint_rejects_weak_condition():
    vex = _vex()
    with pytest.raises(ConditionTemplateError, match="lint"):
        vex.condition_templates.register("weak", WEAK_COND, strict=True)


def test_strict_lint_env_flag():
    import os
    os.environ["VEXINTER_CONDITION_LINT_STRICT"] = "1"
    try:
        vex = _vex()
        with pytest.raises(ConditionTemplateError, match="lint"):
            vex.condition_templates.register("weak", WEAK_COND)
    finally:
        del os.environ["VEXINTER_CONDITION_LINT_STRICT"]


def test_lint_warn_only_by_default():
    vex = _vex()
    entry = vex.condition_templates.register("weak", WEAK_COND)
    assert entry["warnings"]
    assert entry["status"] == "approved"


# === per-agent approved-only policy ======================================


def test_require_approved_templates_rejects_draft_even_with_escape(
        monkeypatch):
    monkeypatch.setenv("VEXINTER_ALLOW_DRAFT_TEMPLATES", "1")
    vex = _vex()
    vex.condition_templates.register("draft1", TEMPLATE_COND,
                                     status="draft")
    vex.identity.enroll_agent("strict", allowed_tools=set(),
                              require_approved_templates=True)
    agent = vex.identity.identity("strict")
    with pytest.raises(ConditionTemplateError, match="draft"):
        vex.condition_templates.effective_condition(
            agent, None, "draft1")
    # an unenrolled caller may still use the draft under the escape hatch
    assert vex.condition_templates.effective_condition(
        None, None, "draft1") == TEMPLATE_COND


def test_require_approved_templates_persists_across_rebuild():
    store = InMemoryEventStore()
    svc = IdentityService(store)
    svc.enroll_agent("a", require_approved_templates=True)
    rebuilt = IdentityService.rebuild(store)
    assert rebuilt.identity("a").require_approved_templates is True


# === provenance ==========================================================


def test_resolve_condition_reports_template_provenance():
    vex = _vex()
    vex.condition_templates.register("t1", TEMPLATE_COND, status="draft")
    vex.condition_templates.set_status("t1", "approved", actor="rev")
    _, prov = vex.condition_templates.resolve_condition(
        None, None, "t1", input={"email": "a@b.c"})
    assert prov == {"source": "template", "template_id": "t1",
                    "template_status": "approved"}


def test_resolve_condition_reports_freeform_provenance():
    vex = _vex()
    _, prov = vex.condition_templates.resolve_condition(
        None, FREE_FORM, None)
    assert prov == {"source": "freeform"}


# === sensitive-operation policy at verdict time ==========================


class _DictSystem:
    system = "dict"

    def __init__(self, data):
        self.data = data

    def tools(self):
        return {}

    def invoke(self, tool, req):
        raise AssertionError("no tools")

    def observe(self, query):
        return Observation(data=self.data,
                           observed_at=datetime.now(UTC),
                           source="dict/test", consistency="strong")


def _run(store, **kw):
    run = TaskRun(task_id="task:t1", execution_id="exec:e1",
                  agent_id="a", objective="o",
                  condition={"op": "exists", "system": "dict",
                             "query": {"type": "x"}},
                  input={}, **kw)
    run.pre_snapshot[snapshot_key("dict", {"type": "x"})] = Observation(
        data={"a": 1}, observed_at=datetime.now(UTC),
        source="dict/test", consistency="strong")
    store.append(EventDraft(
        type=EventType.TOOL_INVOKED, task_id=run.task_id,
        execution_id=run.execution_id, agent_id=run.agent_id,
        payload={"tool": "delete_everything",
                 "operation_class": "effectful_irreversible"}),
        stream=run.stream)
    return run


def test_sensitive_op_with_freeform_condition_is_inconclusive(
        monkeypatch):
    monkeypatch.setenv("VEXINTER_SENSITIVE_OPS_REQUIRE_APPROVED", "1")
    store = InMemoryEventStore()
    adapter = _DictSystem({"a": 1})
    run = _run(store)
    v = Verifier(store, SourceRouter([adapter])).verify(run)
    assert v.status == "inconclusive"
    assert v.action is not None and v.action.value == "human"
    node = next(c for c in v.tree.children
                if c.op == "condition_policy")
    assert node.reason == "unapproved_condition"


def test_sensitive_op_with_approved_template_passes(monkeypatch):
    monkeypatch.setenv("VEXINTER_SENSITIVE_OPS_REQUIRE_APPROVED", "1")
    store = InMemoryEventStore()
    adapter = _DictSystem({"a": 1})
    run = _run(store, condition_source="template",
               condition_template_id="t1",
               condition_template_status="approved")
    v = Verifier(store, SourceRouter([adapter])).verify(run)
    assert v.status == "met"


def test_sensitive_op_with_draft_template_is_inconclusive(monkeypatch):
    monkeypatch.setenv("VEXINTER_SENSITIVE_OPS_REQUIRE_APPROVED", "1")
    store = InMemoryEventStore()
    adapter = _DictSystem({"a": 1})
    run = _run(store, condition_source="template",
               condition_template_id="t1",
               condition_template_status="draft")
    v = Verifier(store, SourceRouter([adapter])).verify(run)
    assert v.status == "inconclusive"


def test_policy_disabled_by_default(monkeypatch):
    monkeypatch.delenv("VEXINTER_SENSITIVE_OPS_REQUIRE_APPROVED",
                       raising=False)
    store = InMemoryEventStore()
    adapter = _DictSystem({"a": 1})
    run = _run(store)
    v = Verifier(store, SourceRouter([adapter])).verify(run)
    assert v.status == "met"


def test_non_sensitive_op_class_ignored(monkeypatch):
    monkeypatch.setenv("VEXINTER_SENSITIVE_OPS_REQUIRE_APPROVED", "1")
    store = InMemoryEventStore()
    adapter = _DictSystem({"a": 1})
    run = TaskRun(task_id="task:t1", execution_id="exec:e1",
                  agent_id="a", objective="o",
                  condition={"op": "exists", "system": "dict",
                             "query": {"type": "x"}},
                  input={})
    run.pre_snapshot[snapshot_key("dict", {"type": "x"})] = Observation(
        data={"a": 1}, observed_at=datetime.now(UTC),
        source="dict/test", consistency="strong")
    store.append(EventDraft(
        type=EventType.TOOL_INVOKED, task_id=run.task_id,
        execution_id=run.execution_id, agent_id=run.agent_id,
        payload={"tool": "read_thing",
                 "operation_class": "read"}),
        stream=run.stream)
    v = Verifier(store, SourceRouter([adapter])).verify(run)
    assert v.status == "met"
