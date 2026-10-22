"""Servidor de Vexinter (§12.2/§12.3) y reconstrucción tras reinicio (§15).

Principio: el registro persistente es la única fuente de verdad. Al
arrancar, identidades, tareas, casos pendientes y revisiones se
reconstruyen desde los acontecimientos; nada más se duplica en tablas.
"""
from __future__ import annotations

from datetime import datetime

from ..identity import IdentityService
from .conditions import canonical_json
from .events import EventType, now
from .runtime import LocalRuntime
from .store import EventQuery
from .taskrun import TaskRun
from .tools import Observation


class ServerRuntime(LocalRuntime):
    """Composición de servicio: registro persistente + estado reconstruido."""

    MAX_FOLLOWUP_ATTEMPTS = 3

    def __init__(self, adapters, store, *, followup_delay_s: float = 30.0,
                 authenticated: bool = True,
                 credential_ttl_s: float = 3600.0,
                 rotation_grace_s: float = 900.0):
        identity = IdentityService.rebuild(store, credential_ttl_s,
                                           rotation_grace_s)
        super().__init__(adapters, store=store, identity_service=identity,
                         authenticated=authenticated,
                         followup_delay_s=followup_delay_s)
        self.last_verdicts: dict[str, object] = {}
        self.messaging.restore_from_log()
        self.memory.restore_from_log()
        runs = self._restore_runs()
        self.human_queue.restore(runs)
        self._restore_followups(runs)

    def _restore_runs(self) -> dict[str, TaskRun]:
        """El dueño de cada tarea sale del propio acontecimiento TASK_CREATED
        (agent_id). Las tareas creadas antes de que se registrara quedan sin
        dueño: solo el plano de administración puede alcanzarlas."""
        runs: dict[str, TaskRun] = {}
        for e in self.store.query(EventQuery(
                types={EventType.TASK_CREATED}, limit=1_000_000)):
            p = e.payload or {}
            if p.get("_redactado"):
                continue          
            run = TaskRun(task_id=e.task_id, execution_id=e.execution_id,
                          agent_id=e.agent_id or "",
                          objective=p.get("objective", ""),
                          condition=p.get("condition") or {},
                          input=p.get("input") or {},
                          instance_id=p.get("instance_id"),
                          credential_id=p.get("credential_id"))
            runs[run.task_id] = run
            self.runs[run.task_id] = run
        for e in self.store.query(EventQuery(
                types={EventType.STATE_OBSERVED}, limit=1_000_000)):
            p = e.payload or {}
            if p.get("tag") != "pre" or e.task_id not in runs:
                continue
            key = f"{p.get('system')}|{canonical_json(p.get('query') or {})}"
            runs[e.task_id].pre_snapshot[key] = Observation(
                data=p.get("observed"), observed_at=e.ts,
                source=str(p.get("system")),
                consistency=p.get("consistency", "strong"))
        for e in self.store.query(EventQuery(
                types={EventType.TASK_ASSIGNED}, limit=1_000_000)):
            p = e.payload or {}
            run = runs.get(e.task_id or "")
            if (run is not None and p.get("collaborator")
                    and e.agent_id == run.agent_id
                    and p["collaborator"] not in run.collaborators):
                run.collaborators.append(p["collaborator"])
        por_exec = {r.execution_id: r for r in runs.values()}
        for e in self.store.query(EventQuery(
                types={EventType.EXECUTION_COMPLETED}, limit=1_000_000)):
            r = por_exec.get(e.execution_id or "")
            if r is not None:
                r.completed = True
        return runs

    def _restore_followups(self, runs: dict[str, TaskRun]) -> None:
        """Una revisión pendiente por ejecución: la última agendada, salvo que
        ya haya terminado en 'cumple' o agotado sus intentos desde entonces."""
        by_exec = {r.execution_id: r for r in runs.values()}
        agendadas: dict[str, object] = {}
        for e in self.store.query(EventQuery(
                types={EventType.FOLLOWUP_SCHEDULED}, limit=1_000_000)):
            if e.execution_id:
                agendadas[e.execution_id] = e           
        ejecutadas: dict[str, list] = {}
        for e in self.store.query(EventQuery(
                types={EventType.FOLLOWUP_EXECUTED}, limit=1_000_000)):
            if e.execution_id:
                ejecutadas.setdefault(e.execution_id, []).append(e)
        for eid, ev in agendadas.items():
            run = by_exec.get(eid)
            if run is None:
                continue
            hechas = [x for x in ejecutadas.get(eid, []) if x.ts >= ev.ts]
            n = len(hechas)
            if n >= self.MAX_FOLLOWUP_ATTEMPTS:
                continue
            if hechas and (hechas[-1].payload or {}).get("status") == "cumple":
                continue
            p = ev.payload or {}
            due = (now() if n else datetime.fromisoformat(
                p.get("due_at", now().isoformat())))
            self.scheduler.restore(run, p.get("reason", ""), due, n)