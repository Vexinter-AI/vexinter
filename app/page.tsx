import { AmbientBackground } from '@/components/ambient-background'
import { CallToAction, SiteFooter } from '@/components/closing'
import { CursorEffects } from '@/components/cursor-effects'
import { Developers } from '@/components/developers'
import { Hero } from '@/components/hero'
import { Marquee } from '@/components/marquee'
import { Pillars } from '@/components/pillars'
import { Security } from '@/components/security'
import { SiteNav } from '@/components/site-nav'
import { Workflow } from '@/components/workflow'

export default function Page() {
  return (
    <>
      <AmbientBackground />
      <SiteNav />
      <div className="relative z-10">
        <main>
          <Hero />
          <Marquee />
          <Pillars />
          <Workflow />
          <Developers />
          <Security />
          <CallToAction />
        </main>
        <SiteFooter />
      </div>
      <CursorEffects />
    </>
  )
}
