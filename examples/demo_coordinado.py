"""Fallos parciales en flujos multisistema (§7): reintento forward,
compensación backward sin borrar historia, y efecto ambiguo → humano."""
from vexinter import Vexinter
from vexinter.core.coordinator import CompensatingSpec, Plan, Step
from vexinter.demo import BillingSystem, CrmSystem, NotifierSystem

DATOS = {"name": "Ana", "email": "ana@ejemplo.com"}


def condicion_coordinada():
    """La condición global expresa el objetivo de NEGOCIO (§4.2):
    cliente activo + factura EMITIDA + relación correcta + sin duplicados."""
    return {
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
             "b": {"from": "cliente", "path": "id"}},          # §7.1
            {"op": "count", "system": "billing",
             "query": {"type": "invoice",
                       "where": {"customer_id": {"$ref": "cliente.id"},
                                 "status": "issued"}},
             "equals": 1},
        ],
    }


def post_recuperacion():
    """Invariant post-recuperación (§7.3): tras compensar, no debe quedar
    ninguna factura EMITIDA para el cliente de la ejecución."""
    return {
        "op": "count", "system": "billing",
        "query": {"type": "invoice",
                  "where": {"customer_id": {"$ref": "steps.a1.data.id"},
                            "status": "issued"}},
        "equals": 0,
    }


def _paso_cliente():
    return Step(
        id="a1", tool="crm.create_customer", args=DATOS,
        postcondition={"op": "exists", "system": "crm",
                       "query": {"type": "customer",
                                 "where": {"email": {"$ref": "input.email"}}},
                       "as": "cliente"},
        compensation=CompensatingSpec(tool="crm.archive_customer",
                                     args_from_result={"customer_id": "id"}))


def _paso_factura():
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


def plan_2pasos() -> Plan:
    return Plan(steps=[_paso_cliente(), _paso_factura()],
                post_recovery_condition=post_recuperacion())


def plan_3pasos() -> Plan:
    return Plan(steps=[_paso_cliente(), _paso_factura(),
                       Step(id="a3", tool="notify.send_welcome_email",
                            args_from={"customer_id": "a1.data.id",
                                       "email": "a1.data.email"},
                            depends_on=["a2"])],
                post_recovery_condition=post_recuperacion())


def _vex(*adapters):
    return Vexinter(embedded=True, adapters=list(adapters))


def escenario_4():
    print("── Escenario 4: falso éxito en un paso → reintento FORWARD (§5.2, §7.3) ──")
    vex = _vex(CrmSystem(), BillingSystem(fail_first=1))
    with vex.task(agent="orquestador",
                  objective="Alta de cliente y factura (plan coordinado)",
                  condition=condicion_coordinada(),
                  input={"email": DATOS["email"]}) as t:
        v = t.run_plan(plan_2pasos())
        print("  veredicto:", v.status)            
        print("  estado:   ", t.state.value)       
        print("  cadena íntegra:", t.audit().ok)


def escenario_5():
    print("── Escenario 5: fallo posterior → compensación BACKWARD (§7.3) ──")
    crm, billing = CrmSystem(), BillingSystem()
    vex = _vex(crm, billing, NotifierSystem())
    with vex.task(agent="orquestador",
                  objective="Alta, factura y bienvenida (plan coordinado)",
                  condition=condicion_coordinada(),
                  input={"email": DATOS["email"]}) as t:
        v = t.run_plan(plan_3pasos())
        print("  veredicto:", v.status)                      
        print("  estado:   ", t.state.value)                 
        print("  factura anulada (no eliminada):",
              billing.find({})[0]["status"])                 
        print("  cliente archivado (no eliminado):",
              crm.observe({"type": "customer",
                           "where": {"email": DATOS["email"]}}).data["status"])
        g = t.graph()
        print("  aristas 'compensó_a':",
              [e for e in g["edges"] if e["rel"] == "compenso_a"])
        print("  cadena íntegra:", t.audit().ok)


def escenario_6():
    print("── Escenario 6: efecto ambiguo → invariant roto → HUMANO (§7.2, §5.4) ──")
    billing = BillingSystem(fail_first=1, supports_idempotency=False,
                            leak_on_fail=True)
    vex = _vex(CrmSystem(), billing)
    with vex.task(agent="orquestador",
                  objective="Alta de cliente y factura (plan coordinado)",
                  condition=condicion_coordinada(),
                  input={"email": DATOS["email"]}) as t:
        v = t.run_plan(plan_2pasos())
        print("  veredicto final:",
              v.status if v is not None else "pendiente de decisión humana")
        print("  estado:   ", t.state.value)     
        print("  casos humanos:", len(t.pending_cases()))
        print("  facturas activas (evidencia):", billing.find({"status": "issued"}))


if __name__ == "__main__":
    escenario_4(); escenario_5(); escenario_6()