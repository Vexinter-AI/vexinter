from __future__ import annotations
from datetime import datetime
from typing import Any, Literal
from pydantic import BaseModel, Field

from .crypto import canonical_json, hash_payload
from .tools import Observation, SourceRouter

Outcome = Literal["cumple", "no_cumple", "no_concluyente"]


class ConditionError(Exception):
    """Condición mal formada o operación no permitida (§4.2)."""

RESERVED_BINDINGS = {"input", "steps"}

def _require(node, *keys):
    for k in keys:
        if k not in node:
            raise ConditionError(f"'{node['op']}' requiere el campo '{k}'")


def _allow(node, permitted):
    extra = set(node) - set(permitted)
    if extra:
        raise ConditionError(f"campos no permitidos en '{node['op']}': {sorted(extra)}")


def validate_condition(node) -> None:
    if not isinstance(node, dict) or "op" not in node:
        raise ConditionError("cada nodo debe ser un objeto con 'op'")
    op = node["op"]
    if op in ("all", "any"):
        _require(node, "args")
        if not isinstance(node["args"], list) or not node["args"]:
            raise ConditionError(f"'{op}' requiere una lista 'args' no vacía")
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
                "'as' debe ser un texto y no puede ser un nombre reservado "
                f"({sorted(RESERVED_BINDINGS)})")
    elif op == "count":
        _require(node, "system", "query", "equals")
        _allow(node, {"op", "system", "query", "equals"})
    elif op == "field_equals":
        _require(node, "from", "path", "equals")
        _allow(node, {"op", "from", "path", "equals"})
    elif op == "var_equals":
        _require(node, "a", "b"); _allow(node, {"op", "a", "b"})
    elif op == "within_window":
        _require(node, "seconds", "arg"); _allow(node, {"op", "seconds", "arg"})
        if not isinstance(node["seconds"], (int, float)) or node["seconds"] <= 0:
            raise ConditionError("'seconds' debe ser un número positivo")
        validate_condition(node["arg"])
    elif op == "snapshot_changed":
        _require(node, "system", "query")
        _allow(node, {"op", "system", "query", "ignore"})
    else:
        raise ConditionError(f"operación no permitida: {op!r}")


def lookup_path(scope: dict, path: str):
    cur = scope
    for part in path.split("."):
        if not isinstance(cur, dict) or part not in cur:
            raise ConditionError(f"referencia no resuelta: '{path}'")
        cur = cur[part]
    return cur


def substitute_refs(obj, ctx: "EvalContext"):
    """Resuelve {"$ref": "cliente.id"} contra el ámbito (input + bindings)."""
    if isinstance(obj, dict):
        if set(obj) == {"$ref"}:
            return lookup_path(ctx.scope, obj["$ref"])
        return {k: substitute_refs(v, ctx) for k, v in obj.items()}
    if isinstance(obj, list):
        return [substitute_refs(v, ctx) for v in obj]
    return obj


def snapshot_key(system: str, query: dict) -> str:
    return f"{system}|{canonical_json(query)}"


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
    children: list["NodeResult"] = Field(default_factory=list)

    def flatten(self) -> list[dict]:
        out = [{"op": self.op, "outcome": self.outcome,
                "detail": None if self.sensitive else self.detail,
                "provisional": self.provisional}]
        for c in self.children:
            out.extend(c.flatten())
        return out

    def evidence_summary(self) -> list[dict]:
        """Metadatos de cada lectura para el registro (§4.1): fuente,
        consistencia y hash de lo observado. NUNCA el contenido: el
        registro es append-only y la redacción (§16) aún no existe."""
        out = []
        for ev in self.evidence:
            try:
                h = hash_payload({"observed": ev.observed})
            except Exception:
                h = None
            out.append({"op": self.op, "system": ev.system,
                        "source": ev.source, "consistency": ev.consistency,
                        "observed_at": (ev.observed_at.isoformat()
                                        if ev.observed_at else None),
                        "observed_hash": h, "note": ev.note})
        for c in self.children:
            out.extend(c.evidence_summary())
        return out


NodeResult.model_rebuild()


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
    if "no_cumple" in outcomes: return "no_cumple"
    if "no_concluyente" in outcomes: return "no_concluyente"
    return "cumple"


def combine_any(outcomes: list[Outcome]) -> Outcome:
    if "cumple" in outcomes: return "cumple"
    if "no_concluyente" in outcomes: return "no_concluyente"
    return "no_cumple"


_MISSING = object()


def eval_condition(node: dict, ctx: EvalContext, router: SourceRouter) -> NodeResult:
    op = node["op"]

    if op in ("all", "any"):
        children = [eval_condition(sub, ctx, router) for sub in node["args"]]
        outcomes = [c.outcome for c in children]
        combined = combine_all(outcomes) if op == "all" else combine_any(outcomes)
        return NodeResult(op=op, outcome=combined,
                          provisional=any(c.provisional for c in children),
                          followup=any(c.followup for c in children),
                          children=children)

    if op == "not":
        child = eval_condition(node["arg"], ctx, router)
        inv = {"cumple": "no_cumple", "no_cumple": "cumple",
               "no_concluyente": "no_concluyente"}
        return NodeResult(op=op, outcome=inv[child.outcome],
                          provisional=child.provisional, followup=child.followup,
                          children=[child])

    if op == "within_window":
        child = eval_condition(node["arg"], ctx, router)
        if child.outcome == "no_concluyente" and child.reason == "consistency":
            return NodeResult(op=op, outcome="cumple", provisional=True,
                              followup=True,
                              detail="cumplimiento provisional dentro de la ventana",
                              children=[child])
        return NodeResult(op=op, outcome=child.outcome,
                          provisional=child.provisional, followup=child.followup,
                          children=[child])

    if op == "exists":     return _leaf_exists(node, ctx, router)
    if op == "count":      return _leaf_count(node, ctx, router)
    if op == "field_equals": return _leaf_field_equals(node, ctx)
    if op == "var_equals": return _leaf_var_equals(node, ctx)
    if op == "snapshot_changed": return _leaf_snapshot_changed(node, ctx, router)
    raise ConditionError(f"operación desconocida: {op}")


def _fetch(node, ctx, router, many=False):
    system = node["system"]
    try:
        query = substitute_refs(node["query"], ctx)
    except ConditionError as e:
        return None, Evidence(system=system, query={}, observed=None,
                              note=str(e))
        
    q = {**query, "many": True} if many else dict(query)
    try:
        obs = router.observe(system, q)
    except Exception as e:    
        return None, Evidence(system=system, query=query,
                            note=f"fuente no disponible: {e}")
    ev = Evidence(system=system, query=query, observed=obs.data,
                  observed_at=obs.observed_at, consistency=obs.consistency,
                  source=obs.source)
    return obs, ev


def _leaf_exists(node, ctx, router):
    obs, ev = _fetch(node, ctx, router)
    if obs is None:
        if "as" in node: ctx.binding_status[node["as"]] = "no_concluyente"
        sin_ref = (ev.note or "").startswith("referencia no resuelta")
        return NodeResult(op="exists", outcome="no_concluyente",
                          reason="unresolved_reference" if sin_ref else "unavailable",
                          detail=(ev.note if sin_ref
                                  else "la fuente no pudo consultarse"),
                          evidence=[ev])
    if obs.consistency != "strong":
        if "as" in node: ctx.binding_status[node["as"]] = "no_concluyente"
        return NodeResult(op="exists", outcome="no_concluyente",
                          reason="consistency",
                          detail=f"lectura con consistencia '{obs.consistency}'",
                          evidence=[ev])
    data = obs.data
    found = bool(data) if isinstance(data, list) else data is not None
    if "as" in node:
        if found:
            ctx.bindings[node["as"]] = data[0] if isinstance(data, list) else data
            ctx.binding_status[node["as"]] = "cumple"
        else:
            ctx.binding_status[node["as"]] = "no_cumple"
    return NodeResult(op="exists", outcome="cumple" if found else "no_cumple",
                      evidence=[ev])


def _leaf_count(node, ctx, router):
    obs, ev = _fetch(node, ctx, router, many=True)
    if obs is None:
        sin_ref = (ev.note or "").startswith("referencia no resuelta")
        return NodeResult(op="count", outcome="no_concluyente",
                          reason="unresolved_reference" if sin_ref else "unavailable",
                          detail=ev.note, evidence=[ev])
    if obs.consistency != "strong":
        return NodeResult(op="count", outcome="no_concluyente",
                          reason="consistency", evidence=[ev])
    n = len(obs.data) if isinstance(obs.data, list) else (0 if obs.data is None else 1)
    expected = node["equals"]
    return NodeResult(op="count", outcome="cumple" if n == expected else "no_cumple",
                      detail=f"contador={n}, esperado={expected}", evidence=[ev])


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
        if ctx.binding_status.get(name) == "no_concluyente":
            return NodeResult(op="field_equals", outcome="no_concluyente",
                              reason="consistency",
                              detail=f"'{name}' no pudo observarse de forma concluyente")
        return NodeResult(op="field_equals", outcome="no_cumple",
                          detail=f"campo ausente: {name}.{path}")
    expected = node["equals"]
    if isinstance(expected, dict) and set(expected) == {"$ref"}:
        try:
            expected = lookup_path(ctx.scope, expected["$ref"])
        except ConditionError as e:
            return NodeResult(op="field_equals", outcome="no_concluyente",
                              reason="unresolved_reference", detail=str(e))
    return NodeResult(op="field_equals",
                      outcome="cumple" if actual == expected else "no_cumple",
                      detail=f"{name}.{path}={actual!r} vs {expected!r}",
                      sensitive=True)


def _not_independent(op: str, name: str) -> NodeResult:
    """Un valor que informó una herramienta no prueba nada sobre sí mismo
    (§4.1): nunca puede dar 'cumple' ni 'no_cumple'."""
    return NodeResult(
        op=op, outcome="no_concluyente", reason="not_independent",
        detail=f"'{name}' proviene de lo que informó una herramienta o el "
               "agente, no de una observación independiente")


def _leaf_var_equals(node, ctx):
    """Relación entre dos registros vinculados (§7.1: factura ↔ cliente)."""
    for lado in ("a", "b"):
        if node[lado]["from"] in ctx.claimed:
            return _not_independent("var_equals", node[lado]["from"])
    a = _binding_value(ctx, node["a"]["from"], node["a"]["path"])
    b = _binding_value(ctx, node["b"]["from"], node["b"]["path"])
    if a is _MISSING or b is _MISSING:
        st = [ctx.binding_status.get(node["a"]["from"]),
              ctx.binding_status.get(node["b"]["from"])]
        if "no_concluyente" in st:
            return NodeResult(op="var_equals", outcome="no_concluyente",
                              reason="consistency",
                              detail="registro no observable de forma concluyente")
        return NodeResult(op="var_equals", outcome="no_cumple", detail="registro ausente")
    return NodeResult(op="var_equals", outcome="cumple" if a == b else "no_cumple",
                      detail=f"{a!r} vs {b!r}", sensitive=True)


def _leaf_snapshot_changed(node, ctx, router):
    """Comparación con la fotografía inicial (§4.5)."""
    system = node["system"]
    try:
        query = substitute_refs(node["query"], ctx)
    except ConditionError as e:
        return NodeResult(op="snapshot_changed", outcome="no_concluyente",
                          reason="unresolved_reference", detail=str(e))
    pre = ctx.pre_snapshot.get(snapshot_key(system, query))
    if pre is None:
        return NodeResult(op="snapshot_changed", outcome="no_concluyente",
                          detail="no hay fotografía previa para esta consulta")
    try:
        obs = router.observe(system, dict(query))
    except Exception as e:
        return NodeResult(op="snapshot_changed", outcome="no_concluyente",
                          reason="unavailable", detail=str(e))
    if obs.consistency != "strong":
        return NodeResult(op="snapshot_changed", outcome="no_concluyente",
                          reason="consistency",
                          detail=f"consistencia '{obs.consistency}'")
    ignore = set(node.get("ignore", []))
    changed = not _same(pre.data, obs.data, ignore)
    return NodeResult(op="snapshot_changed",
                      outcome="cumple" if changed else "no_cumple",
                      detail=f"cambio respecto de la fotografía inicial: {changed}",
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