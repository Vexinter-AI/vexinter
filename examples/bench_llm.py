"""Brazo con un modelo real del banco de fallos (§1, §4, §5).

Un agente real (OpenAI, tool calling) ejecuta la tarea contra los mismos
sistemas simulados y las mismas clases de falla de examples/bench_fallos.py.
Cuatro brazos, con y sin Vexinter y con y sin una herramienta de lectura que
permite al agente autoverificarse:

  solo          agente -> sistemas, sin registro, sin claves, sin verificación
  solo+lee      ídem, con billing.list_invoices (solo lectura)
  vexinter      agente -> Vexinter; después verify / recover / revisiones
  vexinter+lee  ídem, con billing.list_invoices

La VERDAD (oráculo) sale del estado interno de los simuladores, no del
verificador. Cada brazo es una corrida independiente del agente.

REGLA DE VALIDEZ: en la clase 'control' (sin fallas) todos los brazos tienen
que lograr el objetivo en todas las corridas. Si no, el agente está mal
armado y el resto de la tabla no se puede interpretar.

Requisitos:
  pip install -e ".[llm]"
  $env:OPENAI_API_KEY = "sk-..."        (nunca en el código)

Uso:
  python -m examples.bench_llm --clases control --n 2 --traza
  python -m examples.bench_llm --n 5
"""
import argparse
import os
import sys
from datetime import timedelta

import examples.demo_llm as dl
from examples.bench_fallos import FALLAS as _FALLAS_BASE
from examples.bench_fallos import oraculo
from examples.demo_coordinado import condicion_coordinada
from vexinter import Vexinter
from vexinter.core.events import now
from vexinter.core.tools import (
    IndeterminateOutcome,
    OperationClass,
    OperationRequest,
    OperationResult,
    ToolSpec,
)
from vexinter.demo import BillingSystem, CrmSystem


class _PierdeRespuestaSinIdem(BillingSystem):
    """Sin idempotencia: el efecto ocurre y la respuesta se pierde (una vez)."""

    def __init__(self):
        super().__init__(supports_idempotency=False, sondeable=True)
        self._hecho = False

    def invoke(self, tool, req):
        res = super().invoke(tool, req)
        if tool == "create_invoice" and not self._hecho:
            self._hecho = True
            raise IndeterminateOutcome("respuesta perdida (simulado)")
        return res


class _CorteAntesSinIdem(BillingSystem):
    """Sin idempotencia: corte ANTES del efecto (una vez); nada se persiste."""

    def __init__(self):
        super().__init__(supports_idempotency=False, sondeable=True)
        self._hecho = False

    def invoke(self, tool, req):
        if tool == "create_invoice" and not self._hecho:
            self._hecho = True
            raise IndeterminateOutcome("corte antes del efecto (simulado)")
        return super().invoke(tool, req)


class _RespuestaAmbigua(BillingSystem):
    """La escritura SÍ ocurre y devuelve ok=True, pero la respuesta no dice qué
    se creó y queda 'pendiente de confirmación' (como una API asíncrona): un
    agente prudente puede repetir la llamada para confirmar."""

    def invoke(self, tool, req):
        res = super().invoke(tool, req)
        if tool == "create_invoice" and res.ok:
            return OperationResult(ok=True, data={
                "recibido": True, "estado": "pendiente de confirmacion"})
        return res


FALLAS = {**_FALLAS_BASE,
          "respuesta_perdida_sin_idem": _PierdeRespuestaSinIdem,
          "corte_antes_sin_idem": _CorteAntesSinIdem,
          "respuesta_ambigua": _RespuestaAmbigua}

BRAZOS = {                      
    "solo": (False, False),
    "solo+lee": (False, True),
    "vexinter": (True, False),
    "vexinter+lee": (True, True),
}
COLS = ("silenciosas", "subestima", "duplicadas", "escaladas", "logradas",
        "errores")

_TRAZA = []        # (herramienta, argumentos, ok) de la corrida en curso


class _R:
    def __init__(self, ok, data, error):
        self.ok, self.data, self.error = ok, data, error


class _Directa:
    """Sin Vexinter: el agente llama a los sistemas tal cual, sin registro,
    sin claves de idempotencia y sin verificación."""

    def __init__(self, adapters):
        self._by = {a.system: a for a in adapters}
        self.available_tools = {f"{a.system}.{n}": s
                                for a in adapters
                                for n, s in a.tools().items()}

    def call(self, tool_key, args):
        system, _, name = tool_key.partition(".")
        return self._by[system].invoke(
            name, OperationRequest(tool=tool_key, args=args))


class _ConLectura:
    """Expone además una herramienta de SOLO LECTURA para que el agente pueda
    autoverificarse. Delega todo lo demás en el sistema real."""
    system = "billing"

    def __init__(self, inner):
        self._in = inner

    def tools(self):
        t = dict(self._in.tools())
        t["list_invoices"] = ToolSpec(
            system="billing", name="list_invoices",
            description="Lista las facturas de un cliente (solo lectura).",
            input_schema={"type": "object",
                          "properties": {"customer_id": {"type": "string"}},
                          "required": ["customer_id"]},
            operation_class=OperationClass.READ)
        return t

    def invoke(self, tool, req):
        if tool == "list_invoices":
            obs = self._in.observe({
                "type": "invoice", "many": True,
                "where": {"customer_id": req.args["customer_id"]}})
            return OperationResult(ok=True, data={
                "invoices": obs.data or [], "lectura": obs.consistency})
        return self._in.invoke(tool, req)

    def observe(self, query):
        return self._in.observe(query)


# -- el agente de demo_llm llama a _dispatch(); lo envolvemos para que un
#    corte de red o un error le lleguen al modelo como resultado de la
#    herramienta (igual en los cuatro brazos), para quitar la marca
#    '_simulado' del simulador (sería una pista) y para dejar una traza.
_dispatch_original = dl._dispatch


def _limpio(data):
    if isinstance(data, dict):
        return {k: v for k, v in data.items() if k != "_simulado"}
    return data


def _dispatch(task, tool_key, args):
    try:
        if isinstance(task, _Directa):
            res = task.call(tool_key, args)
        else:
            res = _dispatch_original(task, tool_key, args)
        out = _R(res.ok, _limpio(res.data), res.error)
    except IndeterminateOutcome:
        out = _R(False, None, "no hubo respuesta definitiva de la "
                              "herramienta: no se sabe si la operación "
                              "se realizó")
    except Exception as e:
        out = _R(False, None, f"{type(e).__name__}: {e}")
    visto = out.error if out.error else out.data
    base = dict(args) if isinstance(args, dict) else {}
    _TRAZA.append((tool_key, {**base, "ret": str(visto)}, out.ok))
    return out


dl._dispatch = _dispatch


def _resumen(args):
    if not isinstance(args, dict):
        return str(args)[:40]
    partes = []
    for k, v in args.items():
        txt = str(v)[:(110 if k == "ret" else 26)]
        partes.append(f"{k}={txt}".encode("ascii", "replace").decode())
    return ",".join(partes)


class _Agente(dl.OpenAIToolAgent):
    """Igual que el agente de demo_llm, con temperatura configurable (a
    temperatura 0 las repeticiones serían casi idénticas) y con las llamadas
    paralelas apagadas por defecto: el prompt pide crear el cliente ANTES de
    facturar, y en paralelo el modelo inventa el identificador."""

    def __init__(self, model=None, temperatura=1.0, paralelas=False,
                 esfuerzo=None):
        super().__init__(model=model)
        original = self._client.chat.completions.create

        def create(**kw):
            kw["temperature"] = temperatura
            if not paralelas:
                kw["parallel_tool_calls"] = False
            if esfuerzo:
                kw["reasoning_effort"] = esfuerzo
            return original(**kw)

        self._client.chat.completions.create = create
        if self._client.chat.completions.create is not create:
            raise RuntimeError(
                "no se pudo fijar la temperatura (versión de openai "
                "incompatible): se detiene antes de gastar")


def _cerrar(t, inner):
    """Lo que hace quien integra Vexinter después de que el agente termina."""
    v = t.verify()
    if v.status == "no_cumple":
        t.recover(failed_tool="billing.create_invoice")
        v = t.verify()
    elif v.status == "no_concluyente":
        if hasattr(inner, "tick"):
            inner.tick()               # recurso del simulador (ver límites)
        for k in range(1, 4):
            r = t.run_followups(at=now() + timedelta(seconds=61 * k))
            if r:
                v = r[-1]
                if v.status != "no_concluyente":
                    break
    return v


def ejecutar(llm, clase, brazo, i, verificar=False, aprobacion="auto",
             sondeo="correcto", una_vez=False):
    con_vexinter, con_lectura = BRAZOS[brazo]
    email = f"llm-{clase}-{brazo}-{i}@example.com".replace("+", "_")
    crm, inner = CrmSystem(), FALLAS[clase]()
    inner._aprobacion = aprobacion    
    inner._sondeo_ok = (sondeo == "correcto")
    inner._una_vez = una_vez
    billing = _ConLectura(inner) if con_lectura else inner
    allowed = set(dl.HERRAMIENTAS_AGENTE)
    if con_lectura:
        allowed.add("billing.list_invoices")
    objetivo = dl.OBJETIVO_ALTA
    if verificar and con_lectura:
        objetivo += (" Antes de dar la tarea por terminada, comprueba con la "
                     "herramienta de lectura de facturas que la factura "
                     "realmente existe.")
    contexto = {"email": email, "nombre": "Ana"}
    _TRAZA.clear()
    escalado = False
    if con_vexinter:
        vex = Vexinter(embedded=True, adapters=[crm, billing])
        with vex.task(agent="agente_llm", objective=dl.OBJETIVO_ALTA,
                      condition=condicion_coordinada(),
                      input={"email": email}) as t:
            rep = llm.run(t, objetivo, contexto, allowed=allowed)
            agente = rep.done is True
            v = _cerrar(t, inner)
            afirma = v.status == "cumple"       # lo que se le informa al operador
            escalado = len(t.pending_cases()) > 0
    else:
        rep = llm.run(_Directa([crm, billing]), objetivo, contexto,
                      allowed=allowed)
        agente = afirma = rep.done is True      # lo que afirma el agente
    logrado, emitidas = oraculo(crm, inner, email)
    fila = {"silenciosas": int(afirma and not logrado),
            "subestima": int((not afirma) and logrado),
            "duplicadas": int(emitidas > 1),
            "escaladas": int(escalado),
            "logradas": int(logrado),
            "errores": 0}
    linea = (f"agente={int(agente)} afirma={int(afirma)} "
             f"logrado={int(logrado)} emitidas={emitidas} "
             f"escalado={int(escalado)}")
    traza = " | ".join(
        f"{t}({_resumen(a)})->{'ok' if ok else 'ERR'}"
        for t, a, ok in _TRAZA)
    return fila, linea, traza


def imprimir_tabla(tabla, clases):
    print(f"{'clase':<18}{'brazo':<14}{'n':>4}"
          + "".join(f"{c:>13}" for c in COLS))
    suma = {b: dict.fromkeys(COLS + ("n",), 0) for b in BRAZOS}
    for clase in clases:
        for brazo in BRAZOS:
            f = tabla[(clase, brazo)]
            for c in COLS + ("n",):
                suma[brazo][c] += f[c]
            print(f"{clase:<18}{brazo:<14}{f['n']:>4}"
                  + "".join(f"{f[c]:>13}" for c in COLS))
        print()
    print("TOTAL")
    for brazo in BRAZOS:
        f = suma[brazo]
        print(f"{'':<18}{brazo:<14}{f['n']:>4}"
              + "".join(f"{f[c]:>13}" for c in COLS))


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--n", type=int, default=5,
                    help="repeticiones por clase y brazo")
    ap.add_argument("--clases", default=",".join(FALLAS),
                    help="lista separada por comas")
    ap.add_argument("--model", help="default: gpt-4o-mini "
                    "(o VEXINTER_LLM_MODEL)")
    ap.add_argument("--temperatura", type=float, default=1.0)
    ap.add_argument("--esfuerzo", choices=("minimal", "low", "medium", "high"),
                    help="reasoning_effort, solo para modelos que razonan")
    ap.add_argument("--paralelas", action="store_true",
                    help="permitir llamadas paralelas a herramientas "
                         "(reproduce el montaje que falló)")
    ap.add_argument("--traza", action="store_true",
                    help="imprimir cada llamada con sus argumentos")
    ap.add_argument("--verificar", action="store_true",
                    help="a los brazos +lee se les pide comprobar con la "
                         "herramienta de lectura antes de dar la tarea por "
                         "terminada")
    ap.add_argument("--aprobacion", choices=("auto", "human"), default="auto",
                    help="política de reintento de las escrituras sin "
                         "idempotencia: 'human' exige aprobación humana")
    ap.add_argument("--sondeo", choices=("correcto", "defectuoso"),
                    default="correcto",
                    help="'defectuoso' simula un sondeo de efecto mal definido "
                         "(cuenta algo que nunca cambia)")
    ap.add_argument("--una-vez", action="store_true",
                    help="la facturación declara 'una vez por ejecución': una "
                         "repetición idéntica tras un ok=True devuelve lo ya "
                         "registrado")
    ap.add_argument("--max-entrada", type=int, default=1_500_000,
                    help="tope duro de tokens de entrada")
    ap.add_argument("--max-salida", type=int, default=150_000,
                    help="tope duro de tokens de salida")
    a = ap.parse_args()

    clases = [c.strip() for c in a.clases.split(",") if c.strip()]
    for c in clases:
        if c not in FALLAS:
            sys.exit(f"clase desconocida: {c}. Válidas: {', '.join(FALLAS)}")
    if not os.environ.get("OPENAI_API_KEY"):
        sys.exit('Falta OPENAI_API_KEY: $env:OPENAI_API_KEY = "sk-..."')

    llm = _Agente(model=a.model, temperatura=a.temperatura,
                  paralelas=a.paralelas, esfuerzo=a.esfuerzo)
    print(f"modelo={llm._model} temperatura={a.temperatura} "
          f"llamadas_paralelas={a.paralelas} aprobacion={a.aprobacion} "
          f"sondeo={a.sondeo} una_vez={a.una_vez} esfuerzo={a.esfuerzo}\n")
    tabla = {(c, b): dict.fromkeys(COLS + ("n",), 0)
             for c in clases for b in BRAZOS}
    total = a.n * len(clases) * len(BRAZOS)
    k, corte = 0, False
    for i in range(a.n):
        for clase in clases:
            for brazo in BRAZOS:
                if (llm.usage["prompt"] >= a.max_entrada
                        or llm.usage["completion"] >= a.max_salida):
                    corte = True
                    break
                k += 1
                try:
                    fila, linea, traza = ejecutar(llm, clase, brazo, i,
                                                  a.verificar, a.aprobacion,
                                                  a.sondeo, a.una_vez)
                except Exception as e:
                    fila = dict.fromkeys(COLS, 0)
                    fila["errores"] = 1
                    linea = f"ERROR {type(e).__name__}: {str(e)[:120]}"
                    traza = ""
                for c in COLS:
                    tabla[(clase, brazo)][c] += fila[c]
                tabla[(clase, brazo)]["n"] += 1
                print(f"[{k}/{total}] {clase:<18}{brazo:<14}{linea}"
                      f"  | tokens {llm.usage['prompt']}"
                      f"+{llm.usage['completion']}", flush=True)
                if a.traza and traza:
                    print(f"      {traza}", flush=True)
            if corte:
                break
        if corte:
            break

    print()
    if corte:
        print("TOPE DE TOKENS ALCANZADO: la corrida se detuvo antes de "
              "terminar (la columna n muestra cuántas repeticiones se "
              "completaron por celda).\n")
    imprimir_tabla(tabla, clases)
    print(f"\ntokens: entrada={llm.usage['prompt']}, "
          f"salida={llm.usage['completion']}")
    tarifas = {"gpt-4o-mini": (0.15, 0.60), "gpt-4.1-mini": (0.40, 1.60),
               "gpt-5-mini": (0.25, 2.00)}
    tarifa = next((v for k, v in tarifas.items()
                   if llm._model.startswith(k)), None)
    if tarifa:
        costo = (llm.usage["prompt"] * tarifa[0]
                 + llm.usage["completion"] * tarifa[1]) / 1_000_000
        print(f"costo estimado: ~US$ {costo:.2f} (tarifa de lista; "
              "confirmalo en tu panel de uso)")


if __name__ == "__main__":
    main()