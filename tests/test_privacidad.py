import json

from examples.demo_crm_billing import CONDICION, DATOS
from vexinter.core.events import EventDraft, EventType
from vexinter.core.runtime import LocalRuntime
from vexinter.core.store import EventQuery, InMemoryEventStore
from vexinter.demo import BillingAdapter, CrmAdapter
from vexinter.privacy import FileKeyRing, InMemoryKeyRing, PrivacyStore
from vexinter.sdk import Task

EMAIL = DATOS["email"]


def _rt(billing=None):
    inner = InMemoryEventStore()
    ps = PrivacyStore(inner, InMemoryKeyRing())
    rt = LocalRuntime([CrmAdapter(), billing or BillingAdapter()], store=ps)
    return rt, ps, inner


def _tarea(rt):
    return Task(rt, agent="a", objective="Alta de Ana", condition=CONDICION,
                input={"email": EMAIL})


def _crudo(inner):
    return json.dumps(
        [e.payload for e in inner.query(EventQuery(limit=100_000))],
        default=str)


def _alta_completa(rt):
    with _tarea(rt) as t:
        c = t.tools.crm.create_customer(DATOS)
        t.tools.billing.create_invoice({"customer_id": c.id, "amount": 100})
        t.verify()
        return t.execution_id, t.task_id


def test_el_contenido_personal_no_queda_en_claro_en_el_registro():
    rt, ps, inner = _rt()
    eid, _ = _alta_completa(rt)
    crudo = _crudo(inner)
    assert EMAIL not in crudo and "Alta de Ana" not in crudo
    leido = json.dumps(
        [e.payload for e in ps.query(EventQuery(execution_id=eid,
                                                limit=100_000))], default=str)
    assert EMAIL in leido                    # la lectura normal descifra
    assert ps.verify_chain().ok


def test_el_flujo_de_recuperacion_funciona_igual_con_privacidad():
    rt, _ps, _inner = _rt(billing=BillingAdapter(fail_first=1))
    with _tarea(rt) as t:
        c = t.tools.crm.create_customer(DATOS)
        t.tools.billing.create_invoice({"customer_id": c.id, "amount": 100})
        assert t.verify().status == "no_cumple"
        t.recover(failed_tool="billing.create_invoice")
        assert t.verify().status == "cumple"
        assert t.audit().ok


def test_borrar_destruye_el_contenido_y_la_cadena_sigue_valida():
    rt, ps, _inner = _rt()
    eid, _ = _alta_completa(rt)
    assert ps.erase(eid, reason="pedido del titular") is True
    evs = ps.query(EventQuery(execution_id=eid, limit=100_000))
    assert EMAIL not in json.dumps([e.payload for e in evs], default=str)
    creado = next(e for e in evs if e.type == EventType.TASK_CREATED)
    assert "input" in creado.payload["_redactado"]
    invocada = next(e for e in evs if e.type == EventType.TOOL_INVOKED)
    assert invocada.payload["tool"] == "crm.create_customer"   # estructura
    assert "args" not in invocada.payload
    assert "args" in invocada.payload["_redactado"]
    assert any(e.type == EventType.PRIVACY_ERASED
               for e in ps.query(EventQuery(limit=100_000)))
    assert ps.verify_chain().ok


def test_una_ejecucion_borrada_no_se_vuelve_a_cifrar_con_una_clave_nueva():
    rt, ps, inner = _rt()
    eid, tid = _alta_completa(rt)
    ps.erase(eid)
    ps.append(EventDraft(
        type=EventType.TOOL_INVOKED, task_id=tid, execution_id=eid,
        payload={"tool": "crm.create_customer", "args": {"email": EMAIL}}),
        stream=f"task:{tid}")
    crudo = inner.query(EventQuery(execution_id=eid,
                                   types={EventType.TOOL_INVOKED}))[-1]
    assert "_enc" not in crudo.payload
    assert crudo.payload["_redactado"] == ["args"]
    assert EMAIL not in _crudo(inner)


def test_el_llavero_de_archivos_persiste_y_borra(tmp_path):
    r1 = FileKeyRing(tmp_path)
    k = r1.get_or_create("exec_1")
    assert len(k) == 32 and r1.get_or_create("exec_1") == k
    r2 = FileKeyRing(tmp_path)                      # reinicio
    assert r2.get("exec_1") == k
    assert r2.destroy("exec_1") is True
    r3 = FileKeyRing(tmp_path)
    assert r3.get("exec_1") is None and r3.get_or_create("exec_1") is None
    assert r3.is_erased("exec_1")
    assert not any(p.suffix == ".key" for p in tmp_path.iterdir())


def test_olvidar_tareas_quita_los_episodios_de_la_memoria():
    rt = LocalRuntime([CrmAdapter(), BillingAdapter()])
    with Task(rt, agent="a", objective="o", condition=CONDICION,
              input={"email": EMAIL}) as t:
        t.tools.crm.create_customer(DATOS)
        t.verify()
        tid = t.task_id
    assert rt.memory.retrieve(agent="a")
    rt.memory.forget_tasks([tid])
    assert rt.memory.retrieve(agent="a") == []


def test_un_payload_con_enc_falso_no_rompe_la_lectura():
    rt, ps, inner = _rt()
    inner.append(EventDraft(
        type=EventType.TOOL_INVOKED, execution_id="exec_x",
        payload={"tool": "t", "_enc": {"campos": ["args"], "n": "AAAA",
                                       "ct": "AAAA"}}), stream="task:x")
    ev = ps.query(EventQuery(execution_id="exec_x"))[0]
    assert ev.payload["_redactado"] == ["args"]