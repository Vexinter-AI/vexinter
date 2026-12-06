"""Hybrid post-quantum envelopes: ML-KEM-768 + ML-DSA-65 alongside the
classical X25519/Ed25519 path, with full backward compatibility for
classical-only keys and envelopes."""
import base64

import pytest
from cryptography.exceptions import InvalidSignature, InvalidTag

from vexinter.identity.envelope import (
    AgentKeyMaterial,
    build_envelope_for,
    signable_material,
)
from vexinter.identity.pqc import (
    decode_key_blob,
    encode_key_blob,
    is_key_blob,
    verify_signatures,
)


def _env(sender_keys, recipient_pub, plaintext="msg", sequence=1):
    return build_envelope_for(
        recipient_pub, sender_keys=sender_keys,
        from_agent="a", from_instance="i", credential_id="c",
        to_agent="b", plaintext=plaintext, sequence=sequence)


def test_hybrid_envelope_roundtrip():
    sender, recipient = AgentKeyMaterial(), AgentKeyMaterial()
    env = _env(sender, recipient.encryption_pub_b64, "secret")
    assert env.kem_ct is not None
    assert env.pq_signature is not None
    assert recipient.decrypt_body(env) == b"secret"


def test_credential_blobs_advertise_both_algorithms():
    km = AgentKeyMaterial()
    sign = decode_key_blob(km.signing_pub_b64, "signing")
    kem = decode_key_blob(km.encryption_pub_b64, "kem")
    assert set(sign) == {"ed25519", "mldsa65"}
    assert set(kem) == {"x25519", "mlkem768"}
    assert len(sign["ed25519"]) == 32
    assert len(sign["mldsa65"]) == 1952
    assert len(kem["x25519"]) == 32
    assert len(kem["mlkem768"]) == 1184


def test_classical_keys_keep_legacy_format():
    km = AgentKeyMaterial(pqc=False)
    assert not is_key_blob(km.signing_pub_b64)
    assert not is_key_blob(km.encryption_pub_b64)
    assert len(base64.b64decode(km.signing_pub_b64)) == 32
    env = _env(km, km.encryption_pub_b64)
    assert env.kem_ct is None and env.pq_signature is None
    assert km.decrypt_body(env) == b"msg"


def test_mixed_pqc_sender_classical_recipient():
    """A hybrid sender can still message a classical-only recipient:
    the recipient's credential advertises ed25519 only, so only that
    signature is required; KEM stays classical because the recipient
    has no ML-KEM key."""
    sender, recipient = AgentKeyMaterial(), AgentKeyMaterial(pqc=False)
    env = _env(sender, recipient.encryption_pub_b64)
    assert env.kem_ct is None           # recipient has no ML-KEM key
    assert env.pq_signature is not None  # sender still dual-signs
    assert recipient.decrypt_body(env) == b"msg"
    verify_signatures(env, sender.signing_pub_b64,
                      signable_material(env))


def test_classical_sender_pqc_recipient_rejected():
    """A classical-only credential cannot satisfy a hybrid credential's
    advertised algorithm set: the missing ML-DSA signature rejects."""
    sender, recipient = AgentKeyMaterial(pqc=False), AgentKeyMaterial()
    env = _env(sender, recipient.encryption_pub_b64)
    # Recipient side would build to the RECIPIENT's advertised sender
    # credential; simulate by verifying against a hybrid signing_pub.
    hybrid_cred_pub = AgentKeyMaterial().signing_pub_b64
    with pytest.raises(InvalidSignature):
        verify_signatures(env, hybrid_cred_pub, signable_material(env))


def test_missing_pq_signature_rejected():
    sender, recipient = AgentKeyMaterial(), AgentKeyMaterial()
    env = _env(sender, recipient.encryption_pub_b64)
    env.pq_signature = None
    with pytest.raises(InvalidSignature):
        verify_signatures(env, sender.signing_pub_b64,
                          signable_material(env))


def test_tampered_kem_ct_fails_decrypt():
    sender, recipient = AgentKeyMaterial(), AgentKeyMaterial()
    env = _env(sender, recipient.encryption_pub_b64, "secret")
    raw = bytearray(base64.b64decode(env.kem_ct))
    raw[0] ^= 0xFF
    env.kem_ct = base64.b64encode(bytes(raw)).decode()
    with pytest.raises((InvalidTag, ValueError)):
        recipient.decrypt_body(env)


def test_persistence_roundtrip_hybrid():
    km = AgentKeyMaterial()
    restored = AgentKeyMaterial.from_private_b64(
        km.signing_priv_b64, km.encryption_priv_b64,
        km.previous_keys_serialized())
    other = AgentKeyMaterial()
    env = _env(other, restored.encryption_pub_b64, "persisted")
    assert restored.decrypt_body(env) == b"persisted"


def test_rotation_keeps_pqc_decryption_grace():
    old, sender = AgentKeyMaterial(), AgentKeyMaterial()
    rotated = old.successor()
    env = _env(sender, old.encryption_pub_b64, "in-flight")
    assert rotated.decrypt_body(env) == b"in-flight"
    # Serialized previous keys survive a restart too.
    restored = AgentKeyMaterial.from_private_b64(
        rotated.signing_priv_b64, rotated.encryption_priv_b64,
        rotated.previous_keys_serialized())
    assert restored.decrypt_body(env) == b"in-flight"


def test_legacy_serialized_keys_still_load():
    """Key material persisted before PQC (raw b64 classical keys)
    restores as classical-only."""
    from cryptography.hazmat.primitives.asymmetric.ed25519 import (
        Ed25519PrivateKey,
    )
    from cryptography.hazmat.primitives.asymmetric.x25519 import (
        X25519PrivateKey,
    )
    sign_b64 = base64.b64encode(
        Ed25519PrivateKey.generate().private_bytes_raw()).decode()
    enc_b64 = base64.b64encode(
        X25519PrivateKey.generate().private_bytes_raw()).decode()
    km = AgentKeyMaterial.from_private_b64(sign_b64, enc_b64)
    assert not km._has_pqc
    assert not is_key_blob(km.signing_pub_b64)


def test_key_blob_codec_roundtrip():
    keys = {"ed25519": b"\x01" * 32, "mldsa65": b"\x02" * 1952}
    blob = encode_key_blob(keys, "signing")
    assert is_key_blob(blob)
    assert decode_key_blob(blob, "signing") == keys
    # Single classical key stays in legacy raw form.
    legacy = encode_key_blob({"ed25519": b"\x01" * 32}, "signing")
    assert not is_key_blob(legacy)
    assert decode_key_blob(legacy, "signing") == {"ed25519": b"\x01" * 32}


def test_malformed_key_blob_rejected():
    with pytest.raises(ValueError):
        decode_key_blob('{"v": 99, "keys": {}}', "signing")
    with pytest.raises(ValueError):
        decode_key_blob('{"v": 1, "keys": {"rsa": "AA=="}}', "signing")
    with pytest.raises(ValueError):
        decode_key_blob("not-base64!!!", "kem")
