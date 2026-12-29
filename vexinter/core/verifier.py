from __future__ import annotations

import os
from datetime import datetime, timedelta

from pydantic import BaseModel

from .conditions import (
    ACTION_SCHEMA_VERSION,
    EvalContext,
    Evidence,
    NodeResult,
    Outcome,
    VerdictAction,
    _same,
    combine_all,
    derive_action,
    eval_condition,
    snapshot_key,
    validate_condition,
)
from .crypto import sha256_hex
from .events import EventDraft, EventType, now
from .store import EventQuery
from .tools import SourceRouter


class VerdictResult(BaseModel):
    status: Outcome
    task_id: str
    execution_id: str
    checked_at: object = None
    provisional: bool = False
    followup_required: bool = False
    detail: str | None = None
    tree: NodeResult | None = None
    event_id: str | None = None
    # First-class suggested recovery action derived from the tree's
    # failure reasons; consumers branch on this instead of unpacking
    # node reasons. `unmodeled_reason` keeps raw reasons the mapping
    # does not know; `action_schema` versions the enum/mapping.
    action: VerdictAction | None = None
    unmodeled_reason: list[str] | None = None
    action_schema: int = ACTION_SCHEMA_VERSION
    # Re-verification bound: how long after the last action the reads
    # were expected to reflect it (the staleness bound the sources
    # promise), and whether the observed delta broke that promise.
    # `confirm_deadline` is the instant the promise expires; past it,
    # further re-reads cannot be justified by the declared bound.
    verify_read_delta_s: float | None = None
    confirm_bound_s: float | None = None
    confirm_deadline: datetime | None = None
    bound_exceeded: bool = False

    def explain(self) -> str:
        """Human-readable verdict: status header plus one line per
        condition node with its outcome, detail and read source.
        Local debugging aid; works on remote verdicts too since the
        API returns the serialized tree."""
        head = f"verdict: {self.status}"
        if self.provisional:
            head += " (provisional)"
        if self.followup_required:
            head += " (follow-up required)"
        if self.detail:
            head += f" - {self.detail}"
        lines = [head]
        if self.tree is not None:
            lines.extend(self.tree.explain(depth=1))
        return "\n".join(lines)


class Verifier:
    """Layer B: contrasts the agent's claims with real systems.

    It does not accept the tool's response as proof: it queries the
    sources through `observe`.
    """

    def __init__(self, store, router: SourceRouter):
        self._store = store
        self._router = router

    def verify(self, run, condition: dict | None = None,
               record: bool = True,
               extra_bindings: dict | None = None,
               bindings: dict | None = None) -> VerdictResult:
        """ Evaluates the condition against the real systems.

        `extra_bindings` (legacy alias: `bindings`) allows injecting an
        additional scope, e.g. {"steps": done} for the post-recovery
        invariants of layer E.
        """

        cond = condition if condition is not None else run.condition
        validate_condition(cond)
        ctx = EvalContext(run.input, run.pre_snapshot)
        merged: dict = dict(bindings or {})
        if extra_bindings:
            merged.update(extra_bindings)
        if merged:
            ctx.bindings.update(merged)
            ctx.claimed.update(merged)   
        root = eval_condition(cond, ctx, self._router)
        scope_node = self._eval_untouched(run, ctx)
        # Condition-governance policy applies to the task's own
        # condition, not to ad-hoc post-recovery re-verification.
        policy_node = (self._condition_policy_node(run)
                       if condition is None else None)
        action_ts = self._last_action_ts(run)
        children = [c for c in (root, scope_node, policy_node)
                    if c is not None]
        tree = children[0] if len(children) == 1 else NodeResult(
            op="verification",
            outcome=combine_all([c.outcome for c in children]),
            provisional=any(c.provisional for c in children),
            followup=any(c.followup for c in children),
            children=children)
        return self.from_node(
            run, tree,
            scope="post_recovery" if condition is not None else "task",
            record=record, action_ts=action_ts)

    # Event types that mutate external state; the latest one anchors the
    # "action" side of the verify-read delta.
    _ACTION_TYPES = frozenset({
        EventType.TOOL_INVOKED, EventType.TOOL_RETURNED,
        EventType.RECOVERY_EXECUTED, EventType.FOLLOWUP_EXECUTED,
    })

    def _last_action_ts(self, run):
        """Timestamp of the last state-changing event for this
        execution, or None when the log cannot be queried."""
        try:
            evs = self._store.query(EventQuery(
                execution_id=run.execution_id,
                types=set(self._ACTION_TYPES), limit=1000))
        except Exception:  # noqa: BLE001 - metric must never break verify
            return None
        return max((e.ts for e in evs), default=None)

    def _eval_untouched(self, run, ctx) -> NodeResult | None:
        """State diff with scope: re-reads the queries the task declared
        `untouched` and diffs them against the pre-execution snapshot.
        A change is an undeclared side effect and fails the verdict,
        closing the gap where conditions only cover what the operator
        thought to enumerate."""
        entries = getattr(run, "untouched", None) or []
        if not entries:
            return None
        children = [self._untouched_check(e["system"], e["query"],
                                          ctx.pre_snapshot.get(
                                              snapshot_key(
                                                  e["system"], e["query"])),
                                          e)
                    for e in entries]
        return NodeResult(
            op="untouched_scope",
            outcome=combine_all([c.outcome for c in children]),
            provisional=any(c.provisional for c in children),
            followup=any(c.followup for c in children),
            detail="declared-untouched queries diffed against the "
                   "pre-execution snapshot",
            children=children, sensitive=True)

    def _untouched_check(self, system, query, pre, entry) -> NodeResult:
        if pre is None:
            return NodeResult(op="untouched_scope", outcome="inconclusive",
                              reason="no_baseline",
                              detail="no pre-execution snapshot for this "
                                     "query", sensitive=True)
        if pre.consistency != "strong":
            return NodeResult(op="untouched_scope", outcome="inconclusive",
                              reason="consistency",
                              detail=f"baseline read consistency "
                                     f"'{pre.consistency}'", sensitive=True)
        try:
            obs = self._router.observe(system, dict(query))
        except Exception as e:  # noqa: BLE001 - error boundary
            return NodeResult(op="untouched_scope", outcome="inconclusive",
                              reason="unavailable", detail=str(e),
                              sensitive=True)
        if obs.consistency != "strong":
            return NodeResult(op="untouched_scope", outcome="inconclusive",
                              reason="consistency",
                              detail=f"post-execution read consistency "
                                     f"'{obs.consistency}'")
        ignore = set(entry.get("ignore", []))
        changed = not _same(pre.data, obs.data, ignore)
        return NodeResult(
            op="untouched_scope",
            outcome="not_met" if changed else "met",
            detail=("state changed on a query declared untouched"
                    if changed else "unchanged"),
            evidence=[Evidence(system=system, query=query,
                               observed=obs.data,
                               observed_at=obs.observed_at,
                               consistency=obs.consistency,
                               source=obs.source)],
            sensitive=True)

    @staticmethod
    @staticmethod
    def _sensitive_op_classes() -> set[str]:
        raw = os.environ.get(
            "VEXINTER_SENSITIVE_OP_CLASSES", "effectful_irreversible")
        return {c.strip().lower() for c in raw.split(",") if c.strip()}

    def _condition_policy_node(self, run) -> NodeResult | None:
        """Condition-governance check: when
        VEXINTER_SENSITIVE_OPS_REQUIRE_APPROVED is set, a task that
        invoked a sensitive operation class must have been verified
        against an operator-approved condition template. The provenance
        was snapshotted at task creation, so a template approved later
        does not retroactively bless the run. Returns an inconclusive
        node (verification cannot be trusted, route to review) when the
        policy is violated; None when it passes or is disabled."""
        if os.environ.get("VEXINTER_SENSITIVE_OPS_REQUIRE_APPROVED") not in (
                "1", "true", "True"):
            return None
        sensitive = self._sensitive_op_classes()
        try:
            evs = self._store.query(EventQuery(
                execution_id=run.execution_id,
                types={EventType.TOOL_INVOKED}, limit=10_000))
        except Exception:  # noqa: BLE001 - policy must never break verify
            return None
        hit = sorted({
            str((e.payload or {}).get("operation_class"))
            for e in evs
            if str((e.payload or {}).get("operation_class")) in sensitive})
        if not hit:
            return None
        approved = (getattr(run, "condition_source", "") == "template"
                    and getattr(run, "condition_template_status", None)
                    == "approved")
        if approved:
            return None
        source = getattr(run, "condition_source", "") or "none"
        tstatus = getattr(run, "condition_template_status", None)
        return NodeResult(
            op="condition_policy", outcome="inconclusive",
            reason="unapproved_condition", sensitive=True,
            detail=(f"task invoked sensitive operation class(es) "
                    f"{', '.join(hit)} but its condition was not an "
                    "operator-approved template "
                    f"(source={source}, template_status={tstatus})"))

    @staticmethod
    def _iter_evidence(node: NodeResult):
        yield from node.evidence
        for c in node.children:
            yield from Verifier._iter_evidence(c)

    def _confirm_bound(self, root: NodeResult, action_ts):
        """Promised re-verification bound for this verdict.

        The deadline is the bound the sources promise, not a measured
        distribution: 'strong' reads promise read-your-writes (bound
        0), 'eventual' reads promise the adapter's declared
        `staleness_bound_s`. The run's bound is the slowest promise
        across the evidence read. If any read cannot promise a bound
        ('unknown' consistency or an undeclared staleness bound) the
        verdict gets no deadline and the scheduler falls back to its
        attempt cap."""
        bound = 0.0
        promised = False
        for ev in self._iter_evidence(root):
            consistency = ev.consistency or "unknown"
            if consistency == "strong":
                continue
            if consistency != "eventual":
                return None, None
            b = self._router.staleness_bound(ev.system or "")
            if b is None:
                return None, None
            bound = max(bound, b)
            promised = True
        if not promised or action_ts is None:
            return (bound if promised else None), None
        try:
            deadline = action_ts + timedelta(seconds=bound)
        except Exception:  # noqa: BLE001 - metric only
            return bound, None
        return bound, deadline

    def from_node(self, run, root: NodeResult, scope: str = "task",
                  record: bool = True,
                  action_ts=None) -> VerdictResult:
        """Turns an already-computed evaluation result into a verdict and,
        if `record`, logs it as evidence (uncertainty is preserved
        in the log, not only in memory)."""
        action, unmodeled = derive_action(root)
        v = VerdictResult(
            status=root.outcome, task_id=run.task_id, execution_id=run.execution_id,
            checked_at=now(), provisional=root.provisional,
            followup_required=root.followup, detail=root.detail, tree=root,
            action=action, unmodeled_reason=unmodeled or None)
        delta_s = None
        if action_ts is not None and v.checked_at is not None:
            try:
                delta_s = (v.checked_at - action_ts).total_seconds()
            except Exception:  # noqa: BLE001 - metric only
                delta_s = None
        v.verify_read_delta_s = delta_s
        bound_s, deadline = self._confirm_bound(root, action_ts)
        v.confirm_bound_s = bound_s
        v.confirm_deadline = deadline
        v.bound_exceeded = (delta_s is not None and bound_s is not None
                            and delta_s > bound_s)
        if record:
            ev = self._store.append(EventDraft(
                type=EventType.VERIFIER_VERDICT, task_id=run.task_id,
                execution_id=run.execution_id,
                payload={"status": v.status, "provisional": v.provisional,
                         "followup_required": v.followup_required,
                         "scope": scope,
                         # Verify-read delta: how long after the last
                         # state-changing event this verdict was computed.
                         # Large values flag verdicts resting on stale
                         # reads (replica lag, delayed observers).
                         "verify_read_delta_s": delta_s,
                         "confirm_bound_s": bound_s,
                         "confirm_deadline": (deadline.isoformat()
                                              if deadline else None),
                         "bound_exceeded": v.bound_exceeded,
                         "last_action_ts": (action_ts.isoformat()
                                            if action_ts else None),
                         "action": (v.action.value if v.action else None),
                         "unmodeled_reason": v.unmodeled_reason,
                         "unmodeled_reason_count": len(unmodeled),
                         "action_schema": v.action_schema,
                         "checks": root.flatten(),
                         # Deterministic per-execution salt: the stored
                         # observed_hash stays recomputable post-mortem
                         # (a random salt was never persisted, making the
                         # hashes unverifiable) while still differing
                         # across executions.
                         "evidence": root.evidence_summary(
                             privacy_salt=sha256_hex(
                                 f"vexinter-evidence|{run.execution_id}"),
                             action_ts=action_ts)}),
                stream=run.stream)
            v.event_id = ev.id
        return v