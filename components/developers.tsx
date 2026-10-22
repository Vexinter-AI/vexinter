import { Reveal } from './reveal'
import { SectionHeading } from './section-heading'

const code = `import { Vexinter } from "@vexinter/sdk"

const vx = new Vexinter({ apiKey: process.env.VEXINTER_KEY })

const agent = await vx.agents.register({
  name: "billing-agent",
  scopes: ["payments:refund"],
})

const result = await agent.verify({
  action: "payments.refund",
  input: { orderId: "ord_9281", amount: 4900 },
})

if (result.approved) {
  await agent.memory.write({ kind: "episodic", data: result.trace })
  await agent.channel("ops-agent").send({ type: "refund.done", ref: result.id })
}`

const TOKEN = /("[^"]*"|\b(?:import|from|const|await|new|if)\b)/g

function highlight(line: string) {
  return line.split(TOKEN).map((part, i) => {
    if (part.startsWith('"')) return <span key={i} className="text-accent">{part}</span>
    if (/^(import|from|const|await|new|if)$/.test(part)) return <span key={i} className="text-primary">{part}</span>
    return <span key={i}>{part}</span>
  })
}

const features = [
  { title: 'SDK tipado', body: 'TypeScript y Python, con tipos generados desde tus políticas.' },
  { title: 'Agnóstico al modelo', body: 'Funciona con cualquier LLM, framework de agentes o runtime.' },
  { title: 'Trazas completas', body: 'Cada verificación devuelve una traza firmada que puedes auditar.' },
]

export function Developers() {
  const lines = code.split('\n')
  return (
    <section id="desarrolladores" className="scroll-mt-28 px-6 py-28">
      <div className="mx-auto grid max-w-6xl items-center gap-14 lg:grid-cols-2">
        <div className="flex flex-col gap-10">
          <SectionHeading
            eyebrow="Desarrolladores"
            title="Una API. Tres primitivas. Cero fricción."
            description="Integra verificación, memoria y mensajería en tu agente con unas pocas líneas, sin reescribir tu stack."
          />
          <ul className="flex flex-col gap-5">
            {features.map((f, i) => (
              <Reveal as="li" key={f.title} delay={i * 100} className="flex gap-4">
                <span className="bg-brand-gradient mt-2 size-2 shrink-0 rounded-full" aria-hidden="true" />
                <div>
                  <h3 className="font-display font-semibold">{f.title}</h3>
                  <p className="text-sm leading-relaxed text-muted-foreground">{f.body}</p>
                </div>
              </Reveal>
            ))}
          </ul>
        </div>

        <Reveal delay={150}>
          <div className="glass border-gradient overflow-hidden rounded-3xl">
            <div className="flex items-center gap-2 border-b border-border px-5 py-3.5">
              <span className="size-2.5 rounded-full bg-muted-foreground/40" />
              <span className="size-2.5 rounded-full bg-muted-foreground/40" />
              <span className="size-2.5 rounded-full bg-muted-foreground/40" />
              <span className="ml-3 font-mono text-xs text-muted-foreground">agent.ts</span>
            </div>
            <pre className="overflow-x-auto p-5 font-mono text-[13px] leading-6">
              <code>
                {lines.map((line, i) => (
                  <div key={i} className="flex">
                    <span className="mr-5 w-5 shrink-0 select-none text-right text-muted-foreground/50">{i + 1}</span>
                    <span className="text-foreground/90">{highlight(line)}</span>
                  </div>
                ))}
              </code>
            </pre>
          </div>
        </Reveal>
      </div>
    </section>
  )
}
