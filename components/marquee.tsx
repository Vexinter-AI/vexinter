const operations = [
  'policy.check',
  'memory.recall',
  'channel.encrypt',
  'identity.attest',
  'audit.append',
  'memory.forget',
  'tools.authorize',
  'channel.handshake',
  'action.verify',
  'tenant.isolate',
]

function Track({ hidden = false }: { hidden?: boolean }) {
  return (
    <ul aria-hidden={hidden || undefined} className="flex shrink-0 items-center gap-4 pr-4">
      {operations.map((op) => (
        <li
          key={op}
          className="glass flex items-center gap-2.5 rounded-full px-5 py-2.5 font-mono text-sm text-muted-foreground"
        >
          <span className="bg-brand-gradient size-1.5 rounded-full" />
          {op}
        </li>
      ))}
    </ul>
  )
}

export function Marquee() {
  return (
    <section aria-label="Operaciones verificadas por Vexinter" className="marquee relative py-6">
      <div className="overflow-hidden [mask-image:linear-gradient(to_right,transparent,#000_12%,#000_88%,transparent)]">
        <div className="marquee-track flex w-max">
          <Track />
          <Track hidden />
        </div>
      </div>
    </section>
  )
}
