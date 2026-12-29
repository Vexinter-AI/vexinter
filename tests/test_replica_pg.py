"""PostgreSQL-backed replica coordination: scheduler lease and the
monotonic messaging sequence guard (P3).

Requires VEXINTER_TEST_PG_DSN (testcontainers); skipped otherwise.
"""

import os
import threading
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
                     "vex_scheduler_lease")
    return store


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
