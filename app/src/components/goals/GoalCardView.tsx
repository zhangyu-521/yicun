import { useId } from 'react'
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
  /**
   * 仅在目标面板传入：编辑 / 暂停继续 / 标记达成 / 放弃 + 里程碑勾选。
   * 聊天 goal_card 块不传，保持纯只读（无任何按钮或表单控件）。
   */
  actions?: {
    disabled?: boolean
    onEdit: () => void
    onStatusChange: (status: GoalStatus) => void
    onToggleMilestone: (milestoneId: string, done: boolean) => void
  }
}

/**
 * 纸感目标卡：面板列表与聊天 goal_card 块共用。
 *
 * 只展示目标本身的标题、类型、状态、描述（若有）、进度摘要 / 进度条与目标日期；
 * 方向性目标（open）不渲染任何进度条或百分比，避免假进度。
 * 面板内传入 actions 时额外渲染里程碑勾选与目标操作；聊天卡片不传，保持只读。
 * 不写解释性小字、不出现英文。
 */
export function GoalCardView({ goal, testId = 'goal-card', actions }: GoalCardViewProps) {
  const uid = useId()
  const typeLabel = GOAL_TYPE_LABELS[goal.type] ?? '方向性'
  const statusLabel = GOAL_STATUS_LABELS[goal.status] ?? '进行中'
  const TypeIcon = TYPE_ICONS[goal.type] ?? Compass
  const display = describeGoalProgress(goal.type, goal.progress)
  const statusAchieved = goal.status === 'achieved'
  const achievedLook = isGoalAchieved(goal.type, goal.progress, goal.status)
  const targetDate = formatGoalDate(goal.targetOn)
  const description = goal.description?.trim() ?? ''
  const abandoned = goal.status === 'abandoned'
  const interactive = Boolean(actions)
  const milestones = goal.type === 'milestones' && goal.milestones ? goal.milestones : []
  const controlsDisabled = actions?.disabled === true
  const actionClass = 'inline-flex min-h-10 items-center justify-center rounded-full border px-3.5 text-[12.5px] font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--weekly-paper)] disabled:pointer-events-none disabled:opacity-45'
  const neutralAction = 'border-[var(--line)] bg-[var(--surface)]/70 text-[var(--ink-900)] hover:bg-[var(--paper-100)]'
  const positiveAction = 'border-[var(--line)] bg-[var(--mint-50)] text-[var(--leaf-700)] hover:bg-[var(--leaf-100)]'
  const dangerAction = 'border-[var(--line)] bg-[var(--surface)]/70 text-[var(--danger)] hover:bg-[var(--danger-soft)]'

  return (
    <article
      aria-label={`目标：${goal.title}，${statusLabel}`}
      data-testid={testId}
      data-goal-id={goal.id}
      data-goal-type={goal.type}
      data-goal-status={goal.status}
      data-achieved={achievedLook ? 'true' : 'false'}
      tabIndex={interactive ? -1 : undefined}
      className={cn(
        'msg-rise paper-card relative min-w-0 overflow-hidden px-4 pb-4 pt-4 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] sm:px-5 sm:pb-5 sm:pt-5',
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

      {interactive && actions && milestones.length > 0 && (
        <ul
          data-testid={`goal-milestones-${goal.id}`}
          aria-label="里程碑清单"
          className="mt-3 grid min-w-0 gap-0.5"
        >
          {milestones.map((milestone, index) => {
            const checkboxId = `${uid}-milestone-${index}`
            return (
              <li key={milestone.id} className="min-w-0">
                <label
                  htmlFor={checkboxId}
                  className={cn(
                    'flex min-h-10 min-w-0 cursor-pointer items-start gap-2.5 rounded-[12px] px-1.5 py-1.5 transition-colors hover:bg-[var(--paper-100)]/70',
                    controlsDisabled && 'cursor-default hover:bg-transparent',
                  )}
                >
                  <input
                    id={checkboxId}
                    type="checkbox"
                    data-testid={`goal-milestone-${goal.id}-${milestone.id}`}
                    data-goal-id={goal.id}
                    data-milestone-id={milestone.id}
                    checked={milestone.done}
                    disabled={controlsDisabled}
                    onChange={(event) => actions.onToggleMilestone(milestone.id, event.target.checked)}
                    className="mt-0.5 size-[18px] shrink-0 cursor-pointer accent-[var(--leaf-700)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--weekly-paper)] disabled:cursor-not-allowed disabled:opacity-60"
                  />
                  <span
                    className={cn(
                      'min-w-0 break-words text-[13.5px] leading-6 [overflow-wrap:anywhere]',
                      milestone.done
                        ? 'text-[var(--ink-500)] line-through decoration-[var(--leaf-700)]/45'
                        : 'text-[var(--ink-900)]',
                    )}
                  >
                    {milestone.title}
                  </span>
                </label>
              </li>
            )
          })}
        </ul>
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

      {interactive && actions && (
        <div
          role="group"
          aria-label="目标操作"
          data-testid={`goal-actions-${goal.id}`}
          className="mt-3.5 flex min-w-0 flex-wrap items-center gap-2 border-t border-[var(--line-soft)] pt-3"
        >
          <button
            type="button"
            data-testid={`goal-edit-${goal.id}`}
            onClick={actions.onEdit}
            disabled={controlsDisabled}
            aria-label={`编辑目标：${goal.title}`}
            className={cn(actionClass, neutralAction)}
          >
            编辑
          </button>
          {goal.status === 'active' && (
            <button
              type="button"
              data-testid={`goal-action-pause-${goal.id}`}
              onClick={() => actions.onStatusChange('paused')}
              disabled={controlsDisabled}
              aria-label={`暂停目标：${goal.title}`}
              className={cn(actionClass, neutralAction)}
            >
              暂停
            </button>
          )}
          {goal.status === 'paused' && (
            <button
              type="button"
              data-testid={`goal-action-resume-${goal.id}`}
              onClick={() => actions.onStatusChange('active')}
              disabled={controlsDisabled}
              aria-label={`继续目标：${goal.title}`}
              className={cn(actionClass, neutralAction)}
            >
              继续
            </button>
          )}
          {(goal.status === 'active' || goal.status === 'paused') && (
            <>
              <button
                type="button"
                data-testid={`goal-action-achieve-${goal.id}`}
                onClick={() => actions.onStatusChange('achieved')}
                disabled={controlsDisabled}
                aria-label={`标记达成：${goal.title}`}
                className={cn(actionClass, positiveAction)}
              >
                标记达成
              </button>
              <button
                type="button"
                data-testid={`goal-action-abandon-${goal.id}`}
                onClick={() => actions.onStatusChange('abandoned')}
                disabled={controlsDisabled}
                aria-label={`放弃目标：${goal.title}`}
                className={cn(actionClass, dangerAction)}
              >
                放弃
              </button>
            </>
          )}
        </div>
      )}
    </article>
  )
}
