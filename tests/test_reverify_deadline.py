"""Re-verification deadline: the bound the sources promise, not a
fixed attempt count."""
from datetime import timedelta

from examples.demo_crm_billing import CONDITION, DATA
from vexinter import Vexinter
from vexinter.core.events import EventType, now
from vexinter.core.metrics import compute_metrics
from vexinter.core.recovery import CaseStatus
from vexinter.core.store import EventQuery
from vexinter.demo import BillingAdapter, CrmAdapter


def _run(billing, **kw):
    vex = Vexinter(embedded=True, adapters=[CrmAdapter(), billing], **kw)
    t = vex.task(agent="a", objective="o", condition=CONDITION,
                 input={"email": DATA["email"]})
    t.__enter__()
    c = t.tools.crm.create_customer(DATA)
    t.tools.billing.create_invoice({"customer_id": c.id, "amount": 100})
    return vex, t


def test_declared_bound_sets_deadline_and_growing_spacing():
    billing = BillingAdapter(read_consistency="eventual",
                             staleness_bound_s=100)
    vex, t = _run(billing, followup_delay_s=10)
    v = t.verify()
    assert v.status == "inconclusive"
    assert v.confirm_bound_s == 100
    assert v.confirm_deadline is not None
    assert v.bound_exceeded is False

    results = t.run_followups(at=now() + timedelta(seconds=11))
    assert results[-1].status == "inconclusive"
    pending = vex._rt.scheduler._pending
    assert len(pending) == 1
    # spacing grew geometrically and stays inside the promised bound
    assert pending[0].next_delay_s == 20
    assert pending[0].deadline == v.confirm_deadline

    # once the promised bound expires without 'met', the case
    # escalates to the recovery engine (human queue), it does not
    # keep polling forever
    results = t.run_followups(at=now() + timedelta(seconds=200))
    assert results[-1].status == "inconclusive"
    assert vex._rt.scheduler._pending == []
    cases = t.pending_cases()
    assert cases and cases[0].status == CaseStatus.WAITING_HUMAN
    assert any(e.type == EventType.HUMAN_DECISION_REQUESTED
               for e in t.events())
    t.__exit__(None, None, None)


def test_undeclared_bound_keeps_attempt_cap():
    billing = BillingAdapter(read_consistency="eventual")
    vex, t = _run(billing, followup_delay_s=10)
    v = t.verify()
    assert v.status == "inconclusive"
    assert v.confirm_deadline is None

    # three failed follow-ups (spacing grows 10 -> 20 -> 40) then
    # escalation, as before
    for seconds in (10, 31, 71):
        t.run_followups(at=now() + timedelta(seconds=seconds))
    assert vex._rt.scheduler._pending == []
    assert t.pending_cases()
    t.__exit__(None, None, None)


def test_bound_exceeded_flags_promise_violation():
    # deterministic: re-emit the same tree with an action anchor far
    # enough in the past that the read delta breaks the bound
    billing = BillingAdapter(read_consistency="eventual",
                             staleness_bound_s=5)
    vex, t = _run(billing)
    v = t.verify()
    assert v.status == "inconclusive"
    assert v.bound_exceeded is False
    stale = vex._rt.verifier.from_node(
        t.run, v.tree,
        action_ts=now() - timedelta(seconds=30))
    assert stale.bound_exceeded is True
    assert stale.confirm_bound_s == 5
    metrics = compute_metrics(vex._rt.store)
    assert metrics["verify_bound_violations"] >= 1
    t.__exit__(None, None, None)


def test_bound_exceeded_metrics_attribute_per_system():
    billing = BillingAdapter(read_consistency="eventual",
                             staleness_bound_s=5)
    vex, t = _run(billing)
    v = t.verify()
    for _ in range(3):
        vex._rt.verifier.from_node(
            t.run, v.tree,
            action_ts=now() - timedelta(seconds=30))
    m = compute_metrics(vex._rt.store)
    # 3 exceeded verdicts + the clean verify() all touched billing's
    # eventual read
    assert m["bound_exceeded_by_system"]["billing"] == 3
    assert m["bound_verdict_rate_by_system"]["billing"] == 0.75
    # default threshold is 3 exceeded verdicts: re-declaration review
    assert m["bound_redeclare_review"] == ["billing"]
    t.__exit__(None, None, None)


def test_bound_redeclare_threshold_is_configurable(monkeypatch):
    monkeypatch.setenv("VEXINTER_BOUND_REDECLARE_MIN_EXCEEDED", "10")
    billing = BillingAdapter(read_consistency="eventual",
                             staleness_bound_s=5)
    vex, t = _run(billing)
    v = t.verify()
    for _ in range(3):
        vex._rt.verifier.from_node(
            t.run, v.tree,
            action_ts=now() - timedelta(seconds=30))
    m = compute_metrics(vex._rt.store)
    assert m["bound_exceeded_by_system"]["billing"] == 3
    assert m["bound_redeclare_review"] == []
    t.__exit__(None, None, None)


def test_bound_redeclare_clears_review_and_resets_count():
    billing = BillingAdapter(read_consistency="eventual",
                             staleness_bound_s=5)
    vex, t = _run(billing)
    v = t.verify()
    for _ in range(3):
        vex._rt.verifier.from_node(
            t.run, v.tree,
            action_ts=now() - timedelta(seconds=30))
    assert "billing" in compute_metrics(
        vex._rt.store)["bound_redeclare_review"]

    res = vex._rt.redeclare_staleness_bound("billing", 60)
    assert res["old_bound_s"] == 5 and res["new_bound_s"] == 60
    assert vex._rt.router.staleness_bound("billing") == 60

    m = compute_metrics(vex._rt.store)
    # violations against the OLD promise no longer count: the flag
    # reflects the current declaration, not history
    assert m["bound_redeclare_review"] == []
    assert m["bound_exceeded_by_system"].get("billing", 0) == 0
    assert "billing" in m["bound_last_redeclared"]

    # a fresh exceed against the NEW bound counts again, from zero
    stale = vex._rt.verifier.from_node(
        t.run, v.tree, action_ts=now() - timedelta(seconds=120))
    assert stale.bound_exceeded is True
    assert stale.confirm_bound_s == 60
    m2 = compute_metrics(vex._rt.store)
    assert m2["bound_exceeded_by_system"]["billing"] == 1

    events = vex._rt.store.query(EventQuery(
        types={EventType.BOUND_REDECLARED}))
    assert len(events) == 1
    assert events[0].payload["new_bound_s"] == 60
    t.__exit__(None, None, None)


def test_bound_redeclare_replays_on_restart():
    from vexinter.core.runtime import LocalRuntime

    billing = BillingAdapter(read_consistency="eventual",
                             staleness_bound_s=5)
    vex, t = _run(billing)
    vex._rt.redeclare_staleness_bound("billing", 60)
    # restart: fresh runtime + fresh adapter still configured with the
    # OLD bound, same durable log. The replayed event must win.
    billing2 = BillingAdapter(read_consistency="eventual",
                              staleness_bound_s=5)
    rt2 = LocalRuntime([CrmAdapter(), billing2], store=vex._rt.store)
    assert rt2.router.staleness_bound("billing") == 60
    t.__exit__(None, None, None)


def test_bound_redeclare_validates_input():
    vex = Vexinter(embedded=True, adapters=[CrmAdapter(),
                                           BillingAdapter()])
    try:
        try:
            vex._rt.redeclare_staleness_bound("billing", -1)
            assert False, "negative bound accepted"
        except ValueError:
            pass
        try:
            vex._rt.redeclare_staleness_bound("nope", 10)
            assert False, "unknown system accepted"
        except Exception as e:
            assert "unknown system" in str(e)
    finally:
        vex._rt.store.close() if hasattr(vex._rt.store, "close") else None


def test_met_within_bound_never_escalates():
    billing = BillingAdapter(read_consistency="eventual",
                             staleness_bound_s=100)
    vex, t = _run(billing, followup_delay_s=10)
    t.verify()
    billing.tick()
    results = t.run_followups(at=now() + timedelta(seconds=11))
    assert results[-1].status == "met"
    assert vex._rt.scheduler._pending == []
    assert not t.pending_cases()
    t.__exit__(None, None, None)
