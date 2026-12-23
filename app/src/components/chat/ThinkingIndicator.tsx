import { Check, CircleAlert, LoaderCircle } from 'lucide-react'
import type { ProgressStep } from '@/types'

function stepText(step: ProgressStep): string {
  if (step.status === 'failed') return `${step.label}未完成`
  if (step.status === 'active') return `正在${step.label}…`
  return `已${step.label}`
}

/** Live, server-emitted short steps. No timers and no chain-of-thought. */
export function ThinkingIndicator({ steps = [] }: { steps?: ProgressStep[] }) {
  const visible = steps.slice(-4)
  return (
    <div
      role="status"
      aria-live="polite"
      aria-label="一寸正在处理"
      data-testid="thinking-indicator"
      className="msg-rise flex w-full min-w-0 items-start gap-2.5"
    >
      <span aria-hidden="true" className="leaf-seal mt-0.5 grid size-8 shrink-0 place-items-center rounded-full">
        <span className="font-display text-[15px] font-semibold leading-none text-[var(--paper-50)]">寸</span>
      </span>
      <div className="reply-note progress-note min-w-0">
        <div className="flex items-center gap-2 text-[11px] font-medium leading-5 tracking-[0.1em] text-[var(--leaf-700)]">
          <LoaderCircle className="size-3.5 animate-spin" aria-hidden="true" />
          处理中
        </div>
        {visible.length > 0 && (
          <ol className="mt-1.5 grid gap-1.5" aria-label="处理步骤">
            {visible.map((step) => (
              <li key={step.key} className="flex items-start gap-2 text-[13.5px] leading-6 text-[var(--ink-600)]">
                <span className="mt-[0.4rem] grid size-3.5 shrink-0 place-items-center" aria-hidden="true">
                  {step.status === 'active'
                    ? <LoaderCircle className="size-3.5 animate-spin text-[var(--leaf-700)]" />
                    : step.status === 'failed'
                      ? <CircleAlert className="size-3.5 text-[var(--danger)]" />
                      : <Check className="size-3.5 text-[var(--leaf-700)]" />}
                </span>
                <span>{stepText(step)}</span>
              </li>
            ))}
          </ol>
        )}
      </div>
    </div>
  )
}
