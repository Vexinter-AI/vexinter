import { Reveal } from './reveal'
import { SectionHeading } from './section-heading'

const steps = [
  {
    title: 'Registra',
    body: 'Cada agente recibe una identidad criptográfica y un conjunto de permisos explícitos.',
  },
  {
    title: 'Verifica',
    body: 'Antes de actuar, la intención se evalúa contra políticas y contexto en milisegundos.',
  },
  {
    title: 'Recuerda',
    body: 'El resultado y su traza se persisten en memoria dinámica, lista para la siguiente decisión.',
  },
  {
    title: 'Comunica',
    body: 'Los agentes coordinan por canales cifrados con remitente verificable y sin intermediarios.',
  },
]

export function Workflow() {
  return (
    <section id="como-funciona" className="scroll-mt-28 px-6 py-28">
      <div className="mx-auto flex max-w-6xl flex-col gap-14">
        <SectionHeading
          eyebrow="Cómo funciona"
          title="Del primer registro a la coordinación entre agentes."
        />
        <div className="relative">
          <div
            aria-hidden="true"
            className="bg-brand-gradient absolute left-0 right-0 top-7 hidden h-px opacity-40 md:block"
          />
          <ol className="relative grid gap-5 md:grid-cols-4">
            {steps.map((step, i) => (
              <Reveal as="li" key={step.title} delay={i * 120} className="flex flex-col gap-5">
                <span className="glass flex size-14 items-center justify-center rounded-full font-mono text-sm text-primary">
                  {String(i + 1).padStart(2, '0')}
                </span>
                <div className="glass rounded-2xl p-6">
                  <h3 className="font-display text-lg font-semibold">{step.title}</h3>
                  <p className="mt-2 text-sm leading-relaxed text-muted-foreground">{step.body}</p>
                </div>
              </Reveal>
            ))}
          </ol>
        </div>
      </div>
    </section>
  )
}
