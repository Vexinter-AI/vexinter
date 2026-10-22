import { ArrowRight, Check } from 'lucide-react'
import { Fragment } from 'react'
import { Reveal } from './reveal'

const logLines = [
  { agent: 'billing-07', action: 'payments.refund', ms: 12 },
  { agent: 'support-12', action: 'memory.recall', ms: 8 },
  { agent: 'ops-core', action: 'channel.send → audit', ms: 5 },
  { agent: 'research-03', action: 'tools.browse', ms: 17 },
]

const headlineWords = [
  { text: 'Verificación,' },
  { text: 'memoria' },
  { text: 'y' },
  { text: 'comunicación' },
  { text: 'segura' },
  { text: 'para' },
  { text: 'agentes.', highlight: true },
]

export function Hero() {
  return (
    <section className="relative flex min-h-svh items-center px-6 pb-20 pt-36">
      <div className="mx-auto grid w-full max-w-6xl items-center gap-16 lg:grid-cols-[minmax(0,1fr)_minmax(340px,420px)] lg:gap-20">
        <div className="flex max-w-2xl flex-col gap-8">
          <h1 className="font-display text-4xl font-semibold leading-[1.08] tracking-tight text-balance md:text-6xl">
            <span className="sr-only">{headlineWords.map((w) => w.text).join(' ')}</span>
            <span aria-hidden="true">
              {headlineWords.map((word, i) => (
                <Fragment key={word.text}>
                  <span className="word-mask">
                    <span
                      className={word.highlight ? 'word-in text-gradient' : 'word-in'}
                      style={{ animationDelay: `${150 + i * 70}ms` }}
                    >
                      {word.text}
                    </span>
                  </span>{' '}
                </Fragment>
              ))}
            </span>
          </h1>

          <Reveal delay={200}>
            <p className="max-w-xl text-lg leading-relaxed text-muted-foreground text-pretty">
              Vexinter valida cada acción operativa, mantiene memoria dinámica entre sesiones y cifra cada mensaje entre
              agentes. La capa que necesitas para llevar IA a producción sin perder el control.
            </p>
          </Reveal>

          <Reveal delay={300} className="flex flex-wrap items-center gap-4">
            <a
              href="#acceso"
              data-magnetic
              className="shine bg-brand-gradient group inline-flex items-center gap-2 rounded-full px-7 py-3.5 font-semibold text-primary-foreground shadow-[0_0_40px_-8px_var(--primary)] transition-[filter,transform] hover:scale-[1.03] hover:brightness-110"
            >
              Solicitar acceso
              <ArrowRight className="size-4 transition-transform group-hover:translate-x-1" aria-hidden="true" />
            </a>
            <a
              href="#desarrolladores"
              data-magnetic
              className="glass rounded-full px-7 py-3.5 font-medium text-foreground transition-colors hover:border-primary/40"
            >
              Ver la API
            </a>
          </Reveal>
        </div>

        <Reveal delay={450} className="w-full max-w-md lg:justify-self-end">
          <div className="glass border-gradient rounded-2xl p-5 font-mono text-xs">
            <div className="mb-4 flex items-center justify-between text-muted-foreground">
              <span>verificación en vivo</span>
              <span className="text-primary">● online</span>
            </div>
            <ul className="flex flex-col gap-2.5">
              {logLines.map((line, i) => (
                <li
                  key={line.agent}
                  className="animate-log-in flex items-center gap-3"
                  style={{ animationDelay: `${900 + i * 350}ms` }}
                >
                  <Check className="size-3.5 shrink-0 text-primary" aria-hidden="true" />
                  <span className="text-foreground">{line.agent}</span>
                  <span className="truncate text-muted-foreground">{line.action}</span>
                  <span className="ml-auto text-accent">{line.ms}ms</span>
                </li>
              ))}
            </ul>
          </div>
        </Reveal>
      </div>
    </section>
  )
}
