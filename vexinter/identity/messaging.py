from __future__ import annotations

import threading
from enum import Enum
from typing import Any

from cryptography.exceptions import InvalidSignature

from ..core.events import Event, EventDraft, EventType, now
from ..core.store import EventQuery
from .envelope import Envelope, sha256_b, signable_material
from .pqc import verify_signatures
from .service import IdentityError, b64d

# Bounds for in-memory caches: the log is authoritative, these only
# keep hot state small. Older envelopes remain queryable via events.
_MAX_INBOX_PER_AGENT = 1_000
_MAX_SENT_CACHE = 10_000

class RejectionReason(str, Enum):
    INVALID_CREDENTIAL = "invalid_credential"     
    BINDING_MISMATCH   = "binding_mismatch"   
    BAD_SIGNATURE      = "bad_signature"
    TAMPERING          = "tampering"
    STALE_TS           = "stale_timestamp"
    REPLAY             = "replay"
    NOT_AUTHORIZED     = "not_authorized"


class Rejection(Exception):
    def __init__(self, reason: RejectionReason, detail: str = ""):
        self.reason, self.detail = reason, detail
        super().__init__(f"{reason.value}: {detail}")


def verify_envelope(env: Envelope, cred) -> None:
    """Envelope verification by the RECIPIENT.

    Anyone who knows the recipient's public key can encrypt a message for
    them: what authenticates the sender is the Ed25519 signature. The
    recipient checks it with the credential's registered PUBLIC keys,
    without relying solely on the service having done so. It requires the
    signature to have been made within the credential's validity window;
    it does not judge a later revocation.
    """
    if (cred.credential_id != env.header.from_credential
            or cred.agent_id != env.header.from_agent
            or cred.instance_id != env.header.from_instance):
        raise Rejection(RejectionReason.BINDING_MISMATCH,
                        "the credential does not belong to the declared sender")
    try:
        verify_signatures(env, cred.signing_pub, signable_material(env))
    except (InvalidSignature, ValueError):
        raise Rejection(RejectionReason.BAD_SIGNATURE)
    if sha256_b(b64d(env.ct)) != env.ct_hash:
        raise Rejection(RejectionReason.TAMPERING, "ct_hash does not match")
    if not (cred.not_before <= env.header.ts <= cred.valid_until):
        raise Rejection(RejectionReason.STALE_TS,
                        "signed outside the credential's validity window")


class MessageService:
    """ + +: authenticated, intact and confidential channel.

    The service checks FIVE things, in this order (authentication before
    authorization, both are required):
      1. the sender's credential is valid NOW (not revoked, active
         instance, within its window);
      2. the credential belongs to the agent/instance declared in the
         envelope;
      3. the Ed25519 signature is valid over all signable material;
      4. the timestamp is within the clock window and the sequence is
         strictly increasing (anti-replay);
      5. the sender is authorized to communicate with the recipient.
    """

    def __init__(self, identity_service, store,
                 clock=None, max_skew_s: float = 300.0,
                 sequence_guard=None):
        self._ids = identity_service
        self._store = store
        self._clock = clock or (lambda: now())
        self._max_skew_s = max_skew_s
        self._last_seq: dict[tuple[str, str], int] = {}
        # Optional shared durable guard (e.g. PostgresSequenceGuard):
        # when set, sequence state lives in the database so every
        # replica enforces the same anti-replay floor. None keeps the
        # per-process behavior (single-worker deployments).
        self._seq_guard = sequence_guard
        # Optional tenant resolver for the sequence key: isolates the
        # anti-replay floor per tenant even if agent ids ever collide
        # across tenants. None keeps a single global namespace.
        self._seq_tenant_fn = None
        # Atomic seq+message append when the store supports it
        # (PostgresEventStore.append_with_seq): the anti-replay
        # compare-and-swap and the MESSAGE_SENT event commit in ONE
        # transaction, so a crash can never advance the sequence for a
        # message that was not stored (or vice versa).
        self._atomic_append = getattr(store, "append_with_seq", None)
        self._inboxes: dict[str, list[Envelope]] = {}
        self._sent: dict[str, Event] = {}
        self._received_ids: set[str] = set()
        # Inboxes hydrate lazily per agent and stay bounded: the event log
        # is the source of truth, memory is only a cache.
        self._inbox_loaded: set[str] = set()
        self._hydrate_lock = threading.RLock()
        # Anti-replay state must exist before the service is usable:
        # rebuild it eagerly so a caller can never send/receive against
        # an empty replay cache.
        self.restore_from_log()
        if self._seq_guard is not None:
            self._seed_guard()

    def _seq_key(self, from_agent: str, to_agent: str) -> str:
        tenant = self._seq_tenant(from_agent)
        return f"msgseq|{tenant}|{from_agent}|{to_agent}"

    def set_sequence_guard(self, guard) -> None:
        """Installs (or replaces) the shared sequence guard after
        construction, seeding it from the log-restored state so existing
        pairs keep their floor."""
        self._seq_guard = guard
        if guard is not None:
            self._seed_guard()

    def set_seq_tenant_fn(self, fn) -> None:
        """Installs a resolver ``agent_id -> tenant_id`` used to scope
        the anti-replay sequence key. Called with the SENDER's agent
        id; a missing tenant yields an empty segment (global scope).
        Re-seeds the guard when one is already installed: the seq key
        embeds the tenant, so keys written before this resolver
        existed live under a different namespace."""
        self._seq_tenant_fn = fn
        if self._seq_guard is not None:
            self._seed_guard()

    def _seq_tenant(self, agent_id: str) -> str:
        if self._seq_tenant_fn is None:
            return ""
        try:
            return self._seq_tenant_fn(agent_id) or ""
        except Exception:  # noqa: BLE001 - tenant lookup is best-effort
            return ""

    def _seed_guard(self) -> None:
        for (frm, to), seq in self._last_seq.items():
            self._seq_guard.advance_if_greater(
                self._seq_key(frm, to), seq)

    def send(self, env: Envelope) -> Envelope:
        # When the store can commit the anti-replay compare-and-swap
        # atomically with the MESSAGE_SENT event, the authoritative
        # sequence check moves into the append itself.
        atomic = (self._seq_guard is not None
                  and self._atomic_append is not None)
        try:
            self._verify(env, defer_seq_advance=atomic)
        except Rejection as rej:
            self._reject(env, rej)
            raise
        draft = EventDraft(
            type=EventType.MESSAGE_SENT, agent_id=env.header.from_agent,
            task_id=env.header.task_id, execution_id=env.header.execution_id,
            payload={"message_id": env.header.message_id,
                     "to": env.header.to_agent,
                     "sequence": env.header.sequence,
                     "body_hash": env.body_hash,
                     "envelope": env.model_dump(mode="json")})
        if atomic and self._atomic_append is not None:
            pair = (env.header.from_agent, env.header.to_agent)
            ev = self._atomic_append(
                draft, self._stream_for(env.header.task_id),
                self._seq_key(*pair), env.header.sequence)
            if ev is None:
                rep = Rejection(RejectionReason.REPLAY,
                                f"sequence {env.header.sequence} "
                                "already seen")
                self._reject(env, rep)
                raise rep
            self._last_seq[pair] = max(
                self._last_seq.get(pair, 0), env.header.sequence)
        else:
            ev = self._store.append(
                draft, stream=self._stream_for(env.header.task_id))
        self._sent[env.header.message_id] = ev
        inbox = self._inboxes.setdefault(env.header.to_agent, [])
        inbox.append(env)
        del inbox[:-_MAX_INBOX_PER_AGENT]
        # A live send marks the inbox hydrated: pending_for must not
        # re-scan the log and duplicate it.
        self._inbox_loaded.add(env.header.to_agent)
        if len(self._sent) > _MAX_SENT_CACHE:
            for k in list(self._sent)[:len(self._sent) - _MAX_SENT_CACHE]:
                del self._sent[k]
        return env

    def receive(self, recipient_keys, env: Envelope) -> bytes:
        """Recipient side: verifies the sender's signature ON ITS OWN,
        decrypts E2E with ITS key and verifies body_hash."""
        try:
            return self._receive_inner(recipient_keys, env)
        except Rejection as r:
            self._reject(env, r)
            raise

    def _receive_inner(self, recipient_keys, env: Envelope) -> bytes:
        try:
            cred = self._ids.get_credential(env.header.from_credential)
        except IdentityError as e:
            raise Rejection(RejectionReason.INVALID_CREDENTIAL, str(e))
        verify_envelope(env, cred)
        if env.header.message_id in self._received_ids:
            raise Rejection(RejectionReason.REPLAY,
                            f"message already received: "
                            f"{env.header.message_id}")
        try:
            pt = recipient_keys.decrypt_body(env)
        except Exception as e:
            raise Rejection(RejectionReason.TAMPERING,
                            f"decrypt failed: {type(e).__name__}") from e
        if sha256_b(pt) != env.body_hash:
            raise Rejection(RejectionReason.TAMPERING, "body_hash does not match")
        sent = self._find_sent(env.header.message_id)
        self._store.append(EventDraft(
            type=EventType.MESSAGE_RECEIVED, agent_id=env.header.to_agent,
            task_id=env.header.task_id, execution_id=env.header.execution_id,
            caused_by=sent.id if sent else None,
            payload={"message_id": env.header.message_id,
                     "from": env.header.from_agent, "verified": True}),
            stream=self._stream_for(env.header.task_id))
        self._received_ids.add(env.header.message_id)
        return pt

    def next_sequence(self, from_agent: str, to_agent: str) -> int:
        if self._seq_guard is not None:
            return self._seq_guard.current(
                self._seq_key(from_agent, to_agent)) + 1
        return self._last_seq.get((from_agent, to_agent), 0) + 1

    def pending_for(self, agent_id: str) -> list[Envelope]:
        self._hydrate_inbox(agent_id)
        return list(self._inboxes.get(agent_id, []))

    def _hydrate_inbox(self, agent_id: str) -> None:
        """Loads this agent's pending envelopes from the log once.

        restore_from_log() deliberately skips inbox hydration (it would
        materialize every ciphertext in memory); the first pending_for()
        per agent pays one scan instead."""
        with self._hydrate_lock:
            if agent_id in self._inbox_loaded:
                return
            self._inbox_loaded.add(agent_id)
            self._hydrate_inbox_locked(agent_id)

    def _hydrate_inbox_locked(self, agent_id: str) -> None:
        from ..core.store import EventQuery
        inbox = self._inboxes.setdefault(agent_id, [])
        have = {e.header.message_id for e in inbox}
        for e in self._store.query(
                EventQuery(types={EventType.MESSAGE_SENT},
                           payload_eq={"to": agent_id},
                           limit=1_000_000)):
            p = e.payload or {}
            if (p.get("to") == agent_id and p.get("envelope")
                    and p.get("message_id") not in self._received_ids
                    and p["message_id"] not in have):
                inbox.append(Envelope(**p["envelope"]))
        del inbox[:-_MAX_INBOX_PER_AGENT]

    def _verify(self, env: Envelope, defer_seq_advance: bool = False):
        try:
            cred = self._ids.assert_credential_valid(env.header.from_credential)
        except IdentityError as e:
            raise Rejection(RejectionReason.INVALID_CREDENTIAL, str(e))
        if (cred.agent_id != env.header.from_agent
                or cred.instance_id != env.header.from_instance):
            raise Rejection(RejectionReason.BINDING_MISMATCH,
                            "the credential does not belong to the declared sender")
        try:
            verify_signatures(env, cred.signing_pub, signable_material(env))
        except (InvalidSignature, ValueError):
            raise Rejection(RejectionReason.BAD_SIGNATURE)
        if sha256_b(b64d(env.ct)) != env.ct_hash:
            raise Rejection(RejectionReason.TAMPERING, "ct_hash does not match")
        skew = abs((self._clock() - env.header.ts).total_seconds())
        if skew > self._max_skew_s:
            raise Rejection(RejectionReason.STALE_TS,
                            f"skew of {skew:.0f}s")
        pair = (env.header.from_agent, env.header.to_agent)
        if self._seq_guard is not None:
            # Early check only fixes the rejection reason; the atomic
            # advance at the end of _verify is authoritative.
            if (env.header.sequence
                    <= self._seq_guard.current(self._seq_key(*pair))):
                raise Rejection(RejectionReason.REPLAY,
                                f"sequence {env.header.sequence} "
                                "already seen")
        elif env.header.sequence <= self._last_seq.get(pair, 0):
            raise Rejection(RejectionReason.REPLAY,
                            f"sequence {env.header.sequence} already seen")
        if not self._ids.can_communicate_with(env.header.from_credential,
                                              env.header.to_agent):
            raise Rejection(RejectionReason.NOT_AUTHORIZED,
                            f"{env.header.from_agent} cannot write to "
                            f"{env.header.to_agent}")
        if self._seq_guard is not None and not defer_seq_advance:
            if not self._seq_guard.advance_if_greater(
                    self._seq_key(*pair), env.header.sequence):
                raise Rejection(RejectionReason.REPLAY,
                                f"sequence {env.header.sequence} "
                                "already seen")
        elif self._seq_guard is None:
            self._last_seq[pair] = env.header.sequence

    def _reject(self, env: Envelope, r: Rejection) -> None:
        """ The failed attempt is audited, WITHOUT message content.

        Routing metadata (sender, task, execution) IS recorded: an audit
        event that cannot say who tried to send is useless."""
        self._store.append(EventDraft(
            type=EventType.MESSAGE_REJECTED, agent_id=env.header.from_agent,
            task_id=env.header.task_id, execution_id=env.header.execution_id,
            payload={"message_id": env.header.message_id,
                     "to": env.header.to_agent,
                     "reason": r.reason.value, "detail": r.detail}),
            stream=self._stream_for(env.header.task_id))

    def _find_sent(self, message_id: str) -> Event | None:
        ev = self._sent.get(message_id)
        if ev is not None:
            return ev
        for e in reversed(self._store.query(
                EventQuery(types={EventType.MESSAGE_SENT}, limit=1_000_000))):
            if e.payload and e.payload.get("message_id") == message_id:
                self._sent[message_id] = e
                if len(self._sent) > _MAX_SENT_CACHE:
                    for k in list(self._sent)[:len(self._sent) - _MAX_SENT_CACHE]:
                        del self._sent[k]
                return e
        return None

    def restore_from_log(self) -> None:
        """ Rebuilds anti-replay sequences and inboxes from the log."""
        from ..core.store import EventQuery
        received = set()
        for e in self._store.query(
                EventQuery(types={EventType.MESSAGE_RECEIVED}, limit=1_000_000)):
            if e.payload:
                mid = e.payload.get("message_id")
                if mid:
                    received.add(mid)
        self._received_ids |= received
        for e in self._store.query(
                EventQuery(types={EventType.MESSAGE_SENT}, limit=1_000_000)):
            p = e.payload or {}
            pair = (e.agent_id or "", str(p.get("to") or ""))
            seq = p.get("sequence")
            if isinstance(seq, int) and not isinstance(seq, bool):
                self._last_seq[pair] = max(self._last_seq.get(pair, 0),
                                           seq)
            # Inbox envelopes are NOT restored here: pending_for()
            # hydrates them lazily per agent to bound memory.

    def acknowledge(self, message_id: str, body_hash: str,
                   claimed_recipient: str | None = None) -> Event | None:
        """Confirms E2E receipt: only someone who decrypted knows body_hash.

        The confirmation with the content hash is the implicit proof that
        the recipient could decrypt; the server never saw the
        plaintext.
        """
        sent = self._find_sent(message_id)
        sent_payload: dict[str, Any] = (sent.payload or {}) if sent else {}
        if (sent is None or sent_payload.get("body_hash") != body_hash
                or sent_payload.get("to") != (claimed_recipient
                                              or sent_payload.get("to"))):
            return None
        recipient = sent_payload["to"]
        ev = self._store.append(EventDraft(
            type=EventType.MESSAGE_RECEIVED, agent_id=recipient,
            task_id=sent.task_id, execution_id=sent.execution_id,
            caused_by=sent.id,                      
            payload={"message_id": message_id, "from": sent.agent_id,
                     "verified": True}), stream=sent.stream)
        self._inboxes[recipient] = [
            e for e in self._inboxes.get(recipient, [])
            if e.header.message_id != message_id]
        self._received_ids.add(message_id)
        return ev

    @staticmethod
    def _stream_for(task_id: str | None) -> str:
        return f"task:{task_id}" if task_id else "comms"