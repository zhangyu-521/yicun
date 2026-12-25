import { cn } from '@/lib/utils'

interface GoalProgressBarProps {
  /** 0..100（内部再做一次钳制，避免异常值撑破布局）。 */
  percent: number
  achieved: boolean
  /** 可访问名称，例如「每周锻炼 3 次 的进度」。 */
  label: string
  className?: string
}

/**
 * 目标进度条：纸感底轨 + 叶绿填充；已达成时用更饱满的叶绿并带轻微光晕。
 * 只负责展示，样式集中在 index.css 的 .goal-progress-*（含 reduced-motion 处理）。
 */
export function GoalProgressBar({ percent, achieved, label, className }: GoalProgressBarProps) {
  const safe = Math.min(100, Math.max(0, Math.round(Number.isFinite(percent) ? percent : 0)))
  return (
    <div
      role="progressbar"
      aria-label={label}
      aria-valuemin={0}
      aria-valuemax={100}
      aria-valuenow={safe}
      aria-valuetext={`${safe}%${achieved ? '，已达成' : ''}`}
      data-testid="goal-progress"
      data-achieved={achieved ? 'true' : 'false'}
      className={cn('goal-progress-track h-2 w-full overflow-hidden rounded-full', className)}
    >
      <span
        aria-hidden="true"
        className="goal-progress-fill block h-full rounded-full"
        data-achieved={achieved ? 'true' : 'false'}
        style={{ width: `${safe}%` }}
      />
    </div>
  )
}
