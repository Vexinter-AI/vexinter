"""Durable budget ledger: guardrail state shared across workers.

Each Intermediary instance simulates a separate API worker process;
they share one event store, so budget.track deltas written by one
worker must be replayed by the others on their next invocation.
"""
import time
from datetime import datetime

import pytest

from vexinter.core.events import EventType
from vexinter.core.store import EventQuery, InMemoryEventStore
from vexinter.core.tools import (
    CallContext,
    Intermediary,
    Observation,
    OperationClass,
    OperationResult,
    StaticAuthorizer,
    ToolSpec,
)
from vexinter.models.budget import (
    Budget,
    BudgetExceededError,
    ExecutionLimitError,
    LoopViolationError,
)


class MockAdapter:
    """Adapter whose tool returns a fixed token/cost payload."""

    system = "test-system"

    def __init__(self, tokens: int = 60):
        self._tokens = tokens
        self._tools = {
            "test-tool": ToolSpec(
                system="test-system",
                name="test-tool",
                description="Test tool",
                operation_class=OperationClass.READ,
                supports_idempotency=False,
                effect_probe=None,
            )
        }

    def tools(self) -> dict:
        return self._tools

    def invoke(self, tool: str, req):
        return OperationResult(
            ok=True,
            data={
                "tool": "test-system.test-tool",
                "tokens": {"total": self._tokens},
                "model": "test-model",
            },
            error=None,
        )

    def observe(self, query: dict):
        return Observation(
            data=None, observed_at=datetime.now(),
            source="mock", consistency="strong")


def _workers(store: InMemoryEventStore, budget: Budget):
    """Two Intermediary instances = two worker processes, one store."""
    def make():
        authorizer = StaticAuthorizer()
        authorizer.can_invoke = lambda *a, **k: True
        return Intermediary(
            store=store,
            authorizer=authorizer,
            adapters=[MockAdapter()],
            default_budget=budget,
        )
    return make(), make()


def _ctx(execution_id: str = "exec-1") -> CallContext:
    return CallContext(
        agent_id="agent-1",
        task_id="task-1",
        execution_id=execution_id,
        stream="task:task-1",
        instance_id=None,
        credential_id=None,
    )


def test_budget_accumulates_across_workers():
    """Tokens spent on worker A count against worker B's budget."""
    store = InMemoryEventStore()
    w1, w2 = _workers(store, Budget(max_tokens=100))
    ctx = _ctx()

    w1.call(ctx, "test-system.test-tool", {"n": 1}, {})  # 60 tokens
    with pytest.raises(BudgetExceededError):
        w2.call(ctx, "test-system.test-tool", {"n": 2}, {})  # 120 > 100


def test_steps_limit_shared_across_workers():
    """max_steps is enforced on the accumulated ledger, not per worker."""
    store = InMemoryEventStore()
    w1, w2 = _workers(store, Budget(max_steps=2))
    ctx = _ctx()

    w1.call(ctx, "test-system.test-tool", {"n": 1}, {})
    w2.call(ctx, "test-system.test-tool", {"n": 2}, {})
    with pytest.raises(ExecutionLimitError) as exc:
        w1.call(ctx, "test-system.test-tool", {"n": 3}, {})
    assert exc.value.kind == "max_steps"


def test_loop_detection_shared_across_workers():
    """Identical calls alternating workers still trip loop detection.
    The first two calls produce short sequence signatures that cannot
    match (same as single-worker); the stable 3-tool signature repeats
    from the third call on, so the threshold hits on the fifth."""
    store = InMemoryEventStore()
    w1, w2 = _workers(store, Budget(loop_threshold=3))
    ctx = _ctx()

    for i in range(4):
        (w1 if i % 2 == 0 else w2).call(
            ctx, "test-system.test-tool", {"n": 1}, {})
    with pytest.raises(LoopViolationError):
        w1.call(ctx, "test-system.test-tool", {"n": 1}, {})


def test_deadline_uses_original_start_time():
    """A worker joining mid-execution inherits the original start_time,
    so the deadline is not restarted on each replica."""
    store = InMemoryEventStore()
    budget = Budget(deadline_s=0.15)
    w1, w2 = _workers(store, budget)
    ctx = _ctx()

    w1.call(ctx, "test-system.test-tool", {"n": 1}, {})
    time.sleep(0.25)
    with pytest.raises(ExecutionLimitError) as exc:
        w2.call(ctx, "test-system.test-tool", {"n": 2}, {})
    assert exc.value.kind == "deadline"


def test_no_double_counting_on_refresh():
    """A worker's own deltas must not be folded twice: refresh dedups
    by operation id."""
    store = InMemoryEventStore()
    w1, w2 = _workers(store, Budget(max_tokens=200))
    ctx = _ctx()

    for i in range(3):  # 180 tokens total, alternating workers
        (w1 if i % 2 == 0 else w2).call(
            ctx, "test-system.test-tool", {"n": i}, {})
    # If any delta were double-applied the total would exceed 200 here.
    with pytest.raises(BudgetExceededError):
        w2.call(ctx, "test-system.test-tool", {"n": 3}, {})  # 240 > 200


def test_ledger_events_contain_no_raw_args():
    """budget.track payloads must stay PII-free: hashes and counters
    only, never raw arguments or result data."""
    store = InMemoryEventStore()
    w1, _ = _workers(store, Budget(max_tokens=1000))
    ctx = _ctx()

    secret_arg = "user@example.com-secret-token"
    w1.call(ctx, "test-system.test-tool", {"email": secret_arg}, {})

    evs = store.query(EventQuery(execution_id="exec-1",
                                 types={EventType.BUDGET_TRACK}))
    assert evs, "expected at least one budget.track event"
    for ev in evs:
        blob = str(ev.payload)
        assert secret_arg not in blob
        assert "example.com" not in blob


def test_single_worker_still_works():
    """Regression: one worker, sequential calls, no ledger surprises."""
    store = InMemoryEventStore()
    w1, _ = _workers(store, Budget(max_tokens=100))
    ctx = _ctx()

    w1.call(ctx, "test-system.test-tool", {"n": 1}, {})
    with pytest.raises(BudgetExceededError):
        w1.call(ctx, "test-system.test-tool", {"n": 2}, {})
