import type { LucideIcon } from 'lucide-react'
import { CalendarDays, Check, Compass, ListChecks, Target } from 'lucide-react'
import { cn } from '@/lib/utils'
import type { GoalStatus, GoalType, GoalView } from '@/types'
import {
  GOAL_STATUS_LABELS,
  GOAL_TYPE_LABELS,
  describeGoalProgress,
  formatGoalDate,
  isGoalAchieved,
} from '@/lib/goals'
import { GoalProgressBar } from '@/components/goals/GoalProgressBar'

const TYPE_ICONS: Record<GoalType, LucideIcon> = {
  metric: Target,
  milestones: ListChecks,
  open: Compass,
}

const ICON_TONES: Record<GoalStatus, string> = {
  active: 'bg-[var(--leaf-100)] text-[var(--leaf-700)]',
  paused: 'bg-[var(--clay-100)] text-[var(--danger)]',
  achieved: 'bg-[var(--leaf-700)] text-[var(--paper-50)]',
  abandoned: 'bg-[var(--paper-100)] text-[var(--ink-500)]',
}

const STATUS_BADGES: Record<GoalStatus, string> = {
  active: 'bg-[var(--mint-50)] text-[var(--leaf-700)]',
  paused: 'bg-[var(--clay-100)] text-[var(--danger)]',
  achieved: 'bg-[var(--leaf-700)] text-[var(--paper-50)]',
  abandoned: 'bg-[var(--paper-100)] text-[var(--ink-500)]',
}

interface GoalCardViewProps {
  goal: GoalView
  /** 目标面板里用 goal-item，聊天气泡内用默认的 goal-card。 */
  testId?: string
}

/**
 * 纸感目标卡：面板列表与聊天 goal_card 块共用的只读视图。
 *
 * 只展示目标本身的标题、类型、状态、描述（若有）、进度摘要 / 进度条与目标日期；
 * 方向性目标（open）不渲染任何进度条或百分比，避免假进度。
 * 不写解释性小字、不出现英文；无任何新建 / 编辑 / 勾选动作（v1 只读）。
 */
export function GoalCardView({ goal, testId = 'goal-card' }: GoalCardViewProps) {
  const typeLabel = GOAL_TYPE_LABELS[goal.type] ?? '方向性'
  const statusLabel = GOAL_STATUS_LABELS[goal.status] ?? '进行中'
  const TypeIcon = TYPE_ICONS[goal.type] ?? Compass
  const display = describeGoalProgress(goal.type, goal.progress)
  const statusAchieved = goal.status === 'achieved'
  const achievedLook = isGoalAchieved(goal.type, goal.progress, goal.status)
  const targetDate = formatGoalDate(goal.targetOn)
  const description = goal.description?.trim() ?? ''
  const abandoned = goal.status === 'abandoned'

  return (
    <article
      aria-label={`目标：${goal.title}，${statusLabel}`}
      data-testid={testId}
      data-goal-id={goal.id}
      data-goal-type={goal.type}
      data-goal-status={goal.status}
      data-achieved={achievedLook ? 'true' : 'false'}
      className={cn(
        'msg-rise paper-card relative min-w-0 overflow-hidden px-4 pb-4 pt-4 sm:px-5 sm:pb-5 sm:pt-5',
        abandoned && 'border-dashed bg-[var(--paper-50)]/70 shadow-none',
      )}
    >
      {!abandoned && (
        <span
          aria-hidden="true"
          className="absolute inset-y-5 left-0 w-[3px] rounded-r-full bg-gradient-to-b from-[var(--leaf-300)] to-[var(--leaf-700)] opacity-80"
        />
      )}

      <div className="flex items-start gap-3">
        <span
          aria-hidden="true"
          className={cn('grid size-10 shrink-0 place-items-center rounded-[13px]', ICON_TONES[goal.status])}
        >
          <TypeIcon className="size-[18px]" />
        </span>
        <div className="min-w-0 flex-1 pt-0.5">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs leading-5">
            <span className="font-medium tracking-[0.08em] text-[var(--leaf-700)]">{typeLabel}</span>
            {display.comparatorLabel && (
              <>
                <span aria-hidden="true" className="size-1 rounded-full bg-[var(--line-strong)]" />
                <span
                  data-testid="goal-comparator"
                  className="inline-flex items-center rounded-full border border-[var(--weekly-line)] px-2 py-0.5 text-[11px] leading-4 tracking-[0.02em] text-[var(--ink-600)]"
                >
                  {display.comparatorLabel}
                </span>
              </>
            )}
          </div>
        </div>
        <span
          data-testid="goal-status"
          className={cn(
            'inline-flex shrink-0 items-center gap-1 rounded-full px-2.5 py-1 text-[11px] font-medium leading-4 tracking-[0.04em]',
            STATUS_BADGES[goal.status],
          )}
        >
          {statusAchieved && <Check className="size-3" aria-hidden="true" />}
          {statusLabel}
        </span>
      </div>

      <h3
        className={cn(
          'font-display mt-2.5 break-words text-[19px] font-semibold leading-[1.45] tracking-[0.01em] [overflow-wrap:anywhere] sm:text-[20px]',
          abandoned ? 'text-[var(--ink-600)]' : 'text-[var(--foreground)]',
        )}
      >
        {goal.title}
      </h3>

      {description && (
        <p
          data-testid="goal-description"
          className="mt-2 whitespace-pre-wrap break-words text-[13.5px] leading-6 text-[var(--ink-600)] [overflow-wrap:anywhere]"
        >
          {description}
        </p>
      )}

      {display.showProgress && display.summary && (
        <section
          aria-label="进度"
          className={cn(
            'mt-3.5 rounded-[16px] border px-4 py-3',
            abandoned
              ? 'border-[var(--line)] bg-[var(--paper-100)]/50'
              : 'border-[var(--line-soft)] bg-[linear-gradient(135deg,var(--mint-50),oklch(98%_0.008_125))]',
          )}
        >
          <div className="flex items-center justify-between gap-2">
            <span className="text-[11px] font-medium tracking-[0.12em] text-[var(--ink-500)]">进度</span>
            {display.percent !== null && (
              <span
                data-testid="goal-percent"
                className={cn(
                  'font-numeric text-[12px] font-semibold leading-4',
                  display.achieved ? 'text-[var(--leaf-700)]' : 'text-[var(--ink-600)]',
                )}
              >
                {display.percent}%
              </span>
            )}
          </div>
          {display.percent !== null && (
            <GoalProgressBar
              percent={display.percent}
              achieved={display.achieved}
              label={`${goal.title} 的进度`}
              className="mt-2"
            />
          )}
          <p
            data-testid="goal-summary"
            className={cn(
              'mt-2 flex min-w-0 items-start gap-1.5 text-[13px] font-medium leading-5',
              display.achieved ? 'text-[var(--leaf-700)]' : 'text-[var(--ink-900)]',
            )}
          >
            {display.achieved && (
              <Check className="mt-0.5 size-3.5 shrink-0" aria-hidden="true" />
            )}
            <span className="min-w-0 break-words [overflow-wrap:anywhere]">{display.summary}</span>
          </p>
        </section>
      )}

      {targetDate && (
        <p
          data-testid="goal-target-date"
          className="mt-3 flex flex-wrap items-center gap-x-1.5 gap-y-1 text-[12px] leading-5 text-[var(--ink-600)]"
        >
          <CalendarDays className="size-3.5 shrink-0" aria-hidden="true" />
          <span>目标日期</span>
          <span className="font-numeric break-words [overflow-wrap:anywhere]">{targetDate}</span>
        </p>
      )}
    </article>
  )
}
