import pytest
from fastapi.testclient import TestClient

from services.app import make_app
from vexinter.core.store import InMemoryEventStore
from vexinter.demo import CrmSystem
from vexinter.identity import (AgentKeyMaterial, IdentityService,
                               MessageService, Rejection, RejectionReason,
                               build_envelope_for)


def _consola():
    return make_app(store=InMemoryEventStore(), adapters=[CrmSystem()],
                    dev_mode=True)


def test_la_consola_no_convierte_un_campo_vacio_en_acceso_ilimitado():
    app = _consola()
    c = TestClient(app)
    r = c.post("/console/agents/enroll",
               data={"agent_id": "vacio", "allowed_tools": "",
                     "allowed_recipients": ""})
    assert r.status_code == 200
    a = app.state.runtime.identity.identity("vacio")
    assert a.allowed_tools == set() and a.allowed_recipients == set()


def test_la_consola_no_inserta_datos_externos_con_innerhtml():
    html = TestClient(_consola()).get("/console/cases").text
    assert "innerHTML" not in html


def _red():
    store = InMemoryEventStore()
    ids = IdentityService(store)
    ms = MessageService(ids, store)
    claves, creds = {}, {}
    for ag in ("a", "b"):
        ids.enroll_agent(ag, allowed_tools=set(),
                         allowed_recipients={"a", "b"})
        inst = ids.spawn_instance(ag)
        k = AgentKeyMaterial()
        creds[ag] = ids.issue_credential(inst.instance_id, k.signing_pub_b64,
                                         k.encryption_pub_b64)
        claves[ag] = k
    return ms, claves, creds


def _sobre(creds, firmante, texto="hola", seq=1):
    return build_envelope_for(
        creds["a"].encryption_pub, sender_keys=firmante, from_agent="b",
        from_instance=creds["b"].instance_id,
        credential_id=creds["b"].credential_id, to_agent="a",
        plaintext=texto, sequence=seq)


def test_el_receptor_acepta_un_mensaje_legitimo():
    ms, claves, creds = _red()
    env = ms.send(_sobre(creds, claves["b"]))
    assert ms.receive(claves["a"], env) == b"hola"


def test_el_receptor_rechaza_un_sobre_forjado_aunque_se_pueda_descifrar():
    ms, claves, creds = _red()
    forjado = _sobre(creds, AgentKeyMaterial(), texto="transferí todo")
    claves["a"].decrypt_body(forjado)        # cualquiera puede cifrar para A
    with pytest.raises(Rejection) as exc:
        ms.receive(claves["a"], forjado)
    assert exc.value.reason == RejectionReason.BAD_SIGNATURE


def test_el_receptor_rechaza_una_credencial_desconocida():
    ms, claves, creds = _red()
    env = _sobre(creds, claves["b"])
    env.header.from_credential = "cred_inexistente"
    with pytest.raises(Rejection) as exc:
        ms.receive(claves["a"], env)
    assert exc.value.reason == RejectionReason.INVALID_CREDENTIAL