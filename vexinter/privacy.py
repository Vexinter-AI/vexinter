"""Privacidad (§16): cifrado por ejecución y borrado criptográfico.

El registro es append-only y encadenado por hash, así que un contenido no se
puede "editar" para borrarlo. En su lugar, el contenido personal de cada
acontecimiento se cifra con una clave propia de la EJECUCIÓN, ANTES de entrar
al registro; la cadena de hash cubre el texto cifrado. Borrar una ejecución es
destruir su clave: el contenido deja de poder leerse y la cadena sigue
verificando.

Qué se cifra: los campos de CAMPOS_PERSONALES. Todo lo demás (tipos de
acontecimiento, herramientas, veredictos, estados, relaciones, tiempos y los
hashes de lo observado) queda a la vista. Ver los límites en el informe: los
hashes derivados del contenido, las notas de motivo de recuperación, los
encabezados de mensajes y el conocimiento compartido de la memoria NO están
cubiertos, y nada de esto alcanza a los sistemas externos ni a los respaldos
que conserven una clave.

Desactivado por defecto: se activa envolviendo el registro (o con
VEXINTER_KEYRING_DIR en el servicio).
"""
from __future__ import annotations

import base64
import hashlib
import json
import os
import threading
from datetime import datetime, timezone
from pathlib import Path

from cryptography.exceptions import InvalidTag
from cryptography.hazmat.primitives.ciphers.aead import AESGCM

from .core.crypto import canonical_json
from .core.events import Event, EventDraft, EventType

_V = 1

CAMPOS_PERSONALES: dict[str, tuple[str, ...]] = {
    EventType.TASK_CREATED.value: ("objective", "input", "condition"),
    EventType.TOOL_INVOKED.value: ("args",),
    EventType.TOOL_RETURNED.value: ("data", "error"),
    EventType.STATE_OBSERVED.value: ("observed", "query"),
    EventType.VERIFIER_VERDICT.value: ("checks",),
    EventType.MEMORY_UPDATED.value: ("episode",),
}


def _b64e(b: bytes) -> str:
    return base64.b64encode(b).decode()


def _b64d(s: str) -> bytes:
    return base64.b64decode(s.encode())


class InMemoryKeyRing:
    """Llavero en memoria (pruebas y uso embebido): las claves se pierden al
    terminar el proceso."""

    def __init__(self) -> None:
        self._keys: dict[str, bytes] = {}
        self._borradas: set[str] = set()
        self._lock = threading.Lock()

    def get(self, execution_id: str) -> bytes | None:
        return self._keys.get(execution_id)

    def get_or_create(self, execution_id: str) -> bytes | None:
        """None si la ejecución fue borrada: no se vuelve a cifrar con otra
        clave."""
        with self._lock:
            if execution_id in self._borradas:
                return None
            k = self._keys.get(execution_id)
            if k is None:
                k = self._keys[execution_id] = os.urandom(32)
            return k

    def destroy(self, execution_id: str) -> bool:
        with self._lock:
            existia = self._keys.pop(execution_id, None) is not None
            self._borradas.add(execution_id)
            return existia

    def is_erased(self, execution_id: str) -> bool:
        return execution_id in self._borradas


class FileKeyRing:
    """Llavero en archivos: una clave por ejecución, FUERA del registro.

    El directorio tiene que estar en un volumen distinto del de la base de
    datos y NO formar parte de sus respaldos: si un respaldo conserva el
    registro y la clave, el borrado no sirve. Destruir una clave sobrescribe
    el archivo y lo elimina (mejor esfuerzo: un sistema de archivos con
    journal o un SSD no garantizan el borrado físico) y deja una marca
    '.erased' que impide crear otra clave para esa ejecución.
    """

    def __init__(self, directory) -> None:
        self._dir = Path(directory)
        self._dir.mkdir(parents=True, exist_ok=True)
        self._cache: dict[str, bytes] = {}
        self._lock = threading.Lock()

    def _base(self, execution_id: str) -> Path:
        return self._dir / hashlib.sha256(
            execution_id.encode()).hexdigest()[:40]

    def _key_path(self, execution_id: str) -> Path:
        return self._base(execution_id).with_suffix(".key")

    def is_erased(self, execution_id: str) -> bool:
        return self._base(execution_id).with_suffix(".erased").exists()

    def get(self, execution_id: str) -> bytes | None:
        with self._lock:
            if execution_id in self._cache:
                return self._cache[execution_id]
            if self.is_erased(execution_id):
                return None
            p = self._key_path(execution_id)
            if p.exists():
                k = p.read_bytes()
                self._cache[execution_id] = k
                return k
            return None

    def get_or_create(self, execution_id: str) -> bytes | None:
        with self._lock:
            if self.is_erased(execution_id):
                return None
            if execution_id in self._cache:
                return self._cache[execution_id]
            p = self._key_path(execution_id)
            k = os.urandom(32)
            try:
                with open(p, "xb") as f:
                    f.write(k)
            except FileExistsError:
                k = p.read_bytes()
            self._cache[execution_id] = k
            return k

    def destroy(self, execution_id: str) -> bool:
        with self._lock:
            p = self._key_path(execution_id)
            existia = p.exists()
            if existia:
                try:
                    p.write_bytes(b"\x00" * 32)       # mejor esfuerzo
                finally:
                    p.unlink()
            self._base(execution_id).with_suffix(".erased").write_text(
                datetime.now(timezone.utc).isoformat())
            self._cache.pop(execution_id, None)
            return existia


def _aad(execution_id: str, tipo: str, campos) -> bytes:
    """El texto cifrado queda ligado a su ejecución, su tipo y sus campos: un
    bloque no se puede trasplantar a otro acontecimiento."""
    return canonical_json({"v": _V, "execution_id": execution_id,
                           "type": tipo, "campos": sorted(campos)}).encode()


class PrivacyStore:
    """Envoltorio de cualquier registro con la misma interfaz (append, get,
    query, verify_chain, take_checkpoint, head...). Todo lo que no es de
    privacidad se delega en el registro interno."""

    def __init__(self, inner, keyring) -> None:
        self._inner = inner
        self._ring = keyring

    def __getattr__(self, name):
        return getattr(self._inner, name)

    # -- escritura ----------------------------------------------------------
    def _cifrar(self, draft: EventDraft) -> EventDraft:
        campos = CAMPOS_PERSONALES.get(draft.type.value)
        if (not campos or not isinstance(draft.payload, dict)
                or not draft.execution_id):
            return draft
        presentes = [c for c in campos if c in draft.payload]
        if not presentes:
            return draft
        plano = {c: draft.payload[c] for c in presentes}
        resto = {k: v for k, v in draft.payload.items()
                 if k not in presentes and k not in ("_enc", "_redactado")}
        clave = self._ring.get_or_create(draft.execution_id)
        if clave is None:           # ejecución borrada: el contenido se descarta
            resto["_redactado"] = sorted(presentes)
        else:
            nonce = os.urandom(12)
            ct = AESGCM(clave).encrypt(
                nonce, canonical_json(plano).encode(),
                _aad(draft.execution_id, draft.type.value, presentes))
            resto["_enc"] = {"v": _V, "campos": sorted(presentes),
                             "n": _b64e(nonce), "ct": _b64e(ct)}
        return draft.model_copy(update={"payload": resto})

    def append(self, draft: EventDraft, stream: str) -> Event:
        return self._descifrar(self._inner.append(self._cifrar(draft), stream))

    # -- lectura ------------------------------------------------------------
    def _descifrar(self, ev: Event) -> Event:
        p = ev.payload
        if not isinstance(p, dict) or "_enc" not in p:
            return ev
        enc = p["_enc"] if isinstance(p["_enc"], dict) else {}
        campos = list(enc.get("campos", []))
        resto = {k: v for k, v in p.items() if k != "_enc"}
        clave = self._ring.get(ev.execution_id) if ev.execution_id else None
        if clave is None:
            resto["_redactado"] = campos
        else:
            try:
                plano = json.loads(AESGCM(clave).decrypt(
                    _b64d(enc["n"]), _b64d(enc["ct"]),
                    _aad(ev.execution_id, ev.type.value, campos)))
                resto.update(plano)
            except (InvalidTag, ValueError, KeyError, TypeError):
                resto["_redactado"] = campos       # ilegible: no se rompe
        return ev.model_copy(update={"payload": resto})

    def get(self, event_id: str):
        ev = self._inner.get(event_id)
        return self._descifrar(ev) if ev is not None else None

    def query(self, q=None):
        return [self._descifrar(e) for e in self._inner.query(q)]

    # -- borrado ------------------------------------------------------------
    def is_erased(self, execution_id: str) -> bool:
        return self._ring.is_erased(execution_id)

    def erase(self, execution_id: str, reason: str = "",
              requested_by: str = "") -> bool:
        """Destruye la clave de la ejecución. Devuelve True si había clave."""
        existia = self._ring.destroy(execution_id)
        self._inner.append(EventDraft(
            type=EventType.PRIVACY_ERASED,
            payload={"execution_id": execution_id, "reason": reason,
                     "requested_by": requested_by, "had_key": existia}),
            stream="privacy")
        return existia