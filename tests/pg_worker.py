"""Subprocess worker for the multi-process PostgreSQL race tests.

Each invocation is a REAL OS process (fresh interpreter) that connects
to the DSN and coordinates with the parent test over a TCP control
socket. Modes:

  seq <dsn> <wid> <prefix> <seq> <rounds> <ctl_port>
      Per round: barrier-synced append_with_seq of the SAME sequence
      under a fresh seq key; reports accepted/rejected.

  claim <dsn> <wid> <prefix> <rounds> <ctl_port>
      Per round: barrier-synced claim_followup_attempt on a fresh
      (execution_id, attempt=1); reports won/lost.

  lease <dsn> <name> <ttl_s> <wid> <duration_s> <ctl_port>
      Lease check loop; reports leader transitions and throttled
      heartbeats until the duration elapses or the parent kills us.

  followup-victim <dsn> <exec_id> <task_id> <verify_delay_s>
      Schedules a follow-up due immediately, claims attempt 1 and
      sleeps inside the verifier (the window where the parent kills
      us with SIGKILL, between claim and FOLLOWUP_EXECUTED).

  followup-follower <dsn> <exec_id> <task_id> <stale_s> <timeout_s>
      Reconciles the pending follow-up from the log and retries
      run_due until the attempt completes or the timeout hits.

  serve <dsn> <port> [followup_delay_s] [sched_interval_s] [sched_sync_s]
      A REAL uvicorn service over the shared Postgres store: the
      truest replica, own process, own pool, own scheduler lease.
      Used by the HTTP multi-replica and service-restart tests.
"""

import os
import sys
import time

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def _store(dsn):
    from vexinter.store_pg import PostgresEventStore, init_schema
    store = PostgresEventStore(dsn)
    init_schema(store)
    return store


def _ctl(port):
    import socket
    s = socket.create_connection(("127.0.0.1", int(port)), timeout=30)
    f = s.makefile("rw")
    return s, f


def _round_loop(port, wid, rounds, work):
    """Barrier per round: wait for ROUND, do work, send DONE+result."""
    _s, f = _ctl(port)
    f.write(f"HELLO {wid}\n")
    f.flush()
    for r in range(int(rounds)):
        line = f.readline()
        if not line or not line.startswith("ROUND"):
            return
        result = work(r)
        f.write(f"DONE {r} {wid} {result}\n")
        f.flush()


def mode_seq(dsn, wid, prefix, seq, rounds, port):
    from vexinter.core.events import EventDraft, EventType
    store = _store(dsn)
    seq = int(seq)

    def work(r):
        key = f"{prefix}|{r}"
        draft = EventDraft(
            type=EventType.MESSAGE_SENT, agent_id=wid,
            task_id=f"{prefix}-{r}",
            payload={"message_id": f"{wid}-{r}", "sequence": seq})
        ev = store.append_with_seq(draft, "comps", key, seq)
        return "1" if ev is not None else "0"

    try:
        _round_loop(port, wid, rounds, work)
    finally:
        store.close()


def mode_claim(dsn, wid, prefix, rounds, port):
    store = _store(dsn)

    def work(r):
        eid = f"{prefix}|{r}"
        ok = store.claim_followup_attempt(eid, 1, stale_after_s=300)
        return "1" if ok else "0"

    try:
        _round_loop(port, wid, rounds, work)
    finally:
        store.close()


def mode_lease(dsn, name, ttl_s, wid, duration_s, port):
    from vexinter.store_pg import PostgresSchedulerLease
    store = _store(dsn)
    lease = PostgresSchedulerLease(store, name=name, ttl_s=float(ttl_s),
                                   owner=wid)
    _s, f = _ctl(port)
    f.write(f"HELLO {wid}\n")
    f.flush()
    end = time.monotonic() + float(duration_s)
    last = None
    last_beat = 0.0
    try:
        while time.monotonic() < end:
            try:
                leader = lease.check()
            except Exception:
                leader = False
            t = time.time()
            if leader != last:
                f.write(f"EVT {t:.3f} {wid} {'leader' if leader else 'follower'}\n")
                f.flush()
                last = leader
            if t - last_beat >= 0.25:
                f.write(f"BEAT {t:.3f} {wid} {'1' if leader else '0'}\n")
                f.flush()
                last_beat = t
            time.sleep(max(0.05, float(ttl_s) / 5.0))
    finally:
        store.close()


def _followup_run(task_id, exec_id):
    from vexinter.core.taskrun import TaskRun
    return TaskRun(task_id=task_id, execution_id=exec_id, agent_id="w",
                   objective="o", condition={}, input={})


def _stub_verifier(delay_s):
    from vexinter.core.verifier import VerdictResult

    class _V:
        def verify(self, run):
            if delay_s:
                time.sleep(delay_s)
            return VerdictResult(status="met", task_id=run.task_id,
                                 execution_id=run.execution_id)
    return _V()


def mode_followup_victim(dsn, exec_id, task_id, verify_delay_s):
    """Claims attempt 1 then blocks inside the verifier: the parent
    kills us here, between claim and FOLLOWUP_EXECUTED."""
    from vexinter.core.followup import FollowupScheduler
    store = _store(dsn)
    try:
        sched = FollowupScheduler(store, _stub_verifier(verify_delay_s))
        run = _followup_run(task_id, exec_id)
        sched.schedule(run, 0.0, "kill-test")
        sched.run_due()          # claim -> verify(delay) -> executed
    finally:
        store.close()


def mode_followup_follower(dsn, exec_id, task_id, stale_s, timeout_s):
    """Takes over the orphaned attempt once the stale claim expires."""
    os.environ["VEXINTER_FOLLOWUP_CLAIM_STALE_S"] = str(stale_s)
    from vexinter.core.followup import FollowupScheduler
    store = _store(dsn)
    try:
        sched = FollowupScheduler(store, _stub_verifier(0.0))
        run = _followup_run(task_id, exec_id)
        sched.sync_pending({exec_id: run})
        deadline = time.monotonic() + float(timeout_s)
        done = False
        while time.monotonic() < deadline and not done:
            results = sched.run_due()
            done = bool(results)
            if not done:
                time.sleep(0.2)
        if not done:
            raise SystemExit(f"followup {exec_id} never completed")
    finally:
        store.close()


def mode_transition(dsn, wid, prefix, rounds, port, target):
    """Races ExecutionTracker.transition on the same fresh execution:
    all workers attempt the SAME edge, exactly one may commit it."""
    from vexinter.core.statemachine import (
        ExecutionState,
        ExecutionTracker,
    )
    from vexinter.core.taskrun import TaskRun
    store = _store(dsn)
    tracker = ExecutionTracker(store)
    tgt = ExecutionState(target)

    def work(r):
        eid = f"{prefix}-{r}"
        run = TaskRun(task_id=f"task-{eid}", execution_id=eid,
                      agent_id="w", objective="o", condition={},
                      input={})
        try:
            tracker.transition(run, tgt, "race")
            return "1"
        except Exception:
            return "0"

    try:
        _round_loop(port, wid, rounds, work)
    finally:
        store.close()


def mode_toolcall(dsn, wid, prefix, rounds, port):
    """Races Intermediary.call with the SAME client_key on a fresh
    execution per round: exactly one TOOL_INVOKED may be recorded."""
    from datetime import datetime

    from vexinter.core.tools import (
        AmbiguousInvocationError,
        CallContext,
        Intermediary,
        Observation,
        OperationClass,
        OperationResult,
        StaticAuthorizer,
        ToolSpec,
    )
    store = _store(dsn)

    class _Adapter:
        system = "race-sys"

        def tools(self):
            return {"race-tool": ToolSpec(
                system="race-sys", name="race-tool",
                description="d", operation_class=OperationClass.READ,
                supports_idempotency=False, effect_probe=None)}

        def invoke(self, tool, req):
            return OperationResult(ok=True, data={"n": 1}, error=None)

        def observe(self, query):
            return Observation(data=None, observed_at=datetime.now(),
                               source="mock", consistency="strong")

    auth = StaticAuthorizer()
    auth.can_invoke = lambda *a, **k: True
    it = Intermediary(store=store, authorizer=auth, adapters=[_Adapter()])

    def work(r):
        eid = f"{prefix}-{r}"
        ctx = CallContext(agent_id="w", task_id=f"task-{eid}",
                          execution_id=eid,
                          stream=f"task:task-{eid}")
        try:
            it.call(ctx, "race-sys.race-tool", {"n": 1},
                    client_key="ck")
            return "ok"
        except AmbiguousInvocationError:
            return "amb"
        except Exception as e:
            return f"err:{type(e).__name__}"

    try:
        _round_loop(port, wid, rounds, work)
    finally:
        store.close()


def mode_createhit(dsn, wid, agent_id, prefix, rounds, port):
    """One 'replica': a full make_app + TestClient. Per round every
    worker POSTs /v1/tasks with the SAME idempotency_key; all must get
    the same task_id back and exactly one TASK_CREATED may exist."""
    # services.app builds a module-level `app = make_app()` at import
    # time; it needs these before the import happens.
    os.environ.setdefault("VEXINTER_ADMIN_TOKEN",
                          "test-token-12345-67890abcdef")
    os.environ.setdefault("VEXINTER_DEV_MODE", "1")
    # These workers exist to race task creation, not to exercise the
    # rate limiter. With a PG store the limiter is distributed and
    # SHARED across replicas, so hundreds of barrier-synced POSTs as
    # 'anonymous' exhaust the default bucket and every replica gets
    # 429. Disable it for the test.
    os.environ["VEXINTER_RATE_LIMIT_RPS"] = "100000"
    os.environ["VEXINTER_RATE_LIMIT_BURST"] = "100000"
    from fastapi.testclient import TestClient

    from services.app import make_app
    from vexinter.core.tiers import TierManager, set_tier_manager
    from vexinter.demo import BillingSystem, CrmSystem
    store = _store(dsn)
    set_tier_manager(TierManager(store=store))
    app = make_app(store=store, adapters=[CrmSystem(), BillingSystem()],
                   dev_mode=True, admin_token="tok")
    client = TestClient(app)

    def work(r):
        resp = client.post("/v1/tasks", json={
            "agent": agent_id, "objective": "race",
            "condition": {"op": "exists", "system": "crm",
                          "query": {"type": "customer"}},
            "input": {},
            "idempotency_key": f"{prefix}-{r}"})
        if resp.status_code != 200:
            return f"err{resp.status_code}:{resp.text[:120]}"
        return resp.json().get("task_id", "?")

    try:
        _round_loop(port, wid, rounds, work)
    finally:
        store.close()


def mode_serve(dsn, port, followup_delay_s="30", sched_interval_s="0",
               sched_sync_s="30"):
    """Real uvicorn service: own process, own pool, own scheduler
    lease — the deployment shape the multi-replica tests target."""
    # services.app builds a module-level `app = make_app()` at import
    # time; it needs these before the import happens. Forced, not
    # setdefault: a stray VEXINTER_PG_DSN in the parent env must never
    # point this replica at the wrong database.
    os.environ["VEXINTER_ADMIN_TOKEN"] = "test-token-12345-67890abcdef"
    os.environ["VEXINTER_DEV_MODE"] = "1"
    os.environ["VEXINTER_PG_DSN"] = dsn
    os.environ["VEXINTER_TEST_PG_DSN"] = dsn
    os.environ["VEXINTER_COOKIE_SECURE"] = "0"
    os.environ["VEXINTER_ALLOW_VOLATILE_GDPR_INDEX"] = "1"
    os.environ["VEXINTER_SCHEDULER_INTERVAL_S"] = str(sched_interval_s)
    os.environ["VEXINTER_SCHEDULER_SYNC_S"] = str(sched_sync_s)
    # Same as createhit: real replicas share the distributed rate
    # limiter through the PG store; the idempotency race would trip it.
    os.environ["VEXINTER_RATE_LIMIT_RPS"] = "100000"
    os.environ["VEXINTER_RATE_LIMIT_BURST"] = "100000"
    import uvicorn

    from services.app import make_app
    from vexinter.core.tiers import TierManager, set_tier_manager
    from vexinter.demo import BillingSystem, CrmSystem
    from vexinter.store_pg import PostgresEventStore, init_schema
    store = PostgresEventStore(dsn)
    init_schema(store)
    set_tier_manager(TierManager(store=store))
    app = make_app(store=store, adapters=[CrmSystem(), BillingSystem()],
                   dev_mode=True, admin_token="tok",
                   followup_delay_s=float(followup_delay_s))
    uvicorn.run(app, host="127.0.0.1", port=int(port), log_level="warning")


MODES = {
    "seq": mode_seq,
    "claim": mode_claim,
    "lease": mode_lease,
    "followup-victim": mode_followup_victim,
    "followup-follower": mode_followup_follower,
    "transition": mode_transition,
    "toolcall": mode_toolcall,
    "createhit": mode_createhit,
    "serve": mode_serve,
}


def main():
    mode = sys.argv[1]
    MODES[mode](*sys.argv[2:])


if __name__ == "__main__":
    main()
