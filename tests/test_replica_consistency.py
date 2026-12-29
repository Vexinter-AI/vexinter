"""Multi-replica consistency (P3): shared anti-replay state and
scheduler pending reconciliation.

The PostgreSQL-backed pieces (lease, durable sequence guard) are
covered by tests/test_replica_pg.py; these tests exercise the
store-agnostic logic with in-memory fakes.
"""

from datetime import UTC, datetime, timedelta

import pytest

from vexinter.core.events import EventDraft, EventType
from vexinter.core.followup import FollowupScheduler
from vexinter.core.store import InMemoryEventStore
from vexinter.core.taskrun import TaskRun
from vexinter.core.tools import SourceRouter
from vexinter.core.verifier import Verifier
from vexinter.identity import (
    AgentKeyMaterial,
    IdentityService,
    MessageService,
    Rejection,
    RejectionReason,
    build_envelope_for,
)


def _run(task="task:t1", exe="exec:e1"):
    return TaskRun(task_id=task, execution_id=exe, agent_id="a",
                   objective="o", condition={"op": "exists",
                                              "system": "x",
                                              "query": {}},
                   input={})


def _schedule(store, run, due_ago_s=0):
    due = datetime.now(UTC) - timedelta(seconds=due_ago_s)
    return store.append(EventDraft(
        type=EventType.FOLLOWUP_SCHEDULED, task_id=run.task_id,
        execution_id=run.execution_id,
        payload={"reason": "inconclusive", "due_at": due.isoformat()}),
        stream=run.stream)


def _executed(store, run, status="inconclusive", after=None):
    return store.append(EventDraft(
        type=EventType.FOLLOWUP_EXECUTED, task_id=run.task_id,
        execution_id=run.execution_id,
        payload={"reason": "x", "status": status, "attempt": 1}),
        stream=run.stream)


def _scheduler(store):
    return FollowupScheduler(store, Verifier(store, SourceRouter([])))


# === sync_pending =========================================================


def test_sync_pending_restores_scheduled_followups():
    store = InMemoryEventStore()
    sched = _scheduler(store)
    run = _run()
    _schedule(store, run)
    added = sched.sync_pending({run.task_id: run})
    assert added == 1
    assert len(sched._pending) == 1
    # idempotent: a second sync adds nothing
    assert sched.sync_pending({run.task_id: run}) == 0
    assert len(sched._pending) == 1


def test_sync_pending_skips_met_and_exhausted():
    store = InMemoryEventStore()
    sched = _scheduler(store)
    run_met = _run("task:m", "exec:m")
    run_done = _run("task:d", "exec:d")
    _schedule(store, run_met)
    _executed(store, run_met, status="met")
    _schedule(store, run_done)
    for _ in range(3):
        _executed(store, run_done)
    runs = {r.task_id: r for r in (run_met, run_done)}
    assert sched.sync_pending(runs) == 0
    assert sched._pending == []


def test_standby_replica_picks_up_leader_scheduled_work():
    """Replica B booted before the follow-up was scheduled: its first
    sync_pending (as would happen on lease acquisition) picks it up."""
    store = InMemoryEventStore()
    leader, standby = _scheduler(store), _scheduler(store)
    run = _run()
    # leader schedules while standby is already running
    _schedule(store, run)
    assert standby.sync_pending({run.task_id: run}) == 1
    assert leader.sync_pending({run.task_id: run}) == 1
    # both now hold the same pending review; the lease (PG) is what
    # guarantees only one actually runs it
    assert len(leader._pending) == len(standby._pending) == 1


def test_sync_pending_preserves_inflight_state():
    store = InMemoryEventStore()
    sched = _scheduler(store)
    run = _run()
    _schedule(store, run)
    sched.sync_pending({run.task_id: run})
    p = sched._pending[0]
    p.attempts, p.next_delay_s = 2, 120.0
    # a later sync must not reset the backoff state
    sched.sync_pending({run.task_id: run})
    assert sched._pending[0].attempts == 2
    assert sched._pending[0].next_delay_s == 120.0


# === messaging sequence guard ==============================================


class _FakeSeqGuard:
    """In-memory stand-in for PostgresSequenceGuard's monotonic API."""

    def __init__(self):
        self.state = {}

    def current(self, key):
        return self.state.get(key, 0)

    def advance_if_greater(self, key, seq):
        if seq <= self.state.get(key, 0):
            return False
        self.state[key] = seq
        return True


def _enrolled(store):
    ids = IdentityService(store)
    keys, creds = {}, {}
    for ag in ("a", "b"):
        ids.enroll_agent(ag, allowed_tools=set(),
                         allowed_recipients={"a", "b"})
        inst = ids.spawn_instance(ag)
        k = AgentKeyMaterial()
        creds[ag] = ids.issue_credential(inst.instance_id,
                                         k.signing_pub_b64,
                                         k.encryption_pub_b64)
        keys[ag] = k
    return ids, keys, creds


def _env(creds, signer, seq):
    return build_envelope_for(
        creds["a"].encryption_pub, sender_keys=signer, from_agent="b",
        from_instance=creds["b"].instance_id,
        credential_id=creds["b"].credential_id, to_agent="a",
        plaintext="hi", sequence=seq)


def test_shared_guard_rejects_replay_across_replicas():
    guard = _FakeSeqGuard()
    store = InMemoryEventStore()
    ids, keys, creds = _enrolled(store)
    ms1 = MessageService(ids, store, sequence_guard=guard)
    ms2 = MessageService(ids, store, sequence_guard=guard)
    ms1.send(_env(creds, keys["b"], 1))
    # replica 2 sees the shared floor: seq 1 replayed and seq 0 rejected
    for bad in (1, 0):
        with pytest.raises(Rejection) as exc:
            ms2.send(_env(creds, keys["b"], bad))
        assert exc.value.reason == RejectionReason.REPLAY
    ms2.send(_env(creds, keys["b"], 2))
    assert ms2.next_sequence("b", "a") == 3
    assert ms1.next_sequence("b", "a") == 3


def test_guard_seeds_from_log_state():
    """A service booted over a log with seq=5 must not accept seq<=5."""
    guard = _FakeSeqGuard()
    store = InMemoryEventStore()
    ids, keys, creds = _enrolled(store)
    ms1 = MessageService(ids, store, sequence_guard=guard)
    ms1.send(_env(creds, keys["b"], 5))
    # a second service over the same store+guard, rebuilt identity
    ids2 = IdentityService.rebuild(store)
    ms2 = MessageService(ids2, store, sequence_guard=guard)
    with pytest.raises(Rejection) as exc:
        ms2.send(_env(creds, keys["b"], 5))
    assert exc.value.reason == RejectionReason.REPLAY
