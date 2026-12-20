from vexinter.core.conditions import (
    Evidence,
    NodeResult,
    validate_condition,
)
from vexinter.core.verifier import VerdictResult


def test_node_explain_renders_tree_with_marks():
    leaf = NodeResult(
        op="field_equals", outcome="not_met",
        detail="invoice.status='draft' vs 'issued'", sensitive=True,
        evidence=[Evidence(system="billing", source="invoiceninja/api",
                           consistency="strong")])
    root = NodeResult(op="all", outcome="not_met", children=[
        NodeResult(op="exists", outcome="met",
                   evidence=[Evidence(system="crm",
                                      source="invoiceninja/api",
                                      consistency="strong")]),
        leaf])
    lines = root.explain()
    assert lines[0].startswith("FAIL all")
    assert any("ok" in l and "exists" in l for l in lines)
    assert any("FAIL" in l and "field_equals" in l for l in lines)
    assert any("invoiceninja/api" in l and "strong" in l for l in lines)
    # sensitive detail is shown locally (the event log redacts it)
    assert any("draft" in l for l in lines)


def test_verdict_explain_header_and_flags():
    v = VerdictResult(status="inconclusive", task_id="t",
                      execution_id="e", provisional=True,
                      followup_required=True, detail="read lag",
                      tree=NodeResult(op="exists", outcome="inconclusive",
                                      reason="consistency"))
    out = v.explain()
    assert out.splitlines()[0] == (
        "verdict: inconclusive (provisional) (follow-up required)"
        " - read lag")
    assert "?" in out and "exists" in out and "consistency" in out


def test_verdict_explain_without_tree():
    v = VerdictResult(status="met", task_id="t", execution_id="e")
    assert v.explain() == "verdict: met"


def test_example_conditions_validate():
    from vexinter import hubspot, invoiceninja, salesforce, stripe
    for mod in (invoiceninja, stripe, hubspot, salesforce):
        cond = mod.example_condition()
        validate_condition(cond)  # raises on malformed DSL
        assert cond["op"] in ("all", "within_window")
