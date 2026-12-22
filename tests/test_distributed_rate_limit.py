"""Distributed rate limiting without Redis: the event-sourced
backend (`rate.track` events + replay, same pattern as budget.track)
that keeps per-client caps honest across N replicas."""
import time

from vexinter.core.events import EventType
from vexinter.core.observability import (
    DistributedRateLimiter,
    RateLimiter,
)
from vexinter.core.store import EventQuery, InMemoryEventStore


def _limiter(store, **kw):
    # rate * window_s = capacity per window; refresh/flush at 0 so
    # tests control both explicitly.
    kw.setdefault("rate", 0.3)
    kw.setdefault("burst", 3)
    kw.setdefault("window_s", 10.0)
    kw.setdefault("refresh_s", 0.0)
    kw.setdefault("flush_s", 0.0)
    return DistributedRateLimiter(store, **kw)


def test_two_replicas_share_the_same_cap():
    """Replica A spends the window budget; replica B sees it through
    the log and is denied, instead of each getting its own bucket."""
    store = InMemoryEventStore()
    a, b = _limiter(store), _limiter(store)
    for _ in range(3):                      # capacity = 0.3 * 10 = 3
        assert a.allow("cli")[0]
    a._flush(time.time())                   # publish A's pending counts
    b._refresh(time.time())                 # B folds the rate.track events
    assert not b.allow("cli")[0]
    assert not a.allow("cli")[0]            # A sees its own folded counts


def test_denied_requests_do_not_consume_budget():
    store = InMemoryEventStore()
    lim = _limiter(store)
    for _ in range(3):
        lim.allow("cli")
    lim._flush(time.time())
    for _ in range(5):
        assert not lim.allow("cli")[0]
    # still exactly at capacity: nothing was added by the denials
    assert not lim.allow("cli")[0]


def test_clients_are_counted_independently():
    store = InMemoryEventStore()
    lim = _limiter(store)
    for _ in range(3):
        assert lim.allow("cli-a")[0]
    lim._flush(time.time())
    assert lim.allow("cli-b")[0]            # different client, fresh window


def test_pending_counts_flush_as_one_batched_event():
    store = InMemoryEventStore()
    lim = _limiter(store, flush_s=3600.0)
    for cid in ("c1", "c2", "c3", "c4"):
        lim.allow(cid)
    lim._last_flush = 0.0                        # make the flush eligible
    lim._flush(time.time())
    evs = store.query(EventQuery(types={EventType.RATE_TRACK}))
    assert len(evs) == 1                     # one event for all clients
    buckets = evs[0].payload["buckets"]
    assert {b["c"] for b in buckets} == {
        lim._client_key(c) for c in ("c1", "c2", "c3", "c4")}
    # the raw client id never reaches the log: bucket keys are the
    # hashed client keys, never the plaintext ids (a substring check
    # would false-positive on hashes containing e.g. "c1")
    assert all(b["c"] not in ("c1", "c2", "c3", "c4") for b in buckets)


def test_refresh_window_prunes_stale_counts():
    store = InMemoryEventStore()
    lim = _limiter(store)
    lim.allow("cli")
    lim._flush(time.time())
    assert lim._counts                              # folded own write
    # simulate the passage of several windows
    future = time.time() + 10 * lim.window_s * 3
    lim._last_refresh = 0.0
    lim._refresh(future)
    assert not lim._counts or all(
        w >= lim._window(future, lim.window_s) - 1
        for wins in lim._counts.values() for w in wins)


def test_store_failure_degrades_to_local_counts():
    class BrokenStore:
        def query(self, q):
            raise RuntimeError("db down")

        def append(self, draft, stream):
            raise RuntimeError("db down")

    lim = DistributedRateLimiter(BrokenStore(), rate=0.3, burst=3,
                                 window_s=10.0, refresh_s=0.0,
                                 flush_s=0.0)
    assert lim.allow("cli")[0]                # local pending still counts
    for _ in range(2):
        assert lim.allow("cli")[0]
    assert not lim.allow("cli")[0]            # cap still enforced locally


def test_runtime_backend_selection(monkeypatch):
    from vexinter.core.runtime import LocalRuntime

    rt = LocalRuntime(adapters=[])
    monkeypatch.setenv("VEXINTER_RATE_LIMIT_BACKEND", "store")
    lim = rt._build_rate_limiter(100, 20, None)
    assert isinstance(lim, DistributedRateLimiter)

    monkeypatch.setenv("VEXINTER_RATE_LIMIT_BACKEND", "memory")
    lim = rt._build_rate_limiter(100, 20, object())
    assert type(lim) is RateLimiter

    # auto + durable store -> store backend; auto + memory store -> memory
    monkeypatch.delenv("VEXINTER_RATE_LIMIT_BACKEND")
    monkeypatch.setattr(LocalRuntime, "_store_is_durable",
                        staticmethod(lambda s: True))
    assert isinstance(rt._build_rate_limiter(100, 20, None),
                      DistributedRateLimiter)
    monkeypatch.setattr(LocalRuntime, "_store_is_durable",
                        staticmethod(lambda s: False))
    assert type(rt._build_rate_limiter(100, 20, None)) is RateLimiter
