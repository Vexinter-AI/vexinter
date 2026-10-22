from __future__ import annotations
import hashlib
import os
from cryptography.exceptions import InvalidTag
from datetime import datetime
import time 

from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.ed25519 import (Ed25519PrivateKey,
                                                                Ed25519PublicKey)
from cryptography.hazmat.primitives.asymmetric.x25519 import (X25519PrivateKey,
                                                              X25519PublicKey)
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from pydantic import BaseModel

from ..core.crypto import canonical_json
from ..core.events import new_id, now
from .service import b64d, b64e

_KDF_INFO = b"vexinter-envelope-v1"


def sha256_b(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


class MessageHeader(BaseModel):
    """Metadatos autenticados del mensaje (§9.4).

    `sequence` es la ventana anti-replay: monotónica estricta por
    (emisor lógico → receptor lógico).
    """
    message_id: str
    from_agent: str
    from_instance: str
    from_credential: str
    to_agent: str
    task_id: str | None = None         
    execution_id: str | None = None
    ts: datetime
    sequence: int


class Envelope(BaseModel):
    """Sobre firmado y cifrado de extremo a extremo.

    - `body_hash`: sha256 del plaintext (compromiso verificable; no revela
      el contenido porque el hash es resistente a preimagen).
    - `ct_hash`: sha256 del ciphertext, cubierto por la firma → cualquier
      manipulación del ciphertext invalida la firma ANTES de descifrar.
    - `signature`: Ed25519 del emisor sobre header + body_hash + eph_pub +
      nonce + ct_hash ((todo el sobre excepto la propia firma, incluido el ciphertext).
    """
    header: MessageHeader
    body_hash: str
    eph_pub: str        
    nonce: str      
    ct: str            
    ct_hash: str
    signature: str


def signable_material(env: Envelope) -> bytes:
    return canonical_json(env.model_dump(exclude={"signature"})).encode()


def _aad(header: MessageHeader, body_hash: str) -> bytes:
    """Datos autenticados adicionales: el ciphertext queda criptográficamente
    ligado a from/to/seq/message_id/ts/task. Un sobre no puede trasplantarse
    a otro contexto (§9.4)."""
    return canonical_json(
        {"header": header.model_dump(), "body_hash": body_hash}).encode()


class AgentKeyMaterial:
    """Claves del lado del AGENTE (no de la infraestructura).

    La clave privada de firma y la de descifrado viven SOLO aquí (§14).
    Vexinter únicamente conoce las versiones públicas, registradas al
    emitir la credencial.

    Rotación (§9.3): `successor()` genera claves nuevas y conserva las de
    DESCIFRADO anteriores durante un período de gracia, para poder abrir los
    mensajes en vuelo cifrados a la clave vieja. La clave de firma anterior no
    se conserva: desde la rotación se firma con la nueva. Pasada la gracia, la
    clave de descifrado vieja se descarta.
    """

    def __init__(self) -> None:
        self._sign = Ed25519PrivateKey.generate()
        self._enc = X25519PrivateKey.generate()
        self._previous: list[tuple[X25519PrivateKey, float]] = []

    @property
    def signing_pub_b64(self) -> str:
        return b64e(self._sign.public_key().public_bytes_raw())

    @property
    def encryption_pub_b64(self) -> str:
        return b64e(self._enc.public_key().public_bytes_raw())

    def sign(self, data: bytes) -> str:
        return b64e(self._sign.sign(data))

    def successor(self, grace_s: float = 900.0) -> "AgentKeyMaterial":
        """Claves nuevas que heredan, por `grace_s` segundos, las de
        descifrado de esta (y las anteriores que sigan vigentes)."""
        nuevo = AgentKeyMaterial()
        t = time.time()
        nuevo._previous = ([(self._enc, t + grace_s)]
                           + [(k, h) for k, h in self._previous if h > t])
        return nuevo

    def _decryption_keys(self) -> list[X25519PrivateKey]:
        t = time.time()
        self._previous = [(k, h) for k, h in self._previous if h > t]
        return [self._enc] + [k for k, _ in self._previous]

    @staticmethod
    def _open(enc_key: X25519PrivateKey, env: Envelope) -> bytes:
        """Descifrado E2E: ECDH(clave privada, efímera pública) → HKDF → AES-GCM."""
        shared = enc_key.exchange(
            X25519PublicKey.from_public_bytes(b64d(env.eph_pub)))
        key = HKDF(algorithm=hashes.SHA256(), length=32,
                   salt=b64d(env.nonce), info=_KDF_INFO).derive(shared)
        return AESGCM(key).decrypt(b64d(env.nonce), b64d(env.ct),
                                   _aad(env.header, env.body_hash))

    def decrypt_body(self, env: Envelope) -> bytes:
        ultimo: InvalidTag | None = None
        for k in self._decryption_keys():
            try:
                return self._open(k, env)
            except InvalidTag as e:
                ultimo = e
        raise ultimo


def build_envelope_for(recipient_enc_pub_b64: str, *, sender_keys,
                       from_agent: str, from_instance: str, credential_id: str,
                       to_agent: str, plaintext, sequence: int,
                       task_id: str | None = None,
                       execution_id: str | None = None) -> Envelope:
    """Núcleo de construcción: válido embebido o contra el servicio.

    El lado remoto obtiene la clave pública del destinatario por HTTP; la
    privada del emisor nunca sale del cliente (§14).
    """
    pt = plaintext.encode() if isinstance(plaintext, str) else plaintext
    nonce = os.urandom(12)
    eph = X25519PrivateKey.generate()
    shared = eph.exchange(
        X25519PublicKey.from_public_bytes(b64d(recipient_enc_pub_b64)))
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=nonce,
               info=_KDF_INFO).derive(shared)
    body_hash = sha256_b(pt)
    header = MessageHeader(
        message_id=new_id("msg"), from_agent=from_agent,
        from_instance=from_instance, from_credential=credential_id,
        to_agent=to_agent, task_id=task_id, execution_id=execution_id,
        ts=now(), sequence=sequence)
    ct = AESGCM(key).encrypt(nonce, pt, _aad(header, body_hash))
    env = Envelope(header=header, body_hash=body_hash,
                  eph_pub=b64e(eph.public_key().public_bytes_raw()),
                  nonce=b64e(nonce), ct=b64e(ct), ct_hash=sha256_b(ct),
                  signature="")
    env.signature = sender_keys.sign(signable_material(env))
    return env


def build_envelope(*, identity_service, sender_keys, credential_id, to_agent,
                   plaintext, sequence, task_id=None, execution_id=None):
    """Variante embebida: valida la credencial y resuelve la clave pública."""
    cred = identity_service.assert_credential_valid(credential_id)
    enc_pub = identity_service.encryption_pub_for_agent(to_agent)
    return build_envelope_for(enc_pub, sender_keys=sender_keys,
                              from_agent=cred.agent_id,
                              from_instance=cred.instance_id,
                              credential_id=credential_id, to_agent=to_agent,
                              plaintext=plaintext, sequence=sequence,
                              task_id=task_id, execution_id=execution_id)