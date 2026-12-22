"""Re-verification deadline: the bound the sources promise, not a
fixed attempt count."""
from datetime import timedelta

from examples.demo_crm_billing import CONDITION, DATA
from vexinter import Vexinter
from vexinter.core.events import EventType, now
from vexinter.core.metrics import compute_metrics
from vexinter.core.recovery import CaseStatus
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
