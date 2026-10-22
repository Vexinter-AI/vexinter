"""El ejemplo del §10 completo contra el servicio desplegado.

    docker compose up --build -d
    pip install -e ".[client]"   # o ya instalado
    python examples/demo_distribuido.py
"""
import json
import os

from vexinter import Vexinter
from vexinter.identity import AgentKeyMaterial, build_envelope_for

ENDPOINT = os.environ.get("VEXINTER_ENDPOINT", "http://localhost:8000")
ADMIN = os.environ.get("VEXINTER_ADMIN_TOKEN", "demo-admin-token")

from examples.demo_identidad import COND, DATOS


def main():
    adm = Vexinter(endpoint=ENDPOINT, admin_token=ADMIN)

    # §10 paso 2: agentes con permisos mínimos (§13.4)
    adm.remote.enroll_agent("agente_a", allowed_tools=set(),
                            allowed_recipients={"agente_b"})
    adm.remote.enroll_agent("agente_b",
                            allowed_tools={"crm.create_customer"})
    adm.remote.enroll_agent("agente_c",
                            allowed_tools={"billing.create_invoice"})

    # claves privadas: SOLO en el cliente (§14)
    keys = {a: AgentKeyMaterial() for a in ("agente_a", "agente_b", "agente_c")}
    creds = {}
    for a in keys:
        inst = adm.remote.spawn_instance(a)
        creds[a] = adm.remote.issue_credential(inst["instance_id"], keys[a])

    vex_a = Vexinter(endpoint=ENDPOINT, credentials=creds["agente_a"])
    vex_b = Vexinter(endpoint=ENDPOINT, credentials=creds["agente_b"])

    with vex_a.task(agent="agente_a",
                    objective="Registrar cliente y emitir factura (distribuido)",
                    condition=COND, input={"email": DATOS["email"]}) as t:
        # paso 4: comunicación segura A → B (§9)
        env = build_envelope_for(
            vex_a.remote.encryption_pub("agente_b"),
            sender_keys=keys["agente_a"], from_agent="agente_a",
            from_instance=creds["agente_a"].instance_id,
            credential_id=creds["agente_a"].credential_id,
            to_agent="agente_b", plaintext=json.dumps(DATOS),
            sequence=vex_a.remote.message_sequence("agente_a", "agente_b"),
            task_id=t.task_id, execution_id=t.execution_id)
        vex_a.remote.message_send(env)
        datos_b = json.loads(vex_b.remote.receive_all(keys["agente_b"])[-1])

        # paso 5: B registra al cliente con SU identidad
        r = t.call_as(creds["agente_b"], "crm.create_customer", datos_b)
        # paso 6: C emite la factura (la primera invocación "miente", §1)
        t.call_as(creds["agente_c"], "billing.create_invoice",
                  {"customer_id": r.id, "amount": 100})

        v = t.verify()                                   # paso 7
        print("verificación inicial:", v.status)
        if v.status != "cumple":
            case = t.recover(failed_tool="billing.create_invoice")  # pasos 8-9
            print("recuperación:", case.status.value)
            print("verificación final:", t.verify().status)
        print("estado:", t.state.value)
        g = t.graph()
        print(f"grafo: {len(g['nodes'])} nodos, {len(g['edges'])} aristas")
        print("cadena íntegra:", t.audit().ok)
        print("métricas:", {k: v for k, v in adm.remote.metrics().items()
                            if k in ("ejecuciones", "falsos_exitos_detectados",
                                     "estados_finales")})
        print("task_id:", t.task_id, "→ úsalo en demo_reinicio.py")


if __name__ == "__main__":
    main()