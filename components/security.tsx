import { Cloud, FileSearch, KeyRound, Lock, OctagonX, ScanEye } from 'lucide-react'
import { Reveal } from './reveal'
import { SectionHeading } from './section-heading'

const items = [
  { icon: Lock, title: 'Zero-trust por defecto', body: 'Ningún agente confía en otro sin una identidad verificada.' },
  { icon: KeyRound, title: 'Claves por agente', body: 'Rotación automática y material criptográfico aislado.' },
  { icon: FileSearch, title: 'Auditoría exportable', body: 'Trazas firmadas listas para tu SIEM o equipo de cumplimiento.' },
  { icon: Cloud, title: 'Despliegue en tu nube', body: 'Ejecuta Vexinter dentro de tu VPC con residencia de datos configurable.' },
  { icon: OctagonX, title: 'Revocación instantánea', body: 'Corta permisos o canales de un agente en tiempo real.' },
  { icon: ScanEye, title: 'Detección de desvíos', body: 'Alertas cuando un agente actúa fuera de su patrón esperado.' },
]

export function Security() {
  return (
    <section id="seguridad" className="scroll-mt-28 px-6 py-28">
      <div className="mx-auto flex max-w-6xl flex-col gap-14">
        <SectionHeading
          eyebrow="Seguridad"
          title="Diseñado para entornos donde un error cuesta caro."
          description="Finanzas, salud, operaciones críticas: Vexinter asume que cada agente puede fallar y construye las barreras para que no importe."
        />
        <div className="glass grid overflow-hidden rounded-3xl sm:grid-cols-2 lg:grid-cols-3">
          {items.map((item, i) => (
            <Reveal key={item.title} delay={i * 70}>
              <div className="group flex h-full flex-col gap-4 border-b border-border p-8 transition-colors hover:bg-secondary sm:border-r">
                <item.icon
                  className="size-5 text-primary transition-transform duration-500 group-hover:scale-110"
                  aria-hidden="true"
                />
                <h3 className="font-display font-semibold">{item.title}</h3>
                <p className="text-sm leading-relaxed text-muted-foreground">{item.body}</p>
              </div>
            </Reveal>
          ))}
        </div>
      </div>
    </section>
  )
}
