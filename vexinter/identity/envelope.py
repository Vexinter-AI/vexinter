from __future__ import annotations

import hashlib
import os
import time
from datetime import datetime

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives import hashes
from cryptography.hazmat.primitives.asymmetric.mlkem import (
    MLKEM768PublicKey,
)
from cryptography.hazmat.primitives.asymmetric.x25519 import (
    X25519PrivateKey,
    X25519PublicKey,
)
from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.hkdf import HKDF
from pydantic import BaseModel

from ..core.crypto import canonical_json
from ..core.events import new_id, now
from .pqc import (
    decode_key_blob,
    encode_key_blob,
    generate_kem_keys,
    generate_signing_keys,
    private_bytes,
    private_key_from_bytes,
    public_bytes,
    sign_with,
)
from .service import b64d, b64e

_KDF_INFO = b"vexinter-envelope-v1"


def sha256_b(b: bytes) -> str:
    return hashlib.sha256(b).hexdigest()


class MessageHeader(BaseModel):
    """Authenticated message metadata.

    `sequence` is the anti-replay window: strictly monotonic per
    (logical sender → logical recipient).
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
    """End-to-end signed and encrypted envelope.

    - `body_hash`: sha256 of the plaintext (verifiable commitment; does not
      reveal the content because the hash is preimage resistant).
    - `ct_hash`: sha256 of the ciphertext, covered by the signature → any
      manipulation of the ciphertext invalidates the signature BEFORE
      decrypting.
    - `signature`: sender's Ed25519 over header + body_hash + eph_pub +
      nonce + ct_hash (the whole envelope except the signature itself,
      including the ciphertext).
    """
    header: MessageHeader
    body_hash: str
    eph_pub: str        
    nonce: str      
    ct: str            
    ct_hash: str
    signature: str
    # Post-quantum extensions (absent on classical envelopes):
    # `kem_ct` is the ML-KEM-768 encapsulation ciphertext and
    # `pq_signature` the ML-DSA-65 signature. Both are covered by
    # signable_material/ct_hash like every other field.
    kem_ct: str | None = None
    pq_signature: str | None = None


def signable_material(env: Envelope) -> bytes:
    return canonical_json(env.model_dump(
        exclude={"signature", "pq_signature"})).encode()


def _aad(header: MessageHeader, body_hash: str) -> bytes:
    """Additional authenticated data: the ciphertext is cryptographically
    bound to from/to/seq/message_id/ts/task. An envelope cannot be
    transplanted to another context."""
    return canonical_json(
        {"header": header.model_dump(), "body_hash": body_hash}).encode()


class AgentKeyMaterial:
    """AGENT-side keys (not infrastructure keys).

    The signing private key and the decryption key live ONLY here.
    Vexinter only knows the public versions, registered when the credential
    is issued.

    Rotation: `successor` generates new keys and retains the
    previous DECRYPTION keys for a grace period, so that messages in flight
    encrypted to the old key can still be opened. The previous signing key
    is not retained: after rotation, signing uses the new one. Once the
    grace period ends, the old decryption key is discarded.
    """

    def __init__(self, pqc: bool = True) -> None:
        self._sign_keys = generate_signing_keys(pqc)
        self._enc_keys = generate_kem_keys(pqc)
        self._previous: list[tuple[dict, float]] = []

    @property
    def _has_pqc(self) -> bool:
        return "mldsa65" in self._sign_keys

    @property
    def signing_pub_b64(self) -> str:
        return encode_key_blob(
            {alg: public_bytes(k) for alg, k in self._sign_keys.items()},
            "signing")

    @property
    def encryption_pub_b64(self) -> str:
        return encode_key_blob(
            {alg: public_bytes(k) for alg, k in self._enc_keys.items()},
            "kem")

    @property
    def signing_priv_b64(self) -> str:
        """Signing private keys in base64 (local persistence only)."""
        return encode_key_blob(
            {alg: private_bytes(k) for alg, k in self._sign_keys.items()},
            "signing")

    @property
    def encryption_priv_b64(self) -> str:
        """Decryption private keys in base64 (local persistence only)."""
        return encode_key_blob(
            {alg: private_bytes(k) for alg, k in self._enc_keys.items()},
            "kem")

    @classmethod
    def from_private_b64(cls, signing_priv_b64: str,
                         encryption_priv_b64: str,
                         previous: list[dict] | None = None
                         ) -> AgentKeyMaterial:
        """Restores keys from their serialized form (e.g. IdentityPersistence).

        `previous` carries the grace-period decryption keys as
        [{"key": <b64>, "expires_at": <epoch>}]; expired entries are
        dropped on load, same as _decryption_keys() does at runtime.
        Both raw (legacy classical) and versioned JSON key blobs are
        accepted.
        """
        km = cls.__new__(cls)
        km._sign_keys = {
            alg: private_key_from_bytes(alg, raw)
            for alg, raw in decode_key_blob(
                signing_priv_b64, "signing").items()}
        km._enc_keys = {
            alg: private_key_from_bytes(alg, raw)
            for alg, raw in decode_key_blob(
                encryption_priv_b64, "kem").items()}
        km._previous = []
        t = time.time()
        for item in previous or []:
            try:
                keys = {
                    alg: private_key_from_bytes(alg, raw)
                    for alg, raw in decode_key_blob(
                        item["key"], "kem").items()}
                exp = float(item["expires_at"])
            except Exception as e:  # noqa: BLE001 - corrupt entry: skip it
                import logging
                logging.getLogger(__name__).debug(
                    "skipping corrupt previous key entry: %s", e)
                continue
            if exp > t:
                km._previous.append((keys, exp))
        return km

    def previous_keys_serialized(self) -> list[dict]:
        """Grace-period decryption keys in persistable form."""
        return [{
            "key": encode_key_blob(
                {alg: private_bytes(k) for alg, k in keys.items()}, "kem"),
            "expires_at": h,
        } for keys, h in self._previous]

    def sign(self, data: bytes) -> str:
        """Classical (Ed25519) signature, kept for API request auth."""
        return b64e(self._sign_keys["ed25519"].sign(data))

    def sign_all(self, data: bytes) -> dict[str, str]:
        """Signs `data` with every signing key present, b64 per alg."""
        return sign_with(self._sign_keys, data)

    def successor(self, grace_s: float = 900.0) -> AgentKeyMaterial:
        """New keys that inherit, for `grace_s` seconds, the decryption keys
        of this one (and any previous ones still valid)."""
        rotated = AgentKeyMaterial(pqc=self._has_pqc)
        t = time.time()
        rotated._previous = ([(dict(self._enc_keys), t + grace_s)]
                           + [(k, h) for k, h in self._previous if h > t])
        return rotated

    def _decryption_keys(self) -> list[dict]:
        t = time.time()
        self._previous = [(k, h) for k, h in self._previous if h > t]
        return [self._enc_keys] + [k for k, _ in self._previous]

    @staticmethod
    def _open(enc_keys: dict, env: Envelope) -> bytes:
        """E2E decryption: ECDH + optional ML-KEM decapsulation → HKDF
        over the concatenated shared secrets → AES-GCM."""
        shared = enc_keys["x25519"].exchange(
            X25519PublicKey.from_public_bytes(b64d(env.eph_pub)))
        if env.kem_ct:
            if "mlkem768" not in enc_keys:
                raise InvalidTag("envelope requires ML-KEM-768 key")
            shared += enc_keys["mlkem768"].decapsulate(b64d(env.kem_ct))
        key = HKDF(algorithm=hashes.SHA256(), length=32,
                   salt=b64d(env.nonce), info=_KDF_INFO).derive(shared)
        return AESGCM(key).decrypt(b64d(env.nonce), b64d(env.ct),
                                   _aad(env.header, env.body_hash))

    def decrypt_body(self, env: Envelope) -> bytes:
        last_err: Exception | None = None
        for k in self._decryption_keys():
            try:
                return self._open(k, env)
            except (InvalidTag, ValueError, KeyError) as e:
                last_err = e
        if last_err is None:
            raise InvalidTag("no decryption keys")
        raise last_err


def build_envelope_for(recipient_enc_pub_b64: str, *, sender_keys,
                       from_agent: str, from_instance: str, credential_id: str,
                       to_agent: str, plaintext, sequence: int,
                       task_id: str | None = None,
                       execution_id: str | None = None,
                       ts: datetime | None = None) -> Envelope:
    """Core construction: valid embedded or against the service.

    The remote side obtains the recipient's public key over HTTP; the
    sender's private key never leaves the client.
    """
    pt = plaintext.encode() if isinstance(plaintext, str) else plaintext
    nonce = os.urandom(12)
    recipient_kem = decode_key_blob(recipient_enc_pub_b64, "kem")
    eph = X25519PrivateKey.generate()
    shared = eph.exchange(
        X25519PublicKey.from_public_bytes(recipient_kem["x25519"]))
    kem_ct: str | None = None
    if "mlkem768" in recipient_kem:
        # Hybrid KEM: ML-KEM-768 encapsulation adds a PQ shared secret
        # on top of X25519 ECDH; the HKDF input is their concatenation.
        ss_pq, ct_pq = MLKEM768PublicKey.from_public_bytes(
            recipient_kem["mlkem768"]).encapsulate()
        shared += ss_pq
        kem_ct = b64e(ct_pq)
    key = HKDF(algorithm=hashes.SHA256(), length=32, salt=nonce,
               info=_KDF_INFO).derive(shared)
    body_hash = sha256_b(pt)
    header = MessageHeader(
        message_id=new_id("msg"), from_agent=from_agent,
        from_instance=from_instance, from_credential=credential_id,
        to_agent=to_agent, task_id=task_id, execution_id=execution_id,
        ts=ts or now(), sequence=sequence)
    ct = AESGCM(key).encrypt(nonce, pt, _aad(header, body_hash))
    env = Envelope(header=header, body_hash=body_hash,
                  eph_pub=b64e(eph.public_key().public_bytes_raw()),
                  nonce=b64e(nonce), ct=b64e(ct), ct_hash=sha256_b(ct),
                  signature="", kem_ct=kem_ct)
    sigs = sender_keys.sign_all(signable_material(env))
    env.signature = sigs["ed25519"]
    env.pq_signature = sigs.get("mldsa65")
    return env


def build_envelope(*, identity_service, sender_keys, credential_id, to_agent,
                   plaintext, sequence, task_id=None, execution_id=None):
    """Embedded variant: validates the credential and resolves the public key."""
    cred = identity_service.assert_credential_valid(credential_id)
    enc_pub = identity_service.encryption_pub_for_agent(to_agent)
    return build_envelope_for(enc_pub, sender_keys=sender_keys,
                              from_agent=cred.agent_id,
                              from_instance=cred.instance_id,
                              credential_id=credential_id, to_agent=to_agent,
                              plaintext=plaintext, sequence=sequence,
                              task_id=task_id, execution_id=execution_id)