from __future__ import annotations

from collections import Counter, defaultdict

from .events import Event, EventType
from .statemachine import derive_execution_state
from .store import EventQuery

_METRICS_SCAN_LIMIT = 100_000


def compute_metrics(store) -> dict:
    """ metrics, derived EXCLUSIVELY from the log.

    Nothing is computed from in-memory counters: if the log is the
    source of truth, the metrics must be too.
    """
    events = store.query(EventQuery(limit=_METRICS_SCAN_LIMIT))
    by_exec: dict[str, list[Event]] = defaultdict(list)
    for e in events:
        if e.execution_id:
            by_exec[e.execution_id].append(e)

    final = Counter(derive_execution_state(evs).value
                      for evs in by_exec.values())

    false_successes = 0
    false_negatives = 0
    for evs in by_exec.values():
        tool_success = any(
            e.type == EventType.TOOL_RETURNED and e.payload and e.payload.get("ok")
            for e in evs)
        tool_failure = any(
            e.type == EventType.TOOL_RETURNED and e.payload
            and e.payload.get("ok") is False
            for e in evs)
        met_verdict = any(
            e.type == EventType.VERIFIER_VERDICT and e.payload
            and e.payload.get("status") == "met"
            and e.payload.get("scope", "task") == "task"
            for e in evs)                                    
        not_met_verdict = any(
            e.type == EventType.VERIFIER_VERDICT and e.payload
            and e.payload.get("status") == "not_met"
            and e.payload.get("scope", "task") == "task"    
            for e in evs)                                   
        if tool_success and not_met_verdict:
            false_successes += 1
        # Reported failure but the work verifiably happened: the
        # duplicate-work signal. Counted separately from false success
        # because it is a different operational cost (retries and
        # double writes, not silent bad state).
        if tool_failure and met_verdict:
            false_negatives += 1

    c = Counter(e.type for e in events)
    
    msg_rejects = Counter(
        (e.payload or {}).get("reason", "unknown") for e in events
        if e.type == EventType.MESSAGE_REJECTED)
    tool_rejects = Counter(
        (e.payload or {}).get("reason", "unknown") for e in events
        if e.type == EventType.TOOL_REJECTED and e.payload)
    verdict_actions = Counter(
        (e.payload or {}).get("action") or "none"
        for e in events if e.type == EventType.VERIFIER_VERDICT)
    unmodeled_reasons = Counter(
        r for e in events if e.type == EventType.VERIFIER_VERDICT
        for r in ((e.payload or {}).get("unmodeled_reason") or []))
    # Re-verification bound violations: verdicts whose read delta
    # exceeded the staleness bound the sources promised. A sustained
    # nonzero count means an adapter's declared bound does not hold.
    bound_violations = sum(
        1 for e in events
        if e.type == EventType.VERIFIER_VERDICT
        and (e.payload or {}).get("bound_exceeded"))
    deadline_giveups = sum(
        1 for e in events
        if e.type == EventType.FOLLOWUP_EXECUTED
        and (e.payload or {}).get("deadline_expired"))
    return {
        "executions": len(by_exec),
        "final_states": dict(final),
        "false_successes_detected": false_successes,
        "false_negatives_detected": false_negatives,
        "discrepancies": c[EventType.DISCREPANCY_DETECTED],
        "retries_or_compensations": c[EventType.RECOVERY_EXECUTED],
        "human_decisions_requested": c[EventType.HUMAN_DECISION_REQUESTED],
        "human_decisions_made": c[EventType.HUMAN_DECISION_MADE],
        "rejected_operations": c[EventType.TOOL_REJECTED],
        "authentication_errors": msg_rejects.get("invalid_credential", 0),
        "integrity_failures": (msg_rejects.get("bad_signature", 0)
                                 + msg_rejects.get("tampering", 0)),
        "message_rejections_by_reason": dict(msg_rejects),
        "tool_rejections_by_reason": dict(tool_rejects),
        "verdict_actions": dict(verdict_actions),
        # Fall-throughs of the verdict action mapping: a sustained
        # nonzero count means the reason->action enum is too tight.
        "unmodeled_reason_count": sum(unmodeled_reasons.values()),
        "unmodeled_reasons": dict(unmodeled_reasons),
        "verify_bound_violations": bound_violations,
        "followup_deadline_giveups": deadline_giveups,
    }