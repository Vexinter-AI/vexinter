from __future__ import annotations
from enum import Enum

from .events import Event, EventDraft, EventType
from .store import EventQuery


class ExecutionState(str, Enum):
    """Estados operativos de una ejecución (§13.1)."""
    IN_PROGRESS             = "en_curso"
    PENDING_VERIFICATION    = "pendiente_de_verificacion"
    PROVISIONALLY_SATISFIED = "cumplida_provisionalmente"
    SATISFIED               = "cumplida"
    FAILED                   = "no_cumplida"
    INCONCLUSIVE            = "no_concluyente"
    PENDING_RECOVERY         = "pendiente_de_recuperacion"
    PENDING_HUMAN            = "pendiente_de_decision_humana"


VALID: dict[ExecutionState, frozenset[ExecutionState]] = {
    ExecutionState.IN_PROGRESS: frozenset({
        ExecutionState.IN_PROGRESS,              
        ExecutionState.PENDING_VERIFICATION,
        ExecutionState.PENDING_RECOVERY,
        ExecutionState.PENDING_HUMAN,
        ExecutionState.SATISFIED,
        ExecutionState.PROVISIONALLY_SATISFIED,
        ExecutionState.FAILED,
        ExecutionState.INCONCLUSIVE,
    }),
    ExecutionState.PENDING_VERIFICATION: frozenset({
        ExecutionState.SATISFIED,
        ExecutionState.PROVISIONALLY_SATISFIED,
        ExecutionState.FAILED,
        ExecutionState.INCONCLUSIVE,
        ExecutionState.PENDING_RECOVERY,
    }),
    ExecutionState.PROVISIONALLY_SATISFIED: frozenset({
        ExecutionState.PENDING_VERIFICATION,      
        ExecutionState.SATISFIED,                 
        ExecutionState.PROVISIONALLY_SATISFIED,
        ExecutionState.FAILED,                     
        ExecutionState.INCONCLUSIVE,
        ExecutionState.PENDING_RECOVERY,
    }),
    ExecutionState.INCONCLUSIVE: frozenset({
        ExecutionState.IN_PROGRESS,                
        ExecutionState.PENDING_VERIFICATION,
        ExecutionState.PROVISIONALLY_SATISFIED,
        ExecutionState.SATISFIED,
        ExecutionState.FAILED,
        ExecutionState.INCONCLUSIVE,
        ExecutionState.PENDING_RECOVERY,
        ExecutionState.PENDING_HUMAN,              
    }),
    ExecutionState.PENDING_RECOVERY: frozenset({
        ExecutionState.PENDING_RECOVERY,
        ExecutionState.SATISFIED,
        ExecutionState.PROVISIONALLY_SATISFIED,
        ExecutionState.FAILED,
        ExecutionState.INCONCLUSIVE,
        ExecutionState.PENDING_HUMAN,              
    }),
    ExecutionState.PENDING_HUMAN: frozenset({
        ExecutionState.PENDING_HUMAN,
        ExecutionState.SATISFIED,                  
        ExecutionState.PROVISIONALLY_SATISFIED,
        ExecutionState.FAILED,                    
        ExecutionState.INCONCLUSIVE,
        ExecutionState.PENDING_RECOVERY,          
    }),
    ExecutionState.SATISFIED: frozenset({
        ExecutionState.SATISFIED,
        ExecutionState.PROVISIONALLY_SATISFIED,
        ExecutionState.INCONCLUSIVE,
        ExecutionState.FAILED,
        ExecutionState.PENDING_RECOVERY,
    }),
    ExecutionState.FAILED: frozenset({
        ExecutionState.FAILED,
        ExecutionState.SATISFIED,                  
        ExecutionState.PROVISIONALLY_SATISFIED,
        ExecutionState.INCONCLUSIVE,
        ExecutionState.PENDING_RECOVERY,
    }),
}


class StateTransitionError(Exception):
    def __init__(self, current: ExecutionState, target: ExecutionState):
        self.current, self.target = current, target
        super().__init__(f"transición inválida: {current.value} → {target.value}")


def state_from_verdict(status: str, provisional: bool = False) -> ExecutionState:
    """Proyección veredicto → estado (§4.3, §4.4)."""
    if status == "cumple":
        return (ExecutionState.PROVISIONALLY_SATISFIED if provisional
                else ExecutionState.SATISFIED)
    if status == "no_cumple":
        return ExecutionState.FAILED
    return ExecutionState.INCONCLUSIVE


def derive_execution_state(events) -> ExecutionState:
    """Proyección PURA desde el registro (§3.4, §15).

    El registro es la fuente de verdad: tras un reinicio, el estado de
    cualquier ejecución se reconstruye desde aquí, no desde memoria.
    """
    current = ExecutionState.IN_PROGRESS
    for e in sorted(events, key=lambda x: (x.ts, x.seq)):
        if (e.type == EventType.EXECUTION_STATE_CHANGED
                and e.payload and "to" in e.payload):
            current = ExecutionState(e.payload["to"])
    return current


class ExecutionTracker:
    """Aplica transiciones VALIDADAS y las registra (§13.1)."""

    def __init__(self, store):
        self._store = store
        self._cache: dict[str, ExecutionState] = {}

    def current(self, execution_id: str) -> ExecutionState:
        if execution_id in self._cache:
            return self._cache[execution_id]
        evs = self._store.query(EventQuery(execution_id=execution_id, limit=10_000))
        st = derive_execution_state(evs)          
        self._cache[execution_id] = st
        return st

    def can(self, execution_id: str, target: ExecutionState) -> bool:
        return target in VALID[self.current(execution_id)]

    def transition(self, run, target: ExecutionState, reason: str) -> ExecutionState:
        current = self.current(run.execution_id)
        if target not in VALID[current]:
            raise StateTransitionError(current, target)
        self._store.append(EventDraft(
            type=EventType.EXECUTION_STATE_CHANGED,
            task_id=run.task_id, execution_id=run.execution_id,
            payload={"from": current.value, "to": target.value, "reason": reason}),
            stream=run.stream)
        self._cache[run.execution_id] = target
        return target