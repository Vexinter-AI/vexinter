import { ArrowRight } from 'lucide-react'
import { Logo } from './logo'
import { Reveal } from './reveal'

export function CallToAction() {
  return (
    <section id="acceso" className="scroll-mt-28 px-6 py-28">
      <Reveal className="mx-auto max-w-5xl">
        <div className="glass border-gradient relative overflow-hidden rounded-[2.5rem] px-8 py-20 text-center md:px-16">
          <div
            aria-hidden="true"
            className="bg-brand-gradient absolute -top-px left-1/2 h-px w-2/3 -translate-x-1/2 opacity-80"
          />
          <div className="mx-auto flex max-w-2xl flex-col items-center gap-6">
            <h2 className="font-display text-4xl font-semibold leading-tight tracking-tight text-balance md:text-6xl">
              Lleva tus agentes a producción <span className="text-gradient">con confianza</span>.
            </h2>
            <p className="text-lg leading-relaxed text-muted-foreground text-pretty">
              Estamos incorporando a equipos seleccionados. Cuéntanos qué están construyendo y te daremos acceso
              anticipado.
            </p>
            <div className="mt-2 flex flex-wrap justify-center gap-4">
              <a
                href="mailto:hola@vexinter.ai?subject=Acceso%20anticipado"
                data-magnetic
              className="shine bg-brand-gradient group inline-flex items-center gap-2 rounded-full px-7 py-3.5 font-semibold text-primary-foreground shadow-[0_0_50px_-10px_var(--primary)] transition-[filter,transform] hover:scale-[1.03] hover:brightness-110"
              >
                Solicitar acceso
                <ArrowRight className="size-4 transition-transform group-hover:translate-x-1" aria-hidden="true" />
              </a>
              <a
                href="mailto:ventas@vexinter.ai"
                className="glass rounded-full px-7 py-3.5 font-medium transition-colors hover:border-primary/40"
              >
                Hablar con el equipo
              </a>
            </div>
          </div>
        </div>
      </Reveal>
    </section>
  )
}

export function SiteFooter() {
  return (
    <footer className="border-t border-border px-6 py-10">
      <div className="mx-auto flex max-w-6xl flex-col items-center justify-between gap-6 md:flex-row">
        <Logo className="text-2xl" />
        <nav aria-label="Pie de página" className="flex flex-wrap justify-center gap-6 text-sm text-muted-foreground">
          <a href="#plataforma" className="hover:text-foreground">Plataforma</a>
          <a href="#desarrolladores" className="hover:text-foreground">Desarrolladores</a>
          <a href="#seguridad" className="hover:text-foreground">Seguridad</a>
          <a href="mailto:hola@vexinter.ai" className="hover:text-foreground">Contacto</a>
        </nav>
        <p className="text-sm text-muted-foreground">© 2026 Vexinter</p>
      </div>
    </footer>
  )
}
