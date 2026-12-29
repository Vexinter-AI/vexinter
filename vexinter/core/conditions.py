from __future__ import annotations

from datetime import datetime
from enum import Enum
from typing import Any, Literal

from pydantic import BaseModel, Field

from .crypto import canonical_json, hash_payload
from .events import now
from .tools import Observation, SourceRouter, SourceUnavailable

Outcome = Literal["met", "not_met", "inconclusive"]


class ConditionError(Exception):
    """Malformed condition or disallowed operation."""

RESERVED_BINDINGS = {"input", "steps"}

def _require(node, *keys):
    for k in keys:
        if k not in node:
            raise ConditionError(f"'{node['op']}' requires the field '{k}'")


def _allow(node, permitted):
    extra = set(node) - set(permitted)
    if extra:
        raise ConditionError(f"disallowed fields in '{node['op']}': {sorted(extra)}")


def validate_condition(node) -> None:
    if not isinstance(node, dict) or "op" not in node:
        raise ConditionError("each node must be an object with 'op'")
    op = node["op"]
    if op in ("all", "any"):
        _require(node, "args")
        if not isinstance(node["args"], list) or not node["args"]:
            raise ConditionError(f"'{op}' requires a non-empty 'args' list")
        for sub in node["args"]:
            validate_condition(sub)
    elif op == "not":
        _require(node, "arg"); validate_condition(node["arg"])
    elif op == "exists":
        _require(node, "system", "query"); _allow(node, {"op", "system", "query", "as"})
        alias = node.get("as")
        if alias is not None and (not isinstance(alias, str)
                                  or alias in RESERVED_BINDINGS):
            raise ConditionError(
                "'as' must be a string and cannot be a reserved name "
                f"({sorted(RESERVED_BINDINGS)})")
    elif op == "count":
        _require(node, "system", "query", "equals")
        _allow(node, {"op", "system", "query", "equals"})
    elif op == "field_equals":
        _require(node, "from", "path", "equals")
        _allow(node, {"op", "from", "path", "equals"})
    elif op == "var_equals":
        _require(node, "a", "b"); _allow(node, {"op", "a", "b"})
        for side in ("a", "b"):
            ref = node[side]
            if (not isinstance(ref, dict)
                    or not isinstance(ref.get("from"), str)
                    or not isinstance(ref.get("path"), str)):
                raise ConditionError(
                    f"'{op}' operand '{side}' must be an object with "
                    "string 'from' and 'path'")
    elif op == "within_window":
        _require(node, "seconds", "arg"); _allow(node, {"op", "seconds", "arg"})
        if not isinstance(node["seconds"], (int, float)) or node["seconds"] <= 0:
            raise ConditionError("'seconds' must be a positive number")
        validate_condition(node["arg"])
    elif op == "snapshot_changed":
        _require(node, "system", "query")
        _allow(node, {"op", "system", "query", "ignore"})
    elif op == "step_ok":
        _require(node, "step")
        _allow(node, {"op", "step"})
    else:
        raise ConditionError(f"disallowed operation: {op!r}")


_LEAF_OPS = {"exists", "count", "field_equals", "var_equals",
             "snapshot_changed", "step_ok"}


def _walk_ops(node):
    yield node.get("op")
    for sub in node.get("args") or []:
        if isinstance(sub, dict):
            yield from _walk_ops(sub)
    arg = node.get("arg")
    if isinstance(arg, dict):
        yield from _walk_ops(arg)


def lint_condition(condition: dict) -> list[str]:
    """Structural strength warnings for a condition DSL tree.

    Warn-only by design: registration and CI report these, nothing is
    rejected. The one check that matters most is existence-only
    coverage: a tree whose leaves are all `exists` proves presence,
    not content, and is the shape a weak or rushed condition takes.
    A `not` node counts as a content assertion (absence is a claim)."""
    warnings: list[str] = []
    try:
        ops = list(_walk_ops(condition))
    except Exception:  # noqa: BLE001 - lint never breaks validation
        return warnings
    leaves = [o for o in ops if o in _LEAF_OPS]
    has_content = (any(o != "exists" for o in leaves) or "not" in ops)
    if leaves and not has_content:
        warnings.append(
            "existence-only condition: every leaf is `exists`, which "
            "proves a record is present but not its content; consider "
            "field_equals, count, var_equals or a `not` absence check")
    return warnings


def lookup_path(scope: dict, path: str):
    cur = scope
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            raise ConditionError(f"unresolved reference: '{path}'")
        cur = cur[part]
    return cur


_MAX_DEPTH = 100


def substitute_refs(obj, ctx: EvalContext, _depth: int = 0):
    """Resolves {"$ref": "client.id"} against the scope (input + bindings)."""
    if _depth > _MAX_DEPTH:
        raise ConditionError("reference nesting too deep")
    if isinstance(obj, dict):
        if set(obj) == {"$ref"}:
            return lookup_path(ctx.scope, obj["$ref"])
        return {k: substitute_refs(v, ctx, _depth + 1)
                for k, v in obj.items()}
    if isinstance(obj, list):
        return [substitute_refs(v, ctx, _depth + 1) for v in obj]
    return obj


def snapshot_key(system: str, query: dict) -> str:
    return f"{system}|{canonical_json(query)}"


_EXPLAIN_MARK = {"met": "ok  ", "not_met": "FAIL", "inconclusive": "?   "}


class Evidence(BaseModel):
    system: str | None = None
    query: dict | None = None
    observed: Any = None
    observed_at: datetime | None = None
    consistency: str | None = None
    source: str | None = None
    note: str | None = None


class NodeResult(BaseModel):
    op: str
    outcome: Outcome
    provisional: bool = False       
    followup: bool = False         
    reason: str | None = None      
    detail: str | None = None
    evidence: list[Evidence] = Field(default_factory=list)
    sensitive: bool = False        
    children: list[NodeResult] = Field(default_factory=list)

    def flatten(self) -> list[dict]:
        out = [{"op": self.op, "outcome": self.outcome,
                "detail": None if self.sensitive else self.detail,
                "provisional": self.provisional}]
        for c in self.children:
            out.extend(c.flatten())
        return out

    def explain(self, depth: int = 0) -> list[str]:
        """Human-readable rendering of this node and its children.

        Local debugging aid: shows detail and evidence even for
        `sensitive` nodes, which the event log redacts. One line per
        node, children indented."""
        pad = "  " * depth
        mark = _EXPLAIN_MARK.get(self.outcome, "    ")
        extra = self.detail or self.reason or ""
        if self.provisional:
            extra = (extra + ", " if extra else "") + "provisional"
        ev = self.evidence[0] if self.evidence else None
        src = (f" [{ev.system} via {ev.source}, {ev.consistency}"
               f" consistency]" if ev is not None and ev.system else "")
        line = f"{pad}{mark} {self.op}"
        if extra:
            line += f" - {extra}"
        line += src
        out = [line]
        for c in self.children:
            out.extend(c.explain(depth + 1))
        return out

    def evidence_summary(self, privacy_salt: str | None = None,
                         action_ts: datetime | None = None) -> list[dict]:
        """Metadata for each read for the record: source,
        consistency and hash of what was observed. NEVER the content: the
        record is append-only and redaction does not exist yet.

        Allows injecting an optional privacy_salt to avoid dictionary attacks.
        When `action_ts` is given (the last state-changing event), each
        entry also carries `read_delta_s`: how long after the action this
        particular read happened, so replica lag and delayed observers
        are measurable per check.
        """
        import secrets
        salt = privacy_salt or secrets.token_hex(16)
        out = []
        for ev in self.evidence:
            try:
                # Include salt in the hash for robust privacy (Item 8)
                h = hash_payload({"observed": ev.observed, "salt": salt})
            except Exception:  # noqa: BLE001 - error boundary: converted into result/log
                h = None
            read_delta = None
            if action_ts is not None and ev.observed_at is not None:
                try:
                    read_delta = (ev.observed_at - action_ts).total_seconds()
                except Exception:  # noqa: BLE001 - mixed tz: skip metric
                    read_delta = None
            out.append({"op": self.op, "system": ev.system,
                        "source": ev.source, "consistency": ev.consistency,
                        "observed_at": (ev.observed_at.isoformat()
                                        if ev.observed_at else None),
                        "read_delta_s": read_delta,
                        "observed_hash": h, "note": ev.note,
                        "privacy_salt_used": bool(salt)})
        for c in self.children:
            out.extend(c.evidence_summary(
                privacy_salt=salt, action_ts=action_ts))
        return out


NodeResult.model_rebuild()


class VerdictAction(str, Enum):
    """Closed enum of recovery actions a verdict can suggest."""

    REVERIFY = "reverify"
    RETRY = "retry"
    COMPENSATE = "compensate"
    HUMAN = "human"


# Bump when the enum or the reason->action mapping changes; stamped on
# every verdict so stored rows stay interpretable.
ACTION_SCHEMA_VERSION = 2

# Declared mapping from node failure reasons to the recovery action
# they imply. Reasons absent from this table are unmodeled: their raw
# string is preserved in `unmodeled_reason` and counted, never silently
# defaulted (a sustained nonzero count means the enum is too tight).
_REASON_ACTION = {
    # Read-side problems: a fresh verification may land on consistent,
    # reachable, independent evidence.
    "consistency": VerdictAction.REVERIFY,
    "unavailable": VerdictAction.REVERIFY,
    "not_independent": VerdictAction.REVERIFY,
    # The untouched-scope baseline is fixed at task creation; no
    # re-verification can produce it.
    "no_baseline": VerdictAction.HUMAN,
    # Required step evidence missing: the work itself must be redone.
    "step_missing": VerdictAction.RETRY,
    "no_result": VerdictAction.RETRY,
    # A binding or reference cannot resolve: operator input is wrong.
    "unresolved_reference": VerdictAction.HUMAN,
    # Governance violation: the verification itself is untrusted, only
    # an operator can decide whether the run stands.
    "unapproved_condition": VerdictAction.HUMAN,
}

_ACTION_PRIORITY = {
    VerdictAction.HUMAN: 0,
    VerdictAction.COMPENSATE: 1,
    VerdictAction.RETRY: 2,
    VerdictAction.REVERIFY: 3,
}


def derive_action(root: NodeResult | None
                  ) -> tuple[VerdictAction | None, list[str]]:
    """Maps failure reasons in the verdict tree to one suggested
    recovery action (the most restrictive among modeled reasons).

    Returns (action, unmodeled_reasons). `met` verdicts and verdicts
    whose failures carry no modeled reason yield action=None.
    """
    if root is None or root.outcome == "met":
        return None, []
    actions: list[VerdictAction] = []
    unmodeled: list[str] = []
    stack = [root]
    while stack:
        node = stack.pop()
        stack.extend(node.children)
        if node.outcome == "met" or not node.reason:
            continue
        action = _REASON_ACTION.get(node.reason)
        if action is None:
            if node.reason not in unmodeled:
                unmodeled.append(node.reason)
        else:
            actions.append(action)
    if not actions:
        return None, unmodeled
    return min(actions, key=lambda a: _ACTION_PRIORITY[a]), unmodeled


class EvalContext:
    def __init__(self, task_input: dict, pre_snapshot: dict[str, Observation]):
        self.task_input = task_input
        self.pre_snapshot = pre_snapshot        
        self.bindings: dict[str, Any] = {}      
        self.binding_status: dict[str, str] = {}
        self.claimed: set[str] = {"steps"}

    @property
    def scope(self) -> dict:
        return {"input": self.task_input, **self.bindings}


def combine_all(outcomes: list[Outcome]) -> Outcome:
    if "not_met" in outcomes: return "not_met"
    if "inconclusive" in outcomes: return "inconclusive"
    return "met"


def combine_any(outcomes: list[Outcome]) -> Outcome:
    if "met" in outcomes: return "met"
    if "inconclusive" in outcomes: return "inconclusive"
    return "not_met"


_MISSING = object()


def eval_condition(node: dict, ctx: EvalContext, router: SourceRouter,
                   _depth: int = 0) -> NodeResult:
    if _depth > _MAX_DEPTH:
        raise ConditionError("condition nesting too deep")
    op = node["op"]

    if op in ("all", "any"):
        children = [eval_condition(sub, ctx, router, _depth + 1)
                    for sub in node["args"]]
        outcomes = [c.outcome for c in children]
        combined = combine_all(outcomes) if op == "all" else combine_any(outcomes)
        return NodeResult(op=op, outcome=combined,
                          provisional=any(c.provisional for c in children),
                          followup=any(c.followup for c in children),
                          children=children)

    if op == "not":
        child = eval_condition(node["arg"], ctx, router, _depth + 1)
        inv: dict[Outcome, Outcome] = {"met": "not_met", "not_met": "met",
               "inconclusive": "inconclusive"}
        return NodeResult(op=op, outcome=inv[child.outcome],
                          provisional=child.provisional, followup=child.followup,
                          children=[child])

    if op == "within_window":
        child = eval_condition(node["arg"], ctx, router, _depth + 1)
        if child.outcome == "inconclusive" and child.reason == "consistency":
            return NodeResult(op=op, outcome="met", provisional=True,
                              followup=True,
                              detail="provisional compliance within the window",
                              children=[child])
        return NodeResult(op=op, outcome=child.outcome,
                          provisional=child.provisional, followup=child.followup,
                          children=[child])

    if op == "exists":     return _leaf_exists(node, ctx, router)
    if op == "count":      return _leaf_count(node, ctx, router)
    if op == "field_equals": return _leaf_field_equals(node, ctx)
    if op == "var_equals": return _leaf_var_equals(node, ctx)
    if op == "snapshot_changed": return _leaf_snapshot_changed(node, ctx, router)
    if op == "step_ok": return _leaf_step_ok(node, ctx)
    raise ConditionError(f"unknown operation: {op}")


def _fetch(node, ctx, router, many=False):
    system = node["system"]
    try:
        query = substitute_refs(node["query"], ctx)
    except ConditionError as e:
        return None, Evidence(system=system, query={}, observed=None,
                              note=str(e))
        
    q = {**query, "many": True} if many else dict(query)
    # Identical sub-conditions re-evaluate the same external query: memoize
    # per EvalContext (one verification) so a duplicated node does not hit
    # the source twice.
    try:
        from .crypto import canonical_json as _cj
        memo = getattr(ctx, "_fetch_memo", None)
        if memo is None:
            memo = ctx._fetch_memo = {}
        mkey = _cj({"system": system, "q": q})
    except Exception:  # noqa: BLE001 - unserializable query: skip memo
        memo, mkey = None, None
    if memo is not None and mkey in memo:
        return memo[mkey]
    try:
        obs = router.observe(system, q)
    except Exception as e:      # noqa: BLE001 - error boundary: converted into result/log
        out = (None, Evidence(system=system, query=query,
                              note=f"source unavailable: {e}"))
        if memo is not None:
            memo[mkey] = out
        return out
    ev = Evidence(system=system, query=query, observed=obs.data,
                  observed_at=obs.observed_at, consistency=obs.consistency,
                  source=obs.source)
    out = (obs, ev)
    if memo is not None:
        memo[mkey] = out
    return out


def _leaf_exists(node, ctx, router):
    obs, ev = _fetch(node, ctx, router)
    if obs is None:
        if "as" in node: ctx.binding_status[node["as"]] = "inconclusive"
        sin_ref = (ev.note or "").startswith("unresolved reference")
        return NodeResult(op="exists", outcome="inconclusive",
                          reason="unresolved_reference" if sin_ref else "unavailable",
                          detail=(ev.note if sin_ref
                                  else "the source could not be queried"),
                          evidence=[ev], sensitive=True)
    if obs.consistency != "strong":
        if "as" in node: ctx.binding_status[node["as"]] = "inconclusive"
        return NodeResult(op="exists", outcome="inconclusive",
                          reason="consistency",
                          detail=f"read with consistency '{obs.consistency}'",
                          evidence=[ev])
    data = obs.data
    if isinstance(data, list):
        vals = [x for x in data if x is not None]
        found = bool(vals)
        bound = vals[0] if vals else None
    else:
        found = data is not None
        bound = data
    if "as" in node:
        if found:
            ctx.bindings[node["as"]] = bound
            ctx.binding_status[node["as"]] = "met"
        elif isinstance(data, list) and data and bound is None:
            # Adapter returned rows but every value was None: unknown, not absent.
            ctx.binding_status[node["as"]] = "inconclusive"
        else:
            ctx.binding_status[node["as"]] = "not_met"
    return NodeResult(op="exists", outcome="met" if found else "not_met",
                      evidence=[ev])


def _leaf_count(node, ctx, router):
    obs, ev = _fetch(node, ctx, router, many=True)
    if obs is None:
        sin_ref = (ev.note or "").startswith("unresolved reference")
        return NodeResult(op="count", outcome="inconclusive",
                          reason="unresolved_reference" if sin_ref else "unavailable",
                          detail=ev.note, evidence=[ev], sensitive=True)
    if obs.consistency != "strong":
        return NodeResult(op="count", outcome="inconclusive",
                          reason="consistency", evidence=[ev])
    n = len(obs.data) if isinstance(obs.data, list) else (0 if obs.data is None else 1)
    expected = node["equals"]
    return NodeResult(op="count", outcome="met" if n == expected else "not_met",
                      detail=f"count={n}, expected={expected}", evidence=[ev])


def _binding_value(ctx, name, path, default=_MISSING):
    if name not in ctx.bindings:
        return default
    cur = ctx.bindings[name]
    for part in path.split("."):
        if isinstance(cur, dict) and part in cur:
            cur = cur[part]
        else:
            return default
    return cur


def _leaf_field_equals(node, ctx):
    name, path = node["from"], node["path"]
    if name in ctx.claimed:
        return _not_independent("field_equals", name)
    actual = _binding_value(ctx, name, path)
    if actual is _MISSING:
        if ctx.binding_status.get(name) == "inconclusive":
            return NodeResult(op="field_equals", outcome="inconclusive",
                              reason="consistency",
                              detail=f"'{name}' could not be observed conclusively")
        return NodeResult(op="field_equals", outcome="not_met",
                          detail=f"missing field: {name}.{path}")
    expected = node["equals"]
    if isinstance(expected, dict) and set(expected) == {"$ref"}:
        try:
            expected = lookup_path(ctx.scope, expected["$ref"])
        except ConditionError as e:
            return NodeResult(op="field_equals", outcome="inconclusive",
                              reason="unresolved_reference", detail=str(e),
                              sensitive=True)
    return NodeResult(op="field_equals",
                      outcome="met" if actual == expected else "not_met",
                      detail=f"{name}.{path}={actual!r} vs {expected!r}",
                      sensitive=True)


def _not_independent(op: str, name: str) -> NodeResult:
    """A value reported by a tool proves nothing about itself
It can never yield 'met' or 'not_met'."""
    return NodeResult(
        op=op, outcome="inconclusive", reason="not_independent",
        detail=f"'{name}' comes from what a tool or the agent reported, "
               "not from an independent observation")


def _leaf_var_equals(node, ctx):
    """Relation between two linked records (invoice ↔ customer)."""
    for lado in ("a", "b"):
        if node[lado]["from"] in ctx.claimed:
            return _not_independent("var_equals", node[lado]["from"])
    a = _binding_value(ctx, node["a"]["from"], node["a"]["path"])
    b = _binding_value(ctx, node["b"]["from"], node["b"]["path"])
    if a is _MISSING or b is _MISSING:
        st = [ctx.binding_status.get(node["a"]["from"]),
              ctx.binding_status.get(node["b"]["from"])]
        if "inconclusive" in st:
            return NodeResult(op="var_equals", outcome="inconclusive",
                              reason="consistency",
                              detail="record not observable conclusively")
        return NodeResult(op="var_equals", outcome="not_met", detail="record missing")
    return NodeResult(op="var_equals", outcome="met" if a == b else "not_met",
                      detail=f"{a!r} vs {b!r}", sensitive=True)


def _leaf_step_ok(node, ctx):
    """Propagates an upstream step's reported failure as a first-class
    gate for multi-step plans. 'met' means only "the step did not
    report failure"; it is NOT proof the work happened, pair it with
    independent conditions for that. A reported failure always yields
    'not_met', so a broken upstream step fails verification instead of
    letting downstream conditions pass on garbage input."""
    steps = ctx.bindings.get("steps")
    step = node["step"]
    if not isinstance(steps, dict) or step not in steps:
        return NodeResult(op="step_ok", outcome="inconclusive",
                          reason="step_missing",
                          detail=f"step '{step}' has no recorded result")
    entry = steps[step]
    ok = entry.get("ok") if isinstance(entry, dict) else None
    if ok is None:
        return NodeResult(op="step_ok", outcome="inconclusive",
                          reason="no_result",
                          detail=f"step '{step}' has no ok flag")
    return NodeResult(
        op="step_ok",
        outcome="met" if ok else "not_met",
        detail=(f"step '{step}' did not report a failure" if ok
                else f"step '{step}' reported failure"))


def _leaf_snapshot_changed(node, ctx, router):
    """Comparison against the initial snapshot."""
    system = node["system"]
    try:
        query = substitute_refs(node["query"], ctx)
    except ConditionError as e:
        return NodeResult(op="snapshot_changed", outcome="inconclusive",
                          reason="unresolved_reference", detail=str(e))
    pre = ctx.pre_snapshot.get(snapshot_key(system, query))
    if pre is None:
        return NodeResult(op="snapshot_changed", outcome="inconclusive",
                          detail="no previous snapshot for this query")
    try:
        obs = router.observe(system, dict(query))
    except Exception as e:  # noqa: BLE001 - error boundary: converted into result/log
        return NodeResult(op="snapshot_changed", outcome="inconclusive",
                          reason="unavailable", detail=str(e), sensitive=True)
    if obs.consistency != "strong":
        return NodeResult(op="snapshot_changed", outcome="inconclusive",
                          reason="consistency",
                          detail=f"consistency '{obs.consistency}'")
    ignore = set(node.get("ignore", []))
    changed = not _same(pre.data, obs.data, ignore)
    return NodeResult(op="snapshot_changed",
                      outcome="met" if changed else "not_met",
                      detail=f"change relative to initial snapshot: {changed}",
                      evidence=[Evidence(system=system, query=query,
                                         observed=obs.data,
                                         observed_at=obs.observed_at,
                                         consistency=obs.consistency,
                                         source=obs.source)])


def _same(a, b, ignore=frozenset()):
    if isinstance(a, dict) and isinstance(b, dict):
        ka = {k for k in a if k not in ignore}
        kb = {k for k in b if k not in ignore}
        return ka == kb and all(_same(a[k], b[k], ignore) for k in ka)
    return a == b


# === Condition mutation testing ===
#
# Answers "how much of this verdict depends on each clause": remove one
# clause at a time and re-evaluate. On a corpus of known-bad runs, a
# mutation that flips not_met -> met marks a load-bearing clause; a
# condition whose mutations never flip is robust to clause quality.


def condition_mutations(node: dict) -> list[dict]:
    """Single-clause removals of a condition tree.

    Every direct argument of an `all`/`any` node (with siblings present)
    is a clause: removing it yields one mutated condition. Mutations
    inside composite children (`all`/`any`/`not`/`within_window`) are
    propagated upward. A leaf that is the sole content of a wrapper
    produces no mutation, there is no clause list to remove it from.
    """
    def variants(n):
        if not isinstance(n, dict):
            return []
        op = n.get("op")
        res = []
        if op in ("all", "any") and isinstance(n.get("args"), list):
            args = n["args"]
            if len(args) > 1:
                for i in range(len(args)):
                    res.append({**n, "args": args[:i] + args[i + 1:]})
            for i, sub in enumerate(args):
                if isinstance(sub, dict) and sub.get("op") not in (
                        "exists", "count", "field_equals", "var_equals",
                        "snapshot_changed", "step_ok"):
                    for m in variants(sub):
                        res.append({**n, "args": [
                            m if j == i else a
                            for j, a in enumerate(args)]})
        elif op in ("not", "within_window") and isinstance(n.get("arg"), dict):
            for m in variants(n["arg"]):
                res.append({**n, "arg": m})
        return res
    return variants(node)


def mutation_report(node: dict, evaluate) -> dict:
    """Evaluates the condition and each single-clause removal.

    `evaluate` is a callable `condition -> outcome` (e.g. a closure
    over `eval_condition` with a recorded router). Returns the baseline
    outcome, per-mutation outcomes and the flip rate: the fraction of
    removals that changed the verdict. Run it against known-bad
    corpora to measure how much of a "clean" score depends on clause
    quality rather than the mechanism.
    """
    baseline = evaluate(node)
    results = []
    flips = 0
    for m in condition_mutations(node):
        try:
            outcome = evaluate(m)
        except Exception as e:  # noqa: BLE001 - error boundary: reported
            outcome = f"error: {e}"
        flipped = outcome != baseline
        flips += int(flipped)
        results.append({"condition": m, "outcome": outcome,
                        "flipped": flipped})
    return {"baseline": baseline, "mutations": len(results), "flips": flips,
            "flip_rate": (flips / len(results)) if results else None,
            "results": results}


class _RecordedRouter(SourceRouter):
    """SourceRouter backed by recorded observations, for
    evaluating or mutation-testing conditions without live systems.
    Keys are `snapshot_key(system, query)`; missing keys raise
    SourceUnavailable so they surface as 'unavailable' like a real
    source outage."""

    def __init__(self, observations: dict[str, Any]):
        super().__init__([])
        self._obs = observations

    def observe(self, system: str, query: dict) -> Observation:
        key = snapshot_key(system, query)
        if key not in self._obs:
            raise SourceUnavailable(
                f"no recorded observation: {system} "
                f"{canonical_json(query)}")
        return Observation(data=self._obs[key], observed_at=now(),
                           source="recorded", consistency="strong")


def recorded_router(observations: dict[str, Any]) -> _RecordedRouter:
    """`observations` maps `snapshot_key(system, query)` -> observed data."""
    return _RecordedRouter(observations)


# === Condition mutation lint (CI report) ===
#
# `mutation_lint` turns `mutation_report` into a per-clause report over a
# corpus of recorded runs. Corpus entries are dicts:
#   {"observations": {snapshot_key(system, query): data},
#    "input": {...}, "steps": {...}, "fault_class": "name" | None}
# A run with `fault_class` set is known-bad: the condition should return
# not_met; a met verdict is a silent pass (coverage hole). Runs without
# `fault_class` are controls where met is expected.
#
# Two bars, per the roadmap: SHOW_MIN_RUNS gates whether numbers are
# shown at all (below it the report is `insufficient_evidence` with the
# corpus size, never hidden); WARN_BARS per operation class gates the
# coverage-hole warning (a silent pass on effectful_irreversible needs
# less evidence than on read).

SHOW_MIN_RUNS = 10

WARN_BARS = {
    "effectful_irreversible": 1,
    "reversible_write": 2,
    "idempotent_write": 3,
    "read": 5,
}

def _clause_variants(node: dict, path: str = "root"):
    """Yields (label, clause, mutated_condition) for each removable clause.

    Mirrors `condition_mutations` but keeps clause identity for reporting.
    """
    op = node.get("op")
    if op in ("all", "any") and isinstance(node.get("args"), list):
        args = node["args"]
        if len(args) > 1:
            for i, sub in enumerate(args):
                yield (f"{path}.{op}[{i}]", sub,
                       {**node, "args": args[:i] + args[i + 1:]})
        for i, sub in enumerate(args):
            if isinstance(sub, dict) and sub.get("op") not in _LEAF_OPS:
                for label, clause, mut in _clause_variants(
                        sub, f"{path}.{op}[{i}]"):
                    yield label, clause, {**node, "args": [
                        mut if j == i else a for j, a in enumerate(args)]}
    elif op in ("not", "within_window") and isinstance(node.get("arg"), dict):
        for label, clause, mut in _clause_variants(
                node["arg"], f"{path}.{op}"):
            yield label, clause, {**node, "arg": mut}


def _lint_eval(condition: dict, run: dict) -> str:
    ctx = EvalContext(run.get("input") or {}, {})
    if run.get("steps"):
        ctx.bindings["steps"] = run["steps"]
    return eval_condition(
        condition, ctx,
        recorded_router(run.get("observations") or {})).outcome


def mutation_lint(condition: dict, corpus: list[dict],
                  operation_class: Any = "read",
                  show_min: int = SHOW_MIN_RUNS) -> dict:
    """Per-clause mutation report over a corpus of recorded runs.

    Returns a JSON-serializable dict for CI. `status` is
    `insufficient_evidence` below `show_min` runs, `coverage_holes` when
    a fault class produces enough silent passes to warn, else `ok`.
    Clause verdicts: `load-bearing` (removing it flips at least one
    known-bad run to met), `redundant` (removal never changes any
    outcome on this corpus), `partial` (flips but never hides a failure).
    """
    validate_condition(condition)
    oc = str(getattr(operation_class, "value", operation_class)).lower()
    warn_bar = WARN_BARS.get(oc, WARN_BARS["idempotent_write"])

    fault_counts: dict[str, int] = {}
    for run in corpus:
        fc = run.get("fault_class")
        if fc:
            fault_counts[fc] = fault_counts.get(fc, 0) + 1

    report: dict[str, Any] = {
        "operation_class": oc,
        "status": "insufficient_evidence",
        "corpus": {
            "runs": len(corpus),
            "known_bad": sum(fault_counts.values()),
            "show_min": show_min,
            "fault_classes": fault_counts,
        },
        "clauses": [],
        "coverage_holes": [],
        "warnings": [],
    }
    if len(corpus) < show_min:
        return report

    baselines = [_lint_eval(condition, run) for run in corpus]
    bad_idx = [i for i, run in enumerate(corpus) if run.get("fault_class")]

    for label, clause, mut in _clause_variants(condition):
        outcomes = [_lint_eval(mut, run) for run in corpus]
        catches = sum(
            1 for i in bad_idx
            if baselines[i] == "not_met" and outcomes[i] == "met")
        flips = sum(1 for i in range(len(corpus))
                    if outcomes[i] != baselines[i])
        if catches:
            verdict = "load-bearing"
        elif flips == 0:
            verdict = "redundant"
        else:
            verdict = "partial"
        report["clauses"].append({
            "label": label,
            "clause": clause.get("op"),
            "clause_summary": canonical_json(clause)[:200],
            "catches": catches,
            "flips": flips,
            "verdict": verdict,
        })

    for fc, total in sorted(fault_counts.items()):
        idxs = [i for i, run in enumerate(corpus)
                if run.get("fault_class") == fc]
        silent = sum(1 for i in idxs if baselines[i] == "met")
        if silent >= warn_bar:
            hole = {"fault_class": fc, "runs": total,
                    "silent_passes": silent, "warn_bar": warn_bar}
            report["coverage_holes"].append(hole)
            report["warnings"].append(
                f"coverage hole: fault class '{fc}' produced {silent} "
                f"silent pass(es) over {total} known-bad run(s) "
                f"(warn bar {warn_bar} for {oc})")

    report["status"] = "coverage_holes" if report["coverage_holes"] else "ok"
    return report