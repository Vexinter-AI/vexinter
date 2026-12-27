"""Shared machinery for the delayed-write fault class and disagreement
adjudication (benchmark methodology specs consensuated in the dev.to
thread, dic-2026; ROADMAP items 3-4).

Logical clock
-------------
The delay is armed on a per-case counter that always advances on
harness run-loop steps (tool calls through the fault wrapper), NEVER
on oracle reads: the oracle reads the systems' primary state directly
and bypasses the wrapper, so it cannot tick the clock. If a case ends
before the delay elapses, the fault reports armed-but-unfired and the
case is clean — coverage counts FIRED, not registered.

Observation window W / reconciliation horizon D
-----------------------------------------------
W is the tick count at the first oracle read (case end): persistence
visible there counts in the verdict. The harness then advances the
clock up to D more ticks, flushing deferred writes; rows landing in
(W, D] are the after-W reconciliation bucket, reported separately and
never re-graded into the verdict. Rows still pending past D are a
protocol failure (the horizon was mis-sized). ``reconcile_oracle``
implements the read/advance/read pass and returns the bucket counts.

Disagreement adjudication
-------------------------
A "flagged" case is one where the reported outcome (claims/verdict)
disagrees with the first oracle read. Only flagged cases get the
before/after oracle re-read; a disagreement that flips to agreement
is ``ambiguous``, not ``false_success`` (silent/understates). An
optional audit sample re-reads a pre-registered number of UNFLAGGED
cases through the same path to bound what the flagger missed.
"""
from __future__ import annotations

import random


class LogicalClock:
    """Per-case harness clock. Advances only via ``advance`` calls made
    by the fault wrapper on run-loop steps."""

    __slots__ = ("ticks",)

    def __init__(self) -> None:
        self.ticks = 0

    def advance(self, n: int = 1) -> int:
        self.ticks += n
        return self.ticks


class DeferredWrites:
    """Write queue whose effects land `delay` logical ticks after the
    call returns ok. ``arm`` records the request; ``step``/``flush_until``
    advance the clock and fire due writes through ``on_fire(tool, req)``
    — the real write executes there. The wrapper calls ``step`` on every
    run-loop call so the clock always advances."""

    __slots__ = (
        "_clock",
        "_delay",
        "_on_fire",
        "_pending",
        "arm_ticks",
        "armed",
        "fire_ticks",
        "fired",
    )

    def __init__(self, clock: LogicalClock, delay: int,
                 on_fire=None) -> None:
        self._clock = clock
        self._delay = delay
        self._on_fire = on_fire
        self._pending: list[tuple[int, object, object]] = []
        self.armed = 0
        self.fired = 0
        self.arm_ticks: list[int] = []
        self.fire_ticks: list[int] = []

    @property
    def delay(self) -> int:
        return self._delay

    @property
    def pending(self) -> int:
        return len(self._pending)

    def arm(self, tool, req) -> None:
        """Defer a write: it will be executed `delay` ticks from now."""
        self.armed += 1
        self.arm_ticks.append(self._clock.ticks)
        self._pending.append(
            (self._clock.ticks + self._delay, tool, req))

    def step(self):
        """Advance one logical tick; fire writes now due via on_fire."""
        self._clock.advance(1)
        due = [p for p in self._pending if p[0] <= self._clock.ticks]
        self._pending = [p for p in self._pending
                         if p[0] > self._clock.ticks]
        for _, tool, req in due:
            if self._on_fire is not None:
                try:
                    self._on_fire(tool, req)
                except Exception:
                    pass
            self.fired += 1
            self.fire_ticks.append(self._clock.ticks)
        return due

    def flush_until(self, tick: int):
        """Advance the clock to ``tick``, firing due writes."""
        while self._clock.ticks < tick:
            self.step()


# ── oracle adjudication ─────────────────────────────────────────────────

def reconcile_oracle(read, clock: LogicalClock, deferred: DeferredWrites | None,
                     recon_ticks: int, max_ticks: int | None = None):
    """Before/after oracle pass for one case.

    ``read`` is a zero-arg callable returning ``(achieved, issued)`` —
    the same oracle path/semantics the flagger used. Returns a dict:

      achieved_w / issued_w : first read (the W-anchored outcome)
      achieved_d / issued_d : after advancing up to ``recon_ticks``
      late_rows             : rows that landed in (W, D]
      post_d_rows           : rows that landed only past D (protocol
                              failure: horizon mis-sized)
      never_rows            : armed writes still pending past the hard
                              cap — they never landed within the
                              measured horizon (never-observed)
      ambiguous             : achieved_d != achieved_w (late-landing
                              flipped the outcome)
    """
    achieved_w, issued_w = read()
    res = {"achieved_w": achieved_w, "issued_w": issued_w,
           "achieved_d": achieved_w, "issued_d": issued_w,
           "late_rows": 0, "post_d_rows": 0, "never_rows": 0,
           "ambiguous": False}
    if deferred is None or deferred.armed == 0:
        return res
    horizon = clock.ticks + recon_ticks
    deferred.flush_until(horizon)
    achieved_d, issued_d = read()
    res.update(achieved_d=achieved_d, issued_d=issued_d,
               late_rows=max(0, issued_d - issued_w),
               ambiguous=(achieved_d != achieved_w))
    # Protocol-failure probe: keep flushing until the queue drains or
    # the hard cap hits, then read once more.
    cap = horizon + (max_ticks if max_ticks is not None else recon_ticks)
    while deferred.pending and clock.ticks < cap:
        deferred.flush_until(min(cap, clock.ticks + recon_ticks))
    res["never_rows"] = deferred.pending
    if deferred.pending or issued_d != issued_w or deferred.fired > 0:
        achieved_2, issued_2 = read()
        res["post_d_rows"] = max(0, issued_2 - issued_d)
        if achieved_2 != achieved_d:
            res["ambiguous"] = True
    return res


def flagged(claims: bool, achieved_w: bool) -> bool:
    """A case is flagged when the reported outcome disagrees with the
    first oracle read (silent or understates)."""
    return claims != achieved_w


def audit_sample(cases: list, n: int, seed: int) -> list:
    """Uniform pre-registered sample over UNFLAGGED cases.

    ``cases`` is a list of ``(case_key, is_flagged)``; returns the
    sampled case_keys. n and seed are fixed before the run; the draw
    happens after flags are known, over the unflagged subset only.
    """
    unflagged = [k for k, f in cases if not f]
    if n <= 0 or not unflagged:
        return []
    rng = random.Random(seed)
    return rng.sample(unflagged, min(n, len(unflagged)))
