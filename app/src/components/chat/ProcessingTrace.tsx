import { Check, ChevronDown, CircleAlert } from 'lucide-react'
import type { ProgressStep } from '@/types'

function stepText(step: ProgressStep): string {
  if (step.status === 'failed') return `${step.label}未完成`
  if (step.status === 'active') return `正在${step.label}…`
  return `已${step.label}`
}

/** Completed assistant action trace; collapsed by default, restored from message.trace. */
export function ProcessingTrace({ steps }: { steps: ProgressStep[] }) {
  if (steps.length === 0) return null
  const failed = steps.some((step) => step.status === 'failed')
  return (
    <details className="processing-trace msg-rise" data-testid="processing-trace">
      <summary>
        <span className="inline-flex items-center gap-1.5">
          {failed
            ? <CircleAlert className="size-3.5" aria-hidden="true" />
            : <Check className="size-3.5" aria-hidden="true" />}
          {failed ? `处理了 ${steps.length} 步，有未完成项` : `已处理 ${steps.length} 步`}
        </span>
        <span className="processing-trace-toggle">
          查看过程
          <ChevronDown className="trace-chevron size-3.5" aria-hidden="true" />
        </span>
      </summary>
      <ol className="processing-trace-steps" aria-label="处理过程">
        {steps.map((step) => (
          <li key={step.key} className="flex items-start gap-2">
            <span
              aria-hidden="true"
              className={
                step.status === 'failed'
                  ? 'mt-[0.45rem] size-1.5 shrink-0 rounded-full bg-[var(--danger)]'
                  : 'mt-[0.45rem] size-1.5 shrink-0 rounded-full bg-[var(--leaf-300)]'
              }
            />
            <span>{stepText(step)}</span>
          </li>
        ))}
      </ol>
    </details>
  )
}
