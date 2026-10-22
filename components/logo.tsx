import { cn } from '@/lib/utils'

export function Logo({ className }: { className?: string }) {
  return (
    <span
      className={cn(
        'font-display lowercase font-semibold tracking-tight bg-[linear-gradient(100deg,#36EB50,#97EB11)] bg-clip-text text-transparent',
        className,
      )}
    >
      vexinter
    </span>
  )
}
