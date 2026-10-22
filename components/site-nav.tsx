'use client'

import { Logo } from './logo'

const links = [
  { href: '#plataforma', label: 'Platforma' },
  { href: '#como-funciona', label: 'Cómo funciona' },
  { href: '#desarrolladores', label: 'Desarrolladores' },
  { href: '#seguridad', label: 'Seguridad' },
]

export function SiteNav() {
  return (
    <header className="fixed inset-x-0 top-4 z-50 flex justify-center px-4">
      <nav
        aria-label="Main navigation"
        className="glass flex w-full max-w-5xl items-center justify-between overflow-hidden rounded-full border-white/10! bg-background/35! py-2 pl-6 pr-2 shadow-[0_12px_40px_rgba(0,0,0,0.18)] backdrop-blur-2xl"
      >
        <span aria-hidden="true" className="scroll-progress bg-brand-gradient absolute inset-x-0 bottom-0 h-px" />
        <a href="#" aria-label="Vexinter, home">
          <Logo className="text-xl" />
        </a>
        <ul className="hidden items-center gap-8 md:flex">
          {links.map((link) => (
            <li key={link.href}>
              <a
                href={link.href}
                onClick={(event) => {
                  const target = document.querySelector(link.href)
                  if (!target) return
                  event.preventDefault()

                  const start = window.scrollY
                  const destination = target.getBoundingClientRect().top + start - 24
                  const distance = destination - start
                  const duration = Math.min(1100, Math.max(550, Math.abs(distance) * 0.55))
                  const startedAt = performance.now()

                  const animateScroll = (now: number) => {
                    const progress = Math.min(1, (now - startedAt) / duration)
                    const eased = progress < 0.5
                      ? 4 * progress * progress * progress
                      : 1 - Math.pow(-2 * progress + 2, 3) / 2
                    window.scrollTo(0, start + distance * eased)
                    if (progress < 1) requestAnimationFrame(animateScroll)
                  }

                  requestAnimationFrame(animateScroll)
                  window.history.pushState(null, '', link.href)
                }}
                className="link-underline text-sm text-muted-foreground transition-colors hover:text-foreground"
              >
                {link.label}
              </a>
            </li>
          ))}
        </ul>
        <div className="flex items-center gap-2">
          <a
            href="#acceso"
            data-magnetic
            className="shine bg-brand-gradient rounded-full px-5 py-2.5 text-sm font-semibold text-primary-foreground transition-[filter,transform] hover:scale-[1.03] hover:brightness-110"
          >
            Solicitar acceso
          </a>
        </div>
      </nav>
    </header>
  )
}
