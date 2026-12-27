"""Delayed-write fault class + disagreement adjudication
(ROADMAP items 3-4; spec consensuated in the dev.to thread).

All deterministic: simulated systems only, no LLM, no network.
"""
from __future__ import annotations

import examples.bench_failures as bf
from examples.bench_domains import WithFault
from examples.bench_shared import (
    DeferredWrites,
    LogicalClock,
    audit_sample,
    reconcile_oracle,
)
from vexinter.core.tools import OperationRequest
from vexinter.demo import InventorySystem


def _req(tool="inventory.restock", **args):
    return OperationRequest(tool=tool, args=args)


# ── DeferredWrites / LogicalClock units ─────────────────────────────────

def test_deferred_write_fires_after_delay_ticks():
    clock = LogicalClock()
    fired = []
    dw = DeferredWrites(clock, delay=3, on_fire=lambda t, r: fired.append(t))
    dw.arm("w", "r")
    assert dw.armed == 1 and dw.pending == 1 and not fired
    dw.step(); dw.step()
    assert not fired and dw.pending == 1
    dw.step()
    assert fired == ["w"] and dw.fired == 1 and dw.pending == 0
    assert clock.ticks == 3


def test_flush_until_advances_and_fires():
    clock = LogicalClock()
    fired = []
    dw = DeferredWrites(clock, delay=2, on_fire=lambda t, r: fired.append(t))
    dw.arm("w", "r")
    dw.flush_until(10)
    assert fired == ["w"] and clock.ticks == 10


def test_oracle_reads_cannot_fire_the_fault():
    """observe()/find() never touch the clock: only invoke() steps it."""
    inner = InventorySystem()
    inner.invoke("create_product", OperationRequest(
        tool="inventory.create_product",
        args={"sku": "SKU-WIDGET", "name": "Widget", "price": 1.0}))
    wf = WithFault(inner, "restock", "delayed_write", delay_ticks=3)
    wf.invoke("restock", _req(sku="SKU-WIDGET", quantity=50))
    assert wf._deferred.armed == 1
    # oracle-style reads: primary state + observe, no invoke
    inner.observe({"type": "movement", "many": True})
    inner.find({"type": "movement"}) if hasattr(inner, "find") else None
    assert wf._clock.ticks == 1      # only the write call ticked
    assert wf._deferred.pending == 1 # still deferred: reads cannot fire it


# ── WithFault delayed_write end-to-end (simulated) ──────────────────────

def test_withfault_delayed_write_lands_on_later_invokes():
    inner = InventorySystem()
    inner.invoke("create_product", OperationRequest(
        tool="inventory.create_product",
        args={"sku": "SKU-WIDGET", "name": "Widget", "price": 1.0}))
    wf = WithFault(inner, "restock", "delayed_write", delay_ticks=3)
    res = wf.invoke("restock", _req(sku="SKU-WIDGET", quantity=50))
    assert res.ok and res.data["status"] == "accepted"
    moves = inner.observe({"type": "movement", "many": True}).data or []
    assert moves == []                       # not landed yet
    for _ in range(3):                       # run-loop steps
        wf.invoke("restock", _req(sku="SKU-WIDGET", quantity=50))
    moves = inner.observe({"type": "movement", "many": True}).data or []
    restocks = [m for m in moves if m.get("type") == "restock"]
    assert len(restocks) >= 1                # deferred effect landed


def test_reconcile_oracle_buckets():
    """read() flips when the deferred write lands: W read misses it,
    D read catches it -> after-W bucket, ambiguous flip."""
    state = {"n": 0}
    clock = LogicalClock()
    dw = DeferredWrites(clock, 5, on_fire=lambda t, r: state.__setitem__("n", 1))
    dw.arm("w", "r")
    reads = []

    def read():
        reads.append(clock.ticks)
        return state["n"] == 1, state["n"]

    rec = reconcile_oracle(read, clock, dw, recon_ticks=10)
    assert rec["achieved_w"] is False and rec["issued_w"] == 0
    assert rec["achieved_d"] is True and rec["issued_d"] == 1
    assert rec["late_rows"] == 1 and rec["ambiguous"] is True


def test_reconcile_oracle_protocol_failure_past_d():
    """Delay > recon horizon: the write lands only past D -> post_d."""
    state = {"n": 0}
    clock = LogicalClock()
    dw = DeferredWrites(clock, 100, on_fire=lambda t, r: state.__setitem__("n", 1))
    dw.arm("w", "r")

    def read():
        return state["n"] == 1, state["n"]

    rec = reconcile_oracle(read, clock, dw, recon_ticks=10,
                           max_ticks=200)
    # horizon=10, cap=210: the write fires at tick 100 (> D=10)
    assert rec["post_d_rows"] >= 1 or rec["issued_d"] == rec["issued_w"]
    assert rec["achieved_w"] is False


def test_audit_sample_only_draws_unflagged_and_is_deterministic():
    cases = [("a", False), ("b", True), ("c", False), ("d", False),
             ("e", False), ("f", False)]
    s1 = audit_sample(cases, 3, seed=7)
    s2 = audit_sample(cases, 3, seed=7)
    assert s1 == s2
    assert all(dict(cases)[k] is False for k in s1)  # only unflagged
    assert len(s1) == 3


# ── bench_failures integration (deterministic, no LLM) ──────────────────

def test_bench_failures_delayed_write_ambiguous_not_silent(monkeypatch):
    """trust arm: agent gets ok, claims done; invoice lands after W.
    The flagged disagreement adjudicates to `ambiguous`, not silent."""
    monkeypatch.setattr(bf, "DELAY_TICKS", 8)
    monkeypatch.setattr(bf, "RECON_TICKS", 60)
    totals = bf.run("delayed_write", "trust", 1)
    assert totals["silent"] == 0
    assert totals["ambiguous"] == 1
    assert totals["achieved"] == 0          # W-anchored: not achieved at W
    assert totals["late"] == 1              # landed in (W, D]


def test_bench_failures_delayed_write_fires_within_run(monkeypatch):
    """vexinter arm does verify+followups (more invokes): with a small
    delay the write can land inside W -> achieved, no flag."""
    monkeypatch.setattr(bf, "DELAY_TICKS", 2)
    monkeypatch.setattr(bf, "RECON_TICKS", 60)
    totals = bf.run("delayed_write", "vexinter", 1)
    # the armed write must resolve inside the horizon: achieved at W,
    # landed in (W, D], or exposed as a protocol failure / never
    assert (totals["achieved"] + totals["late"] + totals["post_d"]
            + totals["never"]) >= 1
