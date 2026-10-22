"""Registro append-only sobre PostgreSQL (§12.2) y guard de secuencias.

Misma interfaz que InMemoryEventStore: el criterio de aceptación es que
los tests del núcleo pasen contra cualquiera de los dos sin cambios.
"""
from __future__ import annotations

import threading
import time
from datetime import datetime
from pathlib import Path

from .core.crypto import GENESIS, canonical_json, hash_payload, sha256_hex
from .core.events import Event, EventDraft, EventType, new_id, now
from .core.store import ChainAudit, CheckpointSigner, EventQuery

_COLS = ("id, stream, seq, ts, type, task_id, execution_id, agent_id, "
         "operation_id, caused_by, depends_on, compensates, payload, "
         "payload_ref, payload_hash, prev_hash, this_hash, signature")

SCHEMA_PATH = Path(__file__).resolve().parent.parent / "sql" / "schema.sql"


def _row_to_event(row) -> Event:
    return Event(id=row[0], stream=row[1], seq=row[2], ts=row[3],
                 type=EventType(row[4]), task_id=row[5], execution_id=row[6],
                 agent_id=row[7], operation_id=row[8], caused_by=row[9],
                 depends_on=row[10] or [], compensates=row[11],
                 payload=row[12], payload_ref=row[13], payload_hash=row[14],
                 prev_hash=row[15], this_hash=row[16], signature=row[17])


class PostgresEventStore:
    """El registro como única fuente de verdad persistente (§15)."""

    def __init__(self, dsn: str, min_size: int = 1, max_size: int = 8):
        from psycopg_pool import ConnectionPool
        self._pool = ConnectionPool(dsn, min_size=min_size, max_size=max_size,
                                   open=True)

    def close(self) -> None:
        self._pool.close()

    def append(self, draft: EventDraft, stream: str) -> Event:
        with self._pool.connection() as conn:        
            conn.execute(
                "INSERT INTO vex_stream_head (stream, seq, head_hash) "
                "VALUES (%s, 0, %s) ON CONFLICT (stream) DO NOTHING",
                (stream, GENESIS))
            row = conn.execute(
                "SELECT seq, head_hash FROM vex_stream_head "
                "WHERE stream = %s FOR UPDATE", (stream,)).fetchone()
            seq, prev = (row[0], row[1]) if row else (0, GENESIS)
            ev = Event(id=new_id("evt"), stream=stream, seq=seq + 1,
                       payload_hash=hash_payload(draft.payload),
                       prev_hash=prev, this_hash="",
                       **draft.model_dump()).seal()
            from psycopg.types.json import Jsonb
            conn.execute(
                f"INSERT INTO vex_event ({_COLS}) VALUES "
                "(%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
                (ev.id, ev.stream, ev.seq, ev.ts, ev.type.value, ev.task_id,
                 ev.execution_id, ev.agent_id, ev.operation_id, ev.caused_by,
                 Jsonb(ev.depends_on), ev.compensates,
                 Jsonb(ev.payload) if ev.payload is not None else None,
                 ev.payload_ref, ev.payload_hash, ev.prev_hash, ev.this_hash,
                 ev.signature))
            conn.execute("UPDATE vex_stream_head SET seq = %s, head_hash = %s "
                         "WHERE stream = %s", (ev.seq, ev.this_hash, stream))
        return ev

    def get(self, event_id: str) -> Event | None:
        with self._pool.connection() as conn:
            row = conn.execute(f"SELECT {_COLS} FROM vex_event WHERE id = %s",
                               (event_id,)).fetchone()
        return _row_to_event(row) if row else None

    def head(self, stream: str) -> tuple[int, str]:
        with self._pool.connection() as conn:
            row = conn.execute("SELECT seq, head_hash FROM vex_stream_head "
                               "WHERE stream = %s", (stream,)).fetchone()
        return (row[0], row[1]) if row else (0, GENESIS)

    def query(self, q: EventQuery | None = None) -> list[Event]:
        q = q or EventQuery()
        sql, args = f"SELECT {_COLS} FROM vex_event WHERE 1=1", []
        if q.task_id:      sql += " AND task_id = %s";       args.append(q.task_id)
        if q.execution_id: sql += " AND execution_id = %s";  args.append(q.execution_id)
        if q.agent_id:     sql += " AND agent_id = %s";      args.append(q.agent_id)
        if q.types:        sql += " AND type = ANY(%s)";      args.append([t.value for t in q.types])
        if q.since:        sql += " AND ts >= %s";           args.append(q.since)
        if q.until:        sql += " AND ts <= %s";           args.append(q.until)
        sql += " ORDER BY ts, seq LIMIT %s";                 args.append(q.limit)
        with self._pool.connection() as conn:
            rows = conn.execute(sql, args).fetchall()
        return [_row_to_event(r) for r in rows]

    def verify_chain(self, stream: str | None = None) -> ChainAudit:
        with self._pool.connection() as conn:
            streams = ([stream] if stream else
                       [r[0] for r in conn.execute(
                           "SELECT DISTINCT stream FROM vex_event").fetchall()])
            problems, checked = [], 0
            for s in streams:
                prev = GENESIS
                for row in conn.execute(
                        f"SELECT {_COLS} FROM vex_event "
                        "WHERE stream = %s ORDER BY seq", (s,)).fetchall():
                    ev = _row_to_event(row)
                    checked += 1
                    if ev.prev_hash != prev:
                        problems.append(f"{ev.id}: prev_hash no enlaza")
                    if ev.payload_hash != hash_payload(ev.payload):
                        problems.append(f"{ev.id}: contenido alterado")
                    if ev.this_hash != sha256_hex(canonical_json(ev.hash_material())):
                        problems.append(f"{ev.id}: this_hash inválido")
                    prev = ev.this_hash
        return ChainAudit(ok=not problems, events_checked=checked,
                           streams_checked=len(streams), problems=problems)

    def take_checkpoint(self, signer: CheckpointSigner | None = None) -> dict:
        with self._pool.connection() as conn:
            heads = {r[0]: {"seq": r[1], "hash": r[2]} for r in conn.execute(
                "SELECT stream, seq, head_hash FROM vex_stream_head").fetchall()}
        cp = {"id": new_id("ckpt"), "ts": now(), "heads": heads,
              "head_hash": sha256_hex(canonical_json(heads))}
        if signer is not None:
            cp["signature"] = signer.sign(cp["head_hash"])
            cp["signer"] = signer.key_id
        from psycopg.types.json import Jsonb
        with self._pool.connection() as conn:
            conn.execute(
                "INSERT INTO vex_checkpoint (id, ts, heads, head_hash, "
                "signature, signer) VALUES (%s,%s,%s,%s,%s,%s)",
                (cp["id"], cp["ts"], Jsonb(heads), cp["head_hash"],
                 cp.get("signature"), cp.get("signer")))
        return cp


def init_schema(store: PostgresEventStore) -> None:
    stmts = [s.strip() for s in SCHEMA_PATH.read_text().split(";") if s.strip()]
    with store._pool.connection() as conn:
        for s in stmts:
            conn.execute(s)


class PostgresSequenceGuard:
    """Anti-replay de la API, persistente (§9.4 aplicado al transporte).

    Acepta un (credencial, secuencia) solo la primera vez que lo ve; no
    exige orden. El PRIMARY KEY hace atómica la decisión entre procesos.
    """

    def __init__(self, store: PostgresEventStore, retention_s: float = 900.0):
        self._pool = store._pool
        self._retention_s = retention_s
        self._purge_every = min(60.0, retention_s)
        self._last_purge = time.monotonic()

    def check_and_advance(self, key: str, seq: int) -> bool:
        with self._pool.connection() as conn:
            cur = conn.execute(
                "INSERT INTO vex_api_nonce (k, seq) VALUES (%s, %s) "
                "ON CONFLICT (k, seq) DO NOTHING", (key, seq))
            nuevo = cur.rowcount == 1
            t = time.monotonic()
            if t - self._last_purge >= self._purge_every:
                self._last_purge = t
                conn.execute(
                    "DELETE FROM vex_api_nonce "
                    "WHERE seen_at < now() - make_interval(secs => %s::float8)",
                    (self._retention_s,))
        return nuevo