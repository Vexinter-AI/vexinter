from __future__ import annotations

import threading
from dataclasses import dataclass
from datetime import datetime, timedelta

from .events import EventDraft, EventType, now
from .statemachine import state_from_verdict
from .taskrun import TaskRun


@dataclass
class _Pending:
    run: TaskRun
    reason: str
    due_at: datetime
    attempts: int = 0
    max_attempts: int = 3
    deadline: datetime | None = None
    next_delay_s: float = 30.0


class FollowupScheduler:
    """Runs follow-up verifications and recovers them after a restart.

    Availability: in production this scheduler is persistent
    (database queue); here it is in-memory with an injectable clock
    so it can be tested.

    Retry spacing grows geometrically from the first delay instead of
    repeating a fixed interval: under monotonic read lag the extra
    reads add no information, so each retry waits longer than the
    last. When the verdict carries a `confirm_deadline` (the bound the
    sources promise), the deadline is authoritative: once it passes
    without a `met` verdict the case escalates to the recovery
    engine, which lands the terminal decision (`action=human`) in the
    human queue. Without a promised bound the attempt cap applies.
    """

    _GROWTH = 2.0

    def __init__(self, store, verifier, recovery=None, tracker=None):
        self._store, self._verifier = store, verifier
        self._recovery, self._tracker = recovery, tracker
        self._pending: list[_Pending] = []
        self._lock = threading.RLock()

    def schedule(self, run: TaskRun, delay_s: float, reason: str,
                 deadline: datetime | None = None) -> None:
        with self._lock:
            if any(p.run.execution_id == run.execution_id
                   for p in self._pending):
                return
            due = now() + timedelta(seconds=delay_s)
            self._pending.append(_Pending(
                run=run, reason=reason, due_at=due,
                deadline=deadline, next_delay_s=delay_s))
        self._store.append(EventDraft(
            type=EventType.FOLLOWUP_SCHEDULED, task_id=run.task_id,
            execution_id=run.execution_id,
            payload={"reason": reason, "due_at": due.isoformat(),
                     "deadline": (deadline.isoformat()
                                  if deadline else None)}),
            stream=run.stream)

    def run_due(self, at: datetime | None = None):
        with self._lock:
            return self._run_due_locked(at)

    def _run_due_locked(self, at: datetime | None = None):
        t = at or now()
        results, keep = [], []
        for p in self._pending:
            if p.due_at > t:
                keep.append(p)
                continue
            v = self._verifier.verify(p.run)
            if self._tracker is not None:
                target = state_from_verdict(v.status, v.provisional)
                if self._tracker.can(p.run.execution_id, target):
                    self._tracker.transition(p.run, target,
                                             f"follow-up review: {v.status}")
            deadline_expired = (p.deadline is not None
                                and t >= p.deadline)
            self._store.append(EventDraft(
                type=EventType.FOLLOWUP_EXECUTED, task_id=p.run.task_id,
                execution_id=p.run.execution_id,
                payload={"reason": p.reason, "status": v.status,
                         "attempt": p.attempts + 1,
                         "verify_read_delta_s": v.verify_read_delta_s,
                         "bound_exceeded": v.bound_exceeded,
                         "deadline_expired": deadline_expired}),
                stream=p.run.stream)
            results.append(v)
            if v.status == "met":
                continue
            p.attempts += 1
            expired = deadline_expired
            exhausted = (p.deadline is None
                         and p.attempts >= p.max_attempts)
            if expired or exhausted:
                if self._recovery is not None:
                    self._recovery.handle_discrepancy(
                        p.run, v, failed_tool=None)
                continue
            delay = p.next_delay_s * self._GROWTH
            if p.deadline is not None:
                remaining = (p.deadline - t).total_seconds()
                delay = min(delay, max(remaining, 1.0))
            p.next_delay_s = delay
            p.due_at = t + timedelta(seconds=delay)
            keep.append(p)
        self._pending = keep
        return results

    def restore(self, run, reason: str, due_at, attempts: int,
                deadline: datetime | None = None) -> None:
        """ Repopulates a pending review after a restart."""
        self._pending.append(_Pending(
            run=run, reason=reason, due_at=due_at, attempts=attempts,
            deadline=deadline))
