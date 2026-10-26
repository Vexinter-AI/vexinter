import { Reveal } from './reveal'
import { SectionHeading } from './section-heading'
import { useState } from 'react'

const tabs = [
  {
    id: 'quickstart',
    name: '1. Quickstart',
    code: `from vexinter.sdk import Task
from vexinter.core.runtime import LocalRuntime
from vexinter.demo import CrmAdapter, BillingAdapter

# Inicializar runtime supervisado
rt = LocalRuntime([CrmAdapter(), BillingAdapter()])

# Ejecutar tarea con condición declarativa
with Task(rt, agent="soporte_bot", objective="Alta de cliente y factura",
          condition={"op": "equals", "a": {"from": "crm", "path": "status"}, "b": "active"},
          input={"email": "cliente@ejemplo.com"}) as t:
    
    c = t.tools.crm.create_customer({"name": "Juan Pérez", "email": "cliente@ejemplo.com"})
    t.tools.billing.create_invoice({"customer_id": c.id, "amount": 150})
    
    verdict = t.verify()
    print(f"Estado de cumplimiento: {verdict.status}")`
  },
  {
    id: 'async',
    name: '2. Async SDK',
    code: `import asyncio
from vexinter.remote import AsyncRemoteRuntime, AsyncRemoteTask
from vexinter.identity import AgentKeyMaterial

async def main():
    keys = AgentKeyMaterial.generate()
    async with AsyncRemoteRuntime("http://localhost:8000") as rt:
        async with AsyncRemoteTask(
            rt, agent="bot-async", objective="Verificación asíncrona",
            condition={"op": "equals", "a": {"from": "system", "path": "ok"}, "b": True}
        ) as t:
            res = await t.tools.system.ping({"ping": True})
            print("Resultado:", res)

asyncio.run(main())`
  },
  {
    id: 'privacy',
    name: '3. Privacidad y E2E',
    code: `from vexinter.privacy import InMemoryKeyRing, PrivacyStore
from vexinter.store_pg import PostgresEventStore

# Almacén con cifrado E2E y cumplimiento GDPR / derecho al olvido
inner = PostgresEventStore("postgresql://user:pass@localhost:5432/db")
ring = InMemoryKeyRing()
store = PrivacyStore(inner, ring)

# Los datos personales quedan redactados en claro en la BD y cifrados
store.erase(execution_id="exec_12345", reason="solicitud del titular")
print("Cadena auditada:", store.verify_chain("task:exec_12345").ok)`
  },
  {
    id: 'docker',
    name: '4. Docker & Metrics',
    code: `# Levantar servicio completo con Prometheus y PostgreSQL
docker compose up --build

# Consultar métricas de fiabilidad en tiempo real (Prometheus format)
curl -H "X-Vex-Admin: tu-token" http://localhost:8000/metrics

# Inspeccionar esquema OpenAPI
curl http://localhost:8000/openapi.json`
  }
]

const TOKEN = /("[^"]*"|\b(?:from|import|with|as|if|print|async|def|async with|await)\b)/g

function highlight(line: string) {
  return line.split(TOKEN).map((part, i) => {
    if (part.startsWith('"')) return <span key={i} className="text-accent">{part}</span>
    if (/^(from|import|with|as|if|print|async|def|await)$/.test(part)) return <span key={i} className="text-primary">{part}</span>
    return <span key={i}>{part}</span>
  })
}

export function Developers() {
  const [activeTab, setActiveTab] = useState(tabs[0].id)
  const currentTab = tabs.find(t => t.id === activeTab) || tabs[0]
  const lines = currentTab.code.split('\n')

  return (
    <section id="desarrolladores" className="scroll-mt-28 px-6 py-28">
      <div className="mx-auto max-w-6xl">
        <div className="mb-16 text-center">
          <SectionHeading
            eyebrow="Documentación & Desarrolladores"
            title="Construye agentes con garantías formales en minutos"
            description="Explora las primitivas de Vexinter para Python, SDK asíncrono, cifrado E2E de extremo a extremo y observabilidad con Prometheus."
          />
        </div>

        <div className="grid items-start gap-12 lg:grid-cols-12">
          {/* Navegación y explicación */}
          <div className="flex flex-col gap-6 lg:col-span-5">
            <h3 className="font-display text-xl font-bold">Guía de Integración Rápida</h3>
            <p className="text-sm leading-relaxed text-muted-foreground">
              Vexinter se integra de forma transparente con tu stack actual. Selecciona una sección para ver los ejemplos de código listos para producción.
            </p>
            <div className="flex flex-col gap-2.5">
              {tabs.map((tab) => (
                <button
                  key={tab.id}
                  onClick={() => setActiveTab(tab.id)}
                  className={`flex items-center justify-between rounded-xl px-5 py-3.5 text-left font-mono text-sm transition-all ${
                    activeTab === tab.id
                      ? 'bg-primary/10 text-primary border border-primary/20 shadow-sm'
                      : 'glass hover:bg-muted/50 text-muted-foreground'
                  }`}
                >
                  <span>{tab.name}</span>
                  <span className="text-xs">→</span>
                </button>
              ))}
            </div>

            <div className="glass mt-4 rounded-2xl p-6">
              <h4 className="font-display text-sm font-semibold mb-2">💡 ¿Necesitas soporte Enterprise?</h4>
              <p className="text-xs text-muted-foreground leading-relaxed">
                Para despliegues en VPC privada, conectores personalizados o soporte 24/7 con cumplimiento SOC2 y GDPR, contáctanos directamente.
              </p>
            </div>
          </div>

          {/* Bloque de código interactivo */}
          <div className="lg:col-span-7">
            <Reveal delay={150}>
              <div className="glass border-gradient overflow-hidden rounded-3xl shadow-2xl">
                <div className="flex items-center justify-between border-b border-border px-5 py-4">
                  <div className="flex items-center gap-2">
                    <span className="size-3 rounded-full bg-destructive/60" />
                    <span className="size-3 rounded-full bg-yellow-500/60" />
                    <span className="size-3 rounded-full bg-green-500/60" />
                    <span className="ml-3 font-mono text-xs font-medium text-muted-foreground">
                      {currentTab.id}.py
                    </span>
                  </div>
                  <span className="font-mono text-[11px] text-muted-foreground bg-muted px-2.5 py-1 rounded-md">
                    Python 3.11+
                  </span>
                </div>
                <pre className="overflow-x-auto p-6 font-mono text-[13px] leading-7 bg-background/50">
                  <code>
                    {lines.map((line, i) => (
                      <div key={i} className="flex">
                        <span className="mr-6 w-5 shrink-0 select-none text-right text-muted-foreground/40">{i + 1}</span>
                        <span className="text-foreground/90">{highlight(line)}</span>
                      </div>
                    ))}
                  </code>
                </pre>
              </div>
            </Reveal>
          </div>
        </div>
      </div>
    </section>
  )
}
