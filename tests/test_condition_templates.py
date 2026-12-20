"""Operator-approved condition templates.

Agents enrolled with ``condition_templates_only`` (or a non-None
``allowed_condition_templates``) cannot author free-form verification
DSL: they must reference a template the operator registered. These tests
cover the registry, the per-agent policy resolution and the SDK path.
"""

import pytest

from vexinter import Vexinter
from vexinter.core.templates import ConditionTemplateError
from vexinter.demo import BillingSystem, CrmSystem

FREE_FORM = {"op": "exists", "system": "crm",
             "query": {"type": "customer"}}

# Template whose expected value is supplied by the agent through ``input``.
TEMPLATE_COND = {"op": "all", "args": [
    {"op": "exists", "system": "crm",
     "query": {"type": "customer",
               "where": {"email": {"$ref": "input.email"}}},
     "as": "customer"},
    {"op": "field_equals", "from": "customer", "path": "email",
     "equals": {"$ref": "input.email"}}]}


def _vex():
    return Vexinter(embedded=True, adapters=[CrmSystem(), BillingSystem()],
                    authenticated=True)


def test_register_and_resolve_template():
    vex = _vex()
    vex.condition_templates.register("invoice-paid", TEMPLATE_COND,
                                     description="invoice marked paid")
    resolved = vex.condition_templates.effective_condition(
        None, None, "invoice-paid")
    assert resolved == TEMPLATE_COND


def test_unknown_template_rejected():
    vex = _vex()
    with pytest.raises(ConditionTemplateError, match="unknown"):
        vex.condition_templates.effective_condition(None, None, "nope")


def test_invalid_template_condition_rejected():
    vex = _vex()
    with pytest.raises(ConditionTemplateError):
        vex.condition_templates.register("bad", {"op": "equals"})


def test_free_form_allowed_for_unrestricted_agent():
    vex = _vex()
    vex.identity.enroll_agent("a", allowed_tools=set())
    agent = vex.identity.identity("a")
    assert vex.condition_templates.effective_condition(
        agent, FREE_FORM, None) == FREE_FORM


def test_unenrolled_caller_is_unrestricted():
    vex = _vex()
    assert vex.condition_templates.effective_condition(
        None, FREE_FORM, None) == FREE_FORM


def test_templates_only_agent_cannot_use_free_form():
    vex = _vex()
    vex.identity.enroll_agent("a", allowed_tools=set(),
                              condition_templates_only=True)
    agent = vex.identity.identity("a")
    with pytest.raises(ConditionTemplateError, match="condition_template"):
        vex.condition_templates.effective_condition(agent, FREE_FORM, None)


def test_templates_only_agent_resolves_template():
    vex = _vex()
    vex.condition_templates.register("t1", TEMPLATE_COND)
    vex.identity.enroll_agent("a", allowed_tools=set(),
                              condition_templates_only=True)
    agent = vex.identity.identity("a")
    resolved = vex.condition_templates.effective_condition(
        agent, None, "t1")
    assert resolved == TEMPLATE_COND


def test_allowed_templates_whitelist():
    vex = _vex()
    vex.condition_templates.register("t1", TEMPLATE_COND)
    vex.condition_templates.register("t2", FREE_FORM)
    vex.identity.enroll_agent(
        "a", allowed_tools=set(),
        allowed_condition_templates={"t1"})
    agent = vex.identity.identity("a")
    # t1 is allowed.
    assert vex.condition_templates.effective_condition(
        agent, None, "t1") == TEMPLATE_COND
    # t2 is registered but not in the agent's allow-list.
    with pytest.raises(ConditionTemplateError, match="may not use"):
        vex.condition_templates.effective_condition(agent, None, "t2")
    # And free-form is still forbidden because a whitelist is set.
    with pytest.raises(ConditionTemplateError):
        vex.condition_templates.effective_condition(agent, FREE_FORM, None)


def test_template_persists_across_service_restore():
    vex = _vex()
    vex.condition_templates.register("keep", TEMPLATE_COND)
    # A fresh service over the same store rebuilds the registry.
    from vexinter.core.templates import ConditionTemplateService
    restored = ConditionTemplateService(vex._rt.store)
    assert restored.condition("keep") == TEMPLATE_COND


def test_remove_template():
    vex = _vex()
    vex.condition_templates.register("gone", TEMPLATE_COND)
    assert vex.condition_templates.remove("gone") is True
    assert vex.condition_templates.get("gone") is None
    with pytest.raises(ConditionTemplateError):
        vex.condition_templates.effective_condition(None, None, "gone")


def test_sdk_task_uses_template_condition():
    """A templates-only agent creates a task via condition_template and the
    concrete DSL lands on the run (verified against ``input`` at runtime)."""
    vex = _vex()
    vex.condition_templates.register("t1", TEMPLATE_COND)
    vex.identity.enroll_agent("a", allowed_tools=set(),
                              condition_templates_only=True)
    with vex.task(agent="a", objective="o", condition_template="t1",
                  input={"email": "a@b.c"}) as t:
        assert t.run.condition == TEMPLATE_COND


def test_both_condition_and_template_rejected():
    vex = _vex()
    vex.condition_templates.register("t1", TEMPLATE_COND)
    with pytest.raises(ConditionTemplateError, match="not both"):
        vex.condition_templates.effective_condition(
            None, FREE_FORM, "t1")


def test_sdk_task_free_form_rejected_for_templates_only():
    vex = _vex()
    vex.identity.enroll_agent("a", allowed_tools=set(),
                              condition_templates_only=True)
    with (pytest.raises(ConditionTemplateError),
          vex.task(agent="a", objective="o", condition=FREE_FORM)):
        pass


SCHEMA = {"type": "object",
          "properties": {"email": {"type": "string"},
                         "amount": {"type": "number"}},
          "required": ["email"],
          "additionalProperties": False}


def test_input_schema_accepts_declared_params():
    vex = _vex()
    vex.condition_templates.register("t1", TEMPLATE_COND,
                                     input_schema=SCHEMA)
    resolved = vex.condition_templates.effective_condition(
        None, None, "t1", input={"email": "a@b.c", "amount": 10})
    assert resolved == TEMPLATE_COND


def test_input_schema_rejects_missing_required():
    vex = _vex()
    vex.condition_templates.register("t1", TEMPLATE_COND,
                                     input_schema=SCHEMA)
    with pytest.raises(ConditionTemplateError, match="schema"):
        vex.condition_templates.effective_condition(
            None, None, "t1", input={"amount": 10})


def test_input_schema_rejects_extra_keys():
    vex = _vex()
    vex.condition_templates.register("t1", TEMPLATE_COND,
                                     input_schema=SCHEMA)
    with pytest.raises(ConditionTemplateError, match="schema"):
        vex.condition_templates.effective_condition(
            None, None, "t1",
            input={"email": "a@b.c", "evil": "x"})


def test_input_schema_persists_across_restore():
    vex = _vex()
    vex.condition_templates.register("t1", TEMPLATE_COND,
                                     input_schema=SCHEMA)
    from vexinter.core.templates import ConditionTemplateService
    restored = ConditionTemplateService(vex._rt.store)
    assert restored.get("t1")["input_schema"] == SCHEMA
    with pytest.raises(ConditionTemplateError):
        restored.effective_condition(
            None, None, "t1", input={"nope": 1})


def test_templates_only_env_rejects_free_form(monkeypatch):
    monkeypatch.setenv("VEXINTER_CONDITIONS_TEMPLATES_ONLY", "1")
    vex = _vex()
    with pytest.raises(ConditionTemplateError,
                       match="TEMPLATES_ONLY"):
        vex.condition_templates.effective_condition(
            None, FREE_FORM, None)
    # template path still works
    vex.condition_templates.register("t1", TEMPLATE_COND)
    assert vex.condition_templates.effective_condition(
        None, None, "t1") == TEMPLATE_COND


def test_templates_only_env_allows_when_unset(monkeypatch):
    monkeypatch.delenv("VEXINTER_CONDITIONS_TEMPLATES_ONLY",
                       raising=False)
    vex = _vex()
    assert vex.condition_templates.effective_condition(
        None, FREE_FORM, None) == FREE_FORM


def test_lint_warns_on_existence_only_template():
    from vexinter.core.conditions import lint_condition
    weak = {"op": "all", "args": [
        {"op": "exists", "system": "crm",
         "query": {"type": "customer"}},
        {"op": "exists", "system": "billing",
         "query": {"type": "invoice"}}]}
    warnings = lint_condition(weak)
    assert len(warnings) == 1 and "existence-only" in warnings[0]


def test_lint_clean_on_content_assertions():
    from vexinter.core.conditions import lint_condition
    assert lint_condition(TEMPLATE_COND) == []
    # a `not` absence check counts as a content assertion
    absence = {"op": "not", "arg": {"op": "exists", "system": "crm",
                                    "query": {"type": "customer"}}}
    assert lint_condition(absence) == []


def test_registered_template_carries_warnings():
    vex = _vex()
    weak = {"op": "exists", "system": "crm",
            "query": {"type": "customer"}}
    entry = vex.condition_templates.register("weak", weak)
    assert entry["warnings"] and "existence-only" in entry["warnings"][0]
    assert vex.condition_templates.get("weak")["warnings"]
    listed = {t["template_id"]: t for t in
              vex.condition_templates.list()}
    assert listed["weak"]["warnings"]
    strong = vex.condition_templates.register("strong", TEMPLATE_COND)
    assert strong["warnings"] == []
