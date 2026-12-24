"""Approval-fatigue telemetry: per-tool aggregation over the HITL log.

The signal is a lint input, never a verdict: approval_rate only means
something when eligible_approvers shows someone else could have said
no.
"""
from examples.demo_crm_billing import CONDITION, DATA
from vexinter import Vexinter
from vexinter.core.metrics import approval_fatigue
from vexinter.core.recovery import CaseStatus
from vexinter.demo import BillingAdapter, CrmAdapter


def _run(billing=None, **kw):
    vex = Vexinter(embedded=True,
                   adapters=[CrmAdapter(), billing or BillingAdapter()],
                   **kw)
    t = vex.task(agent="a", objective="o", condition=CONDITION,
                 input={"email": DATA["email"]})
    t.__enter__()
    c = t.tools.crm.create_customer(DATA)
    t.tools.billing.create_invoice({"customer_id": c.id, "amount": 100})
    return vex, t


def _waiting_case(t):
    t.verify()
    case = t.recover(failed_tool="billing.create_invoice")
    assert case.status == CaseStatus.WAITING_HUMAN
    return case


def _failing_billing():
    return BillingAdapter(fail_first=1, supports_idempotency=False)


def test_decided_case_reports_latency_rate_and_operator():
    vex, t = _run(_failing_billing())
    case = _waiting_case(t)
    t.decide(case.id, "retry")

    fat = approval_fatigue(vex._rt.store, approvers={"ana", "luis"})
    tool = fat["by_tool"]["billing.create_invoice"]
    assert tool["cases_requested"] == 1
    assert tool["cases_decided"] == 1
    assert tool["cases_pending"] == 0
    assert tool["decisions"] == 1
    assert tool["decisions_by_action"] == {"retry": 1}
    assert tool["approval_rate"] == 1.0
    assert tool["operators"] == {"operator": 1}
    assert tool["median_time_to_decide_s"] is not None
    assert tool["median_time_to_decide_s"] >= 0
    assert fat["eligible_approvers"] == 2
    assert fat["pending_cases"] == 0
    t.__exit__(None, None, None)


def test_pending_case_is_censored_not_in_the_median():
    vex, t = _run(_failing_billing())
    _waiting_case(t)

    fat = approval_fatigue(vex._rt.store)
    tool = fat["by_tool"]["billing.create_invoice"]
    assert tool["cases_requested"] == 1
    assert tool["cases_decided"] == 0
    assert tool["cases_pending"] == 1
    assert tool["approval_rate"] is None
    assert tool["median_time_to_decide_s"] is None
    # right-censored wait shows up only as backlog age
    assert tool["oldest_pending_s"] is not None
    assert tool["oldest_pending_s"] >= 0
    # no registry passed: unknown pool, not a pool of zero
    assert fat["eligible_approvers"] is None
    t.__exit__(None, None, None)


def test_reverify_counts_as_decision_but_not_approval():
    vex, t = _run(_failing_billing())
    case = _waiting_case(t)
    t.decide(case.id, "reverify")
    assert case.status == CaseStatus.WAITING_HUMAN
    t.decide(case.id, "retry", operator="ana")

    fat = approval_fatigue(vex._rt.store, approvers={"ana", "operator"})
    tool = fat["by_tool"]["billing.create_invoice"]
    # one case, two human decisions: reverify does not resolve it
    assert tool["cases_decided"] == 1
    assert tool["cases_pending"] == 0
    assert tool["decisions"] == 2
    assert tool["decisions_by_action"] == {"reverify": 1, "retry": 1}
    assert tool["approval_rate"] == 0.5
    assert tool["operators"] == {"operator": 1, "ana": 1}
    # latency is measured to the FIRST decision
    assert tool["median_time_to_decide_s"] is not None
    t.__exit__(None, None, None)


def test_close_counts_as_non_approval():
    vex, t = _run(_failing_billing())
    case = _waiting_case(t)
    t.decide(case.id, "close", operator="luis")

    fat = approval_fatigue(vex._rt.store)
    tool = fat["by_tool"]["billing.create_invoice"]
    assert tool["decisions_by_action"] == {"close": 1}
    assert tool["approval_rate"] == 0.0
    assert tool["operators"] == {"luis": 1}
    t.__exit__(None, None, None)


def test_empty_log_reports_empty_by_tool():
    vex = Vexinter(embedded=True, adapters=[CrmAdapter(), BillingAdapter()])
    fat = approval_fatigue(vex._rt.store, approvers={"solo"})
    assert fat["by_tool"] == {}
    assert fat["pending_cases"] == 0
    assert fat["eligible_approvers"] == 1


def test_admin_summary_exposes_the_fatigue_block():
    from fastapi.testclient import TestClient

    from services.app import make_app
    from vexinter.core.store import InMemoryEventStore
    from vexinter.demo import BillingSystem, CrmSystem

    app = make_app(store=InMemoryEventStore(),
                   adapters=[CrmSystem(), BillingSystem()],
                   dev_mode=False, admin_token="admin-token-1234",
                   operators={"ana": "ana-token-123456",
                              "luis": "luis-token-123456"})
    r = TestClient(app).get(
        "/v1/admin/summary",
        headers={"X-Vex-Admin": "admin-token-1234"})
    assert r.status_code == 200
    fat = r.json()["approval_fatigue"]
    # ana + luis + the admin token itself are all eligible approvers
    assert fat["eligible_approvers"] == 3
    assert fat["by_tool"] == {}
