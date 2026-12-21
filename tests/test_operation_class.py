"""Operation-class floor (fail-closed) and verdict `action` field.

The declared `operation_class` label can only escalate above the
shape-derived floor; the ambiguous residue (no shape signal, no
declaration) resolves to the most cautious class. Verdicts carry a
first-class `action` derived from failure reasons through a closed,
versioned mapping; unmodeled reasons are preserved raw and counted.
"""
from datetime import UTC, datetime

from vexinter.core.conditions import (
    ACTION_SCHEMA_VERSION,
    NodeResult,
    VerdictAction,
    derive_action,
)
from vexinter.core.events import EventDraft, EventType
from vexinter.core.metrics import compute_metrics
from vexinter.core.store import EventQuery, InMemoryEventStore
from vexinter.core.taskrun import TaskRun
from vexinter.core.tools import (
    Observation,
    OperationClass,
    SourceRouter,
    ToolCompensation,
    ToolSpec,
    effective_operation_class,
    operation_class_floor,
)
from vexinter.core.verifier import Verifier


def _spec(**kw) -> ToolSpec:
    return ToolSpec(system="s", name="t", **kw)


# === operation class floor =============================================


def test_baw_spec_without_shape_or_declaration_is_cautious():
    spec = _spec()
    assert operation_class_floor(spec) is None
    assert effective_operation_class(spec) is OperationClass.EFFECTFUL_IRREVERSIBLE


def test_explicit_read_declaration_lowers_the_residue():
    spec = _spec(operation_class=OperationClass.READ)
    assert effective_operation_class(spec) is OperationClass.READ


def test_default_read_is_not_a_declaration():
    # Same value as the default, but never passed: still residue.
    spec = ToolSpec.model_validate({"system": "s", "name": "t"})
    assert "operation_class" not in spec.model_fields_set
    assert effective_operation_class(spec) is OperationClass.EFFECTFUL_IRREVERSIBLE


def test_get_method_floors_at_read():
    spec = _spec(method="GET")
    assert operation_class_floor(spec) is OperationClass.READ
    assert effective_operation_class(spec) is OperationClass.READ


def test_post_without_idempotency_floors_at_irreversible():
    spec = _spec(method="POST")
    assert operation_class_floor(spec) is OperationClass.EFFECTFUL_IRREVERSIBLE
    assert effective_operation_class(spec) is OperationClass.EFFECTFUL_IRREVERSIBLE


def test_post_with_idempotency_floors_at_idempotent_write():
    spec = _spec(method="POST", supports_idempotency=True)
    assert operation_class_floor(spec) is OperationClass.IDEMPOTENT_WRITE


def test_put_and_delete_are_http_idempotent():
    for m in ("PUT", "DELETE"):
        assert operation_class_floor(_spec(method=m)) is OperationClass.IDEMPOTENT_WRITE


def test_patch_without_idempotency_is_ambiguous():
    assert operation_class_floor(_spec(method="PATCH")) is OperationClass.EFFECTFUL_IRREVERSIBLE


def test_declared_label_cannot_deescalate_below_the_floor():
    spec = _spec(method="POST",
                 operation_class=OperationClass.REVERSIBLE_WRITE)
    assert effective_operation_class(spec) is OperationClass.EFFECTFUL_IRREVERSIBLE


def test_declared_label_can_escalate_above_the_floor():
    spec = _spec(method="GET",
                 operation_class=OperationClass.EFFECTFUL_IRREVERSIBLE)
    assert effective_operation_class(spec) is OperationClass.EFFECTFUL_IRREVERSIBLE


def test_write_hints_floor_without_a_method():
    spec = _spec(compensation=ToolCompensation(tool="undo"))
    assert operation_class_floor(spec) is OperationClass.REVERSIBLE_WRITE
    # A declared READ cannot de-escalate below the shape floor.
    assert effective_operation_class(
        _spec(compensation=ToolCompensation(tool="undo"),
              operation_class=OperationClass.READ)
    ) is OperationClass.REVERSIBLE_WRITE


def test_once_per_execution_is_write_shaped():
    assert operation_class_floor(_spec(once_per_execution=True)) is OperationClass.IDEMPOTENT_WRITE


# === verdict action ====================================================


def _node(reason=None, outcome="inconclusive", children=None) -> NodeResult:
    return NodeResult(op="t", outcome=outcome, reason=reason,
                      children=children or [])


def test_met_verdict_has_no_action():
    assert derive_action(_node(outcome="met")) == (None, [])
    assert derive_action(None) == (None, [])


def test_read_side_reasons_map_to_reverify():
    for reason in ("consistency", "unavailable", "not_independent"):
        action, unmodeled = derive_action(_node(reason=reason))
        assert action is VerdictAction.REVERIFY, reason
        assert unmodeled == []


def test_setup_and_reference_reasons_map_to_human():
    for reason in ("no_baseline", "unresolved_reference"):
        action, _ = derive_action(_node(reason=reason))
        assert action is VerdictAction.HUMAN, reason


def test_missing_step_evidence_maps_to_retry():
    for reason in ("step_missing", "no_result"):
        action, _ = derive_action(_node(reason=reason))
        assert action is VerdictAction.RETRY, reason


def test_most_restrictive_action_wins_across_the_tree():
    tree = _node(children=[_node("consistency"), _node("unresolved_reference")])
    action, unmodeled = derive_action(tree)
    assert action is VerdictAction.HUMAN
    assert unmodeled == []


def test_unmodeled_reason_is_preserved_raw_not_defaulted():
    action, unmodeled = derive_action(_node(reason="brand_new_reason"))
    assert action is None
    assert unmodeled == ["brand_new_reason"]


def test_failure_without_reason_yields_no_action():
    action, unmodeled = derive_action(_node(outcome="not_met"))
    assert action is None
    assert unmodeled == []


# === verdict integration ===============================================


class _DictSystem:
    system = "dict"

    def tools(self):
        return {}

    def invoke(self, tool, req):
        raise AssertionError("no tools")

    def observe(self, query):
        return Observation(data={}, observed_at=datetime.now(UTC),
                           source="dict/test", consistency="strong")


def test_untouched_without_baseline_yields_human_action_and_schema():
    store = InMemoryEventStore()
    run = TaskRun(task_id="task:t1", execution_id="exec:e1",
                  agent_id="a", objective="o",
                  condition={"op": "exists", "system": "dict",
                             "query": {"type": "x"}},
                  input={},
                  untouched=[{"system": "dict", "query": {"type": "x"}}])
    v = Verifier(store, SourceRouter([_DictSystem()])).verify(run)
    assert v.status == "inconclusive"
    assert v.action is VerdictAction.HUMAN
    assert v.action_schema == ACTION_SCHEMA_VERSION
    assert v.unmodeled_reason is None
    ev = next(e for e in store.query(EventQuery(
        types={EventType.VERIFIER_VERDICT})) if e.id == v.event_id)
    assert ev.payload["action"] == "human"
    assert ev.payload["action_schema"] == ACTION_SCHEMA_VERSION
    assert ev.payload["unmodeled_reason_count"] == 0


def test_metrics_count_unmodeled_reason_fallthroughs():
    store = InMemoryEventStore()
    store.append(EventDraft(
        type=EventType.VERIFIER_VERDICT,
        payload={"status": "inconclusive", "action": None,
                 "unmodeled_reason": ["odd_reason", "odd_reason_2"]}),
        stream="exec:e1")
    m = compute_metrics(store)
    assert m["unmodeled_reason_count"] == 2
    assert m["unmodeled_reasons"] == {"odd_reason": 1, "odd_reason_2": 1}
    assert m["verdict_actions"] == {"none": 1}
