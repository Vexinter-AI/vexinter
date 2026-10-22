from datetime import timedelta
from datetime import timezone
from datetime import datetime as _dt
from vexinter.core.tools import (IndeterminateOutcome, Observation, OperationClass, OperationResult, ToolCompensation, ToolSpec)

from vexinter import Vexinter
from vexinter.core.crypto import hash_payload
from vexinter.core.events import EventDraft, EventType, now
from vexinter.core.recovery import CaseStatus
from vexinter.core.store import EventQuery, InMemoryEventStore
from vexinter.demo import BillingAdapter, CrmAdapter
from examples.demo_crm_billing import CONDICION, DATOS
from vexinter.core.coordinated import CoordinatedRecovery
from vexinter.core.coordinator import Step


def test_alteracion_del_registro_es_detectada():
    """§3.3: modificar un acontecimiento rompe la cadena."""
    store = InMemoryEventStore()
    store.append(EventDraft(type=EventType.TASK_CREATED, payload={"x": 1}),
                 stream="task:t1")
    store.append(EventDraft(type=EventType.EXECUTION_STARTED), stream="task:t1")
    assert store.verify_chain().ok
    ev = store.query(EventQuery(types={EventType.TASK_CREATED}))[0]
    ev.payload["x"] = 999                                  
    audit = store.verify_chain()
    assert not audit.ok
    assert any("contenido alterado" in p for p in audit.problems)


def test_falso_exito_detectado_y_recuperado_con_idempotencia():
    """§1 + §5.2: el falso éxito se detecta y el reintento no duplica."""
    vex = Vexinter(embedded=True,
                   adapters=[CrmAdapter(), BillingAdapter(fail_first=1)])
    with vex.task(agent="a", objective="o", condition=CONDICION,
                  input={"email": DATOS["email"]}) as t:
        c = t.tools.crm.create_customer(DATOS)
        t.tools.billing.create_invoice({"customer_id": c.id, "amount": 100})
        assert t.verify().status == "no_cumple"            
        t.recover(failed_tool="billing.create_invoice")
        assert t.verify().status == "cumple"
        n = sum(1 for e in t.events()
                if e.type == EventType.TOOL_INVOKED
                and e.payload["tool"] == "billing.create_invoice")
        assert n == 2                                      


def test_replica_atrasada_produce_no_concluyente_y_la_revision_cierra():
    """§4.3 + §4.4: la incertidumbre se conserva y se resuelve con revisión."""
    billing = BillingAdapter(read_consistency="eventual")
    vex = Vexinter(embedded=True, adapters=[CrmAdapter(), billing])
    with vex.task(agent="a", objective="o", condition=CONDICION,
                  input={"email": DATOS["email"]}) as t:
        c = t.tools.crm.create_customer(DATOS)
        t.tools.billing.create_invoice({"customer_id": c.id, "amount": 100})
        assert t.verify().status == "no_concluyente"       
        billing.tick()
        assert t.run_followups(at=now() + timedelta(seconds=61))[-1].status == "cumple"


def test_decision_humana_reverifica_antes_de_ejecutar():
    """§5.4: si el estado cambió mientras esperaba, no se ejecuta la acción."""
    billing = BillingAdapter(fail_first=1, supports_idempotency=False)
    vex = Vexinter(embedded=True, adapters=[CrmAdapter(), billing])
    with vex.task(agent="a", objective="o", condition=CONDICION,
                  input={"email": DATOS["email"]}) as t:
        c = t.tools.crm.create_customer(DATOS)
        t.tools.billing.create_invoice({"customer_id": c.id, "amount": 100})
        t.verify()
        case = t.recover(failed_tool="billing.create_invoice")
        assert case.status == CaseStatus.WAITING_HUMAN
        billing.simulate_external_sync({"customer_id": c.id, "amount": 100})
        v = t.decide(case.id, action="retry")
        assert v.status == "cumple"
        assert case.status == CaseStatus.RESOLVED


def test_condiciones_maliciosas_son_rechazadas():
    """§4.2: el DSL no permite operaciones arbitrarias."""
    import pytest
    from vexinter.core.conditions import ConditionError, validate_condition
    with pytest.raises(ConditionError):
        validate_condition({"op": "ejecutar_sql", "query": "DROP TABLE"})
    with pytest.raises(ConditionError):
        validate_condition({"op": "exists"})                

def _claves(t, tool):
    return [e.payload["idempotency_key"] for e in t.events()
            if e.type == EventType.TOOL_INVOKED and e.payload["tool"] == tool]


def test_llamadas_identicas_legitimas_tienen_claves_distintas():
    """§5.2: dos operaciones lógicas idénticas no deben colapsar en una."""
    vex = Vexinter(embedded=True, adapters=[CrmAdapter(), BillingAdapter()])
    with vex.task(agent="a", objective="o", condition=CONDICION,
                  input={"email": DATOS["email"]}) as t:
        c = t.tools.crm.create_customer(DATOS)
        t.tools.billing.create_invoice({"customer_id": c.id, "amount": 100})
        t.tools.billing.create_invoice({"customer_id": c.id, "amount": 100})
        claves = _claves(t, "billing.create_invoice")
        assert len(claves) == 2
        assert claves[0] != claves[1]


def test_el_reintento_reutiliza_la_clave_original():
    """§5.2: el reintento de recuperación conserva la clave de la operación."""
    vex = Vexinter(embedded=True,
                   adapters=[CrmAdapter(), BillingAdapter(fail_first=1)])
    with vex.task(agent="a", objective="o", condition=CONDICION,
                  input={"email": DATOS["email"]}) as t:
        c = t.tools.crm.create_customer(DATOS)
        t.tools.billing.create_invoice({"customer_id": c.id, "amount": 100})
        assert t.verify().status == "no_cumple"
        t.recover(failed_tool="billing.create_invoice")
        claves = _claves(t, "billing.create_invoice")
        assert len(claves) == 2
        assert claves[0] == claves[1]

class _FlakyAdapter:
    """Primera llamada: ok=False (timeout). Las siguientes: ok=True."""
    system = "flaky"

    def __init__(self):
        self.calls = 0

    def tools(self):
        return {"do": ToolSpec(system="flaky", name="do",
                               operation_class=OperationClass.IDEMPOTENT_WRITE,
                               supports_idempotency=True)}

    def invoke(self, tool, req):
        self.calls += 1
        if self.calls == 1:
            return OperationResult(ok=False, error="timeout")
        return OperationResult(ok=True, data={"n": self.calls})

    def observe(self, query):
        return Observation(data=None, observed_at=_dt.now(timezone.utc),
                           source="flaky")


def test_llamada_identica_tras_fallo_reutiliza_la_clave():
    """§5.2: repetir tras un ok=False es la MISMA operación lógica; repetir
    tras un ok=True es una operación nueva."""
    vex = Vexinter(embedded=True, adapters=[_FlakyAdapter()])
    with vex.task(agent="a", objective="o", condition=CONDICION,
                  input={"email": DATOS["email"]}) as t:
        t.tools.flaky.do({"x": 1})     # ok=False
        t.tools.flaky.do({"x": 1})     # misma operación: misma clave
        t.tools.flaky.do({"x": 1})     # la anterior fue ok=True: clave nueva
        claves = _claves(t, "flaky.do")
        assert len(claves) == 3
        assert claves[0] == claves[1]
        assert claves[2] != claves[1]

def test_last_invocation_exige_precision_con_operaciones_distintas():
    """Dos operaciones distintas de la misma herramienta: no se adivina."""
    import pytest
    from vexinter.core.recovery import last_invocation
    vex = Vexinter(embedded=True, adapters=[_FlakyAdapter()])
    with vex.task(agent="a", objective="o", condition=CONDICION,
                  input={"email": DATOS["email"]}) as t:
        r1 = t.tools.flaky.do({"x": 1})
        r2 = t.tools.flaky.do({"x": 2})
        store, run = t._rt.store, t._run
        with pytest.raises(LookupError):
            last_invocation(store, run, "flaky.do")
        inv1 = last_invocation(store, run, "flaky.do",
                               invoked_event=r1.provenance.invoked_event)
        inv2 = last_invocation(store, run, "flaky.do",
                               invoked_event=r2.provenance.invoked_event)
        assert inv1["args"] == {"x": 1}
        assert inv2["args"] == {"x": 2}


def test_last_invocation_acepta_la_misma_operacion_reintentada():
    """Reintentos con la misma clave son UNA operación lógica: no es ambiguo."""
    from vexinter.core.recovery import last_invocation
    vex = Vexinter(embedded=True, adapters=[_FlakyAdapter()])
    with vex.task(agent="a", objective="o", condition=CONDICION,
                  input={"email": DATOS["email"]}) as t:
        t.tools.flaky.do({"x": 1})      # ok=False
        t.tools.flaky.do({"x": 1})      # misma clave
        inv = last_invocation(t._rt.store, t._run, "flaky.do")
        assert inv["args"] == {"x": 1}

def test_caso_ambiguo_no_ofrece_retry_a_la_persona():
    """Si no se sabe qué operación falló, la opción 'retry' no se ofrece."""
    vex = Vexinter(embedded=True,
                   adapters=[CrmAdapter(), BillingAdapter(), _FlakyAdapter()])
    with vex.task(agent="a", objective="o", condition=CONDICION,
                  input={"email": DATOS["email"]}) as t:
        t.tools.flaky.do({"x": 1})
        t.tools.flaky.do({"x": 2})
        assert t.verify().status == "no_cumple"
        case = t.recover(failed_tool="flaky.do")
        assert case.status == CaseStatus.WAITING_HUMAN
        acciones = {o.action for o in t.case_options(case.id)}
        assert "retry" not in acciones
        assert "reverify" in acciones

def test_conteo_de_reintentos_es_por_operacion_logica():
    """Dos pasos con la misma herramienta no comparten el contador de
    reintentos: se cuenta por clave de idempotencia."""
    vex = Vexinter(embedded=True, adapters=[_FlakyAdapter()])
    with vex.task(agent="a", objective="o", condition=CONDICION,
                  input={"email": DATOS["email"]}) as t:
        r1 = t.tools.flaky.do({"x": 1})    # paso s1: ok=False
        t.tools.flaky.do({"x": 1})         # reintento de s1 (misma clave)
        r2 = t.tools.flaky.do({"x": 2})    # paso s2: operación distinta

        rt = t._rt
        cr = CoordinatedRecovery(rt.store, rt.intermediary, rt.verifier,
                                 rt.router, rt.human_queue, rt.tracker)
        s1 = Step(id="s1", tool="flaky.do")
        s2 = Step(id="s2", tool="flaky.do")
        done = {"s1": {"invoked_event": r1.provenance.invoked_event},
                "s2": {"invoked_event": r2.provenance.invoked_event}}

        assert cr._count_retries(t._run, s1, done) == 1
        assert cr._count_retries(t._run, s2, done) == 0


def test_el_planificador_no_duplica_revisiones_de_una_ejecucion():
    vex = Vexinter(embedded=True, adapters=[CrmAdapter(), BillingAdapter()])
    with vex.task(agent="a", objective="o", condition=CONDICION,
                  input={"email": DATOS["email"]}) as t:
        sch = t._rt.scheduler
        sch.schedule(t._run, 30, "primera")
        sch.schedule(t._run, 30, "segunda")
        agendados = [e for e in t.events()
                     if e.type == EventType.FOLLOWUP_SCHEDULED]
        assert len(agendados) == 1


class _SeCaeAdapter:
    """La primera llamada 'muere' a mitad (el proceso cae): sin retorno."""
    system = "boom"

    def __init__(self):
        self.calls = 0

    def tools(self):
        return {"do": ToolSpec(system="boom", name="do",
                               operation_class=OperationClass.EFFECTFUL_IRREVERSIBLE,
                               supports_idempotency=False)}

    def invoke(self, tool, req):
        self.calls += 1
        if self.calls == 1:
            raise RuntimeError("proceso caído en mitad de la llamada")
        return OperationResult(ok=True, data={"n": self.calls})

    def observe(self, query):
        return Observation(data=None, observed_at=_dt.now(timezone.utc),
                           source="boom")


def test_invocacion_previa_sin_resultado_no_se_repite_si_no_es_idempotente():
    """Se desconoce si el efecto ocurrió: no se adivina, se avisa."""
    import pytest
    from vexinter.core.tools import AmbiguousInvocationError
    adapter = _SeCaeAdapter()
    vex = Vexinter(embedded=True, adapters=[adapter])
    with vex.task(agent="a", objective="o", condition=CONDICION,
                  input={"email": DATOS["email"]}) as t:
        inter, ctx = t._rt.intermediary, t._run.call_context()
        with pytest.raises(RuntimeError):
            inter.call(ctx, "boom.do", {"x": 1}, client_key="k1")
        with pytest.raises(AmbiguousInvocationError):
            inter.call(ctx, "boom.do", {"x": 1}, client_key="k1")
        assert adapter.calls == 1
        assert inter.call(ctx, "boom.do", {"x": 1}, client_key="k2").ok


def test_replay_solo_cuando_el_resultado_registrado_fue_ok():
    """ok=False: el cliente reintenta a propósito y se ejecuta; ok=True:
    se devuelve lo registrado sin llamar de nuevo al adaptador."""
    adapter = _FlakyAdapter()
    vex = Vexinter(embedded=True, adapters=[adapter])
    with vex.task(agent="a", objective="o", condition=CONDICION,
                  input={"email": DATOS["email"]}) as t:
        inter, ctx = t._rt.intermediary, t._run.call_context()
        r1 = inter.call(ctx, "flaky.do", {"x": 1}, client_key="k")
        assert not r1.ok
        r2 = inter.call(ctx, "flaky.do", {"x": 1}, client_key="k")
        assert r2.ok and adapter.calls == 2
        r3 = inter.call(ctx, "flaky.do", {"x": 1}, client_key="k")
        assert r3.ok and adapter.calls == 2          # replay: no llamó
        assert r3.provenance.invoked_event == r2.provenance.invoked_event


def test_el_replay_deja_rastro_en_el_registro_y_en_el_grafo():
    """§3.1: devolver un resultado ya registrado es un hecho auditable."""
    adapter = _FlakyAdapter()
    vex = Vexinter(embedded=True, adapters=[adapter])
    with vex.task(agent="a", objective="o", condition=CONDICION,
                  input={"email": DATOS["email"]}) as t:
        inter, ctx = t._rt.intermediary, t._run.call_context()
        inter.call(ctx, "flaky.do", {"x": 1}, client_key="k")        # ok=False
        r2 = inter.call(ctx, "flaky.do", {"x": 1}, client_key="k")   # ejecuta
        assert inter.call(ctx, "flaky.do", {"x": 1}, client_key="k").ok  # replay
        replays = [e for e in t.events() if e.type == EventType.TOOL_REPLAYED]
        assert len(replays) == 1
        rp = replays[0]
        assert rp.caused_by == r2.provenance.invoked_event
        assert rp.payload["returned_event"] == r2.provenance.returned_event
        assert "data" not in rp.payload          # no duplica contenido
        assert any(e["rel"] == "se_origino_en"
                   and e["source"] == r2.provenance.invoked_event
                   and e["target"] == rp.id
                   for e in t.graph()["edges"])
        assert t.audit().ok


def test_un_adaptador_que_no_puede_observar_nunca_produce_no_cumple():
    """§6.3: sin observación posible la respuesta es 'no_concluyente'.
    Antes, 'not exists' sobre el notificador daba un 'cumple' sin base."""
    from vexinter.demo import NotifierSystem
    existe = {"op": "exists", "system": "notify",
              "query": {"type": "email",
                        "where": {"to": {"$ref": "input.email"}}}}
    for cond in (existe, {"op": "not", "arg": existe}):
        vex = Vexinter(embedded=True, adapters=[NotifierSystem(fail=False)])
        with vex.task(agent="a", objective="o", condition=cond,
                      input={"email": DATOS["email"]}) as t:
            assert t.verify().status == "no_concluyente"


def test_el_veredicto_registra_fuente_y_consistencia_de_cada_lectura():
    """§4.1: la evidencia queda en el registro, sin el contenido observado."""
    vex = Vexinter(embedded=True,
                   adapters=[CrmAdapter(),
                             BillingAdapter(read_consistency="eventual")])
    with vex.task(agent="a", objective="o", condition=CONDICION,
                  input={"email": DATOS["email"]}) as t:
        c = t.tools.crm.create_customer(DATOS)
        t.tools.billing.create_invoice({"customer_id": c.id, "amount": 100})
        t.verify()
        v = [e for e in t.events()
             if e.type == EventType.VERIFIER_VERDICT][-1]
        evid = v.payload["evidence"]
        assert any(x["source"] == "crm/primary"
                   and x["consistency"] == "strong" for x in evid)
        assert any(x["source"] == "billing/replica-1"
                   and x["consistency"] == "eventual" for x in evid)
        assert all("observed" not in x for x in evid)     # solo hashes
        assert t.audit().ok


def test_un_valor_informado_por_la_herramienta_no_cuenta_como_evidencia():
    """§4.1: comparar la respuesta de la herramienta consigo misma no
    verifica nada."""
    campo = {"op": "field_equals", "from": "steps",
             "path": "a2.data.status", "equals": "issued"}
    vex = Vexinter(embedded=True, adapters=[CrmAdapter()])
    with vex.task(agent="a", objective="o", condition=campo, input={}) as t:
        v = t._rt.verifier.verify(
            t._run, extra_bindings={"steps": {"a2": {"data": {"status": "issued"}}}})
        assert v.status == "no_concluyente"


def test_los_nombres_reservados_no_pueden_usarse_como_binding():
    import pytest
    from vexinter.core.conditions import ConditionError, validate_condition
    for nombre in ("input", "steps"):
        with pytest.raises(ConditionError):
            validate_condition({"op": "exists", "system": "crm",
                                "query": {}, "as": nombre})

class _FlakyLuegoCorte(_FlakyAdapter):
    """Primera llamada: ok=False. Después: sin respuesta definitiva."""
    system = "flaky2"

    def tools(self):
        return {"do": ToolSpec(system="flaky2", name="do",
                               operation_class=OperationClass.IDEMPOTENT_WRITE,
                               supports_idempotency=True)}

    def invoke(self, tool, req):
        self.calls += 1
        if self.calls == 1:
            return OperationResult(ok=False, error="timeout")
        raise IndeterminateOutcome("sin respuesta (simulado)")


def test_un_reintento_sin_respuesta_escala_en_lugar_de_romper():
    """§4.3: si el reintento no obtiene respuesta definitiva, se desconoce
    si el efecto ocurrió: se escala a una persona, no se propaga la excepción."""
    cond = {"op": "exists", "system": "flaky2",
            "query": {"type": "x", "where": {}}}
    vex = Vexinter(embedded=True, adapters=[_FlakyLuegoCorte()])
    with vex.task(agent="a", objective="o", condition=cond, input={}) as t:
        t.tools.flaky2.do({"x": 1})                    # ok=False
        assert t.verify().status == "no_cumple"
        case = t.recover(failed_tool="flaky2.do")      # el reintento no responde
        assert case.status == CaseStatus.WAITING_HUMAN
        assert "retry" not in {o.action for o in t.case_options(case.id)}
        assert t.audit().ok


COND_SIN_EMITIDAS = {"op": "count", "system": "billing",
                     "query": {"type": "invoice", "where": {"status": "issued"}},
                     "equals": 0}
COND_HAY_EMITIDA = {"op": "exists", "system": "billing",
                    "query": {"type": "invoice", "where": {"status": "issued"}}}


class _BillingCompensable(BillingAdapter):
    """create_invoice reversible, sin idempotencia, que declara cómo deshacerse."""
    def tools(self):
        t = super().tools()
        t["create_invoice"] = t["create_invoice"].model_copy(update={
            "operation_class": OperationClass.REVERSIBLE_WRITE,
            "supports_idempotency": False,
            "compensation": ToolCompensation(
                tool="billing.void_invoice",
                args_from_result={"invoice_id": "id"})})
        return t


class _BillingCortaCompensable(_BillingCompensable):
    def invoke(self, tool, req):
        if tool == "create_invoice":
            raise IndeterminateOutcome("sin respuesta (simulado)")
        return super().invoke(tool, req)


def test_compensar_por_decision_humana_anula_lo_que_quedo_persistido():
    """§7.3: el efecto ambiguo (error informado, factura persistida) se
    deshace desde el caso, con rastro, y se re-verifica."""
    billing = _BillingCompensable(fail_first=1, leak_on_fail=True)
    vex = Vexinter(embedded=True, adapters=[billing])
    with vex.task(agent="a", objective="o", condition=COND_SIN_EMITIDAS,
                  input={}) as t:
        r = t.tools.billing.create_invoice({"customer_id": "c1", "amount": 100})
        assert not r.ok
        assert t.verify().status == "no_cumple"
        case = t.recover(failed_tool="billing.create_invoice")
        assert case.status == CaseStatus.WAITING_HUMAN
        assert "compensate" in {o.action for o in t.case_options(case.id)}
        v = t.decide(case.id, "compensate")
        assert v.status == "cumple"
        assert case.status == CaseStatus.RESOLVED
        assert billing.find({})[0]["status"] == "voided"
        comp = [e for e in t.events()
                if e.type == EventType.RECOVERY_EXECUTED and e.compensates]
        assert len(comp) == 1
        assert comp[0].compensates == r.provenance.invoked_event
        assert t.audit().ok


def test_sin_resultado_registrado_no_se_ofrece_compensar():
    """Una invocación sin retorno (corte) no tiene id que deshacer."""
    import pytest
    vex = Vexinter(embedded=True, adapters=[_BillingCortaCompensable()])
    with vex.task(agent="a", objective="o", condition=COND_HAY_EMITIDA,
                  input={}) as t:
        with pytest.raises(IndeterminateOutcome):
            t.tools.billing.create_invoice({"customer_id": "c1", "amount": 100})
        assert t.verify().status == "no_cumple"
        case = t.recover(failed_tool="billing.create_invoice")
        assert case.status == CaseStatus.WAITING_HUMAN
        assert "compensate" not in {o.action for o in t.case_options(case.id)}


def test_una_compensacion_fallida_deja_el_caso_abierto_sin_arista():
    """El registro solo afirma lo que ocurrió (§7.3): si cancelar falla, no
    hay arista 'compensó a' y el caso sigue esperando a una persona."""
    billing = _BillingCompensable(fail_first=1)     # falso éxito: no persiste
    vex = Vexinter(embedded=True, adapters=[billing])
    with vex.task(agent="a", objective="o", condition=COND_HAY_EMITIDA,
                  input={}) as t:
        t.tools.billing.create_invoice({"customer_id": "c1", "amount": 100})
        assert t.verify().status == "no_cumple"
        case = t.recover(failed_tool="billing.create_invoice")
        assert "compensate" in {o.action for o in t.case_options(case.id)}
        t.decide(case.id, "compensate")         
        assert case.status == CaseStatus.WAITING_HUMAN
        assert not any(e.compensates for e in t.events())
        assert t.audit().ok


def test_una_referencia_sin_resolver_se_informa_como_tal():
    """Una referencia sin resolver no es una fuente caída ni una excepción."""
    from vexinter.core.conditions import EvalContext, eval_condition
    from vexinter.core.tools import SourceRouter
    router = SourceRouter([CrmAdapter()])
    donde = {"where": {"id": {"$ref": "cliente.id"}}}
    for op, extra in (("exists", {}), ("count", {"equals": 1}),
                      ("snapshot_changed", {})):
        nodo = {"op": op, "system": "crm",
                "query": {"type": "customer", **donde}, **extra}
        r = eval_condition(nodo, EvalContext({}, {}), router)
        assert r.outcome == "no_concluyente"
        assert r.reason == "unresolved_reference"
        assert "cliente.id" in (r.detail or "")


from vexinter.core.tools import AmbiguousInvocationError as _Ambiguo


class _PierdeRespuestaSinIdemTest:
    """No idempotente: el efecto ocurre y la respuesta se pierde (una vez)."""
    system = "sinidem"

    def __init__(self):
        self.efectos = 0

    def tools(self):
        return {"do": ToolSpec(system="sinidem", name="do",
                               operation_class=OperationClass.IDEMPOTENT_WRITE,
                               supports_idempotency=False)}

    def invoke(self, tool, req):
        self.efectos += 1
        if self.efectos == 1:
            raise IndeterminateOutcome("respuesta perdida (simulado)")
        return OperationResult(ok=True, data={"n": self.efectos})

    def observe(self, query):
        return Observation(data=None, observed_at=_dt.now(timezone.utc),
                           source="sinidem")


def _tarea_sinidem(adapter):
    vex = Vexinter(embedded=True, adapters=[adapter])
    return vex.task(agent="a", objective="o", condition=CONDICION,
                    input={"email": DATOS["email"]})


def test_reintento_tras_respuesta_perdida_en_herramienta_no_idempotente_se_bloquea():
    import pytest
    adapter = _PierdeRespuestaSinIdemTest()
    with _tarea_sinidem(adapter) as t:
        inter, ctx = t._rt.intermediary, t._run.call_context()
        with pytest.raises(IndeterminateOutcome):
            inter.call(ctx, "sinidem.do", {"x": 1})
        with pytest.raises(_Ambiguo):
            inter.call(ctx, "sinidem.do", {"x": 1})
        assert adapter.efectos == 1                 # no se volvió a ejecutar


def test_una_operacion_distinta_no_se_bloquea():
    import pytest
    adapter = _PierdeRespuestaSinIdemTest()
    with _tarea_sinidem(adapter) as t:
        inter, ctx = t._rt.intermediary, t._run.call_context()
        with pytest.raises(IndeterminateOutcome):
            inter.call(ctx, "sinidem.do", {"x": 1})
        assert inter.call(ctx, "sinidem.do", {"x": 2}).ok


def test_el_reintento_autorizado_por_una_persona_si_se_ejecuta():
    import pytest
    adapter = _PierdeRespuestaSinIdemTest()
    with _tarea_sinidem(adapter) as t:
        inter, ctx = t._rt.intermediary, t._run.call_context()
        with pytest.raises(IndeterminateOutcome):
            inter.call(ctx, "sinidem.do", {"x": 1})
        assert inter.call(ctx, "sinidem.do", {"x": 1},
                          retry_authorized=True).ok
        assert adapter.efectos == 2


from vexinter.core.tools import EffectAlreadyApplied, ToolProbe


class _Almacen:
    """Escritura no idempotente con un sondeo declarado. Modos:
    pierde_respuesta (efecto + sin respuesta, una vez), corte_antes (sin
    efecto y sin respuesta, una vez), error_con_efecto (efecto + error
    informado, una vez)."""
    system = "alm"

    def __init__(self, modo, lectura="strong"):
        self.modo, self.lectura = modo, lectura
        self.efectos, self.llamadas = [], 0

    def tools(self):
        return {"do": ToolSpec(
            system="alm", name="do",
            operation_class=OperationClass.REVERSIBLE_WRITE,
            supports_idempotency=False,
            effect_probe=ToolProbe(
                system="alm",
                query={"type": "efecto",
                       "where": {"k": {"$ref": "args.k"}}}))}

    def invoke(self, tool, req):
        self.llamadas += 1
        primera = self.llamadas == 1
        if self.modo == "corte_antes" and primera:
            raise IndeterminateOutcome("corte antes del efecto")
        self.efectos.append({"k": req.args["k"]})
        if primera and self.modo == "pierde_respuesta":
            raise IndeterminateOutcome("respuesta perdida")
        if primera and self.modo == "error_con_efecto":
            return OperationResult(ok=False, error="timeout simulado",
                                   data={"k": req.args["k"]})
        return OperationResult(ok=True, data={"k": req.args["k"]})

    def observe(self, query):
        where = query.get("where", {})
        data = [e for e in self.efectos
                if all(e.get(k) == v for k, v in where.items())]
        return Observation(data=data, observed_at=_dt.now(timezone.utc),
                           source="alm", consistency=self.lectura)


def test_respuesta_perdida_con_efecto_comprobado_no_se_repite():
    import pytest
    a = _Almacen("pierde_respuesta")
    with _tarea_sinidem(a) as t:
        inter, ctx = t._rt.intermediary, t._run.call_context()
        with pytest.raises(IndeterminateOutcome):
            inter.call(ctx, "alm.do", {"k": "x"})
        with pytest.raises(EffectAlreadyApplied):
            inter.call(ctx, "alm.do", {"k": "x"})
        assert len(a.efectos) == 1 and a.llamadas == 1


def test_corte_antes_del_efecto_se_reintenta_sin_duplicar():
    import pytest
    a = _Almacen("corte_antes")
    with _tarea_sinidem(a) as t:
        inter, ctx = t._rt.intermediary, t._run.call_context()
        with pytest.raises(IndeterminateOutcome):
            inter.call(ctx, "alm.do", {"k": "x"})
        assert inter.call(ctx, "alm.do", {"k": "x"}).ok
        assert len(a.efectos) == 1 and a.llamadas == 2


def test_error_informado_con_efecto_persistido_bloquea_el_reintento():
    import pytest
    a = _Almacen("error_con_efecto")
    with _tarea_sinidem(a) as t:
        inter, ctx = t._rt.intermediary, t._run.call_context()
        assert not inter.call(ctx, "alm.do", {"k": "x"}).ok
        with pytest.raises(EffectAlreadyApplied):
            inter.call(ctx, "alm.do", {"k": "x"})
        assert len(a.efectos) == 1
        # una persona puede autorizar el reintento igual
        assert inter.call(ctx, "alm.do", {"k": "x"},
                          retry_authorized=True).ok
        assert len(a.efectos) == 2


def test_sin_lectura_concluyente_se_mantiene_el_bloqueo_conservador():
    import pytest
    a = _Almacen("pierde_respuesta", lectura="eventual")
    with _tarea_sinidem(a) as t:
        inter, ctx = t._rt.intermediary, t._run.call_context()
        with pytest.raises(IndeterminateOutcome):
            inter.call(ctx, "alm.do", {"k": "x"})
        with pytest.raises(_Ambiguo) as e:
            inter.call(ctx, "alm.do", {"k": "x"})
        assert not isinstance(e.value, EffectAlreadyApplied)
        assert len(a.efectos) == 1


def test_error_registrado_sin_lectura_concluyente_se_reintenta_como_antes():
    """Límite documentado: sin poder comprobar, un error explícito se
    reintenta (y puede duplicar). Se evita declarando un sondeo."""
    a = _Almacen("error_con_efecto", lectura="eventual")
    with _tarea_sinidem(a) as t:
        inter, ctx = t._rt.intermediary, t._run.call_context()
        assert not inter.call(ctx, "alm.do", {"k": "x"}).ok
        assert inter.call(ctx, "alm.do", {"k": "x"}).ok
        assert len(a.efectos) == 2


def test_el_conteo_previo_queda_en_el_registro_de_la_invocacion():
    a = _Almacen("corte_antes")
    with _tarea_sinidem(a) as t:
        inter, ctx = t._rt.intermediary, t._run.call_context()
        try:
            inter.call(ctx, "alm.do", {"k": "x"})
        except IndeterminateOutcome:
            pass
        inv = [e for e in t.events() if e.type == EventType.TOOL_INVOKED][0]
        assert inv.payload["probe_before"]["count"] == 0
        assert inv.payload["probe_before"]["consistency"] == "strong"
        assert t.audit().ok


class _AlmacenReintentable(_Almacen):
    """Como _Almacen, pero de clase IDEMPOTENT_WRITE: la política de
    recuperación admite un reintento."""
    def tools(self):
        t = super().tools()
        t["do"] = t["do"].model_copy(
            update={"operation_class": OperationClass.IDEMPOTENT_WRITE})
        return t


COND_ALM_X = {"op": "exists", "system": "alm",
              "query": {"type": "efecto", "where": {"k": "x"}}}
COND_ALM_NUNCA = {"op": "exists", "system": "alm",
                  "query": {"type": "efecto", "where": {"k": "otro"}}}


def _tarea_alm(adapter, cond):
    vex = Vexinter(embedded=True, adapters=[adapter])
    return vex.task(agent="a", objective="o", condition=cond, input={})


def test_la_recuperacion_reintenta_si_la_lectura_comprueba_que_no_hubo_efecto():
    import pytest
    a = _AlmacenReintentable("corte_antes")
    with _tarea_alm(a, COND_ALM_X) as t:
        with pytest.raises(IndeterminateOutcome):
            t.tools.alm.do({"k": "x"})
        assert t.verify().status == "no_cumple"
        case = t.recover(failed_tool="alm.do")
        assert case.status == CaseStatus.RESOLVED
        assert len(a.efectos) == 1 and a.llamadas == 2
        assert t.audit().ok


def test_la_recuperacion_no_reintenta_si_la_lectura_muestra_que_el_efecto_ocurrio():
    a = _AlmacenReintentable("error_con_efecto")
    with _tarea_alm(a, COND_ALM_NUNCA) as t:
        assert not t.tools.alm.do({"k": "x"}).ok     # error informado, efecto persistido
        assert t.verify().status == "no_cumple"      # la condición nunca se cumple
        case = t.recover(failed_tool="alm.do")
        assert case.status == CaseStatus.WAITING_HUMAN
        assert len(a.efectos) == 1 and a.llamadas == 1   # no se reintentó


def test_sin_lectura_concluyente_no_se_comprueba_que_el_efecto_no_ocurrio():
    import pytest
    from vexinter.core.recovery import last_invocation
    a = _AlmacenReintentable("corte_antes", lectura="eventual")
    with _tarea_alm(a, COND_ALM_X) as t:
        with pytest.raises(IndeterminateOutcome):
            t.tools.alm.do({"k": "x"})
        inv = last_invocation(t._rt.store, t._run, "alm.do")
        assert inv["probe_before"]["count"] is None
        assert not t._rt.intermediary.retry_is_provably_safe("alm.do", inv)


class _AlmacenAprobacion(_AlmacenReintentable):
    """Como _AlmacenReintentable, pero exige aprobación humana para repetir."""
    def tools(self):
        t = super().tools()
        t["do"] = t["do"].model_copy(update={"retry_approval": "human"})
        return t


def test_el_valor_por_defecto_de_la_aprobacion_es_auto():
    spec = ToolSpec(system="s", name="n")
    assert spec.retry_approval == "auto"


def test_con_aprobacion_humana_el_reintento_del_agente_se_bloquea():
    import pytest
    from vexinter.core.tools import ApprovalRequired
    a = _AlmacenAprobacion("corte_antes")
    with _tarea_sinidem(a) as t:
        inter, ctx = t._rt.intermediary, t._run.call_context()
        with pytest.raises(IndeterminateOutcome):
            inter.call(ctx, "alm.do", {"k": "x"})
        with pytest.raises(ApprovalRequired):
            inter.call(ctx, "alm.do", {"k": "x"})
        assert a.llamadas == 1                      # no se volvió a ejecutar


def test_con_aprobacion_humana_la_recuperacion_no_reintenta_sola():
    import pytest
    a = _AlmacenAprobacion("corte_antes")
    with _tarea_alm(a, COND_ALM_X) as t:
        with pytest.raises(IndeterminateOutcome):
            t.tools.alm.do({"k": "x"})
        assert t.verify().status == "no_cumple"
        case = t.recover(failed_tool="alm.do")
        assert case.status == CaseStatus.WAITING_HUMAN
        assert a.llamadas == 1
        assert "retry" in {o.action for o in t.case_options(case.id)}
        motivos = [e.payload["motivo"] for e in t.events()
                   if e.type == EventType.RECOVERY_DECIDED]
        assert any("aprobación humana" in m for m in motivos)


def test_la_persona_aprueba_el_reintento_y_se_ejecuta():
    a = _AlmacenAprobacion("corte_antes")
    with _tarea_alm(a, COND_ALM_X) as t:
        try:
            t.tools.alm.do({"k": "x"})
        except IndeterminateOutcome:
            pass
        assert t.verify().status == "no_cumple"
        case = t.recover(failed_tool="alm.do")
        v = t.decide(case.id, "retry")
        assert v.status == "cumple"
        assert case.status == CaseStatus.RESOLVED
        assert a.llamadas == 2 and len(a.efectos) == 1


def test_la_aprobacion_humana_no_afecta_a_las_herramientas_idempotentes():
    vex = Vexinter(embedded=True,
                   adapters=[CrmAdapter(),
                             BillingAdapter(fail_first=1, aprobacion="human")])
    with vex.task(agent="a", objective="o", condition=CONDICION,
                  input={"email": DATOS["email"]}) as t:
        c = t.tools.crm.create_customer(DATOS)
        t.tools.billing.create_invoice({"customer_id": c.id, "amount": 100})
        assert t.verify().status == "no_cumple"
        case = t.recover(failed_tool="billing.create_invoice")
        assert case.status == CaseStatus.RESOLVED
        assert t.verify().status == "cumple"


def test_si_el_efecto_ya_ocurrio_no_se_ofrece_retry_a_la_persona():
    a = _AlmacenReintentable("error_con_efecto")
    with _tarea_alm(a, COND_ALM_NUNCA) as t:
        assert not t.tools.alm.do({"k": "x"}).ok     # error, efecto persistido
        assert t.verify().status == "no_cumple"
        case = t.recover(failed_tool="alm.do")
        assert case.status == CaseStatus.WAITING_HUMAN
        acciones = {o.action for o in t.case_options(case.id)}
        assert "retry" not in acciones and "reverify" in acciones
        motivos = [e.payload["motivo"] for e in t.events()
                   if e.type == EventType.RECOVERY_DECIDED]
        assert any("ya ocurrió" in m for m in motivos)
        assert len(a.efectos) == 1


from vexinter.core.recovery import DEFAULT_POLICIES


class _AlmacenRevAprobacion(_Almacen):
    """Escritura REVERSIBLE sin idempotencia que exige aprobación humana."""
    def tools(self):
        t = super().tools()
        t["do"] = t["do"].model_copy(update={"retry_approval": "human"})
        return t


def test_la_politica_reversible_admite_un_reintento_y_la_irreversible_no():
    rev = DEFAULT_POLICIES[OperationClass.REVERSIBLE_WRITE]
    assert "retry" in rev.allowed and rev.max_retries == 1
    irr = DEFAULT_POLICIES[OperationClass.EFFECTFUL_IRREVERSIBLE]
    assert "retry" not in irr.allowed and irr.max_retries == 0


def test_una_escritura_reversible_sin_idempotencia_se_reintenta_si_no_hubo_efecto():
    import pytest
    a = _Almacen("corte_antes")           # REVERSIBLE_WRITE con sondeo
    with _tarea_alm(a, COND_ALM_X) as t:
        with pytest.raises(IndeterminateOutcome):
            t.tools.alm.do({"k": "x"})
        assert t.verify().status == "no_cumple"
        case = t.recover(failed_tool="alm.do")
        assert case.status == CaseStatus.RESOLVED
        assert a.llamadas == 2 and len(a.efectos) == 1
        assert t.audit().ok


def test_una_escritura_reversible_con_aprobacion_humana_la_aprueba_una_persona():
    import pytest
    a = _AlmacenRevAprobacion("corte_antes")
    with _tarea_alm(a, COND_ALM_X) as t:
        with pytest.raises(IndeterminateOutcome):
            t.tools.alm.do({"k": "x"})
        assert t.verify().status == "no_cumple"
        case = t.recover(failed_tool="alm.do")
        assert case.status == CaseStatus.WAITING_HUMAN
        assert a.llamadas == 1                      # no se reintentó sola
        assert "retry" in {o.action for o in t.case_options(case.id)}
        motivos = [e.payload["motivo"] for e in t.events()
                   if e.type == EventType.RECOVERY_DECIDED]
        assert any("aprobación humana" in m for m in motivos)
        v = t.decide(case.id, "retry")
        assert v.status == "cumple"
        assert case.status == CaseStatus.RESOLVED
        assert a.llamadas == 2 and len(a.efectos) == 1


def test_una_escritura_reversible_no_se_reintenta_si_el_efecto_ya_ocurrio():
    a = _Almacen("error_con_efecto")
    with _tarea_alm(a, COND_ALM_NUNCA) as t:
        assert not t.tools.alm.do({"k": "x"}).ok     # error, efecto persistido
        assert t.verify().status == "no_cumple"
        case = t.recover(failed_tool="alm.do")
        assert case.status == CaseStatus.WAITING_HUMAN
        assert a.llamadas == 1 and len(a.efectos) == 1
        acciones = {o.action for o in t.case_options(case.id)}
        assert "retry" not in acciones and "reverify" in acciones


class _AlmacenSondeoMalo(_Almacen):
    """Su sondeo mide algo que nunca cambia (consulta mal definida)."""
    def tools(self):
        t = super().tools()
        t["do"] = t["do"].model_copy(update={"effect_probe": ToolProbe(
            system="alm",
            query={"type": "efecto", "where": {"k": "__ninguno__"}})})
        return t


class _AlmacenSondeoMaloConAprobacion(_AlmacenSondeoMalo):
    def tools(self):
        t = super().tools()
        t["do"] = t["do"].model_copy(update={"retry_approval": "human"})
        return t


COND_ALM_UNO = {"op": "count", "system": "alm",
                "query": {"type": "efecto", "where": {"k": "x"}},
                "equals": 1}


def test_un_sondeo_defectuoso_permite_duplicar_con_aprobacion_auto():
    """Caracterización del límite: si el sondeo está mal definido, 'auto'
    reintenta a ciegas y duplica el efecto."""
    import pytest
    a = _AlmacenSondeoMalo("pierde_respuesta")
    with _tarea_sinidem(a) as t:
        inter, ctx = t._rt.intermediary, t._run.call_context()
        with pytest.raises(IndeterminateOutcome):
            inter.call(ctx, "alm.do", {"k": "x"})
        assert inter.call(ctx, "alm.do", {"k": "x"}).ok   # el sondeo no vio el efecto
        assert len(a.efectos) == 2                         # y se duplicó


def test_la_aprobacion_humana_protege_aun_con_un_sondeo_defectuoso():
    import pytest
    from vexinter.core.tools import ApprovalRequired
    a = _AlmacenSondeoMaloConAprobacion("pierde_respuesta")
    with _tarea_sinidem(a) as t:
        inter, ctx = t._rt.intermediary, t._run.call_context()
        with pytest.raises(IndeterminateOutcome):
            inter.call(ctx, "alm.do", {"k": "x"})
        with pytest.raises(ApprovalRequired):
            inter.call(ctx, "alm.do", {"k": "x"})
        assert len(a.efectos) == 1


def test_aun_con_un_sondeo_defectuoso_el_verificador_detecta_el_duplicado():
    """El veredicto sale de las condiciones del verificador, no del sondeo."""
    import pytest
    a = _AlmacenSondeoMalo("pierde_respuesta")
    with _tarea_alm(a, COND_ALM_UNO) as t:
        inter, ctx = t._rt.intermediary, t._run.call_context()
        with pytest.raises(IndeterminateOutcome):
            inter.call(ctx, "alm.do", {"k": "x"})
        inter.call(ctx, "alm.do", {"k": "x"})
        assert len(a.efectos) == 2
        assert t.verify().status == "no_cumple"


def test_conformidad_del_sondeo_el_conteo_sube_tras_una_escritura_real():
    """Todo adaptador que declara un sondeo debe cumplir esto: tras una
    escritura exitosa el conteo sube. Si no, el reintento automático es ciego."""
    billing = BillingAdapter(sondeable=True)
    vex = Vexinter(embedded=True, adapters=[CrmAdapter(), billing])
    with vex.task(agent="a", objective="o", condition=CONDICION,
                  input={"email": DATOS["email"]}) as t:
        c = t.tools.crm.create_customer(DATOS)
        inter = t._rt.intermediary
        spec = inter.spec_of("billing.create_invoice")
        args = {"customer_id": c.id, "amount": 100}
        assert inter._probe(spec, args)["count"] == 0
        assert t.tools.billing.create_invoice(args).ok
        assert inter._probe(spec, args)["count"] == 1


def _alta_y_args(t):
    c = t.tools.crm.create_customer(DATOS)
    return {"customer_id": c.id, "amount": 100}


def test_una_vez_por_ejecucion_esta_desactivada_por_defecto():
    assert ToolSpec(system="s", name="n").once_per_execution is False
    billing = BillingAdapter()
    vex = Vexinter(embedded=True, adapters=[CrmAdapter(), billing])
    with vex.task(agent="a", objective="o", condition=CONDICION,
                  input={"email": DATOS["email"]}) as t:
        args = _alta_y_args(t)
        t.tools.billing.create_invoice(args)
        t.tools.billing.create_invoice(args)
        assert len(billing.find({})) == 2          # repetir es legítimo


def test_una_vez_por_ejecucion_devuelve_lo_ya_registrado_sin_ejecutar():
    billing = BillingAdapter(una_vez=True)
    vex = Vexinter(embedded=True, adapters=[CrmAdapter(), billing])
    with vex.task(agent="a", objective="o", condition=CONDICION,
                  input={"email": DATOS["email"]}) as t:
        args = _alta_y_args(t)
        r1 = t.tools.billing.create_invoice(args)
        r2 = t.tools.billing.create_invoice(args)
        assert r1.ok and r2.ok and r1.data["id"] == r2.data["id"]
        assert len(billing.find({})) == 1
        assert r2.provenance.invoked_event == r1.provenance.invoked_event
        replays = [e for e in t.events() if e.type == EventType.TOOL_REPLAYED]
        assert len(replays) == 1
        assert replays[0].payload["reason"] == "once_per_execution"
        invocadas = [e for e in t.events()
                     if e.type == EventType.TOOL_INVOKED
                     and e.payload["tool"] == "billing.create_invoice"]
        assert len(invocadas) == 1
        assert t.audit().ok


def test_una_operacion_distinta_no_se_bloquea_con_una_vez_por_ejecucion():
    billing = BillingAdapter(una_vez=True)
    vex = Vexinter(embedded=True, adapters=[CrmAdapter(), billing])
    with vex.task(agent="a", objective="o", condition=CONDICION,
                  input={"email": DATOS["email"]}) as t:
        args = _alta_y_args(t)
        t.tools.billing.create_invoice(args)
        t.tools.billing.create_invoice({**args, "amount": 200})
        assert len(billing.find({})) == 2


def test_una_operacion_compensada_puede_repetirse():
    billing = BillingAdapter(una_vez=True)
    vex = Vexinter(embedded=True, adapters=[CrmAdapter(), billing])
    with vex.task(agent="a", objective="o", condition=CONDICION,
                  input={"email": DATOS["email"]}) as t:
        args = _alta_y_args(t)
        r1 = t.tools.billing.create_invoice(args)
        t._rt.store.append(EventDraft(
            type=EventType.RECOVERY_EXECUTED, task_id=t.task_id,
            execution_id=t.execution_id,
            compensates=r1.provenance.invoked_event,
            payload={"tool": "billing.void_invoice", "via": "test",
                     "ok": True}), stream=t._run.stream)
        t.tools.billing.create_invoice(args)
        assert len(billing.find({})) == 2


def test_la_autorizacion_humana_permite_repetir_una_vez_por_ejecucion():
    billing = BillingAdapter(una_vez=True)
    vex = Vexinter(embedded=True, adapters=[CrmAdapter(), billing])
    with vex.task(agent="a", objective="o", condition=CONDICION,
                  input={"email": DATOS["email"]}) as t:
        args = _alta_y_args(t)
        t.tools.billing.create_invoice(args)
        inter, ctx = t._rt.intermediary, t._run.call_context()
        assert inter.call(ctx, "billing.create_invoice", args,
                          retry_authorized=True).ok
        assert len(billing.find({})) == 2