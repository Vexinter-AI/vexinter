from __future__ import annotations

from collections import Counter, defaultdict

from .events import Event, EventType
from .statemachine import derive_execution_state
from .store import EventQuery


def compute_metrics(store) -> dict:
    """Métricas del §13.5, derivadas EXCLUSIVAMENTE del registro.

    Nada se calcula desde contadores en memoria: si el registro es la
    fuente de verdad, las métricas también deben serlo.
    """
    events = store.query(EventQuery(limit=100_000))
    by_exec: dict[str, list[Event]] = defaultdict(list)
    for e in events:
        if e.execution_id:
            by_exec[e.execution_id].append(e)

    finales = Counter(derive_execution_state(evs).value
                      for evs in by_exec.values())

    falsos_exitos = 0
    for evs in by_exec.values():
        exito_herramienta = any(
            e.type == EventType.TOOL_RETURNED and e.payload and e.payload.get("ok")
            for e in evs)
        veredicto_no_cumple = any(
            e.type == EventType.VERIFIER_VERDICT and e.payload
            and e.payload.get("status") == "no_cumple"
            and e.payload.get("scope", "task") == "task"    
            for e in evs)                                   
        if exito_herramienta and veredicto_no_cumple:
            falsos_exitos += 1

    c = Counter(e.type for e in events)
    
    msg_rejects = Counter(
        (e.payload or {}).get("reason", "desconocida") for e in events
        if e.type == EventType.MESSAGE_REJECTED)
    tool_rejects = Counter(
        (e.payload or {}).get("reason", "desconocida") for e in events
        if e.type == EventType.TOOL_REJECTED and e.payload)
    return {
        "ejecuciones": len(by_exec),
        "estados_finales": dict(finales),
        "falsos_exitos_detectados": falsos_exitos,
        "discrepancias": c[EventType.DISCREPANCY_DETECTED],
        "reintentos_o_compensaciones": c[EventType.RECOVERY_EXECUTED],
        "decisiones_humanas_solicitadas": c[EventType.HUMAN_DECISION_REQUESTED],
        "decisiones_humanas_ejecutadas": c[EventType.HUMAN_DECISION_MADE],
        "operaciones_rechazadas": c[EventType.TOOL_REJECTED],
        "errores_de_autenticacion": msg_rejects.get("credencial_invalida", 0),
        "fallos_de_integridad": (msg_rejects.get("firma_invalida", 0)
                                 + msg_rejects.get("manipulacion", 0)),
        "rechazos_de_mensaje_por_motivo": dict(msg_rejects),
        "invocaciones_rechazadas_por_motivo": dict(tool_rejects),
    }