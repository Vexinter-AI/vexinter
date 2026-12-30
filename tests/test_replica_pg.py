"""PostgreSQL-backed replica coordination: scheduler lease and the
monotonic messaging sequence guard (P3).

Requires VEXINTER_TEST_PG_DSN (testcontainers); skipped otherwise.
"""

import os
import threading
import time
import uuid

import pytest

from vexinter.store_pg import (
    PostgresEventStore,
    PostgresSchedulerLease,
    PostgresSequenceGuard,
    init_schema,
)


def _store():
    dsn = os.environ.get("VEXINTER_TEST_PG_DSN")
    if not dsn:
        pytest.skip("requiere VEXINTER_TEST_PG_DSN (testcontainers)")
    store = PostgresEventStore(dsn)
    init_schema(store)
    with store._pool.connection() as conn:
        conn.execute("TRUNCATE vex_api_nonce, vex_api_seq, "
                     "vex_scheduler_lease, vex_followup_claim")
    return store


def _two_stores():
    """Two PostgresEventStore pools on the same DSN: two replicas."""
    a = _store()
    dsn = os.environ["VEXINTER_TEST_PG_DSN"]
    b = PostgresEventStore(dsn)
    init_schema(b)
    return a, b


# === scheduler lease =======================================================


def test_lease_single_holder_and_takeover():
    store = _store()
    try:
        name = f"followups-{uuid.uuid4().hex[:8]}"
        a = PostgresSchedulerLease(store, name=name, ttl_s=60,
                                   owner="replica-a")
        b = PostgresSchedulerLease(store, name=name, ttl_s=60,
                                   owner="replica-b")
        assert a.check() is True
        assert b.check() is False       # lease held, not expired
        assert a.check() is True        # holder renews freely
        # force expiry: shrink the stored deadline directly
        with store._pool.connection() as conn:
            conn.execute(
                "UPDATE vex_scheduler_lease SET expires_at = now() "
                "- interval '1 second' WHERE name = %s", (name,))
        assert b.check() is True        # standby takes over
        assert a.check() is False       # old leader loses it
    finally:
        store.close()


def test_lease_is_atomic_under_concurrency():
    """16 replicas racing: exactly one wins the first acquisition."""
    store = _store()
    try:
        name = f"followups-{uuid.uuid4().hex[:8]}"
        results = []
        lock = threading.Lock()

        def contender(i):
            lease = PostgresSchedulerLease(
                store, name=name, ttl_s=60, owner=f"r{i}")
            ok = lease.check()
            with lock:
                results.append(ok)

        threads = [threading.Thread(target=contender, args=(i,))
                   for i in range(16)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert results.count(True) == 1
    finally:
        store.close()


def test_lease_check_fails_closed_on_db_error():
    """A database error must read as 'not leader', never reuse a
    stale positive result."""
    store = _store()
    lease = PostgresSchedulerLease(store, name="x", ttl_s=30,
                                   owner="o")
    store.close()                      # pool dead: every check() errors
    assert lease.check() is False
    lease.release()                    # must not raise either


# === monotonic sequence guard ==============================================


def test_seq_guard_is_monotonic_and_atomic():
    store = _store()
    try:
        g = PostgresSequenceGuard(store)
        k = f"msgseq|b|a-{uuid.uuid4().hex[:8]}"
        assert g.current(k) == 0
        assert g.advance_if_greater(k, 1) is True
        assert g.advance_if_greater(k, 2) is True
        assert g.advance_if_greater(k, 2) is False   # replay
        assert g.advance_if_greater(k, 1) is False   # out of order
        assert g.current(k) == 2
        # a second guard instance (another replica) sees the same floor
        g2 = PostgresSequenceGuard(store)
        assert g2.current(k) == 2
        assert g2.advance_if_greater(k, 2) is False
    finally:
        store.close()


def test_seq_guard_concurrent_advances_serialize():
    store = _store()
    try:
        g = PostgresSequenceGuard(store)
        k = f"msgseq|b|a-{uuid.uuid4().hex[:8]}"
        accepted = []
        lock = threading.Lock()

        def send(seq):
            if g.advance_if_greater(k, seq):
                with lock:
                    accepted.append(seq)

        # two replicas race seq 2 and 3 (each twice): accepts are a
        # strictly increasing subsequence ending at the max, duplicates
        # always lose
        threads = [threading.Thread(target=send, args=(s,))
                   for s in (2, 3, 2, 3)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert accepted and set(accepted) <= {2, 3}
        assert len(accepted) == len(set(accepted))  # no duplicates
        assert 3 in accepted                      # the max always lands
        assert g.current(k) == 3
    finally:
        store.close()


# === per-attempt follow-up claims ==========================================


def test_followup_claim_exclusive_then_stale_reclaim():
    """The lease decides who runs the loop; the claim is the real
    mutual exclusion per attempt. A crashed attempt (claimed, never
    completed) becomes reclaimable only after it goes stale."""
    a, b = _two_stores()
    try:
        eid = f"exec_{uuid.uuid4().hex[:8]}"
        # replica A claims attempt 1
        assert a.claim_followup_attempt(eid, 1, stale_after_s=300)
        # replica B cannot take the same fresh attempt
        assert not b.claim_followup_attempt(eid, 1, stale_after_s=300)
        # A "dies" mid-attempt: claim written, no FOLLOWUP_EXECUTED.
        # Age it past stale_after: B reclaims and re-verifies.
        with a._pool.connection() as conn:
            conn.execute(
                "UPDATE vex_followup_claim SET claimed_at = "
                "now() - interval '1 hour' WHERE execution_id = %s",
                (eid,))
        assert b.claim_followup_attempt(eid, 1, stale_after_s=300)
        # the new owner is now exclusive again
        assert not a.claim_followup_attempt(eid, 1, stale_after_s=300)
        # attempt 2 is independent work: still single-owner
        assert a.claim_followup_attempt(eid, 2, stale_after_s=300)
        assert not b.claim_followup_attempt(eid, 2, stale_after_s=300)
    finally:
        a.close()
        b.close()


def test_paused_leader_loses_lease_on_resume():
    """SIGSTOP simulation: a leader paused beyond its TTL cannot renew
    when it resumes — the standby already owns the lease."""
    a, b = _two_stores()
    try:
        name = f"followups-{uuid.uuid4().hex[:8]}"
        paused = PostgresSchedulerLease(a, name=name, ttl_s=0.1,
                                         owner="paused-leader")
        standby = PostgresSchedulerLease(b, name=name, ttl_s=0.1,
                                         owner="standby")
        assert paused.check() is True
        time.sleep(0.15)          # leader frozen past the TTL
        assert standby.check() is True
        assert paused.check() is False   # resumed: lease is gone
        # graceful shutdown path: the real owner can release early
        standby.release()
        assert paused.check() is True    # free lease, anyone may take it
    finally:
        a.close()
        b.close()


# === atomic seq + message append ===========================================


def _msg_draft(mid: str, seq: int):
    from vexinter.core.events import EventDraft, EventType
    return EventDraft(
        type=EventType.MESSAGE_SENT, agent_id="b", task_id="t1",
        execution_id="e1",
        payload={"message_id": mid, "to": "a", "sequence": seq})


def test_append_with_seq_is_atomic_and_rejects_replay():
    """Sequence advance and event storage commit in ONE transaction:
    a rejected sequence writes nothing, an accepted one always has
    both."""
    from vexinter.core.events import EventType
    from vexinter.core.store import EventQuery
    a, b = _two_stores()
    try:
        k = f"msgseq||b|a-{uuid.uuid4().hex[:8]}"
        ev = a.append_with_seq(_msg_draft("m1", 1), "comms", k, 1)
        assert ev is not None
        before = len(b.query(EventQuery(types={EventType.MESSAGE_SENT})))
        # replay on the other replica: rejected AND nothing appended
        assert b.append_with_seq(_msg_draft("m1b", 1), "comms", k, 1) is None
        assert len(b.query(EventQuery(
            types={EventType.MESSAGE_SENT}))) == before
        # next sequence accepted by either replica
        assert b.append_with_seq(_msg_draft("m2", 2), "comms", k, 2) \
            is not None
    finally:
        a.close()
        b.close()


def test_append_with_seq_concurrent_single_winner():
    a, b = _two_stores()
    try:
        k = f"msgseq||b|a-{uuid.uuid4().hex[:8]}"
        results = []
        lock = threading.Lock()

        def contender(store, mid):
            ev = store.append_with_seq(_msg_draft(mid, 1), "comms", k, 1)
            with lock:
                results.append(ev is not None)

        threads = [threading.Thread(target=contender, args=(a, "mA")),
                   threading.Thread(target=contender, args=(b, "mB"))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert results.count(True) == 1   # exactly one wins the CAS
    finally:
        a.close()
        b.close()


# === follow-up discard audit ===============================================


def test_sync_pending_emits_discard_event_for_exhausted():
    """A follow-up that already exhausted its attempts before this
    worker saw it is discarded WITH an audit event, once."""
    from vexinter.core.events import EventDraft, EventType, now
    from vexinter.core.followup import FollowupScheduler
    from vexinter.core.store import EventQuery
    from vexinter.core.taskrun import TaskRun
    store = _store()
    try:
        run = TaskRun(task_id="task_x", execution_id="exec_x",
                      agent_id="a", objective="o", condition={}, input={})
        sched = FollowupScheduler(store, verifier=None)
        store.append(EventDraft(
            type=EventType.FOLLOWUP_SCHEDULED, task_id=run.task_id,
            execution_id=run.execution_id, agent_id="a",
            payload={"reason": "lag", "due_at": now().isoformat()}),
            stream=run.stream)
        for i in range(3):   # MAX_RESTORED_ATTEMPTS, none met
            store.append(EventDraft(
                type=EventType.FOLLOWUP_EXECUTED, task_id=run.task_id,
                execution_id=run.execution_id, agent_id="a",
                payload={"reason": "lag", "status": "inconclusive",
                         "attempt": i + 1}),
                stream=run.stream)
        assert sched.sync_pending({run.execution_id: run}) == 0
        disc = store.query(EventQuery(types={EventType.FOLLOWUP_DISCARDED}))
        assert len(disc) == 1
        assert disc[0].payload["executed_attempts"] == 3
        # a second sync does not duplicate the audit event
        sched.sync_pending({run.execution_id: run})
        assert len(store.query(
            EventQuery(types={EventType.FOLLOWUP_DISCARDED}))) == 1
    finally:
        store.close()


# === concurrent honest sends on the same pair ==============================


def _messaging_net(dsn, tag=None):
    """Two MessageService replicas (two store pools, shared identity
    log) with two agents enrolled. Agent names carry a unique tag so
    the shared vex_api_seq floor never leaks state between tests or
    between runs against a persistent database."""
    from vexinter.identity import (
        AgentKeyMaterial,
        IdentityService,
        MessageService,
    )
    tag = tag or uuid.uuid4().hex[:8]
    a_id, b_id = f"a-{tag}", f"b-{tag}"
    store_a = PostgresEventStore(dsn)
    init_schema(store_a)
    store_b = PostgresEventStore(dsn)
    init_schema(store_b)
    ids = IdentityService(store_a)
    for ag in (a_id, b_id):
        ids.enroll_agent(ag, allowed_tools=set(),
                         allowed_recipients={a_id, b_id})
    inst = {ag: ids.spawn_instance(ag) for ag in (a_id, b_id)}
    keys = {ag: AgentKeyMaterial() for ag in (a_id, b_id)}
    creds = {ag: ids.issue_credential(
        inst[ag].instance_id, keys[ag].signing_pub_b64,
        keys[ag].encryption_pub_b64) for ag in (a_id, b_id)}
    ms_a = MessageService(ids, store_a)
    ms_b = MessageService(ids, store_b)
    ms_a.set_sequence_guard(PostgresSequenceGuard(store_a))
    ms_b.set_sequence_guard(PostgresSequenceGuard(store_b))
    return (store_a, store_b, ids, keys, creds, ms_a, ms_b,
            a_id, b_id)


def _env_b_to_a(creds, keys, seq, a_id, b_id):
    from vexinter.identity import build_envelope_for
    return build_envelope_for(
        creds[a_id].encryption_pub, sender_keys=keys[b_id],
        from_agent=b_id, from_instance=creds[b_id].instance_id,
        credential_id=creds[b_id].credential_id, to_agent=a_id,
        plaintext=f"m{seq}", sequence=seq)


def test_out_of_order_honest_send_is_rejected_as_replay():
    """Documented limitation: the per-pair floor is strictly
    increasing, so an honest message allocated seq=1 that arrives
    AFTER seq=2 was accepted is rejected as replay. Senders must
    serialize per pair or retry with a fresh sequence."""
    from vexinter.identity import Rejection, RejectionReason
    dsn = os.environ.get("VEXINTER_TEST_PG_DSN")
    if not dsn:
        pytest.skip("requiere VEXINTER_TEST_PG_DSN (testcontainers)")
    (store_a, store_b, _ids, keys, creds, ms_a, ms_b,
     a_id, b_id) = _messaging_net(dsn)
    try:
        ms_a.send(_env_b_to_a(creds, keys, seq=2, a_id=a_id, b_id=b_id))
        with pytest.raises(Rejection) as exc:
            ms_b.send(_env_b_to_a(creds, keys, seq=1,
                                  a_id=a_id, b_id=b_id))
        assert exc.value.reason == RejectionReason.REPLAY
        # and the floor is shared: a third replica sees seq=2 too
        assert PostgresSequenceGuard(store_b).current(
            ms_a._seq_key(b_id, a_id)) == 2
    finally:
        store_a.close()
        store_b.close()


def test_concurrent_same_seq_sends_exactly_one_wins():
    """Two replicas racing the SAME sequence: the atomic
    seq+append commits once; the loser gets REPLAY and nothing is
    stored twice."""
    from vexinter.core.events import EventType
    from vexinter.core.store import EventQuery
    from vexinter.identity import Rejection
    dsn = os.environ.get("VEXINTER_TEST_PG_DSN")
    if not dsn:
        pytest.skip("requiere VEXINTER_TEST_PG_DSN (testcontainers)")
    (store_a, store_b, _ids, keys, creds, ms_a, ms_b,
     a_id, b_id) = _messaging_net(dsn)
    try:
        outcomes = []
        lock = threading.Lock()

        def contender(ms):
            try:
                ms.send(_env_b_to_a(creds, keys, seq=1,
                                    a_id=a_id, b_id=b_id))
                with lock:
                    outcomes.append("ok")
            except Rejection as r:
                with lock:
                    outcomes.append(r.reason.value)

        threads = [threading.Thread(target=contender, args=(ms_a,)),
                   threading.Thread(target=contender, args=(ms_b,))]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert outcomes.count("ok") == 1
        assert outcomes.count("replay") == 1
        sent = store_a.query(EventQuery(
            types={EventType.MESSAGE_SENT}, agent_id=b_id,
            payload_eq={"sequence": 1}))
        assert len(sent) == 1
    finally:
        store_a.close()
        store_b.close()


# === concurrent idempotent task creation ====================================


def test_concurrent_idempotent_create_single_task():
    """Two app instances (two 'replicas') sharing one Postgres store
    race POST /v1/tasks with the same idempotency_key. The per-process
    thread lock cannot serialize them; the store dedup guard must —
    exactly one TASK_CREATED, every caller gets the same task."""
    from fastapi.testclient import TestClient

    from services.app import make_app
    from vexinter.core.tiers import TierManager, set_tier_manager
    from vexinter.demo import BillingSystem, CrmSystem

    dsn = os.environ.get("VEXINTER_TEST_PG_DSN")
    if not dsn:
        pytest.skip("requiere VEXINTER_TEST_PG_DSN (testcontainers)")
    store = _store()
    apps = []
    try:
        for _ in range(2):
            set_tier_manager(TierManager(store=store))
            apps.append(make_app(
                store=store, adapters=[CrmSystem(), BillingSystem()],
                dev_mode=True, admin_token="tok"))
        # Enroll the racer directly on the shared identity log: the
        # plan's registered-agent cap (Community=3) is not what this
        # test exercises, and prior tests leave agents behind in the
        # persistent database.
        from vexinter.identity import IdentityService
        ids = IdentityService(store)
        ids.enroll_agent("racer", allowed_tools=set(),
                         allowed_recipients=set())

        results: list[dict] = []
        errors: list[Exception] = []
        lock = threading.Lock()

        def hit(i: int) -> None:
            # one TestClient per thread: the sync transport is not
            # safe to share across threads.
            c = TestClient(apps[i % 2])
            try:
                resp = c.post("/v1/tasks", json={
                    "agent": "racer", "objective": "race",
                    "condition": {"op": "exists", "system": "crm",
                                  "query": {"type": "customer"}},
                    "input": {}, "idempotency_key": "K"})
                with lock:
                    results.append({"status": resp.status_code,
                                    "body": resp.json()})
            except Exception as e:
                with lock:
                    errors.append(e)

        threads = [threading.Thread(target=hit, args=(i,))
                   for i in range(8)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        assert not errors, errors
        assert all(r["status"] == 200 for r in results), results
        task_ids = {r["body"].get("task_id") for r in results}
        assert len(task_ids) == 1, task_ids

        from vexinter.core.events import EventType
        from vexinter.core.store import EventQuery
        created = store.query(EventQuery(
            types={EventType.TASK_CREATED}, agent_id="racer",
            limit=100))
        ours = [e for e in created
                if (e.payload or {}).get("idem_scope")]
        assert len(ours) == 1, \
            f"{len(ours)} TASK_CREATED for one idempotency_key"
    finally:
        store.close()
