'use client'

import { useEffect, useRef } from 'react'

const INTERACTIVE = 'a, button, [role="button"]'

export function CursorEffects() {
  const dotRef = useRef<HTMLDivElement>(null)
  const ringRef = useRef<HTMLDivElement>(null)

  useEffect(() => {
    const root = document.documentElement
    const finePointer = window.matchMedia('(pointer: fine)').matches
    const reduceMotion = window.matchMedia('(prefers-reduced-motion: reduce)').matches
    const dot = dotRef.current
    const ring = ringRef.current

    let mx = window.innerWidth / 2
    let my = window.innerHeight / 3
    let rx = mx
    let ry = my
    let frame = 0
    let litCard: HTMLElement | null = null
    let tiltCard: HTMLElement | null = null
    let magnet: HTMLElement | null = null

    if (finePointer) root.classList.add('custom-cursor')
    root.style.setProperty('--mx', `${mx}px`)
    root.style.setProperty('--my', `${my}px`)

    const resetTilt = (el: HTMLElement | null) => {
      el?.style.setProperty('--rx', '0deg')
      el?.style.setProperty('--ry', '0deg')
    }

    const onMove = (e: PointerEvent) => {
      mx = e.clientX
      my = e.clientY
      root.style.setProperty('--mx', `${mx}px`)
      root.style.setProperty('--my', `${my}px`)
      if (ring) ring.dataset.visible = 'true'
      if (dot) dot.dataset.visible = 'true'

      const target = e.target instanceof Element ? e.target : null
      if (!target) return

      const card = target.closest<HTMLElement>('.glass')
      if (card !== litCard) {
        litCard?.removeAttribute('data-lit')
        litCard = card
        card?.setAttribute('data-lit', 'true')
      }
      if (card) {
        const r = card.getBoundingClientRect()
        card.style.setProperty('--sx', `${mx - r.left}px`)
        card.style.setProperty('--sy', `${my - r.top}px`)
      }

      const tilt = target.closest<HTMLElement>('.glass-hover')
      if (tilt !== tiltCard) {
        resetTilt(tiltCard)
        tiltCard = tilt
      }
      if (tilt && !reduceMotion) {
        const r = tilt.getBoundingClientRect()
        const px = (mx - r.left) / r.width - 0.5
        const py = (my - r.top) / r.height - 0.5
        tilt.style.setProperty('--rx', `${(-py * 8).toFixed(2)}deg`)
        tilt.style.setProperty('--ry', `${(px * 10).toFixed(2)}deg`)
      }

      const magnetic = target.closest<HTMLElement>('[data-magnetic]')
      if (magnetic !== magnet) {
        if (magnet) magnet.style.transform = ''
        magnet = magnetic
      }
      if (magnetic && !reduceMotion) {
        const r = magnetic.getBoundingClientRect()
        const dx = (mx - (r.left + r.width / 2)) * 0.3
        const dy = (my - (r.top + r.height / 2)) * 0.4
        magnetic.style.transform = `translate(${dx.toFixed(1)}px, ${dy.toFixed(1)}px)`
      }

      if (ring) ring.dataset.state = target.closest(INTERACTIVE) ? 'link' : 'idle'
    }

    const onDown = (e: PointerEvent) => {
      if (ring) ring.dataset.pressed = 'true'
      if (reduceMotion || e.pointerType !== 'mouse') return
      const ripple = document.createElement('span')
      ripple.className = 'click-ripple'
      ripple.style.left = `${e.clientX}px`
      ripple.style.top = `${e.clientY}px`
      ripple.setAttribute('aria-hidden', 'true')
      document.body.appendChild(ripple)
      ripple.addEventListener('animationend', () => ripple.remove(), { once: true })
    }

    const onUp = () => {
      if (ring) ring.dataset.pressed = 'false'
    }

    const onLeave = () => {
      if (ring) ring.dataset.visible = 'false'
      if (dot) dot.dataset.visible = 'false'
      litCard?.removeAttribute('data-lit')
      litCard = null
      resetTilt(tiltCard)
      tiltCard = null
      if (magnet) magnet.style.transform = ''
      magnet = null
    }

    const loop = () => {
      const ease = reduceMotion ? 1 : 0.18
      rx += (mx - rx) * ease
      ry += (my - ry) * ease
      if (dot) dot.style.transform = `translate3d(${mx}px, ${my}px, 0)`
      if (ring) ring.style.transform = `translate3d(${rx}px, ${ry}px, 0)`
      frame = requestAnimationFrame(loop)
    }

    window.addEventListener('pointermove', onMove, { passive: true })
    window.addEventListener('pointerdown', onDown, { passive: true })
    window.addEventListener('pointerup', onUp, { passive: true })
    document.documentElement.addEventListener('pointerleave', onLeave)
    if (finePointer) frame = requestAnimationFrame(loop)

    return () => {
      cancelAnimationFrame(frame)
      root.classList.remove('custom-cursor')
      window.removeEventListener('pointermove', onMove)
      window.removeEventListener('pointerdown', onDown)
      window.removeEventListener('pointerup', onUp)
      document.documentElement.removeEventListener('pointerleave', onLeave)
    }
  }, [])

  return (
    <div aria-hidden="true" className="cursor-layer">
      <div ref={ringRef} className="cursor-ring" data-state="idle" data-visible="false">
        <span className="cursor-ring-inner" />
      </div>
      <div ref={dotRef} className="cursor-dot" data-visible="false" />
    </div>
  )
}
