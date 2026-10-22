from __future__ import annotations
from pydantic import BaseModel

from .conditions import (EvalContext, NodeResult, Outcome, eval_condition,
                         validate_condition)
from .events import EventDraft, EventType, now
from .taskrun import TaskRun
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


class Verifier:
    """Capa B (§4): contrasta afirmaciones del agente con sistemas reales.

    No acepta como prueba la respuesta de la herramienta: consulta
    las fuentes a través de `observe` (§4.1).
    """

    def __init__(self, store, router: SourceRouter):
        self._store = store
        self._router = router

    def verify(self, run, condition: dict | None = None,
               record: bool = True,
               extra_bindings: dict | None = None,
               bindings: dict | None = None) -> VerdictResult:
        """§4: evalúa la condición contra los sistemas reales.

        `extra_bindings` (alias legado: `bindings`) permite inyectar un
        ámbito adicional — p. ej. {"steps": done} para los invariants
        post-recuperación de la capa E.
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
        return self.from_node(
            run, root,
            scope="post_recovery" if condition is not None else "task",
            record=record)

    def from_node(self, run, root: NodeResult, scope: str = "task",
                  record: bool = True) -> VerdictResult:
        """Convierte un resultado de evaluación ya hecho en veredicto y,
        si `record`, lo registra como evidencia (§4.3: la incertidumbre
        se conserva en el registro, no solo en memoria)."""
        v = VerdictResult(
            status=root.outcome, task_id=run.task_id, execution_id=run.execution_id,
            checked_at=now(), provisional=root.provisional,
            followup_required=root.followup, detail=root.detail, tree=root)
        if record:
            ev = self._store.append(EventDraft(
                type=EventType.VERIFIER_VERDICT, task_id=run.task_id,
                execution_id=run.execution_id,
                payload={"status": v.status, "provisional": v.provisional,
                         "followup_required": v.followup_required,
                         "scope": scope,
                         "checks": root.flatten(),
                         "evidence": root.evidence_summary()}),
                stream=run.stream)
            v.event_id = ev.id
        return v