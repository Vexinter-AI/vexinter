import { BrainCircuit, ShieldCheck, Waypoints } from 'lucide-react'
import { Reveal } from './reveal'
import { SectionHeading } from './section-heading'

const pillars = [
  {
    icon: ShieldCheck,
    title: 'Verificación operativa',
    body: 'Cada acción de un agente se valida contra políticas, permisos y contexto antes de ejecutarse, con pruebas criptográficas auditables.',
    points: ['Políticas declarativas', 'Atestación por acción', 'Registro inmutable'],
  },
  {
    icon: BrainCircuit,
    title: 'Memoria dinámica',
    body: 'Memoria episódica, semántica y de trabajo que evoluciona con el agente, con control de retención y aislamiento estricto por tenant.',
    points: ['Recuperación contextual', 'Olvido programado', 'Aislamiento por tenant'],
  },
  {
    icon: Waypoints,
    title: 'Comunicación segura',
    body: 'Canales cifrados de extremo a extremo entre agentes, con identidad verificable y permisos granulares por tipo de mensaje.',
    points: ['Identidad por agente', 'Cifrado E2E', 'Permisos por canal'],
  },
]

export function Pillars() {
  return (
    <section id="plataforma" className="scroll-mt-28 px-6 py-28">
      <div className="mx-auto flex max-w-6xl flex-col gap-14">
        <SectionHeading
          eyebrow="Plataforma"
          title="Tres capas. Un solo protocolo de confianza."
          description="Vexinter se sitúa entre tus agentes y el mundo real, para que cada decisión sea verificable, cada recuerdo útil y cada mensaje privado."
        />
        <div className="grid gap-5 md:grid-cols-3">
          {pillars.map((pillar, i) => (
            <Reveal key={pillar.title} delay={i * 120}>
              <article className="glass glass-hover group flex h-full flex-col gap-6 rounded-3xl p-7">
                <div className="bg-brand-gradient flex size-12 items-center justify-center rounded-2xl text-primary-foreground transition-transform duration-500 ease-out group-hover:-rotate-6 group-hover:scale-110">
                  <pillar.icon className="size-6" aria-hidden="true" />
                </div>
                <div className="flex flex-col gap-3">
                  <h3 className="font-display text-xl font-semibold">{pillar.title}</h3>
                  <p className="leading-relaxed text-muted-foreground">{pillar.body}</p>
                </div>
                <ul className="mt-auto flex flex-wrap gap-2">
                  {pillar.points.map((point) => (
                    <li
                      key={point}
                      className="rounded-full border border-border bg-secondary px-3 py-1 text-xs text-foreground"
                    >
                      {point}
                    </li>
                  ))}
                </ul>
              </article>
            </Reveal>
          ))}
        </div>
      </div>
    </section>
  )
}
