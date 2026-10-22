from __future__ import annotations
from datetime import datetime, timezone
from enum import Enum
from typing import Any
from uuid import uuid4

from pydantic import BaseModel, ConfigDict, Field

from .crypto import canonical_json, hash_payload, sha256_hex


def now() -> datetime:
    return datetime.now(timezone.utc)


def new_id(prefix: str) -> str:
    return f"{prefix}_{uuid4().hex}"


class EventType(str, Enum):
    """Catálogo de acontecimientos (§3.1)."""
    TASK_CREATED             = "task.created"
    TASK_ASSIGNED            = "task.assigned"
    EXECUTION_STARTED        = "execution.started"
    EXECUTION_COMPLETED      = "execution.completed"
    MESSAGE_SENT             = "message.sent"
    MESSAGE_RECEIVED         = "message.received"
    TOOL_INVOKED             = "tool.invoked"
    TOOL_RETURNED            = "tool.returned"
    TOOL_REJECTED            = "tool.rejected"
    TOOL_REPLAYED            = "tool.replayed"
    STATE_OBSERVED           = "state.observed"
    VERIFIER_VERDICT         = "verifier.verdict"
    DISCREPANCY_DETECTED     = "recovery.discrepancy"
    RECOVERY_DECIDED         = "recovery.decided"
    RECOVERY_EXECUTED        = "recovery.executed"
    HUMAN_DECISION_REQUESTED = "recovery.human_requested"
    HUMAN_DECISION_MADE      = "recovery.human_decided"
    CASE_RESOLVED            = "recovery.case_resolved"
    FOLLOWUP_SCHEDULED       = "followup.scheduled"
    FOLLOWUP_EXECUTED        = "followup.executed"
    MEMORY_RETRIEVED         = "memory.retrieved"
    MEMORY_UPDATED           = "memory.updated"
    CORRECTION_RECORDED      = "correction.recorded"
    EXECUTION_STATE_CHANGED  = "execution.state_changed"
    IDENTITY_ENROLLED        = "identity.enrolled"     
    IDENTITY_REVOKED         = "identity.revoked"   
    MESSAGE_REJECTED         = "message.rejected"
    CREDENTIAL_ISSUED        = "identity.credential_issued"
    CREDENTIAL_REVOKED       = "identity.credential_revoked"
    INSTANCE_SPAWNED         = "instance_spawned"
    PRIVACY_ERASED           = "privacy.erased"


class EventDraft(BaseModel):
    """Acontecimiento antes de ser sellado (el store asigna seq y prev_hash)."""
    model_config = ConfigDict(extra="forbid")

    type: EventType
    ts: datetime = Field(default_factory=now)
    task_id: str | None = None
    execution_id: str | None = None
    agent_id: str | None = None
    operation_id: str | None = None
    caused_by: str | None = None          
    depends_on: list[str] = Field(default_factory=list)  
    payload: dict[str, Any] | None = None
    payload_ref: str | None = None        
    compensates: str | None = None


class Event(EventDraft):
    """Acontecimiento sellado: inmutable por construcción lógica."""
    id: str
    stream: str
    seq: int
    payload_hash: str
    prev_hash: str
    this_hash: str
    signature: str | None = None

    def hash_material(self) -> dict:
        return {
            "id": self.id, "stream": self.stream, "seq": self.seq,
            "type": self.type.value, "ts": self.ts,
            "task_id": self.task_id, "execution_id": self.execution_id,
            "agent_id": self.agent_id, "operation_id": self.operation_id,
            "caused_by": self.caused_by, "depends_on": self.depends_on,
            "compensates": self.compensates,            # NUEVO (v0.2)
            "payload_hash": self.payload_hash, "prev_hash": self.prev_hash,
        }

    def seal(self) -> "Event":
        self.this_hash = sha256_hex(canonical_json(self.hash_material()))
        return self