import os
import uuid

import pytest

from examples.demo_crm_billing import CONDICION, DATOS
from vexinter.core.events import EventType
from vexinter.core.runtime import LocalRuntime
from vexinter.core.store import EventQuery
from vexinter.demo import BillingAdapter, CrmAdapter
from vexinter.privacy import InMemoryKeyRing, PrivacyStore
from vexinter.sdk import Task

DSN = os.environ.get("VEXINTER_TEST_PG_DSN")
pytestmark = pytest.mark.skipif(
    not DSN, reason="requiere VEXINTER_TEST_PG_DSN")


def _almacen():
    from vexinter.store_pg import PostgresEventStore, init_schema
    inner = PostgresEventStore(DSN)
    init_schema(inner)
    ring = InMemoryKeyRing()
    return inner, ring, PrivacyStore(inner, ring)


def _alta(ps, email, objetivo):
    rt = LocalRuntime([CrmAdapter(), BillingAdapter()], store=ps)
    with Task(rt, agent="a", objective=objetivo, condition=CONDICION,
              input={"email": email}) as t:
        c = t.tools.crm.create_customer({**DATOS, "email": email})
        t.tools.billing.create_invoice({"customer_id": c.id, "amount": 100})
        assert t.verify().status == "cumple"
        return t.task_id, t.execution_id


def _apariciones(inner, execution_id, texto):
    """Filas de la ejecución cuyo payload, tal como está en la base, contiene
    el texto."""
    with inner._pool.connection() as conn:
        return conn.execute(
            "SELECT count(*) FROM vex_event WHERE execution_id = %s "
            "AND position(%s in payload::text) > 0",
            (execution_id, texto)).fetchone()[0]


def _leido(almacen, eid):
    return str([e.payload for e in almacen.query(
        EventQuery(execution_id=eid, limit=100_000))])


def test_el_contenido_personal_no_queda_en_claro_en_la_base():
    inner, ring, ps = _almacen()
    try:
        email = f"priv-{uuid.uuid4().hex}@ejemplo.com"
        objetivo = f"Alta privada {uuid.uuid4().hex}"
        tid, eid = _alta(ps, email, objetivo)
        assert _apariciones(inner, eid, email) == 0
        assert _apariciones(inner, eid, objetivo) == 0
        assert email in _leido(ps, eid)            # la lectura normal descifra
        assert ps.verify_chain(f"task:{tid}").ok
    finally:
        inner.close()


def test_borrar_en_postgres_destruye_el_contenido_y_conserva_la_cadena():
    inner, ring, ps = _almacen()
    try:
        email = f"priv-{uuid.uuid4().hex}@ejemplo.com"
        tid, eid = _alta(ps, email, "Alta privada")
        antes = len(inner.query(EventQuery(execution_id=eid, limit=100_000)))
        assert ps.erase(eid, reason="pedido del titular") is True
        evs = ps.query(EventQuery(execution_id=eid, limit=100_000))
        assert len(evs) == antes               # el registro conserva los hechos
        assert email not in str([e.payload for e in evs])
        creado = [e for e in evs if e.type == EventType.TASK_CREATED][0]
        assert "input" in creado.payload["_redactado"]
        assert ps.verify_chain(f"task:{tid}").ok
        assert ps.verify_chain("privacy").ok
        borrados = [e for e in ps.query(EventQuery(
            types={EventType.PRIVACY_ERASED}, limit=100_000))
            if e.payload.get("execution_id") == eid]
        assert len(borrados) == 1
    finally:
        inner.close()


def test_otra_instancia_solo_lee_si_comparte_el_llavero():
    inner, ring, ps = _almacen()
    try:
        email = f"priv-{uuid.uuid4().hex}@ejemplo.com"
        tid, eid = _alta(ps, email, "Alta privada")
        otro = PrivacyStore(inner, ring)
        assert email in _leido(otro, eid)
        sin_llave = PrivacyStore(inner, InMemoryKeyRing())
        assert email not in _leido(sin_llave, eid)
    finally:
        inner.close()