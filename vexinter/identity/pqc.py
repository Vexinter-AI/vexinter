"""Post-quantum crypto agility for agent identity keys.

Algorithm registry and key-blob codecs shared by envelopes, credentials
and persistence. Public and private key material is encoded as either
the legacy raw base64 of a single classical key (Ed25519/X25519, 32
bytes) or a versioned JSON blob::

    {"v": 1, "keys": {"ed25519": "<b64>", "mldsa65": "<b64>"}}

The legacy form decodes to the single classical algorithm, so existing
credentials, envelopes and persisted keys keep working unchanged.
"""
from __future__ import annotations

import base64
import json
from typing import Any

from cryptography.exceptions import InvalidSignature
from cryptography.hazmat.primitives.asymmetric.ed25519 import (
    Ed25519PrivateKey,
    Ed25519PublicKey,
)
from cryptography.hazmat.primitives.asymmetric.mldsa import (
    MLDSA65PrivateKey,
    MLDSA65PublicKey,
)
from cryptography.hazmat.primitives.asymmetric.mlkem import (
    MLKEM768PrivateKey,
    MLKEM768PublicKey,
)
from cryptography.hazmat.primitives.asymmetric.x25519 import (
    X25519PrivateKey,
    X25519PublicKey,
)

_KEY_BLOB_VERSION = 1

# Signing algorithms a credential may advertise, mapped to the envelope
# field carrying their signature.
SIGNING_ALGS = ("ed25519", "mldsa65")
SIG_FIELD = {"ed25519": "signature", "mldsa65": "pq_signature"}

# Key-establishment algorithms a credential may advertise.
KEM_ALGS = ("x25519", "mlkem768")

# Classical vs post-quantum signing algorithms. SLH-DSA is deliberately
# absent: its signatures are far too large for per-request auth; it is
# reserved for long-lived documents (anchors, licenses) in
# core/external_anchor.py.
CLASSICAL_SIGNING_ALGS = frozenset({"ed25519"})
PQC_SIGNING_ALGS = frozenset(a for a in SIGNING_ALGS
                             if a not in CLASSICAL_SIGNING_ALGS)

_PRIV_TYPES: dict[str, tuple[Any, Any]] = {
    "ed25519": (Ed25519PrivateKey, Ed25519PublicKey),
    "mldsa65": (MLDSA65PrivateKey, MLDSA65PublicKey),
    "x25519": (X25519PrivateKey, X25519PublicKey),
    "mlkem768": (MLKEM768PrivateKey, MLKEM768PublicKey),
}

_ALG_GROUPS = {"signing": SIGNING_ALGS, "kem": KEM_ALGS}


def _b64e(b: bytes) -> str:
    return base64.b64encode(b).decode()


def _b64d(s: str) -> bytes:
    return base64.b64decode(s)


def is_key_blob(value: str) -> bool:
    """True when the value is a versioned JSON key blob rather than a
    legacy raw base64 key."""
    return isinstance(value, str) and value.lstrip().startswith("{")


def decode_key_blob(blob: str, group: str) -> dict[str, bytes]:
    """Decodes a public or private key blob into {alg: raw key bytes}.

    `group` is "signing" or "kem"; it selects the legacy single-key
    algorithm for raw base64 input and validates the advertised set.
    """
    allowed = set(_ALG_GROUPS[group])
    if is_key_blob(blob):
        try:
            doc = json.loads(blob)
        except json.JSONDecodeError as e:
            raise ValueError(f"malformed key blob: {e}") from e
        if doc.get("v") != _KEY_BLOB_VERSION or not isinstance(
                doc.get("keys"), dict):
            raise ValueError("unsupported key blob version")
        keys = doc["keys"]
        unknown = set(keys) - allowed
        if unknown:
            raise ValueError(f"unexpected algorithms: {sorted(unknown)}")
        if not keys:
            raise ValueError("key blob carries no keys")
        return {alg: _b64d(raw) for alg, raw in keys.items()}
    legacy_alg = _ALG_GROUPS[group][0]
    return {legacy_alg: _b64d(blob)}


def encode_key_blob(keys: dict[str, bytes], group: str) -> str:
    """Encodes {alg: raw key bytes} as a key blob. Emits the legacy raw
    base64 form when the set is exactly the single classical algorithm,
    so classical-only material stays readable by older versions."""
    legacy_alg = _ALG_GROUPS[group][0]
    if set(keys) == {legacy_alg}:
        return _b64e(keys[legacy_alg])
    return json.dumps({
        "v": _KEY_BLOB_VERSION,
        "keys": {alg: _b64e(raw) for alg, raw in sorted(keys.items())},
    }, separators=(",", ":"))


def generate_signing_keys(pqc: bool = True) -> dict[str, Any]:
    """Private signing keys by algorithm (ed25519 always, mldsa65 when
    `pqc`)."""
    keys: dict[str, Any] = {"ed25519": Ed25519PrivateKey.generate()}
    if pqc:
        keys["mldsa65"] = MLDSA65PrivateKey.generate()
    return keys


def generate_kem_keys(pqc: bool = True) -> dict[str, Any]:
    """Private key-establishment keys by algorithm (x25519 always,
    mlkem768 when `pqc`)."""
    keys: dict[str, Any] = {"x25519": X25519PrivateKey.generate()}
    if pqc:
        keys["mlkem768"] = MLKEM768PrivateKey.generate()
    return keys


def public_bytes(priv: Any) -> bytes:
    return priv.public_key().public_bytes_raw()


def private_bytes(priv: Any) -> bytes:
    return priv.private_bytes_raw()


def _classical_priv(alg: str):
    return _PRIV_TYPES[alg][0].from_private_bytes


# PQC private keys are seed-based: private_bytes_raw() returns the seed
# and from_seed_bytes() regenerates the full key.
def _seed_priv(alg: str):
    return lambda raw: _PRIV_TYPES[alg][0].from_seed_bytes(raw)


_PRIV_LOADERS = {
    "ed25519": _classical_priv,
    "mldsa65": _seed_priv,
    "x25519": _classical_priv,
    "mlkem768": _seed_priv,
}


def private_key_from_bytes(alg: str, raw: bytes) -> Any:
    return _PRIV_LOADERS[alg](alg)(raw)


def public_key_from_bytes(alg: str, raw: bytes) -> Any:
    return _PRIV_TYPES[alg][1].from_public_bytes(raw)


def sign_with(priv_keys: dict[str, Any], data: bytes) -> dict[str, str]:
    """Signs `data` with every signing key present, b64 per algorithm."""
    return {alg: _b64e(k.sign(data))
            for alg, k in priv_keys.items() if alg in SIGNING_ALGS}


def verify_with(pub_keys: dict[str, bytes], alg: str,
                signature_b64: str, data: bytes) -> None:
    """Verifies one algorithm's signature; raises InvalidSignature or
    ValueError on failure."""
    pub = public_key_from_bytes(alg, pub_keys[alg])
    pub.verify(_b64d(signature_b64), data)


def has_pqc_signing(signing_pub_blob: str) -> bool:
    """True when the advertised signing set includes a non-classical
    (post-quantum) algorithm. Malformed blobs return False."""
    try:
        return bool(
            set(decode_key_blob(signing_pub_blob, "signing"))
            & PQC_SIGNING_ALGS)
    except ValueError:
        return False


def verify_signature_map(signing_pub_blob: str, sig_map: dict,
                         data: bytes) -> None:
    """Verifies a {alg: b64 signature} map against every algorithm the
    credential advertises: same commit-to-all semantics as
    verify_signatures, but the signatures arrive as a plain map (the
    X-Vex-Signatures request header) instead of envelope fields."""
    pub_keys = decode_key_blob(signing_pub_blob, "signing")
    for alg in pub_keys:
        sig_b64 = sig_map.get(alg)
        if not sig_b64:
            raise InvalidSignature(f"missing {alg} signature")
        try:
            verify_with(pub_keys, alg, sig_b64, data)
        except (InvalidSignature, ValueError) as e:
            raise InvalidSignature(f"{alg}: {e}") from e


def signing_sigs_from_envelope(env: Any) -> dict[str, str | None]:
    """Maps signing algorithms to the envelope field carrying each
    signature."""
    return {
        "ed25519": env.signature,
        "mldsa65": getattr(env, "pq_signature", None),
    }


def verify_signatures(env: Any, signing_pub_blob: str,
                      signable: bytes) -> None:
    """Verifies EVERY algorithm the credential advertises: a hybrid
    credential commits to all its signing keys, so an envelope missing
    or failing any of them is rejected. Classical credentials advertise
    ed25519 only and verify exactly as before."""
    pub_keys = decode_key_blob(signing_pub_blob, "signing")
    sigs = signing_sigs_from_envelope(env)
    for alg in pub_keys:
        sig_b64 = sigs.get(alg)
        if not sig_b64:
            raise InvalidSignature(f"missing {alg} signature")
        try:
            verify_with(pub_keys, alg, sig_b64, signable)
        except (InvalidSignature, ValueError) as e:
            raise InvalidSignature(f"{alg}: {e}") from e
