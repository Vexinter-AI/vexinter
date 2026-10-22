from __future__ import annotations
import threading
import time

from dataclasses import dataclass, field
from datetime import datetime
from typing import Protocol

from pydantic import BaseModel

from .crypto import GENESIS, canonical_json, hash_payload, sha256_hex
from .events import Event, EventDraft, EventType, new_id, now


@dataclass
class EventQuery:
    """Consultas del registro (§3.4)."""
    task_id: str | None = None
    execution_id: str | None = None
    agent_id: str | None = None
    types: set[EventType] | None = None
    since: datetime | None = None
    until: datetime | None = None
    limit: int = 1000


class ChainAudit(BaseModel):
    ok: bool
    events_checked: int
    streams_checked: int = 0
    problems: list[str] = []


class CheckpointSigner(Protocol):
    """Firma los puntos de control (§3.3). La clave NUNCA vive en el store."""
    key_id: str
    def sign(self, data: str) -> str: ...


class InMemoryEventStore:
    """Registro append-only en memoria.

    Producción: misma interfaz sobre PostgreSQL (ver sql/schema.sql).
    """

    def __init__(self) -> None:
        self._events: dict[str, Event] = {}
        self._streams: dict[str, list[Event]] = {}
        self._head: dict[str, tuple[int, str]] = {}   
        self._lock = threading.Lock()
        self._checkpoints: list[dict] = []

    def append(self, draft: EventDraft, stream: str) -> Event:
        with self._lock:
            seq, prev = self._head.get(stream, (0, GENESIS))
            ev = Event(
                **draft.model_dump(),
                id=new_id("evt"), stream=stream, seq=seq + 1,
                payload_hash=hash_payload(draft.payload),
                prev_hash=prev, this_hash="",
            ).seal()
            self._events[ev.id] = ev
            self._streams.setdefault(stream, []).append(ev)
            self._head[stream] = (ev.seq, ev.this_hash)
            return ev

    def get(self, event_id: str) -> Event | None:
        return self._events.get(event_id)

    def query(self, q: EventQuery | None = None) -> list[Event]:
        q = q or EventQuery()
        out = []
        for ev in self._events.values():
            if q.task_id and ev.task_id != q.task_id: continue
            if q.execution_id and ev.execution_id != q.execution_id: continue
            if q.agent_id and ev.agent_id != q.agent_id: continue
            if q.types and ev.type not in q.types: continue
            if q.since and ev.ts < q.since: continue
            if q.until and ev.ts > q.until: continue
            out.append(ev)
        out.sort(key=lambda e: (e.ts, e.seq))
        return out[: q.limit]

    def head(self, stream: str) -> tuple[int, str]:
        return self._head.get(stream, (0, GENESIS))

    def verify_chain(self, stream: str | None = None) -> ChainAudit:
        streams = [stream] if stream else list(self._streams)
        problems, checked = [], 0
        for s in streams:
            prev = GENESIS
            for ev in self._streams.get(s, []):
                checked += 1
                if ev.prev_hash != prev:
                    problems.append(f"{ev.id}: prev_hash no enlaza con la cadena")
                if ev.payload_hash != hash_payload(ev.payload):
                    problems.append(f"{ev.id}: contenido alterado (hash no coincide)")
                if ev.this_hash != sha256_hex(canonical_json(ev.hash_material())):
                    problems.append(f"{ev.id}: this_hash inválido")
                prev = ev.this_hash
        return ChainAudit(ok=not problems, events_checked=checked,
                           streams_checked=len(streams), problems=problems)

    def take_checkpoint(self, signer: CheckpointSigner | None = None) -> dict:
        """Congela las cabezas de todos los flujos y (opcionalmente) las firma.

        En despliegues que lo requieran, la firma se verifica desde un
        dominio administrativo independiente (§3.3).
        """
        with self._lock:
            heads = {s: {"seq": seq, "hash": h} for s, (seq, h) in self._head.items()}
        cp = {"id": new_id("ckpt"), "ts": now(), "heads": heads,
              "head_hash": sha256_hex(canonical_json(heads))}
        if signer is not None:
            cp["signature"] = signer.sign(cp["head_hash"])
            cp["signer"] = signer.key_id
        self._checkpoints.append(cp)
        return cp

class InMemorySequenceGuard:
    """Anti-replay del transporte, en memoria (se pierde al reiniciar; la
    ventana de la marca temporal cubre ese hueco).

    Rechaza un par (credencial, secuencia) ya visto dentro de la ventana de
    retención. NO exige orden creciente: peticiones concurrentes, varios
    procesos con la misma credencial o un reloj que retrocede no producen
    rechazos falsos. `retention_s` debe ser >= 2 × la tolerancia de reloj
    del servicio: una petición aceptada en T con marca t cumple |T-t| <= S,
    así que solo puede repetirse hasta T+2S con la marca aún vigente.
    """

    def __init__(self, retention_s: float = 900.0) -> None:
        self._retention_s = retention_s
        self._purge_every = min(60.0, retention_s)
        self._seen: dict[tuple[str, int], float] = {}
        self._last_purge = time.monotonic()
        self._lock = threading.Lock()

    def check_and_advance(self, key: str, seq: int) -> bool:
        t = time.monotonic()
        with self._lock:
            if t - self._last_purge >= self._purge_every:
                limite = t - self._retention_s
                self._seen = {k: v for k, v in self._seen.items()
                              if v >= limite}
                self._last_purge = t
            if (key, seq) in self._seen:
                return False
            self._seen[(key, seq)] = t
            return True