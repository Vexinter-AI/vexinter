"""Delegation governance (P1): condition-policy inheritance down the
sub-task tree, monotone tightening, delegator allowlists, and the
delegation chain recorded in SUB_TASK_CREATED / TASK_CREATED.

A sub-task can never loosen the condition policy its ancestors
enforced: the parent's effective policy (agent + tenant + inherited)
becomes the child's ``inherited_policy``, merged monotonically when
the child resolves its own condition -- both at delegation time and
again when the delegatee turns the sub-task into a task.
"""

from fastapi.testclient import TestClient

from services.app import make_app
from vexinter.core.store import EventQuery, InMemoryEventStore
from vexinter.core.tiers import TierManager, set_tier_manager
from vexinter.demo import BillingSystem, CrmSystem

ADMIN = {"x-vex-admin": "tok"}

T1_COND = {"op": "all", "args": [
    {"op": "exists", "system": "crm",
     "query": {"type": "customer",
               "where": {"email": {"$ref": "input.email"}}},
     "as": "customer"},
    {"op": "field_equals", "from": "customer", "path": "email",
     "equals": {"$ref": "input.email"}}]}
T2_COND = {"op": "exists", "system": "crm",
           "query": {"type": "lead"}}
FREE_FORM = {"op": "exists", "system": "crm",
             "query": {"type": "customer"}}


def _app(store=None):
    store = store or InMemoryEventStore()
    set_tier_manager(TierManager(store=store))
    return make_app(store=store,
                    adapters=[CrmSystem(), BillingSystem()],
                    dev_mode=True, admin_token="tok")


def _enroll(c, agent_id, **kw):
    body = {"agent_id": agent_id}
    body.update(kw)
    r = c.post("/v1/identity/agents", json=body, headers=ADMIN)
    assert r.status_code == 200, r.text


def _template(c, tid, condition=T1_COND, status="approved"):
    r = c.post("/v1/admin/condition-templates", headers=ADMIN, json={
        "template_id": tid, "condition": condition, "status": status})
    assert r.status_code == 200, r.text


def _task(c, agent="parent", **extra):
    body = {"agent": agent, "objective": "do something",
            "condition": FREE_FORM, "input": {}}
    body.update(extra)
    r = c.post("/v1/tasks", json=body)
    assert r.status_code == 200, r.text
    return r.json()


def _delegate(c, parent_ref, agent_id="child", **extra):
    body = {"agent_id": agent_id, "objective": "sub work"}
    body.update(extra)
    return c.post(f"/v1/tasks/{parent_ref}/subtasks", json=body)


# === inherited condition policy ==========================================


def test_subtask_cannot_use_freeform_when_parent_requires_templates():
    c = TestClient(_app())
    _enroll(c, "parent", condition_templates_only=True,
            allowed_condition_templates=["t1"])
    _enroll(c, "child")
    _template(c, "t1")
    _template(c, "t2", condition=T2_COND)
    t = _task(c, agent="parent", condition=None,
              condition_template="t1", input={"email": "a@b.c"})

    # free-form and non-whitelisted templates are both rejected: the
    # parent's policy is inherited even though 'child' is unenrolled.
    assert _delegate(c, t["task_id"], condition=FREE_FORM
                     ).status_code == 403
    assert _delegate(c, t["task_id"], condition_template="t2"
                     ).status_code == 403
    r = _delegate(c, t["task_id"], condition_template="t1",
                  input={"email": "a@b.c"})
    assert r.status_code == 200, r.text


def test_subtask_cannot_use_draft_when_parent_requires_approved():
    c = TestClient(_app())
    _enroll(c, "parent", require_approved_templates=True)
    _enroll(c, "child")
    _template(c, "ok")
    _template(c, "draft1", status="draft")
    t = _task(c, agent="parent", condition=None,
              condition_template="ok", input={"email": "a@b.c"})
    r = _delegate(c, t["task_id"], condition_template="draft1")
    assert r.status_code == 403
    assert "draft" in r.json()["detail"]


def test_delegated_task_creation_rechecks_inherited_policy():
    store = InMemoryEventStore()
    c = TestClient(_app(store))
    _enroll(c, "parent", condition_templates_only=True,
            allowed_condition_templates=["t1"])
    _enroll(c, "child")
    _template(c, "t1")
    t = _task(c, agent="parent", condition=None,
              condition_template="t1", input={"email": "a@b.c"})
    sid = _delegate(c, t["task_id"], condition_template="t1",
                    input={"email": "a@b.c"}).json()["subtask_id"]

    # The delegatee cannot launder the condition when materializing
    # the sub-task into a real task: free-form is rejected again.
    bad = c.post("/v1/tasks", json={
        "agent": "child", "objective": "sub", "condition": FREE_FORM,
        "subtask_id": sid})
    assert bad.status_code == 403

    good = c.post("/v1/tasks", json={
        "agent": "child", "objective": "sub", "condition_template": "t1",
        "input": {"email": "a@b.c"}, "subtask_id": sid})
    assert good.status_code == 200, good.text

    created = [e for e in store.query(EventQuery(
        types={__import__("vexinter.core.events", fromlist=["EventType"])
               .EventType.TASK_CREATED}))
        if e.task_id == good.json()["task_id"]]
    p = created[0].payload
    assert p["delegated_from_subtask"] == sid
    assert p["delegation_chain"][-1]["ref"] == sid
    assert p["delegation_chain"][-1]["kind"] == "subtask"
    # The effective policy (parent's whitelist) is recorded so any
    # further delegation from this task stays constrained.
    assert p["condition_policy_inherited"][
        "allowed_condition_templates"] == ["t1"]

    # The sub-task is now running under the child's execution.
    subs = c.get(f"/v1/tasks/{t['task_id']}/subtasks").json()["subtasks"]
    assert subs[0]["status"] == "running"


def test_only_delegatee_agent_may_execute_subtask():
    c = TestClient(_app())
    _enroll(c, "parent")
    _enroll(c, "child")
    _enroll(c, "impostor")
    t = _task(c, agent="parent")
    sid = _delegate(c, t["task_id"], agent_id="child",
                    condition=FREE_FORM).json()["subtask_id"]
    r = c.post("/v1/tasks", json={
        "agent": "impostor", "objective": "x", "condition": FREE_FORM,
        "subtask_id": sid})
    assert r.status_code == 403


def test_cascade_delegation_extends_chain_and_policy():
    store = InMemoryEventStore()
    c = TestClient(_app(store))
    _enroll(c, "root", condition_templates_only=True,
            allowed_condition_templates=["t1"])
    _enroll(c, "mid")
    _enroll(c, "leaf")
    _template(c, "t1")
    t = _task(c, agent="root", condition=None,
              condition_template="t1", input={"email": "a@b.c"})
    s1 = _delegate(c, t["task_id"], agent_id="mid",
                   condition_template="t1",
                   input={"email": "a@b.c"}).json()["subtask_id"]
    s2 = _delegate(c, s1, agent_id="leaf", condition_template="t1",
                   input={"email": "a@b.c"})
    assert s2.status_code == 200, s2.text

    # The grandchild inherits the ROOT's whitelist through 'mid':
    # free-form is still rejected two hops down.
    assert _delegate(c, s2.json()["subtask_id"], agent_id="leaf2",
                     condition=FREE_FORM).status_code == 403

    events = store.query(EventQuery(
        payload_eq={"subtask_id": s2.json()["subtask_id"]}))
    created = [e for e in events
               if e.type.value == "subtask.created"]
    chain = created[0].payload["delegation_chain"]
    assert [h["kind"] for h in chain] == ["task", "subtask"]
    assert chain[0]["agent_id"] == "root"
    assert chain[1]["agent_id"] == "mid"
    assert created[0].payload["inherited_policy"][
        "allowed_condition_templates"] == ["t1"]


# === who may delegate =====================================================


def test_can_delegate_false_blocks_delegation():
    c = TestClient(_app())
    _enroll(c, "parent", can_delegate=False)
    _enroll(c, "child")
    t = _task(c, agent="parent")
    r = _delegate(c, t["task_id"], agent_id="child",
                  condition=FREE_FORM)
    assert r.status_code == 403
    assert "may not delegate" in r.json()["detail"]


def test_delegate_allowlist_restricts_targets():
    c = TestClient(_app())
    _enroll(c, "parent", delegate_allowlist=["child-ok"])
    _enroll(c, "child-ok")
    _enroll(c, "child-bad")
    t = _task(c, agent="parent")
    assert _delegate(c, t["task_id"], agent_id="child-bad",
                     condition=FREE_FORM).status_code == 403
    assert _delegate(c, t["task_id"], agent_id="child-ok",
                     condition=FREE_FORM).status_code == 200


def test_unenrolled_agents_delegate_freely_in_dev():
    """Backward compatibility: unenrolled agents keep unrestricted
    delegation (development posture)."""
    c = TestClient(_app())
    t = _task(c, agent="ghost")
    r = _delegate(c, t["task_id"], agent_id="other",
                  condition=FREE_FORM)
    assert r.status_code == 200
