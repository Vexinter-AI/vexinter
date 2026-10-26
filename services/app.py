"""Servicio Vexinter: §12.2 (autohospedado) y §12.3 (gestionado).

Plano de DATOS — firmado por credencial de agente (§9 aplicado al
transporte): tareas, invocaciones, verificación, mensajes.

Plano de CONTROL — token de administración o modo desarrollo (§13.4, la
consola futura): identidad, colas, revisiones, puntos de control, métricas.

Configuración por entorno:
  VEXINTER_PG_DSN         DSN de PostgreSQL (si no hay, store en memoria)
  VEXINTER_AUTO_MIGRATE   "1" (defecto) aplica el esquema al arrancar
  VEXINTER_ADAPTERS       "paq.modulo:Clase,otro:fabrica"
  VEXINTER_ADMIN_TOKEN    token del plano de control (sin él: dev mode)
  VEXINTER_DEV_MODE       "1" desactiva la autenticación (SOLO desarrollo)
"""
from __future__ import annotations

import hashlib
import hmac
import importlib
import json
import os
import re
import time

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey
from fastapi import Depends, FastAPI, Header, HTTPException, Request, Response
from fastapi.openapi.utils import get_openapi
from pydantic import BaseModel, Field

from vexinter.core.conditions import (
    EvalContext,
    snapshot_key,
    substitute_refs,
    validate_condition,
)
from vexinter.core.crypto import canonical_json, sha256_hex
from vexinter.core.events import EventDraft, EventType, new_id
from vexinter.core.graph import execution_graph
from vexinter.core.metrics import compute_metrics
from vexinter.core.reconstruct import ServerRuntime
from vexinter.core.recovery import StateError
from vexinter.core.statemachine import ExecutionState, state_from_verdict
from vexinter.core.store import EventQuery, InMemoryEventStore
from vexinter.core.taskrun import TaskRun
from vexinter.core.tools import (
    AmbiguousInvocationError,
    AuthorizationError,
    CallContext,
    IndeterminateOutcome,
    UnknownToolError,
)
from vexinter.core.verifier import VerdictResult
from vexinter.identity import Rejection, b64d

MAX_SKEW_S = 300.0


class TaskBody(BaseModel):
    agent: str | None = None
    objective: str
    condition: dict
    input: dict = Field(default_factory=dict)
    snapshot: list[dict] = Field(default_factory=list)


class InvokeBody(BaseModel):
    tool: str
    args: dict = Field(default_factory=dict)
    agent: str | None = None
    depends_on: list[str] = Field(default_factory=list)
    idempotency_key: str | None = Field(default=None, max_length=200)


class RecoverBody(BaseModel):
    failed_tool: str | None = None
    invoked_event: str | None = None


class CompleteBody(BaseModel):
    exception: bool = False
    last_status: str | None = None


class PlanBody(BaseModel):
    plan: dict


class EventBody(BaseModel):
    type: str
    payload: dict | None = None
    task_id: str | None = None
    execution_id: str | None = None
    agent_id: str | None = None
    operation_id: str | None = None
    caused_by: str | None = None
    depends_on: list[str] = Field(default_factory=list)


class EnvelopeBody(BaseModel):
    envelope: dict


class AckBody(BaseModel):
    message_id: str
    body_hash: str


class EnrollBody(BaseModel):
    agent_id: str
    display_name: str = ""
    allowed_tools: list[str] | None = None
    allowed_recipients: list[str] | None = None


class InstanceBody(BaseModel):
    agent_id: str


class CredIssueBody(BaseModel):
    instance_id: str
    signing_pub: str
    encryption_pub: str


class RotateBody(BaseModel):
    signing_pub: str
    encryption_pub: str


class RevokeBody(BaseModel):
    reason: str = ""


class DecideBody(BaseModel):
    action: str
    operator: str = "operador"


class EraseBody(BaseModel):
    execution_ids: list[str] = Field(min_length=1, max_length=500)
    reason: str = ""


class CollaboratorBody(BaseModel):
    agent: str


def _load_adapters(spec: str | None):
    """"paq.mod:Clase" o "paq.mod:fabrica" (devuelve adaptador o lista)."""
    if not spec:
        return []
    out = []
    for part in spec.split(","):
        part = part.strip()
        if not part:
            continue
        mod_name, _, attr = part.partition(":")
        obj = getattr(importlib.import_module(mod_name.strip()), attr.strip())
        produced = obj()
        out.extend(produced if isinstance(produced, list) else [produced])
    return out


_NOMBRE_OPERADOR = re.compile(r"^[A-Za-z0-9_-]{1,32}$")


def _check_operators(ops: dict[str, str]) -> dict[str, str]:
    vistos: set[str] = set()
    for nombre, token in ops.items():
        if not _NOMBRE_OPERADOR.match(nombre or ""):
            raise ValueError(f"nombre de operador inválido: {nombre!r}")
        if nombre == "admin":
            raise ValueError("el nombre 'admin' está reservado para el "
                             "token de administración")
        if len(token or "") < 12:
            raise ValueError(f"el token de {nombre} es demasiado corto "
                             "(mínimo 12 caracteres)")
        if token in vistos:
            raise ValueError("dos operadores no pueden compartir el mismo "
                             "token")
        vistos.add(token)
    return dict(ops)


def _parse_operators(spec: str | None) -> dict[str, str]:
    """'ana:token1,luis:token2' -> {'ana': 'token1', 'luis': 'token2'}."""
    ops: dict[str, str] = {}
    for parte in (spec or "").split(","):
        parte = parte.strip()
        if not parte:
            continue
        nombre, sep, token = parte.partition(":")
        nombre, token = nombre.strip(), token.strip()
        if not sep:
            raise ValueError("operador mal formado (se espera nombre:token)")
        if nombre in ops:
            raise ValueError(f"operador repetido: {nombre}")
        ops[nombre] = token
    return _check_operators(ops)


def make_app(*, store=None, adapters=None, dev_mode=None, admin_token=None,
             checkpoint_signer=None, followup_delay_s: float = 30.0,
             console: bool = True,
             operators: dict[str, str] | None = None) -> FastAPI:
    dev_mode = (os.environ.get("VEXINTER_DEV_MODE") == "1"
                if dev_mode is None else dev_mode)
    admin_token = admin_token or os.environ.get("VEXINTER_ADMIN_TOKEN")
    operators = (_check_operators(operators) if operators is not None
                 else _parse_operators(
                     os.environ.get("VEXINTER_OPERATOR_TOKENS")))
    if admin_token:
        if admin_token in operators.values():
            raise ValueError("el token de administración no puede repetirse "
                             "entre los operadores")
        operators = {**operators, "admin": admin_token}
    if store is None:
        dsn = os.environ.get("VEXINTER_PG_DSN")
        if dsn:
            from vexinter.store_pg import PostgresEventStore, init_schema
            store = PostgresEventStore(dsn)
            if os.environ.get("VEXINTER_AUTO_MIGRATE", "1") == "1":
                init_schema(store)
        else:
            store = InMemoryEventStore()

    keyring_dir = os.environ.get("VEXINTER_KEYRING_DIR")
    if keyring_dir:
        from vexinter.privacy import FileKeyRing, PrivacyStore
        if not isinstance(store, PrivacyStore):
            store = PrivacyStore(store, FileKeyRing(keyring_dir))

    seq_guard = InMemorySequenceGuard_safe(store)
    rt = ServerRuntime(adapters if adapters is not None
                       else _load_adapters(os.environ.get("VEXINTER_ADAPTERS")),
                       store, followup_delay_s=followup_delay_s,
                       authenticated=not dev_mode,
                       credential_ttl_s=float(os.environ.get(
                           "VEXINTER_CREDENTIAL_TTL_S", "3600")),
                       rotation_grace_s=float(os.environ.get(
                           "VEXINTER_ROTATION_GRACE_S", "900")))

    app = FastAPI(title="Vexinter", version="0.4.0",
                  debug=os.environ.get("VEXINTER_DEBUG") == "1")
    app.state.runtime = rt

    async def principal(request: Request):
        if dev_mode:
            return None
        cred_id = request.headers.get("X-Vex-Credential")
        ts_h = request.headers.get("X-Vex-Timestamp")
        seq_h = request.headers.get("X-Vex-Sequence")
        sig = request.headers.get("X-Vex-Signature")
        if not all([cred_id, ts_h, seq_h, sig]):
            raise HTTPException(401, "faltan cabeceras de autenticación")
        try:
            cred = rt.identity.assert_credential_valid(cred_id)
        except Exception as e:
            raise HTTPException(401, f"credencial inválida: {e}")

        body = await request.body()
        async def receive():
            return {"type": "http.request", "body": body, "more_body": False}
        request._receive = receive

        material = (f"{request.method}|{request.url.path}|"
                    f"{hashlib.sha256(body).hexdigest()}|{ts_h}|{seq_h}")
        try:
            Ed25519PublicKey.from_public_bytes(b64d(cred.signing_pub)).verify(
                b64d(sig), material.encode())
        except InvalidSignature:
            raise HTTPException(401, "firma inválida")
        try:
            if abs(time.time() - float(ts_h)) > MAX_SKEW_S:
                raise HTTPException(401, "marca temporal fuera de ventana")
            if not seq_guard.check_and_advance(cred_id, int(seq_h)):
                raise HTTPException(401, "replay o secuencia no creciente")
        except ValueError:
            raise HTTPException(401, "cabeceras numéricas inválidas")
        return cred

    def require_admin(x_vex_admin: str | None = Header(None)):
        """Devuelve el nombre del operador que presentó el token (None en
        modo desarrollo). Compara contra todos los tokens, sin cortar al
        primero, para no filtrar por tiempo cuál acertó."""
        if dev_mode:
            return None
        dado = (x_vex_admin or "").encode()
        elegido = None
        for nombre, token in operators.items():
            if hmac.compare_digest(dado, token.encode()):
                elegido = nombre
        if elegido is None:
            raise HTTPException(403, "se requiere token de administración")
        return elegido

    def _run_or_404(task_id: str) -> TaskRun:
        run = rt.runs.get(task_id)
        if run is None:
            raise HTTPException(404, f"tarea desconocida: {task_id}")
        return run

    def _require_owner(cred, run) -> None:
        if cred is not None and cred.agent_id != run.agent_id:
            raise HTTPException(403, "la tarea pertenece a otro agente")

    def _do_verify(run: TaskRun) -> VerdictResult:
        """Réplica exacta de Task.verify (con su máquina de estados)."""
        if rt.tracker.can(run.execution_id, ExecutionState.PENDING_VERIFICATION):
            rt.tracker.transition(run, ExecutionState.PENDING_VERIFICATION,
                                  "verificación solicitada")
        v = rt.verifier.verify(run)
        rt.last_verdicts[run.execution_id] = v
        rt.tracker.transition(run, state_from_verdict(v.status, v.provisional),
                              f"veredicto: {v.status}")
        if v.status == "no_concluyente" or v.followup_required:
            rt.scheduler.schedule(run, rt.followup_delay_s,
                                  "resultado no concluyente o provisional (§4.4)")
        return v

    @app.post("/v1/tasks")
    def create_task(b: TaskBody, _p=Depends(principal)):
        validate_condition(b.condition)
        agent = _p.agent_id if _p is not None else b.agent
        if agent is None:
            raise HTTPException(400, "se requiere agente o credencial")
        run = TaskRun(task_id=new_id("task"), execution_id=new_id("exec"),
                      agent_id=agent, objective=b.objective,
                      condition=b.condition, input=b.input,
                      instance_id=_p.instance_id if _p else None,
                      credential_id=_p.credential_id if _p else None)
        rt.store.append(EventDraft(
            type=EventType.TASK_CREATED, task_id=run.task_id,
            execution_id=run.execution_id, agent_id=run.agent_id,
            payload={"objective": b.objective, "condition": b.condition,
                     "input": b.input, "instance_id": run.instance_id,
                     "credential_id": run.credential_id}),
            stream=run.stream)
        rt.store.append(EventDraft(
            type=EventType.EXECUTION_STARTED, task_id=run.task_id,
            execution_id=run.execution_id), stream=run.stream)
        ectx = EvalContext(run.input, {})
        for s in b.snapshot:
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
        return {"task_id": run.task_id, "execution_id": run.execution_id}

    @app.post("/v1/tasks/{task_id}/invoke")
    def invoke_tool(task_id: str, b: InvokeBody, _p=Depends(principal)):
        run = _run_or_404(task_id)
        if (_p is not None and _p.agent_id != run.agent_id
                and _p.agent_id not in run.collaborators):
            raise HTTPException(
                403, "la tarea pertenece a otro agente y su dueño no lo "
                     "autorizó como colaborador")
        if run.completed:
            raise HTTPException(409, "la ejecución ya está completada")
        agent = _p.agent_id if _p is not None else b.agent
        if agent is None:
            raise HTTPException(400, "se requiere agente o credencial")
        ctx = CallContext(agent_id=agent,
                          instance_id=_p.instance_id if _p else None,
                          credential_id=_p.credential_id if _p else None,
                          task_id=run.task_id, execution_id=run.execution_id,
                          stream=run.stream)
        client_key = None
        if b.idempotency_key:
            client_key = sha256_hex(
                f"{run.execution_id}|{b.idempotency_key}|{b.tool}|"
                f"{canonical_json(b.args)}")
        try:
            res = rt.intermediary.call(ctx, b.tool, b.args,
                                       depends_on=b.depends_on,
                                       client_key=client_key)
        except AuthorizationError as e:
            raise HTTPException(403, str(e))
        except UnknownToolError as e:
            raise HTTPException(404, str(e))
        except AmbiguousInvocationError as e:
            raise HTTPException(409, str(e))
        except IndeterminateOutcome as e:
            raise HTTPException(502, f"resultado desconocido: {e}")
        except Exception as e:
            raise HTTPException(422, str(e))
        return {"ok": res.ok, "data": res.data, "error": res.error,
                "provenance": res.provenance.model_dump()}

    @app.post("/v1/tasks/{task_id}/verify")
    def verify_task(task_id: str, _p=Depends(principal)):
        run = _run_or_404(task_id)
        _require_owner(_p, run)
        return _do_verify(run).model_dump(mode="json")

    @app.post("/v1/tasks/{task_id}/recover")
    def recover_task(task_id: str, b: RecoverBody, _p=Depends(principal)):
        run = _run_or_404(task_id)
        _require_owner(_p, run)
        v = rt.last_verdicts.get(run.execution_id) or _do_verify(run)
        try:
            case = rt.recovery.handle_discrepancy(
                run, v, failed_tool=b.failed_tool,
                invoked_event=b.invoked_event)
        except AuthorizationError as e:
            raise HTTPException(403, str(e))
        except IndeterminateOutcome as e:
            raise HTTPException(502, f"resultado desconocido: {e}")
        return {"case": case.model_dump(mode="json") if case else None}

    @app.post("/v1/tasks/{task_id}/plan")
    def run_plan(task_id: str, b: PlanBody, _p=Depends(principal)):
        from vexinter.core.coordinator import Plan
        run = _run_or_404(task_id)
        _require_owner(_p, run)
        try:
            v = rt.coordinator.run(Plan(**b.plan), run)
        except AuthorizationError as e:
            raise HTTPException(403, str(e))
        except Exception as e:
            raise HTTPException(422, f"fallo del plan: {e}")
        if v is not None:
            rt.last_verdicts[run.execution_id] = v
            if v.status == "no_concluyente" or v.followup_required:
                rt.scheduler.schedule(
                    run, rt.followup_delay_s,
                    "resultado no concluyente o provisional (§4.4)")
        return {"verdict": v.model_dump(mode="json") if v else None}

    @app.post("/v1/tasks/{task_id}/complete")
    def complete_task(task_id: str, b: CompleteBody, _p=Depends(principal)):
        run = _run_or_404(task_id)
        _require_owner(_p, run)
        if run.completed:
            raise HTTPException(409, "la ejecución ya está completada")
        rt.store.append(EventDraft(
            type=EventType.EXECUTION_COMPLETED, task_id=run.task_id,
            execution_id=run.execution_id,
            payload={"exception": b.exception,
                     "last_status": b.last_status}), stream=run.stream)
        run.completed = True
        v = rt.last_verdicts.get(run.execution_id)
        if v is not None:
            rt.memory.record_episode(run, v)
        else:
            target = (ExecutionState.INCONCLUSIVE if b.exception
                      else ExecutionState.PENDING_VERIFICATION)
            if rt.tracker.can(run.execution_id, target):
                rt.tracker.transition(run, target,
                                      "ejecución finalizada sin verificación")
        return {"completed": True}

    @app.post("/v1/tasks/{task_id}/collaborators")
    def add_collaborator(task_id: str, b: CollaboratorBody,
                         _p=Depends(principal)):
        """El DUEÑO de la tarea autoriza a otro agente a invocar herramientas
        en ella (flujos multiagente, §10)."""
        from vexinter.identity import IdentityError
        run = _run_or_404(task_id)
        _require_owner(_p, run)
        if not dev_mode:
            try:
                rt.identity.identity(b.agent)
            except IdentityError:
                raise HTTPException(422, f"agente desconocido: {b.agent}")
        if b.agent != run.agent_id and b.agent not in run.collaborators:
            rt.store.append(EventDraft(
                type=EventType.TASK_ASSIGNED, task_id=run.task_id,
                execution_id=run.execution_id, agent_id=run.agent_id,
                payload={"collaborator": b.agent}), stream=run.stream)
            run.collaborators.append(b.agent)
        return {"collaborators": sorted(run.collaborators)}

    @app.get("/v1/tasks/{task_id}")
    def get_task(task_id: str, _p=Depends(principal)):
        run = _run_or_404(task_id)
        _require_owner(_p, run)
        return {"task_id": run.task_id, "execution_id": run.execution_id,
                "agent": run.agent_id, "objective": run.objective,
                "state": rt.tracker.current(run.execution_id).value}

    @app.get("/v1/tasks/{task_id}/events")
    def task_events(task_id: str, _p=Depends(principal)):
        run = _run_or_404(task_id)
        _require_owner(_p, run)
        return [e.model_dump(mode="json") for e in rt.store.query(
            EventQuery(task_id=task_id, limit=10_000))]

    @app.get("/v1/tasks/{task_id}/graph")
    def task_graph(task_id: str, _p=Depends(principal)):
        run = _run_or_404(task_id)
        _require_owner(_p, run)
        return execution_graph(rt.store.query(
            EventQuery(task_id=task_id, limit=10_000)))

    @app.get("/v1/tasks/{task_id}/audit")
    def task_audit(task_id: str, _p=Depends(principal)):
        run = _run_or_404(task_id)
        _require_owner(_p, run)
        return rt.store.verify_chain(run.stream).model_dump()

    @app.post("/v1/streams/{stream}/events",
              dependencies=[Depends(require_admin)])
    def append_event(stream: str, b: EventBody):
        try:
            et = EventType(b.type)
        except ValueError:
            raise HTTPException(422, f"tipo desconocido: {b.type}")
        ev = rt.store.append(EventDraft(
            type=et, payload=b.payload, task_id=b.task_id,
            execution_id=b.execution_id, agent_id=b.agent_id,
            operation_id=b.operation_id, caused_by=b.caused_by,
            depends_on=b.depends_on), stream=stream)
        return {"id": ev.id, "seq": ev.seq, "this_hash": ev.this_hash}

    @app.post("/v1/privacy/erase")
    def privacy_erase(b: EraseBody, operador=Depends(require_admin)):
        """Borrado criptográfico por ejecución (§16): destruye la clave que
        cifra su contenido personal. Solo ejecuciones terminadas y sin casos
        pendientes."""
        if not hasattr(rt.store, "erase"):
            raise HTTPException(
                501, "el cifrado por ejecución no está activado "
                     "(VEXINTER_KEYRING_DIR)")
        por_exec = {r.execution_id: r for r in rt.runs.values()}
        pendientes = {c.task_id for c in rt.human_queue.pending()}
        borradas, rechazadas = [], {}
        for eid in b.execution_ids:
            run = por_exec.get(eid)
            if run is not None:
                if run.task_id in pendientes:
                    rechazadas[eid] = "tiene un caso pendiente de decisión"
                    continue
                if rt.tracker.current(eid) not in (ExecutionState.SATISFIED,
                                                   ExecutionState.FAILED):
                    rechazadas[eid] = "la ejecución no terminó"
                    continue
            rt.store.erase(eid, reason=b.reason, requested_by=operador or "")
            if run is not None:
                rt.runs.pop(run.task_id, None)
                rt.last_verdicts.pop(eid, None)
                rt.memory.forget_tasks([run.task_id])
            borradas.append(eid)
        if rechazadas and not borradas:
            raise HTTPException(409, rechazadas)
        return {"erased": borradas, "rejected": rechazadas}

    @app.get("/v1/events")
    def query_events(task_id: str | None = None,
                     execution_id: str | None = None,
                     agent_id: str | None = None, limit: int = 1000,
                     _p=Depends(principal)):
        if _p is not None:
            if agent_id is not None and agent_id != _p.agent_id:
                raise HTTPException(
                    403, "solo se pueden consultar los acontecimientos propios")
            if task_id is not None:
                _require_owner(_p, _run_or_404(task_id))
        evs = rt.store.query(EventQuery(
            task_id=task_id, execution_id=execution_id,
            agent_id=agent_id, limit=limit))
        if _p is not None:
            propias = {t for t, r in rt.runs.items()
                       if r.agent_id == _p.agent_id}
            evs = [e for e in evs
                   if e.agent_id == _p.agent_id or e.task_id in propias]
        return [e.model_dump(mode="json") for e in evs]

    @app.post("/v1/messages")
    def send_message(b: EnvelopeBody, _p=Depends(principal)):
        from vexinter.identity import Envelope
        try:
            env = Envelope(**b.envelope)
        except Exception as e:
            raise HTTPException(422, f"sobre inválido: {e}")
        if _p is not None and env.header.from_agent != _p.agent_id:
            raise HTTPException(403,
                                "el sobre no corresponde a la credencial")
        try:
            rt.messaging.send(env)
        except Rejection as r:
            raise HTTPException(422, {"reason": r.reason.value,
                                      "detail": r.detail})
        return {"accepted": True, "message_id": env.header.message_id}

    @app.get("/v1/messages/inbox")
    def inbox(agent: str | None = None, _p=Depends(principal)):
        target = _p.agent_id if _p is not None else agent
        if target is None:
            raise HTTPException(400, "se requiere agente o credencial")
        return [e.model_dump(mode="json")
                for e in rt.messaging.pending_for(target)]

    @app.post("/v1/messages/ack")
    def ack_message(b: AckBody, _p=Depends(principal)):
        ev = rt.messaging.acknowledge(b.message_id, b.body_hash,
                                      _p.agent_id if _p else None)
        if ev is None:
            raise HTTPException(422, "message_id o body_hash no válidos")
        return {"received": True}

    @app.get("/v1/messages/sequence")
    def msg_sequence(from_agent: str, to_agent: str, _p=Depends(principal)):
        return {"next": rt.messaging.next_sequence(from_agent, to_agent)}

    @app.get("/v1/identity/key")
    def enc_key(agent: str, _p=Depends(principal)):
        try:
            return {"encryption_pub": rt.identity.encryption_pub_for_agent(agent)}
        except Exception:
            raise HTTPException(404, f"sin credencial activa para {agent}")

    @app.get("/v1/identity/credentials/{cid}/public")
    def credential_public(cid: str, _p=Depends(principal)):
        """Claves PÚBLICAS de una credencial, para que el receptor verifique
        por su cuenta la firma de un sobre (§9.5)."""
        try:
            c = rt.identity.get_credential(cid)
        except Exception:
            raise HTTPException(404, f"credencial desconocida: {cid}")
        return c.model_dump(mode="json", exclude={"revoked_reason"})

    @app.post("/v1/identity/credentials/rotate")
    def rotate_own_credential(b: RotateBody, _p=Depends(principal)):
        """El agente rota sus propias claves firmando con su credencial
        vigente; la anterior queda válida durante el período de gracia."""
        from vexinter.identity import IdentityError
        if _p is None:
            raise HTTPException(400, "la rotación requiere una credencial")
        try:
            nueva = rt.identity.rotate_credential(
                _p.credential_id, b.signing_pub, b.encryption_pub)
        except IdentityError as e:
            raise HTTPException(422, str(e))
        anterior = rt.identity.get_credential(_p.credential_id)
        return {"credential_id": nueva.credential_id,
                "agent_id": nueva.agent_id,
                "instance_id": nueva.instance_id,
                "expires_at": nueva.expires_at.isoformat(),
                "previous_valid_until": anterior.valid_until.isoformat()}

    @app.get("/v1/memory")
    def memory(system: str | None = None, agent: str | None = None,
               text: str | None = None, _p=Depends(principal)):
        if _p is not None and agent is not None and agent != _p.agent_id:
            raise HTTPException(
                403, "solo se puede consultar la memoria propia")
        items = rt.memory.retrieve(
            system=system, agent=agent, text=text,
            as_agent=_p.agent_id if _p is not None else None)
        return {"results": [it if isinstance(it, dict)
                            else it.model_dump(mode="json") for it in items]}

    from vexinter.identity import IdentityError

    @app.post("/v1/identity/agents", dependencies=[Depends(require_admin)])
    def enroll(b: EnrollBody):
        if not dev_mode and b.allowed_tools is None:
            raise HTTPException(
                422, "en modo autenticado hay que declarar allowed_tools "
                     "(una lista vacía significa ninguna herramienta)")
        try:
            a = rt.identity.enroll_agent(
                b.agent_id, display_name=b.display_name,
                allowed_tools=(set(b.allowed_tools)
                               if b.allowed_tools is not None else None),
                allowed_recipients=(set(b.allowed_recipients)
                                    if b.allowed_recipients is not None
                                    else None))
        except IdentityError as e:
            raise HTTPException(422, str(e))
        return a.model_dump(mode="json")

    @app.get("/v1/identity/agents", dependencies=[Depends(require_admin)])
    def list_agents():
        return [a.model_dump(mode="json") for a in rt.identity.list_agents()]

    @app.post("/v1/identity/instances", dependencies=[Depends(require_admin)])
    def spawn(b: InstanceBody):
        try:
            return rt.identity.spawn_instance(b.agent_id).model_dump(mode="json")
        except IdentityError as e:
            raise HTTPException(422, str(e))

    @app.post("/v1/identity/credentials", dependencies=[Depends(require_admin)])
    def issue(b: CredIssueBody):
        try:
            return rt.identity.issue_credential(
                b.instance_id, b.signing_pub, b.encryption_pub).model_dump(
                    mode="json")
        except IdentityError as e:
            raise HTTPException(422, str(e))

    @app.delete("/v1/identity/credentials/{cid}",
                dependencies=[Depends(require_admin)])
    def revoke_cred(cid: str, reason: str = ""):
        try:
            rt.identity.revoke_credential(cid, reason or "revocación administrativa")
        except IdentityError as e:
            raise HTTPException(404, str(e))
        return {"revoked": cid}

    @app.post("/v1/identity/instances/{iid}/revoke",
              dependencies=[Depends(require_admin)])
    def revoke_inst(iid: str, b: RevokeBody):
        try:
            rt.identity.revoke_instance(iid, b.reason or "revocación administrativa")
        except IdentityError as e:
            raise HTTPException(404, str(e))
        return {"revoked": iid}

    @app.get("/v1/cases", dependencies=[Depends(require_admin)])
    def cases():
        return [{"case": c.model_dump(mode="json"),
                 "options": [o.model_dump(mode="json")
                            for o in rt.human_queue.options(c.id)]}
                for c in rt.human_queue.pending()]

    @app.post("/v1/cases/{case_id}/decide")
    def decide(case_id: str, b: DecideBody, operador=Depends(require_admin)):
        try:
            v = rt.human_queue.decide(case_id, b.action,
                                      operador or b.operator)
        except StateError as e:
            raise HTTPException(409, str(e))
        except KeyError:
            raise HTTPException(404, f"caso desconocido: {case_id}")
        except LookupError as e:
            raise HTTPException(409, str(e))
        except AuthorizationError as e:
            raise HTTPException(403, str(e))
        return v.model_dump(mode="json") if v else {"decided": True}

    @app.post("/v1/followups/run-due", dependencies=[Depends(require_admin)])
    def run_due():
        return [{"status": v.status, "task_id": v.task_id}
                for v in rt.scheduler.run_due()]

    @app.post("/v1/checkpoints", dependencies=[Depends(require_admin)])
    def checkpoint():
        return rt.store.take_checkpoint(checkpoint_signer)

    @app.get("/v1/metrics", dependencies=[Depends(require_admin)])
    def metrics():
        return compute_metrics(rt.store)

    @app.get("/metrics")
    def prometheus_metrics():
        """Endpoint Prometheus para scraping (§13.5)."""
        from prometheus_client import generate_latest, CONTENT_TYPE_LATEST
        m = compute_metrics(rt.store)
        # Generar métricas Prometheus en formato texto
        lines = [
            "# HELP vexinter_ejecuciones_total Total de ejecuciones registradas",
            "# TYPE vexinter_ejecuciones_total counter",
            f"vexinter_ejecuciones_total {m.get('ejecuciones', 0)}",
            "# HELP vexinter_falsos_exitos_total Falsos éxitos detectados",
            "# TYPE vexinter_falsos_exitos_total counter",
            f"vexinter_falsos_exitos_total {m.get('falsos_exitos_detectados', 0)}",
            "# HELP vexinter_discrepancias_total Discrepancias detectadas",
            "# TYPE vexinter_discrepancias_total counter",
            f"vexinter_discrepancias_total {m.get('discrepancias', 0)}",
            "# HELP vexinter_reintentos_compensaciones_total Reintentos y compensaciones",
            "# TYPE vexinter_reintentos_compensaciones_total counter",
            f"vexinter_reintentos_compensaciones_total {m.get('reintentos_o_compensaciones', 0)}",
            "# HELP vexinter_decisiones_humanas_solicitadas_total Decisiones humanas solicitadas",
            "# TYPE vexinter_decisiones_humanas_solicitadas_total counter",
            f"vexinter_decisiones_humanas_solicitadas_total {m.get('decisiones_humanas_solicitadas', 0)}",
            "# HELP vexinter_decisiones_humanas_ejecutadas_total Decisiones humanas ejecutadas",
            "# TYPE vexinter_decisiones_humanas_ejecutadas_total counter",
            f"vexinter_decisiones_humanas_ejecutadas_total {m.get('decisiones_humanas_ejecutadas', 0)}",
            "# HELP vexinter_operaciones_rechazadas_total Operaciones rechazadas",
            "# TYPE vexinter_operaciones_rechazadas_total counter",
            f"vexinter_operaciones_rechazadas_total {m.get('operaciones_rechazadas', 0)}",
            "# HELP vexinter_errores_autenticacion_total Errores de autenticación",
            "# TYPE vexinter_errores_autenticacion_total counter",
            f"vexinter_errores_autenticacion_total {m.get('errores_de_autenticacion', 0)}",
            "# HELP vexinter_fallos_integridad_total Fallos de integridad",
            "# TYPE vexinter_fallos_integridad_total counter",
            f"vexinter_fallos_integridad_total {m.get('fallos_de_integridad', 0)}",
        ]
        # Estados finales
        for estado, count in m.get('estados_finales', {}).items():
            lines.append(f"vexinter_estados_finales{{estado=\"{estado}\"}} {count}")
        # Rechazos por motivo
        for motivo, count in m.get('rechazos_de_mensaje_por_motivo', {}).items():
            lines.append(f"vexinter_rechazos_mensaje{{motivo=\"{motivo}\"}} {count}")
        for motivo, count in m.get('invocaciones_rechazadas_por_motivo', {}).items():
            lines.append(f"vexinter_rechazos_invocacion{{motivo=\"{motivo}\"}} {count}")
        
        return Response(content="\n".join(lines) + "\n", media_type="text/plain")

    @app.get("/openapi.json", include_in_schema=False)
    def openapi_spec():
        """Especificación OpenAPI 3.1 del servicio."""
        return app.openapi()

    @app.get("/v1/chains/verify", dependencies=[Depends(require_admin)])
    def chains(stream: str | None = None):
        return rt.store.verify_chain(stream).model_dump()

    @app.get("/v1/tasks", dependencies=[Depends(require_admin)])
    def list_tasks(state: str | None = None, limit: int = 500):
        """Panel de ejecuciones (§13.1) como dato."""
        out = []
        for e in rt.store.query(EventQuery(
                types={EventType.TASK_CREATED}, limit=limit)):
            st = (rt.tracker.current(e.execution_id).value
                  if e.execution_id else None)
            if state and st != state:
                continue
            out.append({"task_id": e.task_id, "execution_id": e.execution_id,
                        "agent": e.agent_id,
                        "objective": (e.payload or {}).get("objective", ""),
                        "created_at": e.ts, "state": st})
        out.sort(key=lambda r: r["created_at"], reverse=True)
        return out

    @app.get("/v1/cases/{case_id}", dependencies=[Depends(require_admin)])
    def case_detail_json(case_id: str):
        case = rt.human_queue.get_case(case_id)
        if case is None:
            raise HTTPException(404, f"caso desconocido: {case_id}")
        evidence = []
        for hid in case.history:
            ev = rt.store.get(hid)
            if ev is not None:
                evidence.append({"id": ev.id, "type": ev.type.value,
                               "ts": ev.ts, "payload": ev.payload})
        run = rt.runs.get(case.task_id)
        return {"case": case.model_dump(mode="json"),
                "objective": run.objective if run else None,
                "options": [o.model_dump() for o in
                            rt.human_queue.options_for(case_id)],
                "evidence": evidence}

    @app.post("/v1/cases/{case_id}/preview", dependencies=[Depends(require_admin)])
    def case_preview_json(case_id: str):
        from .console import preview_case
        data = preview_case(rt, case_id)
        if data is None:
            raise HTTPException(404, f"caso desconocido: {case_id}")
        return data

    @app.get("/v1/admin/summary", dependencies=[Depends(require_admin)])
    def admin_summary():
        m = compute_metrics(rt.store)
        return {"metrics": m, "casos": len(rt.human_queue.pending())}

    @app.get("/v1/identity/credentials", dependencies=[Depends(require_admin)])
    def list_credentials(agent: str | None = None):
        return [c.model_dump(mode="json")
                for c in rt.identity.list_credentials(agent)]

    @app.get("/v1/identity/instances", dependencies=[Depends(require_admin)])
    def list_instances(agent: str | None = None):
        return [i.model_dump(mode="json")
                for i in rt.identity.list_instances(agent)]

    @app.get("/v1/admin/tasks/{task_id}", dependencies=[Depends(require_admin)])
    def admin_task(task_id: str):
        """Detalle completo para la consola (§13.2): todo lo que la página
        del explorador necesita, en un solo JSON renderizable."""
        run = rt.runs.get(task_id)
        if run is None:
            raise HTTPException(404, f"tarea desconocida: {task_id}")
        evs = rt.store.query(EventQuery(task_id=task_id, limit=10_000))
        state = rt.tracker.current(run.execution_id)
        verdicts = [{"ts": e.ts.isoformat(),
                     "status": (e.payload or {}).get("status"),
                     "provisional": (e.payload or {}).get("provisional", False),
                     "scope": (e.payload or {}).get("scope", "task")}
                    for e in evs
                    if e.type == EventType.VERIFIER_VERDICT and e.payload]
        events = []
        for e in evs:
            p = e.payload or {}
            label = next((str(p[k]) for k in ("tool", "to", "status",
                                              "case_id", "strategy",
                                              "message_id") if k in p), "")
            rels = []
            if e.caused_by: rels.append(f"← {e.caused_by[:10]}…")
            for dep in e.depends_on: rels.append(f"⚑ {dep[:10]}…")
            if e.compensates: rels.append(f"↩ compensa a {e.compensates[:10]}…")
            events.append({"seq": e.seq, "ts": e.ts.isoformat(),
                           "type": e.type.value, "label": label,
                           "rels": " ".join(rels) or "—",
                           "payload": json.dumps(
                               p, ensure_ascii=False, default=str)[:1200]})
        return {"task_id": task_id, "execution_id": run.execution_id,
                "objective": run.objective, "agent": run.agent_id,
                "state": state.value,
                "insufficient": (state is ExecutionState.INCONCLUSIVE
                                 or any(v["status"] == "no_concluyente"
                                        for v in verdicts)),
                "verdicts": verdicts, "events": events,
                "graph": execution_graph(evs),
                "audit": rt.store.verify_chain(run.stream).model_dump()}

    if console:
        try:
            from .console import mount_console
            mount_console(app, rt, admin_token, dev_mode, operators)
        except ImportError:
            import logging
            logging.getLogger("vexinter").warning(
                "jinja2 no está instalado: consola desactivada "
                "(pip install 'vexinter[server]')")

    from pathlib import Path
    ui_dist = Path(os.environ.get("VEXINTER_UI_DIST") or (
        Path(__file__).resolve().parent.parent / "vexinter" / "app" / "dist"))
    if ui_dist.is_dir():
        from fastapi.staticfiles import StaticFiles
        from starlette.exceptions import HTTPException as _HTTPError

        class _SPAStatic(StaticFiles):
            """Sirve la interfaz. Una ruta del cliente (sin extensión) que no
            es un archivo devuelve index.html, para que recargar /app/tasks/x
            funcione. Un archivo que falta sigue siendo 404."""

            async def get_response(self, path, scope):
                try:
                    return await super().get_response(path, scope)
                except _HTTPError as e:
                    if (e.status_code == 404
                            and "." not in path.rsplit("/", 1)[-1]):
                        return await super().get_response("index.html", scope)
                    raise

        app.mount("/app", _SPAStatic(directory=str(ui_dist), html=True))
    return app


def InMemorySequenceGuard_safe(store):
    """Elige el guard según el tipo de store, sin exigir psycopg."""
    retention = 2 * MAX_SKEW_S + 60
    from vexinter.core.store import InMemorySequenceGuard
    if hasattr(store, "_pool"):
        from vexinter.store_pg import PostgresSequenceGuard
        return PostgresSequenceGuard(store, retention_s=retention)
    return InMemorySequenceGuard(retention_s=retention)


app = make_app()

if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="0.0.0.0", port=8000)
