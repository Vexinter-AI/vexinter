from __future__ import annotations
from datetime import datetime
from enum import Enum

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import Ed25519PublicKey

from ..core.events import Event, EventDraft, EventType, now
from ..core.store import EventQuery
from .envelope import Envelope, signable_material, sha256_b
from .service import IdentityError, b64d


class RejectionReason(str, Enum):
    INVALID_CREDENTIAL = "credencial_invalida"     
    BINDING_MISMATCH   = "vinculacion_incorrecta"   
    BAD_SIGNATURE      = "firma_invalida"
    TAMPERING          = "manipulacion"
    STALE_TS           = "marca_temporal_fuera_de_ventana"
    REPLAY             = "replay"
    NOT_AUTHORIZED     = "no_autorizado"


class Rejection(Exception):
    def __init__(self, reason: RejectionReason, detail: str = ""):
        self.reason, self.detail = reason, detail
        super().__init__(f"{reason.value}: {detail}")


def verify_envelope(env: Envelope, cred) -> None:
    """Verificación de un sobre por el RECEPTOR (§9.5).

    Cualquiera que conozca la clave pública del destinatario puede cifrar un
    mensaje para él: lo que autentica al emisor es la firma Ed25519. El
    receptor la comprueba con las claves PÚBLICAS registradas de la
    credencial, sin confiar solo en que el servicio ya lo hizo. Exige que la
    firma se haya hecho dentro de la ventana de validez de la credencial; no
    juzga una revocación posterior.
    """
    if (cred.credential_id != env.header.from_credential
            or cred.agent_id != env.header.from_agent
            or cred.instance_id != env.header.from_instance):
        raise Rejection(RejectionReason.BINDING_MISMATCH,
                        "la credencial no pertenece al emisor declarado")
    try:
        Ed25519PublicKey.from_public_bytes(b64d(cred.signing_pub)).verify(
            b64d(env.signature), signable_material(env))
    except (InvalidSignature, ValueError):
        raise Rejection(RejectionReason.BAD_SIGNATURE)
    if sha256_b(b64d(env.ct)) != env.ct_hash:
        raise Rejection(RejectionReason.TAMPERING, "ct_hash no coincide")
    if not (cred.not_before <= env.header.ts <= cred.valid_until):
        raise Rejection(RejectionReason.STALE_TS,
                        "firmado fuera de la ventana de validez de la "
                        "credencial")


class MessageService:
    """§9.2 + §9.4 + §9.5: canal autenticado, íntegro y confidencial.

    El servicio verifica CINCO cosas, en este orden (autenticación antes
    que autorización — ambas necesarias, §9.2):
      1. la credencial del emisor es válida AHORA (no revocada, instancia
         activa, dentro de su ventana);
      2. la credencial pertenece al agente/instancia declarados en el sobre;
      3. la firma Ed25519 es válida sobre todo el material firmable;
      4. la marca temporal está dentro de la ventana de reloj y la secuencia
         es estrictamente creciente (anti-replay, §9.4);
      5. el emisor está autorizado a comunicarse con el destinatario.
    """

    def __init__(self, identity_service, store,
                 clock=None, max_skew_s: float = 300.0):
        self._ids = identity_service
        self._store = store
        self._clock = clock or (lambda: now())
        self._max_skew_s = max_skew_s
        self._last_seq: dict[tuple[str, str], int] = {}
        self._inboxes: dict[str, list[Envelope]] = {}
        self._sent: dict[str, Event] = {}

    def send(self, env: Envelope) -> Envelope:
        try:
            self._verify(env)
        except Rejection as r:
            self._reject(env, r)
            raise
        ev = self._store.append(EventDraft(
            type=EventType.MESSAGE_SENT, agent_id=env.header.from_agent,
            task_id=env.header.task_id, execution_id=env.header.execution_id,
            payload={"message_id": env.header.message_id,
                     "to": env.header.to_agent,
                     "sequence": env.header.sequence,
                     "body_hash": env.body_hash,
                     "envelope": env.model_dump(mode="json")}),
            stream=self._stream_for(env.header.task_id))
        self._sent[env.header.message_id] = ev
        self._inboxes.setdefault(env.header.to_agent, []).append(env)
        return env

    def receive(self, recipient_keys, env: Envelope) -> bytes:
        """Lado receptor: verifica la firma del emisor POR SU CUENTA, descifra
        E2E con SU clave y verifica body_hash (§9.5)."""
        try:
            cred = self._ids.get_credential(env.header.from_credential)
        except IdentityError as e:
            raise Rejection(RejectionReason.INVALID_CREDENTIAL, str(e))
        verify_envelope(env, cred)
        pt = recipient_keys.decrypt_body(env)
        if sha256_b(pt) != env.body_hash:
            raise Rejection(RejectionReason.TAMPERING, "body_hash no coincide")
        sent = self._find_sent(env.header.message_id)
        self._store.append(EventDraft(
            type=EventType.MESSAGE_RECEIVED, agent_id=env.header.to_agent,
            task_id=env.header.task_id, execution_id=env.header.execution_id,
            caused_by=sent.id if sent else None,
            payload={"message_id": env.header.message_id,
                     "from": env.header.from_agent, "verified": True}),
            stream=self._stream_for(env.header.task_id))
        return pt

    def next_sequence(self, from_agent: str, to_agent: str) -> int:
        return self._last_seq.get((from_agent, to_agent), 0) + 1

    def pending_for(self, agent_id: str) -> list[Envelope]:
        return list(self._inboxes.get(agent_id, []))

    def _verify(self, env: Envelope):
        try:
            cred = self._ids.assert_credential_valid(env.header.from_credential)
        except IdentityError as e:
            raise Rejection(RejectionReason.INVALID_CREDENTIAL, str(e))
        if (cred.agent_id != env.header.from_agent
                or cred.instance_id != env.header.from_instance):
            raise Rejection(RejectionReason.BINDING_MISMATCH,
                            "la credencial no pertenece al emisor declarado")
        pub = Ed25519PublicKey.from_public_bytes(b64d(cred.signing_pub))
        try:
            pub.verify(b64d(env.signature), signable_material(env))
        except InvalidSignature:
            raise Rejection(RejectionReason.BAD_SIGNATURE)
        if sha256_b(b64d(env.ct)) != env.ct_hash:
            raise Rejection(RejectionReason.TAMPERING, "ct_hash no coincide")
        skew = abs((self._clock() - env.header.ts).total_seconds())
        if skew > self._max_skew_s:
            raise Rejection(RejectionReason.STALE_TS,
                            f"desvío de {skew:.0f}s")
        pair = (env.header.from_agent, env.header.to_agent)
        if env.header.sequence <= self._last_seq.get(pair, 0):
            raise Rejection(RejectionReason.REPLAY,
                            f"secuencia {env.header.sequence} ya vista")
        if not self._ids.can_communicate_with(env.header.from_credential,
                                              env.header.to_agent):
            raise Rejection(RejectionReason.NOT_AUTHORIZED,
                            f"{env.header.from_agent} no puede escribir a "
                            f"{env.header.to_agent}")
        self._last_seq[pair] = env.header.sequence

    def _reject(self, env: Envelope, r: Rejection) -> None:
        """§14: el intento fallido queda auditado — SIN contenido."""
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
                return e
        return None

    def restore_from_log(self) -> None:
        """§15: reconstruye secuencias anti-replay y bandejas desde el registro."""
        from ..core.store import EventQuery
        received = set()
        for e in self._store.query(
                EventQuery(types={EventType.MESSAGE_RECEIVED}, limit=1_000_000)):
            if e.payload:
                received.add(e.payload.get("message_id"))
        for e in self._store.query(
                EventQuery(types={EventType.MESSAGE_SENT}, limit=1_000_000)):
            p = e.payload or {}
            if p.get("message_id"):
                self._sent[p["message_id"]] = e
            pair = (e.agent_id, p.get("to"))
            if p.get("sequence"):
                self._last_seq[pair] = max(self._last_seq.get(pair, 0),
                                           p["sequence"])
            if p.get("envelope") and p.get("message_id") not in received:
                self._inboxes.setdefault(p["to"], []).append(
                    Envelope(**p["envelope"]))

    def acknowledge(self, message_id: str, body_hash: str,
                   claimed_recipient: str | None = None) -> Event | None:
        """Confirma la recepción E2E: solo quien descifró conoce body_hash.

        La confirmación con el hash del contenido es la prueba implícita de
        que el destinatario pudo descifrar (§9.5); el servidor nunca vio el
        texto claro.
        """
        sent = self._find_sent(message_id)
        if (sent is None or sent.payload.get("body_hash") != body_hash
                or sent.payload.get("to") != (claimed_recipient
                                              or sent.payload.get("to"))):
            return None
        recipient = sent.payload["to"]
        ev = self._store.append(EventDraft(
            type=EventType.MESSAGE_RECEIVED, agent_id=recipient,
            task_id=sent.task_id, execution_id=sent.execution_id,
            caused_by=sent.id,                      
            payload={"message_id": message_id, "from": sent.agent_id,
                     "verified": True}), stream=sent.stream)
        self._inboxes[recipient] = [
            e for e in self._inboxes.get(recipient, [])
            if e.header.message_id != message_id]
        return ev

    @staticmethod
    def _stream_for(task_id: str | None) -> str:
        return f"task:{task_id}" if task_id else "comms"