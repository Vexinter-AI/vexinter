"""§9 en acción: multiagente autenticado (escenario 7), ataques detectados
(escenario 8) y respuesta a una instancia comprometida (escenario 9, §14)."""
import json

from vexinter import Vexinter
from vexinter.core.tools import AuthorizationError
from vexinter.demo import BillingSystem, CrmSystem
from vexinter.identity import (AgentKeyMaterial, IdentityService, Principal,
                               Rejection, build_envelope)

DATOS = {"name": "Ana", "email": "ana@ejemplo.com"}

COND = {
    "op": "all",
    "args": [
        {"op": "exists", "system": "crm",
         "query": {"type": "customer",
                   "where": {"email": {"$ref": "input.email"}}},
         "as": "cliente"},
        {"op": "exists", "system": "billing",
         "query": {"type": "invoice",
                   "where": {"customer_id": {"$ref": "cliente.id"},
                             "status": "issued"}},
         "as": "factura"},
        {"op": "var_equals",
         "a": {"from": "factura", "path": "customer_id"},
         "b": {"from": "cliente", "path": "id"}},
        {"op": "count", "system": "billing",
         "query": {"type": "invoice",
                   "where": {"customer_id": {"$ref": "cliente.id"},
                             "status": "issued"}},
         "equals": 1},
    ],
}


def _spawn(ids: IdentityService, agent_id: str):
    """Levanta una instancia con sus claves: las privadas NUNCA pasan
    por Vexinter (§14)."""
    keys = AgentKeyMaterial()
    inst = ids.spawn_instance(agent_id)
    cred = ids.issue_credential(inst.instance_id,
                                keys.signing_pub_b64, keys.encryption_pub_b64)
    return keys, inst, cred


def _vex_autenticada():
    vex = Vexinter(embedded=True, adapters=[CrmSystem(), BillingSystem()],
                   authenticated=True)
    ids = vex.identity
    # §10 paso 2 + §14 permisos mínimos:
    ids.enroll_agent("agente_a", allowed_tools=set(),          # solo mensajería
                     allowed_recipients={"agente_b"})
    ids.enroll_agent("agente_b", allowed_tools={"crm.create_customer"},
                     allowed_recipients={"agente_a"})
    ids.enroll_agent("agente_c", allowed_tools={"billing.create_invoice"})
    return vex, ids


def escenario_7():
    print("── Escenario 7: §10 pasos 1-7 con identidades y canal seguro ──")
    vex, ids = _vex_autenticada()
    msgs = vex.messaging
    kA, iA, cA = _spawn(ids, "agente_a")
    kB, iB, cB = _spawn(ids, "agente_b")
    kC, iC, cC = _spawn(ids, "agente_c")

    with vex.task(agent="agente_a",
                  principal=Principal(
                      agent_id="agente_a",
                      instance_id=iA.instance_id,
                      credential_id=cA.credential_id
                  ),
                  objective="Registrar cliente y emitir factura (multiagente)",
                  condition=COND, input={"email": DATOS["email"]}) as t:
        # paso 4 (§10): A → B por comunicación segura
        env = build_envelope(
            identity_service=ids, sender_keys=kA,
            credential_id=cA.credential_id, to_agent="agente_b",
            plaintext=json.dumps(DATOS),
            sequence=msgs.next_sequence("agente_a", "agente_b"),
            task_id=t.task_id, execution_id=t.execution_id)
        msgs.send(env)
        datos_b = json.loads(msgs.receive(kB, env))      # B descifra con SU clave
        # paso 5: B registra al cliente con su identidad (permisos mínimos)
        r = t.call_as(Principal(
                          agent_id="agente_b",
                          instance_id=iB.instance_id,
                          credential_id=cB.credential_id
                      ),
                      "crm.create_customer", datos_b)
        # paso 6: C emite la factura con su identidad
        t.call_as(Principal(
                      agent_id="agente_c",
                      instance_id=iC.instance_id,
                      credential_id=cC.credential_id
                  ),
                  "billing.create_invoice",
                  {"customer_id": r.id, "amount": 100})
        # paso 7: verificación independiente
        v = t.verify()
        print("  veredicto:", v.status, "| estado:", t.state.value)
        g = t.graph()
        print("  mensajes en el grafo:",
              sum(1 for n in g["nodes"] if n["type"].startswith("message")))
        print("  cadena íntegra:", t.audit().ok)


def escenario_8():
    print("── Escenario 8: §9.4 — replay, manipulación, firma inválida ──")
    vex, ids = _vex_autenticada()
    msgs = vex.messaging
    kA, iA, cA = _spawn(ids, "agente_a")
    _spawn(ids, "agente_b")

    env = build_envelope(identity_service=ids, sender_keys=kA,
                         credential_id=cA.credential_id, to_agent="agente_b",
                         plaintext=json.dumps(DATOS),
                         sequence=msgs.next_sequence("agente_a", "agente_b"))
    msgs.send(env)                                       # mensaje legítimo

    from vexinter.identity import b64d, b64e
    for etiqueta, mutar in [
        ("replay del mismo sobre", lambda e: e),
        ("ciphertext manipulado", lambda e: e.model_copy(
            deep=True, update={"ct": b64e(b64d(e.ct) + b"x")})),
        ("firma inválida", lambda e: e.model_copy(
            deep=True, update={"signature": b64e(b"\x00" * 64)})),
    ]:
        try:
            msgs.send(mutar(env))
            print(f"  {etiqueta}: NO DETECTADO (¡error!)")
        except Rejection as r:
            print(f"  {etiqueta}: rechazado ({r.reason.value})")

    # revocación EN VUELO: el sobre se construyó con credencial válida,
    # pero la revocación llega antes del envío
    env2 = build_envelope(identity_service=ids, sender_keys=kA,
                          credential_id=cA.credential_id, to_agent="agente_b",
                          plaintext=json.dumps(DATOS), sequence=2)
    ids.revoke_credential(cA.credential_id, "revocación en vuelo (demo)")
    try:
        msgs.send(env2)
    except Rejection as r:
        print(f"  credencial revocada en vuelo: rechazado ({r.reason.value})")


def escenario_9():
    print("── Escenario 9: §14 — instancia comprometida, agente intacto ──")
    vex, ids = _vex_autenticada()
    kA, iA, cA = _spawn(ids, "agente_a")
    kB, iB, cB = _spawn(ids, "agente_b")
    kC, iC, cC = _spawn(ids, "agente_c")

    with vex.task(agent="agente_a",
                  principal=Principal(
                      agent_id="agente_a",
                      instance_id=iA.instance_id,
                      credential_id=cA.credential_id
                  ),
                  objective="Registrar cliente y emitir factura",
                  condition=COND, input={"email": DATOS["email"]}) as t:
        # la instancia de B se compromete y se revoca EN VIVO
        ids.revoke_instance(iB.instance_id, "instancia comprometida (§14)")
        try:
            t.call_as(Principal(
                          agent_id="agente_b",
                          instance_id=iB.instance_id,
                          credential_id=cB.credential_id
                      ),
                      "crm.create_customer", DATOS)
        except AuthorizationError as e:
            print("  B comprometido, invocación rechazada:", e)
        # el agente LÓGICO sobrevive: una instancia nueva de agente_b opera
        kB2 = AgentKeyMaterial()
        iB2 = ids.spawn_instance("agente_b")
        cB2 = ids.issue_credential(iB2.instance_id, kB2.signing_pub_b64,
                                   kB2.encryption_pub_b64)
        r = t.call_as(Principal(
                          agent_id="agente_b",
                          instance_id=iB2.instance_id,
                          credential_id=cB2.credential_id
                      ),
                      "crm.create_customer", DATOS)
        print("  instancia nueva de agente_b: cliente", r.data["id"])
        t.call_as(Principal(
                      agent_id="agente_c",
                      instance_id=iC.instance_id,
                      credential_id=cC.credential_id
                  ),
                  "billing.create_invoice", {"customer_id": r.id, "amount": 100})
        print("  veredicto:", t.verify().status)
        print("  rechazos auditados:",
              sum(1 for e in t.events() if e.type.value == "tool.rejected"))


if __name__ == "__main__":
    escenario_7(); escenario_8(); escenario_9()