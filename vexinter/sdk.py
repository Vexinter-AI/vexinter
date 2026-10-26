from __future__ import annotations

from typing import Self

from .core.conditions import (
    EvalContext,
    snapshot_key,
    substitute_refs,
    validate_condition,
)
from .core.coordinator import Plan
from .core.events import EventDraft, EventType, new_id
from .core.graph import execution_graph
from .core.runtime import LocalRuntime
from .core.statemachine import ExecutionState, state_from_verdict
from .core.store import EventQuery
from .core.taskrun import TaskRun
from .core.tools import CallContext
from .identity.service import Principal


class _SystemTools:
    def __init__(self, run: TaskRun, system: str):
        self._run, self._system = run, system

    def __getattr__(self, tool: str):
        def _call(*args, **kwargs):
            if len(args) == 1 and isinstance(args[0], dict):
                a = args[0]
            elif not args:
                a = dict(kwargs)
            else:
                raise TypeError("pasa un dict o argumentos con nombre")
            return self._run._intermediary.call(
                self._run.call_context(), f"{self._system}.{tool}", a)
        return _call


class ToolNamespace:
    def __init__(self, run: TaskRun, intermediary):
        run._intermediary = intermediary
        self._run = run

    def __getattr__(self, system: str):
        return _SystemTools(self._run, system)


class Task:
    """Contexto de tarea supervisada (§11.1)."""

    def __init__(self, rt: LocalRuntime, *, agent, objective, condition,
                 input=None, snapshot=None, principal=None):
        self._rt = rt
        self.principal = principal
        self.agent = principal.agent_id if principal else agent
        self.objective = objective
        self.condition, self.input = condition, (input or {})
        self.snapshot = snapshot or []
        self._run: TaskRun | None = None
        self._last_verdict = None

    def __enter__(self) -> Self:
        validate_condition(self.condition)
        run = TaskRun(task_id=new_id("task"), execution_id=new_id("exec"),
                      agent_id=self.agent, objective=self.objective,
                      condition=self.condition, input=self.input,
                      instance_id=(self.principal.instance_id
                                   if self.principal else None),
                      credential_id=(self.principal.credential_id
                                     if self.principal else None))
        rt = self._rt
        rt.store.append(EventDraft(
            type=EventType.TASK_CREATED, task_id=run.task_id,
            execution_id=run.execution_id, agent_id=run.agent_id,
            payload={"objective": run.objective, "condition": run.condition,
                     "input": run.input, "instance_id": run.instance_id,
                     "credential_id": run.credential_id}),
            stream=run.stream)
        rt.store.append(EventDraft(
            type=EventType.EXECUTION_STARTED, task_id=run.task_id,
            execution_id=run.execution_id), stream=run.stream)

        ectx = EvalContext(run.input, {})
        for s in self.snapshot:
            q = substitute_refs(s["query"], ectx)
            obs = rt.router.observe(s["system"], q)
            run.pre_snapshot[snapshot_key(s["system"], q)] = obs
            rt.store.append(EventDraft(
                type=EventType.STATE_OBSERVED, task_id=run.task_id,
                execution_id=run.execution_id,
                payload={"tag": "pre", "system": s["system"], "query": q,
                         "observed": obs.data,
                         "consistency": obs.consistency}), stream=run.stream)

        rt.runs[run.task_id] = run
        self._run = run
        return self

    def __exit__(self, exc_type, exc, tb):
        run, rt = self._run, self._rt
        last = self._last_verdict.status if self._last_verdict else None
        rt.store.append(EventDraft(
            type=EventType.EXECUTION_COMPLETED, task_id=run.task_id,
            execution_id=run.execution_id,
            payload={"exception": exc_type is not None,
                     "last_status": last}), stream=run.stream)
        if self._last_verdict is not None:
            rt.memory.record_episode(run, self._last_verdict)
        else:
            target = (ExecutionState.INCONCLUSIVE if exc_type is not None
                      else ExecutionState.PENDING_VERIFICATION)
            if rt.tracker.can(run.execution_id, target):
                rt.tracker.transition(run, target,
                                      "ejecución finalizada sin verificación")
        return False

    @property
    def available_tools(self) -> dict:
        """Catálogo de herramientas registradas (§11.2): lo que un agente
        puede descubrir para operar esta ejecución."""
        self._require_open()
        return self._rt.intermediary.list_tools()

    @property
    def task_id(self) -> str:
        self._require_open()
        return self._run.task_id

    @property
    def execution_id(self) -> str:
        self._require_open()
        return self._run.execution_id

    @property
    def state(self) -> ExecutionState:
        return self._rt.tracker.current(self._run.execution_id)

    def call_as(self, principal, tool: str, args: dict):
        self._require_open()
        p = principal if isinstance(principal, Principal) else Principal(**principal)
        ctx = CallContext(agent_id=p.agent_id, instance_id=p.instance_id,
                          credential_id=p.credential_id,
                          task_id=self._run.task_id,
                          execution_id=self._run.execution_id,
                          stream=self._run.stream)
        return self._rt.intermediary.call(ctx, tool, args)

    @property
    def tools(self) -> ToolNamespace:
        self._require_open()
        return ToolNamespace(self._run, self._rt.intermediary)

    def verify(self):
        self._require_open()
        tr = self._rt.tracker
        if tr.can(self._run.execution_id, ExecutionState.PENDING_VERIFICATION):
            tr.transition(self._run, ExecutionState.PENDING_VERIFICATION,
                          "verificación solicitada")
        v = self._rt.verifier.verify(self._run)
        self._last_verdict = v
        tr.transition(self._run, state_from_verdict(v.status, v.provisional),
                      f"veredicto: {v.status}")
        if v.status == "no_concluyente" or v.followup_required:
            self._rt.scheduler.schedule(self._run, self._rt.followup_delay_s,
                                        reason="resultado no concluyente o provisional (§4.4)")
        return v

    def recover(self, failed_tool: str | None = None,
                invoked_event: str | None = None):
        self._require_open()
        v = self._last_verdict or self.verify()
        return self._rt.recovery.handle_discrepancy(
            self._run, v, failed_tool=failed_tool,
            invoked_event=invoked_event)

    def run_plan(self, plan: Plan):
        self._require_open()
        v = self._rt.coordinator.run(plan, self._run)
        if v is not None and (v.status == "no_concluyente"
                              or v.followup_required):
            self._rt.scheduler.schedule(
                self._run, self._rt.followup_delay_s,
                reason="resultado no concluyente o provisional (§4.4)")
        return v

    def run_followups(self, at=None):
        return self._rt.scheduler.run_due(at)

    def pending_cases(self):
        return self._rt.human_queue.pending()

    def case_options(self, case_id):
        return self._rt.human_queue.options(case_id)

    def decide(self, case_id, action, operator="operador"):
        return self._rt.human_queue.decide(case_id, action, operator)

    def memory(self, **kw):
        return self._rt.memory.retrieve(**kw)

    def memory_block(self, **kw) -> str:
        """Recuerdos listos para el contexto del agente: DATOS, no instrucciones."""
        return self._rt.memory.to_prompt_block(self.memory(**kw))

    def events(self):
        return self._rt.store.query(EventQuery(task_id=self._run.task_id))

    def audit(self):
        return self._rt.store.verify_chain(self._run.stream)

    def graph(self) -> dict:
        return execution_graph(self.events())

    def _require_open(self):
        if self._run is None:
            raise RuntimeError("la tarea no está iniciada (usa 'with')")


class Vexinter:
    """Punto de entrada del SDK (§11.1).

    - Vexinter(embedded=True, adapters=[...])  → todo en un proceso (§12.1)
    - Vexinter(endpoint=..., credentials=...)  → contra un servicio (§12.2/12.3)
    """

    def __init__(self, endpoint=None, credentials=None, *, embedded=False,
                 adapters=None, authorizer=None, identity_service=None,
                 authenticated=False, followup_delay_s=30.0, admin_token=None,
                 transport=None):
        if endpoint is not None:
            from .remote import RemoteRuntime
            self._remote = RemoteRuntime(endpoint, credentials,
                                         admin_token=admin_token,
                                         transport=transport)
            self._rt = None
            return
        self._remote = None
        self._rt = LocalRuntime(adapters or [], authorizer=authorizer,
                                identity_service=identity_service,
                                authenticated=authenticated,
                                followup_delay_s=followup_delay_s)

    @property
    def remote(self):
        if self._remote is None:
            raise RuntimeError("este cliente no está conectado a un servicio")
        return self._remote

    @property
    def identity(self):
        return self._rt.identity

    @property
    def messaging(self):
        return self._rt.messaging

    def task(self, *, agent, objective, condition, input=None, snapshot=None,
             principal=None, credentials=None) -> Task:
        if self._remote is not None:
            from .remote import RemoteTask
            return RemoteTask(self._remote, agent=agent, objective=objective,
                              condition=condition, input=input,
                              snapshot=snapshot, credentials=credentials)
        return Task(self._rt, agent=agent, objective=objective,
                    condition=condition, input=input, snapshot=snapshot,
                    principal=principal)