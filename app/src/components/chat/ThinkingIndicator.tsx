import { useEffect, useState } from 'react'

const STAGES: Array<{ after: number; label: string }> = [
  { after: 0, label: '正在理解…' },
  { after: 2800, label: '正在查找、整理…' },
  { after: 8000, label: '正在认真核对…' },
]

/** 同步等待回复期间的适度进度提示（不是模型思维链）。 */
export function ThinkingIndicator() {
  const [stage, setStage] = useState(0)

  useEffect(() => {
    const timers = STAGES.slice(1).map((item, index) => window.setTimeout(() => setStage(index + 1), item.after))
    return () => timers.forEach((timer) => window.clearTimeout(timer))
  }, [])

  const label = STAGES[Math.min(stage, STAGES.length - 1)].label

  return (
    <div
      role="status"
      aria-live="polite"
      aria-label={`一寸${label.replace(/…$/, '')}`}
      data-testid="thinking-indicator"
      className="msg-rise flex w-full items-start gap-2.5"
    >
      <span aria-hidden="true" className="leaf-seal mt-0.5 grid size-8 shrink-0 place-items-center rounded-full">
        <span className="font-display text-[15px] font-semibold leading-none text-[var(--paper-50)]">寸</span>
      </span>
      <div className="flex min-w-0 items-center gap-2.5 rounded-[18px] rounded-tl-[7px] border border-[var(--line-soft)] bg-[var(--surface)]/70 px-3.5 py-2.5">
        <span className="flex items-center gap-1" aria-hidden="true">
          <span className="thinking-dot size-1.5 rounded-full bg-[var(--leaf-700)]" />
          <span className="thinking-dot size-1.5 rounded-full bg-[var(--leaf-700)]" />
          <span className="thinking-dot size-1.5 rounded-full bg-[var(--leaf-700)]" />
        </span>
        <span className="text-sm leading-6 tracking-[0.02em] text-[var(--ink-600)]">{label}</span>
      </div>
    </div>
  )
}
