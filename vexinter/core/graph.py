from __future__ import annotations

from .events import Event, EventType


def _label(e: Event) -> str:
    p = e.payload or {}
    for k in ("tool", "to", "status", "case_id", "strategy"):
        if k in p:
            return f"{e.type.value}:{p[k]}"
    return e.type.value


def execution_graph(events: list[Event]) -> dict:
    """Nodos = acontecimientos; aristas tipadas (§3.4):
    'se_origino_en', 'depende_de', 'fue_verificado_por', 'compenso_a'."""
    verdicts = [e for e in events if e.type == EventType.VERIFIER_VERDICT]
    nodes, edges = [], []
    for e in events:
        nodes.append({"id": e.id, "type": e.type.value,
                      "ts": e.ts.isoformat(), "label": _label(e)})
        if e.caused_by:
            edges.append({"source": e.caused_by, "target": e.id,
                          "rel": "se_origino_en"})
        for d in e.depends_on:
            edges.append({"source": d, "target": e.id, "rel": "depende_de"})
        if e.compensates:
            edges.append({"source": e.compensates, "target": e.id,
                          "rel": "compenso_a"})
        if e.type == EventType.TOOL_RETURNED:
            for v in verdicts:
                if v.execution_id == e.execution_id:
                    edges.append({"source": e.id, "target": v.id,
                                  "rel": "fue_verificado_por"})
    return {"nodes": nodes, "edges": edges}