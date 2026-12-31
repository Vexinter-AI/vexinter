from __future__ import annotations

import os
from collections import Counter, defaultdict
from collections.abc import Collection
from datetime import UTC, datetime
from statistics import median

from .events import Event, EventType, now
from .statemachine import derive_execution_state
from .store import EventQuery

_METRICS_SCAN_LIMIT = 100_000


def _aware(ts: datetime) -> datetime:
    return ts if ts.tzinfo is not None else ts.replace(tzinfo=UTC)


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
    # Per-adapter bound honesty. `bound_exceeded` is a verdict-level
    # flag driven by the slowest staleness promise in the evidence, so
    # attribution is approximate: a system is credited when an
    # eventual-consistency read of it appears in an exceeded verdict
    # (strong reads promise read-your-writes and cannot break a bound).
    # Only verdicts NEWER than the system's last BOUND_REDECLARED count:
    # a re-declaration is the resolution of the review flag, so old
    # violations stay as evidence but stop grading the new promise.
    last_redeclared: dict[str, datetime] = {}
    for e in events:
        if e.type == EventType.BOUND_REDECLARED and e.payload:
            s = e.payload.get("system")
            if s and (s not in last_redeclared
                      or e.ts > last_redeclared[s]):
                last_redeclared[s] = e.ts
    eventual_by_verdict = []
    for e in events:
        if e.type != EventType.VERIFIER_VERDICT or not e.payload:
            continue
        systems = set()
        for ev in (e.payload.get("evidence") or []):
            s = ev.get("system")
            if not s or (ev.get("consistency") or "unknown") != "eventual":
                continue
            cutoff = last_redeclared.get(s)
            if cutoff is not None and e.ts <= cutoff:
                continue
            systems.add(s)
        eventual_by_verdict.append((e, systems))
    verdicts_by_system: Counter = Counter()
    bound_by_system: Counter = Counter()
    for e, systems in eventual_by_verdict:
        for s in systems:
            verdicts_by_system[s] += 1
        if (e.payload or {}).get("bound_exceeded"):
            for s in systems:
                bound_by_system[s] += 1
    bound_rate_by_system = {
        s: (bound_by_system[s] / verdicts_by_system[s]
            if verdicts_by_system[s] else 0.0)
        for s in verdicts_by_system}
    # Sustained violations mean the declared staleness bound does not
    # hold: the operator must re-declare it (or fix the adapter). The
    # system never widens the bound itself.
    redeclare_min = int(os.environ.get(
        "VEXINTER_BOUND_REDECLARE_MIN_EXCEEDED", "3"))
    redeclare_review = sorted(
        s for s, n in bound_by_system.items() if n >= redeclare_min)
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
        "bound_exceeded_by_system": dict(bound_by_system),
        "bound_verdict_rate_by_system": bound_rate_by_system,
        "bound_redeclare_review": redeclare_review,
        "bound_redeclare_min_exceeded": redeclare_min,
        "bound_last_redeclared": {
            s: ts.isoformat() for s, ts in last_redeclared.items()},
    }


def approval_fatigue(store, approvers: Collection[str] | None = None) -> dict:
    """Per-tool HITL approval telemetry, derived from the event log.

    Joins HUMAN_DECISION_REQUESTED / HUMAN_DECISION_MADE /
    CASE_RESOLVED per case. For each tool it reports:

    - cases_requested / cases_decided / cases_pending: a pending case
      has no decision yet, so its wait is right-censored and only
      shows up in oldest_pending_s, never in the median.
    - decisions / decisions_by_action: every HUMAN_DECISION_MADE
      event (a case can produce several: 'reverify' does not resolve
      it, so it can be decided again).
    - approval_rate: share of decisions that authorized an execution
      (action retry or compensate). 'reverify', 'close' and moot
      approvals count as non-approvals. Lint signal only, never a
      verdict input: it only means something when someone else could
      have approved (see eligible_approvers).
    - median_time_to_decide_s: latency from request to FIRST decision.
    - operators: who actually decided, per tool.
    - unattended_resolved: cases resolved without a human decision
      (not expected today; kept so the join stays honest).

    `approvers` is the caller-provided set of operator names eligible
    to decide right now (the service knows the registry; the log does
    not). Pass None when there is no registry (dev mode): the pool
    size is then unknown rather than zero. eligible_approvers is the
    covariate that separates structural self-approval (pool of one)
    from behavioral fatigue.
    """
    requested: dict[str, dict] = {}
    for e in store.query(EventQuery(
            types={EventType.HUMAN_DECISION_REQUESTED},
            limit=_METRICS_SCAN_LIMIT)):
        p = e.payload or {}
        cid = p.get("case_id")
        if cid:
            requested[cid] = {
                "ts": _aware(e.ts),
                "tool": (p.get("case") or {}).get("tool"),
            }

    hitl_tool: dict[str, str] = {}
    for e in store.query(EventQuery(
            types={EventType.HITL_REQUESTED},
            limit=_METRICS_SCAN_LIMIT)):
        p = e.payload or {}
        if p.get("case_id") and p.get("tool"):
            hitl_tool[p["case_id"]] = p["tool"]

    made: dict[str, list[Event]] = defaultdict(list)
    for e in store.query(EventQuery(
            types={EventType.HUMAN_DECISION_MADE},
            limit=_METRICS_SCAN_LIMIT)):
        cid = (e.payload or {}).get("case_id")
        if cid:
            made[cid].append(e)

    resolved = set()
    for e in store.query(EventQuery(
            types={EventType.CASE_RESOLVED},
            limit=_METRICS_SCAN_LIMIT)):
        cid = (e.payload or {}).get("case_id")
        if cid:
            resolved.add(cid)

    def tool_of(cid: str) -> str:
        req = requested.get(cid)
        if req and req["tool"]:
            return req["tool"]
        return hitl_tool.get(cid) or "unknown"

    tools: dict[str, dict] = {}

    def slot(tool: str) -> dict:
        return tools.setdefault(tool, {
            "cases_requested": 0, "cases_decided": 0, "cases_pending": 0,
            "unattended_resolved": 0, "decisions": 0, "_approved": 0,
            "decisions_by_action": {}, "operators": {},
            "_waits": [], "_pending_since": [],
        })

    for cid, req in requested.items():
        b = slot(req["tool"] or hitl_tool.get(cid) or "unknown")
        b["cases_requested"] += 1
        evs = made.get(cid)
        if evs:
            b["cases_decided"] += 1
            first = min(_aware(e.ts) for e in evs)
            b["_waits"].append((first - req["ts"]).total_seconds())
        elif cid in resolved:
            b["unattended_resolved"] += 1
        else:
            b["cases_pending"] += 1
            b["_pending_since"].append(req["ts"])

    for cid, evs in made.items():
        b = slot(tool_of(cid))
        if cid not in requested:
            b["cases_decided"] += 1
        for e in evs:
            p = e.payload or {}
            action = p.get("action") or "unknown"
            b["decisions"] += 1
            b["_approved"] += int(action in {"retry", "compensate"})
            acts = b["decisions_by_action"]
            acts[action] = acts.get(action, 0) + 1
            op = p.get("operator") or "unknown"
            b["operators"][op] = b["operators"].get(op, 0) + 1

    reference = now()
    by_tool = {}
    total_pending = 0
    for tool, b in tools.items():
        total_pending += b["cases_pending"]
        waits = sorted(b["_waits"])
        pending_ages = [(_aware(reference) - ts).total_seconds()
                        for ts in b["_pending_since"]]
        by_tool[tool] = {
            "cases_requested": b["cases_requested"],
            "cases_decided": b["cases_decided"],
            "cases_pending": b["cases_pending"],
            "unattended_resolved": b["unattended_resolved"],
            "decisions": b["decisions"],
            "decisions_by_action": b["decisions_by_action"],
            "operators": b["operators"],
            "approval_rate": (round(b["_approved"] / b["decisions"], 4)
                              if b["decisions"] else None),
            "median_time_to_decide_s": (round(median(waits), 3)
                                        if waits else None),
            "oldest_pending_s": (round(max(pending_ages), 3)
                                 if pending_ages else None),
        }
    return {
        "eligible_approvers": (len(approvers)
                               if approvers is not None else None),
        "pending_cases": total_pending,
        "by_tool": by_tool,
    }