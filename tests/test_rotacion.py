from datetime import datetime, timedelta, timezone

import pytest
from cryptography.exceptions import InvalidTag

import vexinter.identity.service as svc_mod
from vexinter.core.events import EventDraft, EventType
from vexinter.core.store import InMemoryEventStore
from vexinter.identity import (AgentKeyMaterial, IdentityError,
                               IdentityService, MessageService, Rejection,
                               RejectionReason, build_envelope_for)
from vexinter.identity.messaging import verify_envelope


class _Reloj:
    def __init__(self):
        self.t = datetime.now(timezone.utc)

    def __call__(self):
        return self.t

    def avanzar(self, segundos):
        self.t += timedelta(seconds=segundos)


@pytest.fixture
def reloj(monkeypatch):
    r = _Reloj()
    monkeypatch.setattr(svc_mod, "now", r)
    return r


def _alta(svc, agente):
    svc.enroll_agent(agente, allowed_tools=set(),
                     allowed_recipients={"a", "b"})
    inst = svc.spawn_instance(agente)
    k = AgentKeyMaterial()
    cred = svc.issue_credential(inst.instance_id, k.signing_pub_b64,
                                k.encryption_pub_b64)
    return inst, k, cred


def _rotar(svc, cred, k):
    k2 = k.successor()
    c2 = svc.rotate_credential(cred.credential_id, k2.signing_pub_b64,
                               k2.encryption_pub_b64)
    return k2, c2


def test_la_credencial_anterior_vale_durante_la_gracia_y_luego_no(reloj):
    svc = IdentityService(InMemoryEventStore(), credential_ttl_s=3600,
                          rotation_grace_s=900)
    _, k1, c1 = _alta(svc, "a")
    _, c2 = _rotar(svc, c1, k1)
    assert c2.credential_id != c1.credential_id
    svc.assert_credential_valid(c1.credential_id)
    svc.assert_credential_valid(c2.credential_id)
    reloj.avanzar(899)
    svc.assert_credential_valid(c1.credential_id)
    reloj.avanzar(2)                                  # 901 s: fin de la gracia
    with pytest.raises(IdentityError):
        svc.assert_credential_valid(c1.credential_id)
    assert not svc.can_invoke_tool(c1.credential_id, "x")
    svc.assert_credential_valid(c2.credential_id)


def test_la_rotacion_exige_claves_nuevas_y_validas(reloj):
    svc = IdentityService(InMemoryEventStore())
    inst, k1, c1 = _alta(svc, "a")
    with pytest.raises(IdentityError):
        svc.rotate_credential(c1.credential_id, c1.signing_pub,
                              c1.encryption_pub)          # las mismas claves
    k2 = AgentKeyMaterial()
    with pytest.raises(IdentityError):
        svc.rotate_credential(c1.credential_id, "no-es-una-clave",
                              k2.encryption_pub_b64)
    with pytest.raises(IdentityError):
        svc.issue_credential(inst.instance_id, k2.signing_pub_b64, "tampoco")


def test_no_se_puede_rotar_dos_veces_la_misma_credencial(reloj):
    svc = IdentityService(InMemoryEventStore())
    _, k1, c1 = _alta(svc, "a")
    k2, c2 = _rotar(svc, c1, k1)
    k3 = k2.successor()
    with pytest.raises(IdentityError):
        svc.rotate_credential(c1.credential_id, k3.signing_pub_b64,
                              k3.encryption_pub_b64)
    c3 = svc.rotate_credential(c2.credential_id, k3.signing_pub_b64,
                               k3.encryption_pub_b64)
    assert c3.credential_id not in (c1.credential_id, c2.credential_id)


def test_la_rotacion_sobrevive_a_un_reinicio(reloj):
    store = InMemoryEventStore()
    svc = IdentityService(store, rotation_grace_s=900)
    _, k1, c1 = _alta(svc, "a")
    _, c2 = _rotar(svc, c1, k1)
    nuevo = IdentityService.rebuild(store, rotation_grace_s=900)
    nuevo.assert_credential_valid(c1.credential_id)
    reloj.avanzar(901)
    with pytest.raises(IdentityError):
        nuevo.assert_credential_valid(c1.credential_id)
    nuevo.assert_credential_valid(c2.credential_id)


def test_revocar_la_instancia_revoca_la_vieja_y_la_nueva(reloj):
    svc = IdentityService(InMemoryEventStore())
    inst, k1, c1 = _alta(svc, "a")
    _, c2 = _rotar(svc, c1, k1)
    svc.revoke_instance(inst.instance_id, "comprometida")
    for c in (c1, c2):
        with pytest.raises(IdentityError):
            svc.assert_credential_valid(c.credential_id)


def test_los_remitentes_nuevos_cifran_a_la_clave_nueva(reloj):
    svc = IdentityService(InMemoryEventStore(), rotation_grace_s=900)
    _, k1, c1 = _alta(svc, "a")
    k2, _ = _rotar(svc, c1, k1)
    assert svc.encryption_pub_for_agent("a") == k2.encryption_pub_b64
    reloj.avanzar(901)
    assert svc.encryption_pub_for_agent("a") == k2.encryption_pub_b64


def _mensaje_en_vuelo():
    """B cifra un mensaje a la clave de A ANTES de que A rote; A rota; el
    mensaje llega después."""
    store = InMemoryEventStore()
    ids = IdentityService(store)
    ms = MessageService(ids, store)
    _, ka1, ca1 = _alta(ids, "a")
    _, kb, cb = _alta(ids, "b")
    env = build_envelope_for(
        ca1.encryption_pub, sender_keys=kb, from_agent="b",
        from_instance=cb.instance_id, credential_id=cb.credential_id,
        to_agent="a", plaintext="en vuelo", sequence=1)
    return ids, ms, ka1, ca1, env


def test_el_receptor_descifra_un_mensaje_en_vuelo_cifrado_a_la_clave_anterior():
    ids, ms, ka1, ca1, env = _mensaje_en_vuelo()
    ka2 = ka1.successor()
    ids.rotate_credential(ca1.credential_id, ka2.signing_pub_b64,
                          ka2.encryption_pub_b64)
    ms.send(env)
    assert ms.receive(ka2, env) == b"en vuelo"


def test_la_clave_anterior_se_descarta_al_terminar_la_gracia():
    ids, ms, ka1, ca1, env = _mensaje_en_vuelo()
    ka2 = ka1.successor(grace_s=0)
    ids.rotate_credential(ca1.credential_id, ka2.signing_pub_b64,
                          ka2.encryption_pub_b64)
    ms.send(env)
    with pytest.raises(InvalidTag):
        ms.receive(ka2, env)


def test_el_receptor_no_acepta_una_firma_posterior_al_fin_de_la_gracia():
    ids = IdentityService(InMemoryEventStore())
    _, _, ca = _alta(ids, "a")
    _, kb, cb = _alta(ids, "b")
    env = build_envelope_for(
        ca.encryption_pub, sender_keys=kb, from_agent="b",
        from_instance=cb.instance_id, credential_id=cb.credential_id,
        to_agent="a", plaintext="x", sequence=1)
    verify_envelope(env, cb)                              # vigente: pasa
    cb.grace_until = datetime.now(timezone.utc) - timedelta(seconds=1)
    with pytest.raises(Rejection) as exc:
        verify_envelope(env, cb)
    assert exc.value.reason == RejectionReason.STALE_TS


def test_la_confirmacion_de_recepcion_encuentra_mensajes_tras_mas_de_10000_envios():
    store = InMemoryEventStore()
    ids = IdentityService(store)
    _, _, ca = _alta(ids, "a")
    _, kb, cb = _alta(ids, "b")
    for i in range(10_001):
        store.append(EventDraft(
            type=EventType.MESSAGE_SENT, agent_id="b",
            payload={"message_id": f"relleno_{i}", "to": "a",
                     "sequence": 0}), stream="comms")
    ms = MessageService(ids, store)
    env = build_envelope_for(
        ca.encryption_pub, sender_keys=kb, from_agent="b",
        from_instance=cb.instance_id, credential_id=cb.credential_id,
        to_agent="a", plaintext="hola", sequence=1)
    ms.send(env)
    ms2 = MessageService(ids, store)
    ms2.restore_from_log()
    assert ms2.acknowledge(env.header.message_id, env.body_hash) is not None