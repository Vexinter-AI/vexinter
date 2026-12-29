"""Verification quality: the five feedback items from the dev.to review.

1. State diff with scope (`untouched` queries diffed post-execution).
2. False-negative metric (reported failure but the work happened).
3. Condition-mutation testing (drop a clause, count verdict flips).
4. Verify-read delta (action->read timestamps in the evidence record).
5. Upstream failures observable (`step_ok` binds output to input).
"""
from datetime import UTC, datetime

from vexinter import Vexinter
from vexinter.core.conditions import (
    EvalContext,
    condition_mutations,
    eval_condition,
    mutation_lint,
    mutation_report,
    recorded_router,
    snapshot_key,
    validate_condition,
)
from vexinter.core.events import EventDraft, EventType
from vexinter.core.metrics import compute_metrics
from vexinter.core.store import EventQuery, InMemoryEventStore
from vexinter.core.taskrun import TaskRun
from vexinter.core.tools import Observation, SourceRouter
from vexinter.core.verifier import Verifier
from vexinter.demo import CrmSystem

DATA = {"name": "Ana", "email": "ana@example.com"}

COND_EXISTS = {
    "op": "exists", "system": "crm",
    "query": {"type": "customer",
              "where": {"email": {"$ref": "input.email"}}},
}


def _run(condition=None, **kw) -> TaskRun:
    return TaskRun(task_id="task:t1", execution_id="exec:e1",
                   agent_id="a", objective="o",
                   condition=condition or COND_EXISTS,
                   input={"email": DATA["email"]}, **kw)


class _DictSystem:
    """Minimal adapter: observe() reads a mutable dict, no tools."""
    system = "dict"

    def __init__(self, data):
        self.data = data

    def tools(self):
        return {}

    def invoke(self, tool, req):
        raise AssertionError("no tools in this test")

    def observe(self, query):
        q = dict(query)
        q.pop("many", None)
        return Observation(data=self.data, observed_at=datetime.now(UTC),
                           source="dict/test", consistency="strong")


# === 1. State diff with scope ==========================================


def test_untouched_unchanged_keeps_the_verdict_met():
    crm = CrmSystem()
    vex = Vexinter(embedded=True, adapters=[crm])
    untouched = [{"system": "crm",
                  "query": {"type": "customer",
                            "where": {"email": "ghost@example.com"}}}]
    with vex.task(agent="a", objective="o", condition=COND_EXISTS,
                  input={"email": DATA["email"]},
                  untouched=untouched) as t:
        t.tools.crm.create_customer(DATA)
        v = t.verify()
        assert v.status == "met"
        # the diff ran as part of the verdict tree
        ops = [c["op"] for c in v.tree.flatten()] if v.tree else []
        assert "untouched_scope" in ops


def test_untouched_changed_fails_the_verdict():
    """An undeclared side effect on a declared-untouched query is a
    not_met even when every written condition passes."""
    crm = CrmSystem()
    vex = Vexinter(embedded=True, adapters=[crm])
    untouched = [{"system": "crm",
                  "query": {"type": "customer",
                            "where": {"email": {"$ref": "input.email"}}}}]
    with vex.task(agent="a", objective="o", condition=COND_EXISTS,
                  input={"email": DATA["email"]},
                  untouched=untouched) as t:
        t.tools.crm.create_customer(DATA)
        v = t.verify()
        assert v.status == "not_met"
        assert "untouched" in (v.detail or "") or any(
            c.op == "untouched_scope" and c.outcome == "not_met"
            for c in v.tree.children)


COND_DICT = {"op": "exists", "system": "dict", "query": {"type": "x"}}


def test_untouched_ignore_paths_absorb_volatile_fields():
    store = InMemoryEventStore()
    adapter = _DictSystem({"status": "ok", "seen_at": 1})
    router = SourceRouter([adapter])
    run = _run(condition=COND_DICT)
    run.untouched = [{"system": "dict",
                      "query": {"type": "x"},
                      "ignore": ["seen_at"]}]
    run.pre_snapshot[snapshot_key("dict", {"type": "x"})] = Observation(
        data={"status": "ok", "seen_at": 1},
        observed_at=datetime.now(UTC), source="dict/test",
        consistency="strong")
    verifier = Verifier(store, router)
    adapter.data = {"status": "ok", "seen_at": 2}   # only ignored field moved
    assert verifier.verify(run).status == "met"
    adapter.data = {"status": "changed", "seen_at": 2}
    assert verifier.verify(run).status == "not_met"


def test_untouched_without_baseline_is_inconclusive_not_met():
    store = InMemoryEventStore()
    adapter = _DictSystem({"a": 1})
    run = _run(condition=COND_DICT)
    run.untouched = [{"system": "dict", "query": {"type": "x"}}]
    v = Verifier(store, SourceRouter([adapter])).verify(run)
    assert v.status == "inconclusive"


def test_remote_task_body_carries_untouched():
    from vexinter.remote import _task_create_body
    body = _task_create_body(
        agent="a", objective="o", condition=COND_EXISTS, input={},
        snapshot=[], untouched=[{"system": "s", "query": {"q": 1}}])
    assert body["untouched"] == [{"system": "s", "query": {"q": 1}}]
    body2 = _task_create_body(
        agent="a", objective="o", condition=COND_EXISTS, input={},
        snapshot=[])
    assert "untouched" not in body2


# === 2. False-negative metric ==========================================


def _exec_events(store, execution_id, events):
    for payload_type, payload in events:
        store.append(EventDraft(type=payload_type, payload=payload,
                                task_id="task:t", execution_id=execution_id),
                     stream="task:t")


def test_false_negative_counted_when_work_happened_despite_failure():
    store = InMemoryEventStore()
    _exec_events(store, "exec:fn", [
        (EventType.TOOL_RETURNED, {"ok": False, "tool": "x.y"}),
        (EventType.VERIFIER_VERDICT, {"status": "met", "scope": "task"}),
    ])
    _exec_events(store, "exec:fs", [
        (EventType.TOOL_RETURNED, {"ok": True, "tool": "x.y"}),
        (EventType.VERIFIER_VERDICT, {"status": "not_met", "scope": "task"}),
    ])
    _exec_events(store, "exec:clean", [
        (EventType.TOOL_RETURNED, {"ok": False, "tool": "x.y"}),
        (EventType.VERIFIER_VERDICT, {"status": "not_met", "scope": "task"}),
    ])
    m = compute_metrics(store)
    assert m["false_negatives_detected"] == 1
    assert m["false_successes_detected"] == 1


# === 3. Condition mutation =============================================


def test_condition_mutations_drop_one_clause_at_a_time():
    cond = {"op": "all", "args": [
        {"op": "exists", "system": "a", "query": {"k": 1}},
        {"op": "exists", "system": "b", "query": {"k": 2}},
        {"op": "count", "system": "a", "query": {"k": 1}, "equals": 1},
    ]}
    validate_condition(cond)
    muts = condition_mutations(cond)
    assert len(muts) == 3
    for m in muts:
        validate_condition(m)
        assert len(m["args"]) == 2


def test_mutation_report_counts_flips_on_a_known_bad_run():
    """Recorded router replays observations; dropping the clause that
    carries the failure flips the verdict and is counted."""
    cond = {"op": "all", "args": [
        {"op": "exists", "system": "crm",
         "query": {"type": "customer", "where": {"email": "a@x.com"}}},
        {"op": "exists", "system": "billing",
         "query": {"type": "invoice", "where": {"customer_id": "c1"}}},
    ]}
    obs = {
        snapshot_key("crm", {"type": "customer",
                             "where": {"email": "a@x.com"}}): {"id": "c1"},
        snapshot_key("billing", {"type": "invoice",
                                 "where": {"customer_id": "c1"}}): None,
    }
    router = recorded_router(obs)

    def evaluate(node):
        return eval_condition(node, EvalContext({}, {}), router).outcome

    report = mutation_report(cond, evaluate)
    assert report["baseline"] == "not_met"          # invoice missing
    assert report["mutations"] == 2
    assert report["flips"] == 1                     # dropping the billing clause
    assert report["flip_rate"] == 0.5
    flipped = [r for r in report["results"] if r["flipped"]]
    assert flipped[0]["outcome"] == "met"


def test_recorded_router_missing_key_surfaces_as_unavailable():
    router = recorded_router({})
    r = eval_condition(
        {"op": "exists", "system": "s", "query": {"k": 1}},
        EvalContext({}, {}), router)
    assert r.outcome == "inconclusive"
    assert r.reason == "unavailable"


# === 4. Verify-read delta ==============================================


def test_verify_read_delta_is_logged_in_the_verdict_event():
    crm = CrmSystem()
    vex = Vexinter(embedded=True, adapters=[crm])
    with vex.task(agent="a", objective="o", condition=COND_EXISTS,
                  input={"email": DATA["email"]}) as t:
        t.tools.crm.create_customer(DATA)
        v = t.verify()
        store = t._rt.store
        assert v.event_id
    ev = next(e for e in store.query(EventQuery(
        types={EventType.VERIFIER_VERDICT}))
        if e.id == v.event_id)
    p = ev.payload
    assert p["verify_read_delta_s"] is not None
    assert p["verify_read_delta_s"] >= 0
    assert p["last_action_ts"] is not None
    # every recorded read carries its own delta against the action
    entries = p["evidence"]
    assert entries and all("read_delta_s" in e for e in entries)
    assert all(e["read_delta_s"] is not None for e in entries)


# === 5. Upstream failures observable ===================================


def test_step_ok_gates_on_the_recorded_step_result():
    node = {"op": "step_ok", "step": "s1"}
    validate_condition(node)

    def ev(steps):
        ctx = EvalContext({}, {})
        ctx.bindings["steps"] = steps
        return eval_condition(node, ctx, recorded_router({})).outcome

    assert ev({"s1": {"ok": False}}) == "not_met"
    assert ev({"s1": {"ok": True}}) == "met"
    assert ev({}) == "inconclusive"                  # step_missing
    assert ev({"s1": {"data": {}}}) == "inconclusive"  # no_result


def test_step_ok_inside_all_fails_the_whole_condition():
    cond = {"op": "all", "args": [
        {"op": "step_ok", "step": "s1"},
        {"op": "exists", "system": "crm",
         "query": {"type": "customer", "where": {"email": "a@x.com"}}},
    ]}
    obs = {snapshot_key("crm", {"type": "customer",
                                "where": {"email": "a@x.com"}}): {"id": "c"}}
    ctx = EvalContext({}, {})
    ctx.bindings["steps"] = {"s1": {"ok": False}}
    r = eval_condition(cond, ctx, recorded_router(obs))
    assert r.outcome == "not_met"


# === 6. Mutation lint report ==========================================


def _lint_corpus():
    """Two fault classes the condition catches + one control."""
    crm_q = {"type": "customer", "where": {"email": "a@x.com"}}
    bill_q = {"type": "invoice", "where": {"customer_id": "c1"}}

    def obs(crm, bill):
        return {
            snapshot_key("crm", crm_q): crm,
            snapshot_key("billing", bill_q): bill,
        }

    cond = {"op": "all", "args": [
        {"op": "exists", "system": "crm", "query": crm_q},
        {"op": "exists", "system": "billing", "query": bill_q},
    ]}
    corpus = [
        {"observations": obs({"id": "c1"}, {"id": "i1"})},
        {"observations": obs(None, {"id": "i1"}),
         "fault_class": "missing_customer"},
        {"observations": obs({"id": "c1"}, None),
         "fault_class": "missing_invoice"},
    ]
    return cond, corpus


def test_mutation_lint_marks_load_bearing_clauses():
    cond, corpus = _lint_corpus()
    report = mutation_lint(cond, corpus, show_min=3)
    assert report["status"] == "ok"
    assert report["corpus"]["known_bad"] == 2
    assert {c["verdict"] for c in report["clauses"]} == {"load-bearing"}
    assert all(c["catches"] == 1 for c in report["clauses"])
    assert report["warnings"] == []


def test_mutation_lint_flags_redundant_clause():
    crm_q = {"type": "customer", "where": {"email": "a@x.com"}}
    leaf = {"op": "exists", "system": "crm", "query": crm_q}
    cond = {"op": "all", "args": [dict(leaf), dict(leaf)]}
    corpus = [
        {"observations": {snapshot_key("crm", crm_q): {"id": "c1"}}},
        {"observations": {snapshot_key("crm", crm_q): None},
         "fault_class": "missing_customer"},
    ]
    report = mutation_lint(cond, corpus, show_min=2)
    # removing either duplicate leaves the other: never flips
    assert {c["verdict"] for c in report["clauses"]} == {"redundant"}
    assert all(c["catches"] == 0 for c in report["clauses"])


def test_mutation_lint_insufficient_evidence_below_show_min():
    cond, corpus = _lint_corpus()
    report = mutation_lint(cond, corpus[:2])  # default show_min=10
    assert report["status"] == "insufficient_evidence"
    assert report["corpus"]["runs"] == 2
    assert report["clauses"] == []


def test_mutation_lint_coverage_hole_warn_bar_scales_with_class():
    """A fault class the condition cannot see produces silent passes;
    effectful_irreversible warns on 1, read needs 5."""
    cond = {"op": "exists", "system": "crm",
            "query": {"type": "customer", "where": {"email": "a@x.com"}}}
    key = snapshot_key("crm", {"type": "customer",
                               "where": {"email": "a@x.com"}})
    corpus = [{"observations": {key: {"id": "c1"}},
               "fault_class": "wrong_amount"} for _ in range(3)]

    strict = mutation_lint(cond, corpus, operation_class="effectful_irreversible",
                           show_min=3)
    assert strict["status"] == "coverage_holes"
    assert strict["coverage_holes"][0]["silent_passes"] == 3
    assert strict["coverage_holes"][0]["warn_bar"] == 1

    lax = mutation_lint(cond, corpus, operation_class="read", show_min=3)
    assert lax["status"] == "ok"
    assert lax["coverage_holes"] == []

    import json
    json.dumps(strict)  # report must be CI-serializable


# === CLI: vexinter conditions lint =======================================


def _write_corpus(tmp_path, runs):
    import json
    p = tmp_path / "corpus.jsonl"
    with open(p, "w") as fh:
        fh.writelines(json.dumps(r) + "\n" for r in runs)
    return p


def _write_templates(tmp_path, name, payload):
    import json
    p = tmp_path / name
    p.write_text(json.dumps(payload))
    return p


def test_conditionlint_cli_ok_and_coverage_hole(tmp_path, capsys):
    from vexinter.conditionlint import main as lint_main
    cond, corpus = _lint_corpus()
    cpath = _write_corpus(tmp_path, corpus)
    good = _write_templates(tmp_path, "good.json",
                            {"good": {"condition": cond}})
    # good template: every known-bad run is caught -> status ok
    assert lint_main(["--corpus", str(cpath),
                      "--templates", str(good),
                      "--show-min", "3"]) == 0

    blind = {"op": "exists", "system": "unrelated",
             "query": {"type": "zzz"}}
    bad = _write_templates(tmp_path, "bad.json",
                           {"blind": {"condition": blind}})
    # the blind template never sees the faults -> silent passes
    corpus_holes = [
        {"observations": {snapshot_key("unrelated",
                                       {"type": "zzz"}): {"id": "x"}},
         "fault_class": "missing_customer"}
        for _ in range(3)]
    cpath2 = _write_corpus(tmp_path, corpus_holes)
    assert lint_main(["--corpus", str(cpath2),
                      "--templates", str(bad),
                      "--show-min", "3",
                      "--operation-class", "effectful_irreversible"]) == 1
    # --no-fail keeps CI green while still printing the report
    assert lint_main(["--corpus", str(cpath2),
                      "--templates", str(bad),
                      "--show-min", "3",
                      "--operation-class", "effectful_irreversible",
                      "--no-fail"]) == 0


def test_conditionlint_cli_rejects_bad_inputs(tmp_path):
    from vexinter.conditionlint import main as lint_main
    empty = tmp_path / "empty"
    empty.mkdir()
    assert lint_main(["--corpus", str(empty),
                      "--templates", str(empty)]) == 2
