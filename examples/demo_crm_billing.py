"""Reproduce el ejemplo completo del documento (§10) en tres escenarios."""
from datetime import timedelta

from vexinter import Vexinter
from vexinter.core.events import now
from vexinter.demo import BillingAdapter, CrmAdapter

CONDICION = {
    "op": "all",
    "args": [
        {"op": "exists", "system": "crm",
         "query": {"type": "customer", "where": {"email": {"$ref": "input.email"}}},
         "as": "cliente"},
        {"op": "exists", "system": "billing",
         "query": {"type": "invoice", "where": {"customer_id": {"$ref": "cliente.id"}}},
         "as": "factura"},
        {"op": "var_equals",
         "a": {"from": "factura", "path": "customer_id"},
         "b": {"from": "cliente", "path": "id"}},
        {"op": "count", "system": "billing",
         "query": {"type": "invoice", "where": {"customer_id": {"$ref": "cliente.id"}}},
         "equals": 1},
    ],
}

DATOS = {"name": "Ana", "email": "ana@ejemplo.com"}


def _nueva_vex(adapters):
    return Vexinter(embedded=True, adapters=adapters)


def escenario_1():
    print("── Escenario 1: falso éxito detectado y recuperado ──")
    vex = _nueva_vex([CrmAdapter(), BillingAdapter(fail_first=1)])
    with vex.task(agent="agente_facturacion",
                  objective="Crear un cliente y generar su factura",
                  condition=CONDICION, input={"email": DATOS["email"]}) as t:
        cliente = t.tools.crm.create_customer(DATOS)              
        factura = t.tools.billing.create_invoice(                  
            {"customer_id": cliente.id, "amount": 100})
        r = t.verify()                                             
        print("  verificación inicial:", r.status)                 
        if r.status != "cumple":                                   
            t.recover(failed_tool="billing.create_invoice")
            print("  verificación final:  ", t.verify().status)    
        print("  cadena íntegra:", t.audit().ok)                   


def escenario_2():
    print("── Escenario 2: réplica atrasada, resultado no concluyente ──")
    billing = BillingAdapter(read_consistency="eventual")
    vex = _nueva_vex([CrmAdapter(), billing])
    with vex.task(agent="agente_facturacion",
                  objective="Crear un cliente y generar su factura",
                  condition=CONDICION, input={"email": DATOS["email"]}) as t:
        cliente = t.tools.crm.create_customer(DATOS)
        factura = t.tools.billing.create_invoice(
            {"customer_id": cliente.id, "amount": 100})
        r = t.verify()
        print("  verificación inicial:", r.status)          
        billing.tick()                                      
        res = t.run_followups(at=now() + timedelta(seconds=61))  
        print("  tras la revisión:    ", res[-1].status)   


def escenario_3():
    print("── Escenario 3: decisión humana; el estado cambió mientras esperaba ──")
    billing = BillingAdapter(fail_first=1, supports_idempotency=False)
    vex = _nueva_vex([CrmAdapter(), billing])
    with vex.task(agent="agente_facturacion",
                  objective="Crear un cliente y generar su factura",
                  condition=CONDICION, input={"email": DATOS["email"]}) as t:
        cliente = t.tools.crm.create_customer(DATOS)
        factura = t.tools.billing.create_invoice(
            {"customer_id": cliente.id, "amount": 100})
        t.verify()                                          
        case = t.recover(failed_tool="billing.create_invoice")
        print("  caso:", case.status)                       
        print("  opciones:", [o.action for o in t.case_options(case.id)])
        billing.simulate_external_sync({"customer_id": cliente.id, "amount": 100})
        v = t.decide(case.id, action="retry")
        print("  decisión 'retry' → resultado:", v.status)   
        print("  caso:", case.status)                       


if __name__ == "__main__":
    escenario_1(); escenario_2(); escenario_3()