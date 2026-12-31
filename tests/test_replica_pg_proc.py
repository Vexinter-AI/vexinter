"""Multi-PROCESS PostgreSQL race tests (P3 hardening).

Unlike test_replica_pg.py (threads, one interpreter), every worker
here is a separate OS process running tests/pg_worker.py: fresh
interpreter, own connection pool, real scheduling. Workers are
barrier-synced per round over a TCP control socket so all replicas
start each attempt at the same instant, and scenarios repeat for
hundreds of rounds because races are intermittent by nature.

Invariants checked (not just "did not crash"):
  * same sequence from N replicas: exactly one accepted append per
    round, one event stored, floor == that sequence;
  * follow-up claim race: exactly one winner per (execution, attempt);
  * SIGKILL between claim and FOLLOWUP_EXECUTED: the orphaned attempt
    is reclaimed after staleness, verified again, and produces
    exactly one executed event — no duplicate effect, no lost task;
  * scheduler leader SIGKILL: the standby takes the lease within TTL
    and the dead leader never leads again;
  * the event chain stays verifiable after all of the above.

Requires VEXINTER_TEST_PG_DSN; skipped otherwise.
"""

import json
import os
import signal
import socket
import subprocess
import sys
import tempfile
import time
import urllib.error
import urllib.request
import uuid

import pytest

from vexinter.store_pg import (
    PostgresEventStore,
    init_schema,
)

_WORKER = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                       "pg_worker.py")
_DSN = os.environ.get("VEXINTER_TEST_PG_DSN")
_ROUNDS = int(os.environ.get("VEXINTER_PG_PROC_ROUNDS", "300"))
_KILL_ITERS = int(os.environ.get("VEXINTER_PG_KILL_ITERS", "6"))

pytestmark = pytest.mark.skipif(
    not _DSN, reason="requiere VEXINTER_TEST_PG_DSN")


class _Ctl:
    """Parent side of the worker control socket."""

    def __init__(self, n_workers: int):
        self._srv = socket.socket()
        self._srv.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        self._srv.bind(("127.0.0.1", 0))
        self._srv.listen(n_workers)
        # createhit workers boot a full FastAPI app before connecting;
        # give them room on slow CI machines.
        self._srv.settimeout(240)
        self.port = self._srv.getsockname()[1]
        self._n_workers = n_workers
        self.conns = []
        self.files = []
        self._rbufs = [""] * n_workers

    def await_workers(self) -> None:
        """Accepts one control connection per spawned worker."""
        if self.conns:
            return
        for _ in range(self._n_workers):
            conn, _ = self._srv.accept()
            conn.settimeout(60)
            # Byte-wise HELLO read: a lease worker may already be
            # streaming EVT/BEAT lines, and a buffered readline could
            # swallow them before read_events() sees the socket.
            hello = b""
            while not hello.endswith(b"\n"):
                chunk = conn.recv(1)
                if not chunk:
                    raise RuntimeError("worker closed before HELLO")
                hello += chunk
            assert hello.startswith(b"HELLO "), hello
            self.conns.append(conn)
            self.files.append(conn.makefile("rw"))

    def broadcast_round(self, r: int) -> None:
        self.await_workers()
        for f in self.files:
            f.write(f"ROUND {r}\n")
            f.flush()

    def collect_dones(self, r: int, n: int) -> list[str]:
        """Reads n DONE lines for round r; returns result tokens."""
        out = []
        while len(out) < n:
            for f in self.files:
                line = f.readline()
                if not line:
                    raise RuntimeError(
                        f"worker died before DONE for round {r}")
                parts = line.split()
                if len(parts) >= 4 and parts[0] == "DONE" \
                        and int(parts[1]) == r:
                    out.append(parts[3])
                    if len(out) == n:
                        return out
        return out

    def read_events(self, timeout: float) -> list[list[str]]:
        """Non-blocking-ish read of all pending worker lines for up to
        `timeout` seconds. Returns parsed tokens per line."""
        import select
        out = []
        deadline = time.monotonic() + timeout
        self.await_workers()
        bufs = self._rbufs
        while time.monotonic() < deadline:
            ready, _, _ = select.select(self.conns, [], [], 0.2)
            if not ready:
                if out:
                    break
                continue
            for conn in ready:
                i = self.conns.index(conn)
                try:
                    chunk = conn.recv(65536).decode()
                except OSError:
                    chunk = ""
                if not chunk:
                    continue
                bufs[i] += chunk
                while "\n" in bufs[i]:
                    line, bufs[i] = bufs[i].split("\n", 1)
                    parts = line.split()
                    if parts:
                        out.append(parts)
            if out:
                break
        return out

    def close(self) -> None:
        for f in self.files:
            try:
                f.close()
            except OSError:
                pass
        self._srv.close()


def _spawn(mode: str, *args) -> subprocess.Popen:
    # stderr goes to a file, not DEVNULL: when a worker dies early the
    # traceback is the only way to tell an infra flake from a real bug.
    fd, err_path = tempfile.mkstemp(
        prefix=f"pgw-{mode}-", suffix=".log")
    err = os.fdopen(fd, "w")
    p = subprocess.Popen(
        [sys.executable, _WORKER, mode, _DSN,
         *[str(a) for a in args]],
        stdout=subprocess.DEVNULL, stderr=err)
    err.close()
    p._stderr_path = err_path  # type: ignore[attr-defined]
    return p


def _err_tail(p: subprocess.Popen, limit: int = 2000) -> str:
    try:
        with open(p._stderr_path, errors="replace") as f:  # type: ignore[attr-defined]
            return f.read()[-limit:]
    except OSError:
        return "<no stderr>"


def _store():
    store = PostgresEventStore(_DSN)
    init_schema(store)
    return store


# === 1. same sequence from N replicas ======================================


def test_seq_race_n_processes_exactly_one_winner():
    """N processes race append_with_seq with the SAME seq per round,
    hundreds of rounds. Per round: exactly one winner, exactly one
    event, floor == seq. Afterwards the whole vex_api_seq floor set
    and the event chain are audited."""
    n_workers = 4
    prefix = f"seqrace-{uuid.uuid4().hex[:8]}"
    seq = 7
    ctl = _Ctl(n_workers)
    procs = [_spawn("seq", wid, prefix, str(seq), str(_ROUNDS),
                    str(ctl.port)) for wid in range(n_workers)]
    try:
        winners_per_round: dict[int, int] = {}
        for r in range(_ROUNDS):
            ctl.broadcast_round(r)
            dones = ctl.collect_dones(r, n_workers)
            assert len(dones) == n_workers, f"round {r}: {dones}"
            winners_per_round[r] = dones.count("1")
        for r, w in winners_per_round.items():
            assert w == 1, f"round {r}: {w} winners"
    finally:
        ctl.close()
        for p in procs:
            p.wait(timeout=30)

    store = _store()
    try:
        with store._pool.connection() as conn:
            rows = conn.execute(
                "SELECT k, last_seq FROM vex_api_seq WHERE k LIKE %s",
                (f"{prefix}|%",)).fetchall()
        assert len(rows) == _ROUNDS
        assert all(seq_v == seq for _k, seq_v in rows)
        # exactly one MESSAGE_SENT per round: task_id is "<prefix>-<r>"
        # so events from other runs/races never collide.
        from vexinter.core.events import EventType
        from vexinter.core.store import EventQuery
        events = store.query(EventQuery(
            types={EventType.MESSAGE_SENT}, limit=1_000_000))
        per_task: dict[str, int] = {}
        for e in events:
            if e.task_id and e.task_id.startswith(prefix):
                per_task[e.task_id] = per_task.get(e.task_id, 0) + 1
        assert len(per_task) == _ROUNDS
        assert all(c == 1 for c in per_task.values())
        audit = store.verify_chain("comps")
        assert audit.ok, audit
    finally:
        store.close()


# === 2. follow-up claim race ===============================================


def test_claim_race_n_processes_exactly_one_owner():
    """N processes race claim_followup_attempt on a fresh
    (execution_id, attempt) per round. Exactly one winner per round
    and exactly one claim row survives."""
    n_workers = 4
    prefix = f"claim-{uuid.uuid4().hex[:8]}"
    ctl = _Ctl(n_workers)
    procs = [_spawn("claim", wid, prefix, str(_ROUNDS), str(ctl.port))
             for wid in range(n_workers)]
    try:
        for r in range(_ROUNDS):
            ctl.broadcast_round(r)
            dones = ctl.collect_dones(r, n_workers)
            assert len(dones) == n_workers
            assert dones.count("1") == 1, \
                f"round {r}: winners={dones.count('1')}"
    finally:
        ctl.close()
        for p in procs:
            p.wait(timeout=30)

    store = _store()
    try:
        with store._pool.connection() as conn:
            rows = conn.execute(
                "SELECT execution_id, count(*) FROM vex_followup_claim "
                "WHERE execution_id LIKE %s GROUP BY execution_id",
                (f"{prefix}|%",)).fetchall()
        assert len(rows) == _ROUNDS
        assert all(c == 1 for _eid, c in rows)
    finally:
        store.close()


# === 3. SIGKILL between claim and FOLLOWUP_EXECUTED =========================


def _wait_claim_row(store, exec_id: str, timeout: float = 10.0) -> bool:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        with store._pool.connection() as conn:
            row = conn.execute(
                "SELECT owner FROM vex_followup_claim "
                "WHERE execution_id = %s AND attempt = 1",
                (exec_id,)).fetchone()
        if row:
            return True
        time.sleep(0.05)
    return False


def test_sigkill_mid_attempt_reclaimed_and_completed_once():
    """Victim claims attempt 1 then sleeps inside the verifier; the
    parent SIGKILLs it. The follower reclaims the stale claim, runs
    verification again and the attempt completes exactly once."""
    store = _store()
    try:
        for i in range(_KILL_ITERS):
            exec_id = f"kill-{uuid.uuid4().hex[:8]}"
            task_id = f"task-{exec_id}"
            victim = _spawn("followup-victim", exec_id, task_id, "2.0")
            try:
                assert _wait_claim_row(store, exec_id), \
                    f"iter {i}: victim never claimed"
                victim.kill()          # SIGKILL between claim and executed
                victim.wait(timeout=10)
                assert victim.returncode == -signal.SIGKILL, \
                    f"iter {i}: victim stderr:\n{_err_tail(victim)}"
            finally:
                if victim.poll() is None:
                    victim.kill()
                    victim.wait(timeout=10)

            follower = _spawn("followup-follower", exec_id, task_id,
                              "1.0", "20")
            try:
                follower.wait(timeout=40)
                assert follower.returncode == 0, \
                    f"iter {i}: follower rc={follower.returncode}\n" \
                    f"{_err_tail(follower)}"
            finally:
                if follower.poll() is None:
                    follower.kill()
                    follower.wait(timeout=10)

            from vexinter.core.events import EventType
            from vexinter.core.store import EventQuery
            executed = store.query(EventQuery(
                types={EventType.FOLLOWUP_EXECUTED},
                execution_id=exec_id, limit=100))
            assert len(executed) == 1, \
                f"iter {i}: {len(executed)} executed events"
            assert (executed[0].payload or {}).get("attempt") == 1
            assert (executed[0].payload or {}).get("status") == "met"
            with store._pool.connection() as conn:
                claims = conn.execute(
                    "SELECT count(*) FROM vex_followup_claim "
                    "WHERE execution_id = %s", (exec_id,)).fetchone()
            assert claims[0] == 1     # one claim row per attempt
    finally:
        store.close()


# === 4. scheduler leader SIGKILL ============================================


def test_scheduler_leader_kill_standby_takes_over():
    """Two lease-loop processes, TTL 0.6s, real OS processes.

    Invariants: while both are alive at most one reports leadership
    (fresh reports only — a stalled worker's last report ages out);
    after SIGKILL on the leader the standby acquires the lease within
    TTL + slack; the killed process stays dead."""
    for it in range(3):
        name = f"lease-{uuid.uuid4().hex[:8]}"
        wids = [f"L{it}a", f"L{it}b"]
        ctl = _Ctl(len(wids))
        procs = {w: _spawn("lease", name, "0.6", w, "30",
                           str(ctl.port)) for w in wids}
        state = {w: {"leader": None, "t": 0.0} for w in wids}
        first_seen = None
        killed = standby = None
        try:
            deadline = time.monotonic() + 15
            while time.monotonic() < deadline:
                for parts in ctl.read_events(0.3):
                    if parts[0] == "EVT":
                        t, wid, is_l = (float(parts[1]), parts[2],
                                        parts[3] == "leader")
                    elif parts[0] == "BEAT":
                        t, wid = float(parts[1]), parts[2]
                        is_l = parts[3] == "1"
                    else:
                        continue
                    state[wid].update(leader=is_l, t=t)
                    first_seen = first_seen or t
                now = time.time()
                fresh = {w for w in wids
                         if state[w]["leader"] is not None
                         and now - state[w]["t"] < 0.6}
                leaders = [w for w in fresh if state[w]["leader"]]
                assert len(leaders) <= 1, \
                    f"iter {it}: dual leaders {leaders}"
                if killed is None and first_seen is not None \
                        and now - first_seen > 1.5 \
                        and len(fresh) == 2 and len(leaders) == 1 \
                        and all(state[w]["leader"] is not None
                                for w in wids):
                    leader_wid = leaders[0]
                    standby = wids[1] if leader_wid == wids[0] \
                        else wids[0]
                    procs[leader_wid].kill()
                    killed = leader_wid
                if killed is not None \
                        and state[standby]["leader"] is True:
                    break
            assert killed is not None, \
                f"iter {it}: no stable single leader emerged"
            assert state[standby]["leader"] is True, \
                f"iter {it}: standby never took the lease"
            assert procs[killed].poll() is not None
        finally:
            ctl.close()
            for p in procs.values():
                if p.poll() is None:
                    p.kill()
                p.wait(timeout=10)

        store = _store()
        try:
            with store._pool.connection() as conn:
                row = conn.execute(
                    "SELECT owner FROM vex_scheduler_lease WHERE name=%s",
                    (name,)).fetchone()
            assert row is not None
            assert row[0] in wids
        finally:
            store.close()


# === 5. concurrent drives on the SAME task ==================================


def test_state_transition_race_exactly_one_commits():
    """N processes race the SAME state edge on a fresh execution per
    round. pending_verification has no self-loop in VALID, so exactly
    one transition may commit; the rest must get StateTransitionError.
    Invariant: one EXECUTION_STATE_CHANGED per execution, chain ok."""
    n_workers = 4
    prefix = f"trans-{uuid.uuid4().hex[:8]}"
    ctl = _Ctl(n_workers)
    procs = [_spawn("transition", wid, prefix, str(_ROUNDS),
                    str(ctl.port), "pending_verification")
             for wid in range(n_workers)]
    try:
        for r in range(_ROUNDS):
            ctl.broadcast_round(r)
            dones = ctl.collect_dones(r, n_workers)
            assert len(dones) == n_workers
            assert dones.count("1") == 1, \
                f"round {r}: {dones.count('1')} commits"
    finally:
        ctl.close()
        for p in procs:
            p.wait(timeout=30)

    store = _store()
    try:
        from vexinter.core.events import EventType
        from vexinter.core.store import EventQuery
        events = store.query(EventQuery(
            types={EventType.EXECUTION_STATE_CHANGED},
            limit=1_000_000))
        ours = [e for e in events
                if e.execution_id and e.execution_id.startswith(prefix)]
        assert len(ours) == _ROUNDS
        for e in ours:
            p = e.payload or {}
            assert p.get("from") == "in_progress"
            assert p.get("to") == "pending_verification"
        assert store.verify_chain().ok
    finally:
        store.close()


def test_tool_client_key_race_exactly_one_invocation():
    """N processes call the same tool with the SAME client_key on a
    fresh execution per round. The dedup check and the TOOL_INVOKED
    append are serialized by dedup_guard, so exactly one invocation
    is recorded; losers replay or get AmbiguousInvocationError —
    never a silent second effect."""
    n_workers = 4
    prefix = f"tool-{uuid.uuid4().hex[:8]}"
    ctl = _Ctl(n_workers)
    procs = [_spawn("toolcall", wid, prefix, str(_ROUNDS),
                    str(ctl.port)) for wid in range(n_workers)]
    try:
        for r in range(_ROUNDS):
            ctl.broadcast_round(r)
            dones = ctl.collect_dones(r, n_workers)
            assert len(dones) == n_workers
            assert all(not d.startswith("err:") for d in dones), dones
    finally:
        ctl.close()
        for p in procs:
            p.wait(timeout=30)

    store = _store()
    try:
        from vexinter.core.events import EventType
        from vexinter.core.store import EventQuery
        invoked = store.query(EventQuery(
            types={EventType.TOOL_INVOKED}, limit=1_000_000))
        per_exec: dict[str, int] = {}
        for e in invoked:
            if e.execution_id and e.execution_id.startswith(prefix):
                per_exec[e.execution_id] = \
                    per_exec.get(e.execution_id, 0) + 1
        assert len(per_exec) == _ROUNDS
        assert all(c == 1 for c in per_exec.values()), \
            f"duplicate invocations: " \
            f"{[k for k, c in per_exec.items() if c != 1][:5]}"
        assert store.verify_chain().ok
    finally:
        store.close()


def test_idempotent_create_race_n_processes_single_task():
    """N full app replicas (real make_app + TestClient per process)
    race POST /v1/tasks with the SAME idempotency_key per round.
    Invariant: every replica returns the SAME task_id and exactly one
    TASK_CREATED exists per key — dedup_guard serializes the
    check-then-act across processes."""
    n_workers = 3
    agent_id = f"racer-{uuid.uuid4().hex[:8]}"
    prefix = f"idem-{uuid.uuid4().hex[:8]}"
    store = _store()
    try:
        from vexinter.identity import IdentityService
        ids = IdentityService(store)
        ids.enroll_agent(agent_id, allowed_tools=set(),
                         allowed_recipients=set())
    finally:
        store.close()

    ctl = _Ctl(n_workers)
    procs = [_spawn("createhit", wid, agent_id, prefix, str(_ROUNDS),
                    str(ctl.port)) for wid in range(n_workers)]
    try:
        for r in range(_ROUNDS):
            ctl.broadcast_round(r)
            dones = ctl.collect_dones(r, n_workers)
            assert len(dones) == n_workers
            assert not any(d.startswith("err") for d in dones), dones
            assert len(set(dones)) == 1, \
                f"round {r}: replicas disagree {dones}"
    finally:
        ctl.close()
        for p in procs:
            p.wait(timeout=60)

    store = _store()
    try:
        from vexinter.core.events import EventType
        from vexinter.core.store import EventQuery
        created = store.query(EventQuery(
            types={EventType.TASK_CREATED}, agent_id=agent_id,
            limit=10_000))
        assert len(created) == _ROUNDS, \
            f"{len(created)} tasks for {_ROUNDS} idempotent creates"
        task_ids = {e.task_id for e in created}
        assert len(task_ids) == _ROUNDS
        assert store.verify_chain().ok
    finally:
        store.close()


# === 6. real HTTP services (uvicorn) ======================================

_HTTP_ROUNDS = int(os.environ.get("VEXINTER_PG_HTTP_ROUNDS", "30"))


def _free_port() -> int:
    s = socket.socket()
    s.bind(("127.0.0.1", 0))
    port = s.getsockname()[1]
    s.close()
    return port


def _spawn_serve(*args) -> subprocess.Popen:
    fd, err_path = tempfile.mkstemp(prefix="pgw-serve-", suffix=".log")
    err = os.fdopen(fd, "w")
    p = subprocess.Popen(
        [sys.executable, _WORKER, "serve", _DSN,
         *[str(a) for a in args]],
        stdout=subprocess.DEVNULL, stderr=err)
    err.close()
    p._stderr_path = err_path  # type: ignore[attr-defined]
    return p


def _wait_ready(port: int, timeout: float = 300.0,
                proc: subprocess.Popen | None = None) -> None:
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        try:
            with urllib.request.urlopen(
                    f"http://127.0.0.1:{port}/health", timeout=2) as r:
                if r.status == 200:
                    return
        except Exception:
            time.sleep(0.5)
    tail = f"\nworker stderr:\n{_err_tail(proc)}" if proc else ""
    raise TimeoutError(f"service on :{port} not ready{tail}")


def _post_json(port: int, path: str, payload: dict) -> tuple[int, dict]:
    req = urllib.request.Request(
        f"http://127.0.0.1:{port}{path}",
        data=json.dumps(payload).encode(),
        headers={"Content-Type": "application/json"}, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=30) as r:
            return r.status, json.loads(r.read())
    except urllib.error.HTTPError as e:
        return e.code, json.loads(e.read() or b"{}")


def _enroll(agent_id: str) -> None:
    store = _store()
    try:
        from vexinter.identity import IdentityService
        IdentityService(store).enroll_agent(
            agent_id, allowed_tools=set(), allowed_recipients=set())
    finally:
        store.close()


def test_http_multireplica_idempotent_create():
    """Three REAL uvicorn services sharing the Postgres store race
    POST /v1/tasks over actual HTTP with the same idempotency_key.
    Invariant per round: every replica returns the SAME task_id; in
    the DB exactly one TASK_CREATED exists per key."""
    n = 3
    agent_id = f"http-{uuid.uuid4().hex[:8]}"
    prefix = f"hidem-{uuid.uuid4().hex[:8]}"
    ports = [_free_port() for _ in range(n)]
    _enroll(agent_id)
    procs = [_spawn_serve(p, "0") for p in ports]
    try:
        for p, proc in zip(ports, procs):
            _wait_ready(p, proc=proc)
        from concurrent.futures import ThreadPoolExecutor
        for r in range(_HTTP_ROUNDS):
            body = {"agent": agent_id, "objective": "http-race",
                    "condition": {"op": "exists", "system": "crm",
                                  "query": {"type": "customer"}},
                    "input": {},
                    "idempotency_key": f"{prefix}-{r}"}
            with ThreadPoolExecutor(max_workers=n) as ex:
                results = list(ex.map(
                    lambda p, b=body: _post_json(p, "/v1/tasks", b),
                    ports))
            for status, data in results:
                assert status == 200, (status, data)
            ids = {d.get("task_id") for _, d in results}
            assert len(ids) == 1 and None not in ids, results
    finally:
        for p in procs:
            p.kill()
        for p in procs:
            p.wait(timeout=30)

    store = _store()
    try:
        from vexinter.core.events import EventType
        from vexinter.core.store import EventQuery
        created = store.query(EventQuery(
            types={EventType.TASK_CREATED}, agent_id=agent_id,
            limit=10_000))
        assert len(created) == _HTTP_ROUNDS, \
            f"{len(created)} tasks for {_HTTP_ROUNDS} idempotent creates"
        assert len({e.task_id for e in created}) == _HTTP_ROUNDS
        assert store.verify_chain().ok
    finally:
        store.close()


def test_service_restart_recovers_scheduled_followup():
    """Full service restart: replica A schedules a follow-up through
    the real verify endpoint, is SIGKILLed before it fires, and
    replica B (fresh process, fresh pool) reconstructs state from the
    log and executes the pending attempt exactly once."""
    agent_id = f"rst-{uuid.uuid4().hex[:8]}"
    port_a, port_b = _free_port(), _free_port()
    _enroll(agent_id)
    proc_a = _spawn_serve(port_a, "2.0", "1", "2")
    proc_b = None
    try:
        _wait_ready(port_a, proc=proc_a)
        status, created = _post_json(port_a, "/v1/tasks", {
            "agent": agent_id, "objective": "restart-me",
            "condition": {"op": "exists", "system": "no-such-system",
                          "query": {"type": "x"}},
            "input": {}})
        assert status == 200, created
        tid, eid = created["task_id"], created["execution_id"]
        status, verdict = _post_json(
            port_a, f"/v1/tasks/{tid}/verify", {})
        assert status == 200, verdict
        # inconclusive verdict -> the endpoint schedules a follow-up
        # due in followup_delay_s (2s); kill A well before it fires.
        assert verdict.get("status") == "inconclusive", verdict
        time.sleep(0.3)
        proc_a.kill()
        proc_a.wait(timeout=30)

        proc_b = _spawn_serve(port_b, "2.0", "1", "2")
        _wait_ready(port_b, proc=proc_b)

        store = _store()
        try:
            from vexinter.core.events import EventType
            from vexinter.core.store import EventQuery
            deadline = time.monotonic() + 150
            executed = []
            while time.monotonic() < deadline and not executed:
                executed = store.query(EventQuery(
                    types={EventType.FOLLOWUP_EXECUTED},
                    execution_id=eid, limit=100))
                if not executed:
                    time.sleep(1.0)
            assert executed, "follow-up never executed after restart"
            attempt1 = [e for e in executed
                        if (e.payload or {}).get("attempt") == 1]
            assert len(attempt1) == 1, \
                f"attempt 1 executed {len(attempt1)} times"
            # Grace window: a duplicate execution would show up here.
            time.sleep(3)
            executed = store.query(EventQuery(
                types={EventType.FOLLOWUP_EXECUTED},
                execution_id=eid, limit=100))
            attempt1 = [e for e in executed
                        if (e.payload or {}).get("attempt") == 1]
            assert len(attempt1) == 1, \
                "attempt 1 duplicated after restart"
            with store._pool.connection() as conn:
                rows = conn.execute(
                    "SELECT owner FROM vex_followup_claim "
                    "WHERE execution_id=%s AND attempt=1",
                    (eid,)).fetchall()
            assert len(rows) == 1, \
                f"expected 1 claim row for attempt 1, got {rows}"
        finally:
            store.close()
    finally:
        for p in (proc_a, proc_b):
            if p is not None and p.poll() is None:
                p.kill()
                p.wait(timeout=30)
