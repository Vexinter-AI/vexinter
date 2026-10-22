import { Reveal } from './reveal'

export function SectionHeading({
  eyebrow,
  title,
  description,
}: {
  eyebrow: string
  title: string
  description?: string
}) {
  return (
    <Reveal className="flex max-w-2xl flex-col gap-4">
      <span className="font-mono text-xs uppercase tracking-[0.2em] text-primary">{eyebrow}</span>
      <h2 className="font-display text-4xl font-semibold leading-tight tracking-tight text-balance md:text-5xl">
        {title}
      </h2>
      {description && <p className="text-lg leading-relaxed text-muted-foreground text-pretty">{description}</p>}
    </Reveal>
  )
}
