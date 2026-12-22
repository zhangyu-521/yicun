import { useState } from 'react'
import { Link } from 'react-router'
import {
  ArrowLeftRight,
  ArrowRight,
  BatteryFull,
  BatteryLow,
  BatteryMedium,
  Check,
  Circle,
  PenLine,
  Sprout,
  Trash2,
  Zap,
} from 'lucide-react'
import { toast } from 'sonner'
import { AddActionDialog } from '@/components/AddActionDialog'
import { DailyFocusDialog } from '@/components/DailyFocusDialog'
import { NextStepFollowUpDialog } from '@/components/NextStepFollowUpDialog'
import { useTodayKey } from '@/hooks/useTodayKey'
import { getDailyFocusCandidates, getPendingNextStepPrompts, type PendingNextStepPrompt } from '@/lib/closure'
import { formatFullDate } from '@/lib/date'
import { cn } from '@/lib/utils'
import { useApp } from '@/store/AppContext'
import type { EnergyLevel, NextStepFollowUp } from '@/types'

const energyOptions: { value: EnergyLevel; label: string; icon: typeof BatteryLow }[] = [
  { value: 'low', label: '休息', icon: BatteryLow },
  { value: 'steady', label: '平稳', icon: BatteryMedium },
  { value: 'good', label: '不错', icon: BatteryFull },
  { value: 'high', label: '充足', icon: Zap },
]

const focusButtonClass =
  'inline-flex min-h-11 cursor-pointer items-center justify-center gap-2 rounded-full border border-white/25 px-4 text-sm font-medium text-[var(--primary-foreground)] transition-colors hover:bg-white/10 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--progress-light)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--primary)]'

export default function TodayPage() {
  const { state, toggleAction, deleteAction, setEnergy, setDailyFocus } = useApp()
  const today = useTodayKey()
  const actions = state.actions.filter((action) => action.date === today)
  const completed = actions.filter((action) => action.completed).length
  const progress = actions.length ? Math.round((completed / actions.length) * 100) : 0
  const focusGoal = state.goals[0]
  const energy = state.energy?.date === today ? state.energy.value : null
  const circumference = 2 * Math.PI * 52

  const todayFocus = actions.find((action) => action.isDailyFocus === true)
  const todayFocusGoal = todayFocus ? state.goals.find((goal) => goal.id === todayFocus.goalId) : undefined
  const otherActions = actions.filter((action) => action.isDailyFocus !== true)
  const otherCompleted = otherActions.filter((action) => action.completed).length
  const focusCandidates = getDailyFocusCandidates(state, today)
  const pendingPrompts = getPendingNextStepPrompts(state)

  const [focusDialogOpen, setFocusDialogOpen] = useState(false)
  const [followUp, setFollowUp] = useState<NextStepFollowUp | null>(null)

  function handleToggle(id: string) {
    const result = toggleAction(id)
    if (!result.ok) return
    if (result.completed && result.followUp?.kind === 'focus') {
      // 完成状态已经保存；打开对话框只是接续下一步，稍后设置 / 关闭都不会回滚。
      setFollowUp(result.followUp)
    }
  }

  function handleSetFocus(actionId: string) {
    const result = setDailyFocus(actionId)
    if (!result.ok) {
      toast.error(result.error)
      return
    }
    if (result.replacedActionId) {
      toast.success('已更换')
    } else {
      toast.success('已设为关键')
    }
  }

  function openFollowUpFromPrompt(prompt: PendingNextStepPrompt) {
    const goal = state.goals.find((item) => item.id === prompt.goalId)
    if (!goal) return
    setFollowUp({
      kind: 'source',
      actionId: prompt.actionId,
      actionTitle: prompt.actionTitle,
      goalId: goal.id,
      goalTitle: goal.title,
      initialNextAction: goal.nextAction,
      clearedOldNextAction: true,
    })
  }

  const canPromote = !todayFocus?.completed

  return (
    <div className="mx-auto w-full max-w-6xl px-5 py-8 sm:px-8 md:py-12 lg:px-12">
      <div className="flex flex-col gap-5 sm:flex-row sm:items-center sm:justify-between">
        <p className="text-sm font-medium tracking-wide text-[var(--muted-foreground)]">{formatFullDate()}</p>
        <AddActionDialog />
      </div>
      
      {pendingPrompts.length > 0 && (
        <section className="mt-8 grid gap-3" aria-label="下一步提示">
          {pendingPrompts.map((prompt) => (
            <div
              key={`${prompt.goalId}-${prompt.actionId}`}
              className="flex flex-col gap-3 rounded-2xl border border-[var(--line-strong)] bg-[var(--surface)] p-4 shadow-[var(--shadow-soft)] sm:flex-row sm:items-center sm:justify-between sm:p-5"
            >
              <div className="flex min-w-0 items-start gap-3">
                <span className="grid size-10 shrink-0 place-items-center rounded-full bg-[var(--nav-active)] text-[var(--primary)]">
                  <Sprout className="size-4" aria-hidden="true" />
                </span>
                <p className="min-w-0 self-center text-sm leading-6 break-words">为「{prompt.goalTitle}」设置下一步</p>
              </div>
              <button
                type="button"
                onClick={() => openFollowUpFromPrompt(prompt)}
                className="inline-flex min-h-11 shrink-0 cursor-pointer items-center justify-center gap-2 rounded-full bg-[var(--primary)] px-5 text-sm font-semibold text-[var(--primary-foreground)] transition-opacity hover:opacity-90 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--background)]"
              >
                <PenLine className="size-4" aria-hidden="true" />
                设置
              </button>
            </div>
          ))}
        </section>
      )}

      <div className="mt-8 grid gap-6 lg:grid-cols-[minmax(0,1.65fr)_minmax(0,1fr)]">
        <div className="grid min-w-0 content-start gap-6">
          <section
            aria-labelledby="daily-focus-heading"
            className="relative overflow-hidden rounded-3xl bg-[var(--primary)] p-5 text-[var(--primary-foreground)] shadow-[var(--shadow-soft)] sm:p-7"
          >
            <div className="pointer-events-none absolute -top-16 -right-12 size-48 rounded-full border border-white/10" aria-hidden="true" />
            <div className="pointer-events-none absolute -top-10 -right-6 size-32 rounded-full border border-white/10" aria-hidden="true" />
            <div className="relative">
              <div className="flex flex-wrap items-center justify-between gap-3">
                <div className="flex items-center gap-2.5">
                  <span className="grid size-9 place-items-center rounded-full bg-white/10">
                    <Sprout className="size-4" aria-hidden="true" />
                  </span>
                  <h2 id="daily-focus-heading" className="font-display text-xl font-semibold tracking-wide">今日关键进展</h2>
                </div>
                <span className="rounded-full bg-white/10 px-3 py-1 text-xs font-medium text-[var(--on-primary-muted)]">
                  {todayFocus?.completed ? '已完成' : '未完成'}
                </span>
              </div>

              {todayFocus ? (
                <div className="mt-6">
                  <div className="flex items-start gap-2 sm:gap-3">
                    <button
                      type="button"
                      onClick={() => handleToggle(todayFocus.id)}
                      aria-label={`${todayFocus.completed ? '标记为未完成' : '完成行动'}：${todayFocus.title}`}
                      className="group -ml-1 grid size-12 shrink-0 cursor-pointer place-items-center rounded-full focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--progress-light)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--primary)]"
                    >
                      <span
                        className={cn(
                          'grid size-8 place-items-center rounded-full border-2 transition-colors',
                          todayFocus.completed
                            ? 'border-[var(--progress-light)] bg-[var(--progress-light)] text-[var(--primary)]'
                            : 'border-white/45 text-transparent group-hover:border-[var(--progress-light)]',
                        )}
                        aria-hidden="true"
                      >
                        {todayFocus.completed ? <Check className="size-5" /> : <Circle className="size-3" />}
                      </span>
                    </button>
                    <div className="min-w-0 flex-1 pt-1">
                      <p className={cn(
                        'font-display text-2xl leading-9 font-medium break-words sm:text-[1.75rem] sm:leading-10',
                        todayFocus.completed && 'text-[var(--on-primary-muted)] line-through decoration-white/30',
                      )}>
                        {todayFocus.title}
                      </p>
                      {todayFocusGoal && (
                        <p className="mt-2 text-sm leading-6 break-words text-[var(--on-primary-muted)]">{todayFocusGoal.title}</p>
                      )}
                    </div>
                  </div>

                  {!todayFocus.completed && (
                    <div className="mt-5 flex flex-wrap items-center gap-2 border-t border-white/10 pt-4">
                      <button type="button" onClick={() => setFocusDialogOpen(true)} className={focusButtonClass}>
                        <ArrowLeftRight className="size-4" aria-hidden="true" />
                        更换
                      </button>
                    </div>
                  )}
                  <div className="mt-2 flex items-center gap-1">
                    <button
                      type="button"
                      onClick={() => deleteAction(todayFocus.id)}
                      aria-label={`删除行动：${todayFocus.title}`}
                      className="inline-flex min-h-11 cursor-pointer items-center gap-2 rounded-full px-3 text-xs font-medium text-[var(--on-primary-muted)] transition-colors hover:bg-white/10 hover:text-[var(--primary-foreground)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--progress-light)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--primary)]"
                    >
                      <Trash2 className="size-4" aria-hidden="true" />
                      删除
                    </button>
                  </div>
                </div>
              ) : (
                <div className="mt-6">
                  <p className="font-display max-w-lg text-2xl leading-9 font-medium sm:text-[1.75rem] sm:leading-10">今天想推进什么？</p>
                  {focusCandidates.length > 0 ? (
                    <button
                      type="button"
                      onClick={() => setFocusDialogOpen(true)}
                      className="mt-6 inline-flex min-h-12 cursor-pointer items-center justify-center gap-2 rounded-full bg-[var(--surface)] px-6 text-[15px] font-semibold text-[var(--primary)] transition-colors hover:bg-[var(--nav-active)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--progress-light)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--primary)]"
                    >
                      选一项
                      <ArrowRight className="size-4" aria-hidden="true" />
                    </button>
                  ) : (
                    <Link
                      to="/goals"
                      className="mt-6 inline-flex min-h-12 items-center justify-center gap-2 rounded-full bg-[var(--surface)] px-6 text-[15px] font-semibold text-[var(--primary)] transition-colors hover:bg-[var(--nav-active)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--progress-light)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--primary)]"
                    >
                      去目标
                      <ArrowRight className="size-4" aria-hidden="true" />
                    </Link>
                  )}
                </div>
              )}
            </div>
          </section>

          <section
            aria-labelledby="other-actions-heading"
            className="min-w-0 rounded-3xl border border-[var(--line)] bg-[var(--surface)] p-5 shadow-[var(--shadow-soft)] sm:p-7"
          >
            <div className="flex items-end justify-between gap-4">
              <h2 id="other-actions-heading" className="font-display text-xl font-semibold sm:text-2xl">其他行动</h2>
              {otherActions.length > 0 && (
                <span className="shrink-0 text-sm font-medium text-[var(--muted-foreground)]">{otherCompleted} / {otherActions.length}</span>
              )}
            </div>

            {otherActions.length > 0 ? (
              <div className="mt-4 divide-y divide-[var(--line)]">
                {otherActions.map((action) => {
                  const goal = action.goalId ? state.goals.find((item) => item.id === action.goalId) : undefined
                  const canPromoteAction = canPromote && Boolean(goal) && !action.completed
                  return (
                    <div key={action.id} className="group py-2">
                      <div className="flex items-center gap-1">
                        <button
                          type="button"
                          onClick={() => handleToggle(action.id)}
                          aria-label={`${action.completed ? '标记为未完成' : '完成行动'}：${action.title}`}
                          className="flex min-h-12 min-w-0 flex-1 cursor-pointer items-center gap-3 rounded-xl px-2 text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] sm:gap-4"
                        >
                          <span
                            className={cn(
                              'grid size-7 shrink-0 place-items-center rounded-full border transition-all duration-200',
                              action.completed
                                ? 'border-[var(--primary)] bg-[var(--primary)] text-[var(--primary-foreground)]'
                                : 'border-[var(--line-strong)] text-transparent hover:border-[var(--primary)]',
                            )}
                            aria-hidden="true"
                          >
                            {action.completed ? <Check className="size-4" /> : <Circle className="size-3" />}
                          </span>
                          <span className="min-w-0 py-1">
                            <span className={cn('block text-base leading-6 break-words transition-colors', action.completed && 'text-[var(--muted-foreground)] line-through')}>
                              {action.title}
                            </span>
                            {goal && (
                              <span className="mt-0.5 block text-xs leading-5 break-words text-[var(--muted-foreground)]">{goal.title}</span>
                            )}
                          </span>
                        </button>
                        <button
                          type="button"
                          onClick={() => deleteAction(action.id)}
                          className="grid size-11 shrink-0 cursor-pointer place-items-center rounded-full text-[var(--muted-foreground)] transition-colors hover:bg-[var(--danger-soft)] hover:text-[var(--danger)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] md:opacity-0 md:group-hover:opacity-100 md:focus-visible:opacity-100"
                          aria-label={`删除行动：${action.title}`}
                        >
                          <Trash2 className="size-4" aria-hidden="true" />
                        </button>
                      </div>
                      {canPromoteAction && (
                        <div className="flex flex-wrap items-center gap-2 pt-1 pr-2 pb-1 pl-11 sm:pl-14">
                          <button
                            type="button"
                            onClick={() => handleSetFocus(action.id)}
                            aria-label="设为今日关键进展"
                            className="inline-flex min-h-11 cursor-pointer items-center gap-1.5 rounded-full border border-[var(--line)] px-3.5 text-xs font-medium text-[var(--primary)] transition-colors hover:border-[var(--line-strong)] hover:bg-[var(--nav-active)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
                          >
                            <Sprout className="size-3.5" aria-hidden="true" />
                            设为关键
                          </button>
                        </div>
                      )}
                    </div>
                  )
                })}
              </div>
            ) : (
              <div className="mt-5 rounded-2xl bg-[var(--nav-hover)] px-5 py-8 text-center">
                <p className="font-display text-lg font-medium text-[var(--muted-foreground)]">暂无其他行动</p>
              </div>
            )}
          </section>
        </div>

        <div className="grid min-w-0 content-start gap-6">
          <section
            aria-label={`今日行动完成 ${progress}%`}
            className="relative overflow-hidden rounded-3xl bg-[var(--primary)] p-6 text-[var(--primary-foreground)] shadow-[var(--shadow-soft)] sm:p-7"
          >
            <div className="pointer-events-none absolute -right-12 -top-16 size-48 rounded-full border border-white/10" aria-hidden="true" />
            <div className="pointer-events-none absolute -right-6 -top-10 size-32 rounded-full border border-white/10" aria-hidden="true" />
            <div className="relative mx-auto grid size-28 place-items-center">
              <svg className="absolute inset-0 size-full -rotate-90" viewBox="0 0 120 120" aria-hidden="true">
                <circle cx="60" cy="60" r="52" fill="none" stroke="currentColor" strokeWidth="5" className="text-white/15" />
                <circle
                  cx="60"
                  cy="60"
                  r="52"
                  fill="none"
                  stroke="currentColor"
                  strokeWidth="5"
                  strokeLinecap="round"
                  className="text-[var(--progress-light)] transition-all duration-300"
                  strokeDasharray={circumference}
                  strokeDashoffset={circumference * (1 - progress / 100)}
                />
              </svg>
              <span className="font-display text-3xl font-semibold">{progress}<span className="text-base">%</span></span>
            </div>
          </section>

          {focusGoal && (
            <section className="flex items-center justify-between gap-4 rounded-3xl border border-[var(--line)] bg-[var(--surface)] p-6 shadow-[var(--shadow-soft)] sm:p-7" aria-label="方向">
              <p className="font-display min-w-0 text-xl leading-7 font-semibold break-words">{focusGoal.title}</p>
              <Link
                to="/goals"
                className="grid size-11 shrink-0 place-items-center rounded-full text-[var(--primary)] transition-colors hover:bg-[var(--nav-hover)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
                aria-label="查看全部目标"
              >
                <ArrowRight className="size-5" aria-hidden="true" />
              </Link>
            </section>
          )}
        </div>
      </div>

      <section className="mt-8 rounded-3xl border border-[var(--line)] bg-[var(--surface)] p-5 shadow-[var(--shadow-soft)] sm:p-6" aria-labelledby="energy-heading">
        <div className="flex flex-col gap-4 lg:flex-row lg:items-center lg:justify-between">
          <h2 id="energy-heading" className="font-display text-lg font-semibold">能量</h2>
          <div className="grid grid-cols-2 gap-2 sm:grid-cols-4">
            {energyOptions.map(({ value, label, icon: Icon }) => (
              <button
                key={value}
                type="button"
                onClick={() => setEnergy(value)}
                aria-pressed={energy === value}
                className={cn(
                  'flex min-h-12 cursor-pointer items-center justify-center gap-2 rounded-full border px-4 text-sm font-medium transition-all duration-200 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]',
                  energy === value
                    ? 'border-[var(--primary)] bg-[var(--nav-active)] text-[var(--primary)]'
                    : 'border-[var(--line)] bg-transparent text-[var(--muted-foreground)] hover:border-[var(--line-strong)] hover:text-[var(--foreground)]',
                )}
              >
                <Icon className="size-4" aria-hidden="true" />
                {label}
              </button>
            ))}
          </div>
        </div>
      </section>

      {focusDialogOpen && !todayFocus?.completed && (
        <DailyFocusDialog
          key={today}
          today={today}
          replacing={Boolean(todayFocus)}
          onClose={() => setFocusDialogOpen(false)}
        />
      )}
      {followUp && (
        <NextStepFollowUpDialog followUp={followUp} onClose={() => setFollowUp(null)} />
      )}
    </div>
  )
}
