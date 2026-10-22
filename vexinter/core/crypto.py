from __future__ import annotations
import hashlib
import json
from datetime import datetime, timezone

GENESIS = "0" * 64


def _json_default(o):
    if isinstance(o, datetime):
        return o.astimezone(timezone.utc).isoformat()
    raise TypeError(f"no serializable de forma determinista: {type(o)!r}")


def canonical_json(obj) -> str:
    """Serialización canónica: claves ordenadas, sin espacios."""
    return json.dumps(obj, sort_keys=True, separators=(",", ":"),
                      ensure_ascii=False, default=_json_default)


def sha256_hex(s: str) -> str:
    return hashlib.sha256(s.encode("utf-8")).hexdigest()


def hash_payload(payload) -> str:
    """Huella del contenido (§3.1). None se trata como dict vacío."""
    return sha256_hex(canonical_json(payload if payload is not None else {}))