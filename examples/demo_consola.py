"""Puebla el servicio con estados variados para recorrer la consola (§13).

Requisito previo: demo_distribuido ya ejecutado (consume el falso éxito
inicial de facturación). Genera tres tareas: cumplida, no cumplida con
compensación, y pendiente de decisión humana."""
import os
import sys

from vexinter import Vexinter
from vexinter.core.coordinator import CompensatingSpec, Plan, Step
from vexinter.identity import AgentKeyMaterial
from vexinter.remote import RemoteError

from examples.demo_coordinado import condicion_coordinada

ENDPOINT = os.environ.get("VEXINTER_ENDPOINT", "http://localhost:8000")
ADMIN = os.environ.get("VEXINTER_ADMIN_TOKEN", "demo-admin-token")

PERMISOS_ORQUESTADOR = {
    "crm.create_customer", "billing.create_invoice",
    "notify.send_welcome_email",
    "crm.archive_customer", "billing.void_invoice"}


def _enroll(adm):
    try:
        adm.remote.enroll_agent("orquestador",
                                allowed_tools=PERMISOS_ORQUESTADOR)
    except RemoteError as e:
        print(f"no se pudo registrar 'orquestador': {e}")
        print("si ya existe con permisos incompletos, ejecuta:")
        print("  docker compose down -v && docker compose up --build -d")
        print("y repite demo_distribuido antes de este demo.")
        sys.exit(1)


def _a1(email, nombre, compensable=True):
    return Step(
        id="a1", tool="crm.create_customer",
        args={"name": nombre, "email": email},
        postcondition={"op": "exists", "system": "crm",
                       "query": {"type": "customer",
                                 "where": {"email": email}},
                       "as": "cliente"},
        compensation=(CompensatingSpec(tool="crm.archive_customer",
                                       args_from_result={"customer_id": "id"})
                     if compensable else None))


def _a2():
    return Step(
        id="a2", tool="billing.create_invoice", args={"amount": 100},
        args_from={"customer_id": "a1.data.id"}, depends_on=["a1"],
        postcondition={"op": "exists", "system": "billing",
                       "query": {"type": "invoice",
                                 "where": {"customer_id": {"$ref": "cliente.id"},
                                           "status": "issued"}},
                       "as": "factura"},
        compensation=CompensatingSpec(tool="billing.void_invoice",
                                      args_from_result={"invoice_id": "id"}))


def _a3(depends_on=("a2",)):
    return Step(id="a3", tool="notify.send_welcome_email",
                args_from={"customer_id": "a1.data.id",
                           "email": "a1.data.email"},
                depends_on=list(depends_on))


def _post_recuperacion():
    return {"op": "count", "system": "billing",
            "query": {"type": "invoice",
                      "where": {"customer_id": {"$ref": "steps.a1.data.id"},
                                "status": "issued"}},
            "equals": 0}


def main():
    adm = Vexinter(endpoint=ENDPOINT, admin_token=ADMIN)
    _enroll(adm)
    keys = AgentKeyMaterial()
    inst = adm.remote.spawn_instance("orquestador")
    cred = adm.remote.issue_credential(inst["instance_id"], keys)
    vex = Vexinter(endpoint=ENDPOINT, credentials=cred)

    def tarea(objetivo, nombre, email, plan):
        with vex.task(agent="orquestador", objective=objetivo,
                      condition=condicion_coordinada(),
                      input={"email": email}) as t:
            v = t.run_plan(plan)
            print(f"{objetivo}: {v.status if v else 'sin veredicto'} "
                  f"→ estado {t.state.value} ({t.task_id})")

    # 1) camino feliz → cumplida
    tarea("Alta y factura (feliz)", "Luis", "luis@ejemplo.com",
          Plan(steps=[_a1("luis@ejemplo.com", "Luis"), _a2()],
               post_recovery_condition=_post_recuperacion()))

    # 2) notificación fallida → compensación backward → no_cumplida
    tarea("Alta, factura y bienvenida (compensación)", "Eva", "eva@ejemplo.com",
          Plan(steps=[_a1("eva@ejemplo.com", "Eva"), _a2(), _a3()],
               post_recovery_condition=_post_recuperacion()))

    tarea("Alta y bienvenida (decisión humana)", "Sofía", "sofia@ejemplo.com",
          Plan(steps=[_a1("sofia@ejemplo.com", "Sofía", compensable=False),
                      _a3(depends_on=("a1",))]))

    print("\nConsola: http://localhost:8000/console/login "
          "(token: el valor de VEXINTER_ADMIN_TOKEN)")


if __name__ == "__main__":
    main()