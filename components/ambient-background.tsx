export function AmbientBackground() {
  return (
    <div aria-hidden="true" className="pointer-events-none fixed inset-0 z-0 overflow-hidden">
      <div className="horizon absolute inset-0" />
      <div className="dot-grid absolute inset-0" />
      <div className="dot-grid-scan absolute inset-0" />
      <div className="dot-grid-lit absolute inset-0" />
      <div className="cursor-glow absolute inset-0" />
      <div className="absolute inset-0 bg-[radial-gradient(ellipse_at_center,transparent_40%,var(--background)_95%)]" />
    </div>
  )
}
