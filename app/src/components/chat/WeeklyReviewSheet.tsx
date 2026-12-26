import { useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import {
  AlertCircle,
  ArrowLeft,
  BookOpenText,
  Check,
  ChevronRight,
  LoaderCircle,
  MoonStar,
  NotebookPen,
  RefreshCw,
  Shapes,
  Sparkles,
  Target,
  X,
} from 'lucide-react'
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetTitle,
} from '@/components/ui/sheet'
import { cn } from '@/lib/utils'
import type { GoalProgressItem, WeeklyReview, WeeklyReviewCommentary } from '@/types'
import type { UseWeeklyReviewResult, WeeklyReviewCommentaryState } from '@/hooks/useWeeklyReview'
import { WEEKLY_REVIEW_HISTORY_SHOW_LIMIT } from '@/hooks/useWeeklyReview'
import {
  WEEKDAY_LABELS,
  WEEKDAY_LONG_LABELS,
  expenseTrend,
  exerciseTrend,
  formatHours,
  formatMinutes,
  formatMoney,
  formatMoneyCompact,
  formatMonthDay,
  formatWeekRange,
  sleepTrend,
  type WeeklyReviewTrend,
} from '@/lib/weeklyReview'
import {
  GOAL_STATUS_LABELS,
  GOAL_TYPE_LABELS,
  describeGoalProgress,
  formatGoalDate,
} from '@/lib/goals'
import { GoalProgressBar } from '@/components/goals/GoalProgressBar'

interface WeeklyReviewSheetProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  weekly: UseWeeklyReviewResult
  /** 显式刷新（刷新按钮/错误重试）：由 ChatApp 清空已读重试防抖后再拉 current + history。 */
  onRefresh: () => void | Promise<void>
  /** Sheet 关闭后把焦点还给页头「回顾」按钮（Banner 打开后已被卸载，Radix 自动还原会落空）。 */
  onRestoreFocus?: () => void
}

const PRIMARY_BUTTON =
  'inline-flex min-h-11 items-center justify-center gap-1.5 rounded-full bg-[var(--primary)] px-5 text-[13px] font-medium text-[var(--primary-foreground)] transition-all hover:bg-[var(--leaf-700)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--weekly-paper)] disabled:pointer-events-none disabled:opacity-55'

/**
 * 独立回顾面板（右侧抽屉，与通知面板同一套 ui/sheet 模式）。
 *
 * 视觉：一页摊开的周记纸 —— 宋体日期与摘要、双栏账页主统计、
 * 睡眠 / 工作日志 / 其它数据行、七日足迹小柱与往期目录；只留数据名、数字与必要状态，不写解释小字。
 * 状态：加载骨架 / 错误 + 重试 / 空状态（仅当前回顾区；往期列表仍可查看）。
 */
export function WeeklyReviewSheet({ open, onOpenChange, weekly, onRefresh, onRestoreFocus }: WeeklyReviewSheetProps) {
  const {
    current,
    reviews,
    loading,
    loaded,
    error,
    refreshing,
    historyLoading,
    historyLoaded,
    historyRefreshing,
    historyError,
    markSeenError,
    refreshHistory,
    markSeen,
    commentaryStates,
    generateCommentary,
  } = weekly

  // 只记住选中的周次，渲染时从最新 reviews 里取对象：刷新后详情跟着更新；
  // 该周若因记录全部作废而从列表消失，自动回落到当前回顾。
  const [selectedWeekStart, setSelectedWeekStart] = useState<string | null>(null)
  const scrollRef = useRef<HTMLDivElement>(null)

  // 每次打开都回到当前回顾；往期只在本次打开内切换。
  // 用「渲染期调整 state」而不是 effect，避免多余的一帧旧选中项闪烁。
  const [wasOpen, setWasOpen] = useState(open)
  if (wasOpen !== open) {
    setWasOpen(open)
    if (open) setSelectedWeekStart(null)
  }

  const selected = selectedWeekStart
    ? reviews.find((item) => item.weekStart === selectedWeekStart) ?? null
    : null
  const selectedWeek = selected && selected.weekStart !== current?.weekStart ? selected : null
  const viewing = selectedWeek ?? current
  const viewingHistory = selectedWeek !== null
  const viewingWeek = viewing?.weekStart ?? null
  const viewingCommentary = viewing?.commentary ?? null

  // 打开面板 / 切换到某周详情时自动请求一次点评：已有点评、已自动尝试过、同周在途都由 hook 去重。
  // 这里只做「当前正在看的那一周」的触发；请求结果按 weekStart 回填，切换周次不会串点评。
  useEffect(() => {
    if (!open || !viewingWeek || viewingCommentary?.text) return
    void generateCommentary(viewingWeek)
  }, [open, viewingWeek, viewingCommentary, generateCommentary])

  // 切换周次 / 重新打开时回到顶部；否则从往期列表点进去会停在页尾。
  useEffect(() => {
    if (!open) return
    const element = scrollRef.current
    if (element) element.scrollTop = 0
  }, [open, viewingWeek])

  const pastReviews = useMemo(() => {
    const currentWeek = current?.weekStart
    return reviews
      .filter((item) => item.weekStart !== currentWeek)
      .slice(0, WEEKLY_REVIEW_HISTORY_SHOW_LIMIT)
  }, [reviews, current?.weekStart])

  let main: ReactNode
  if (viewing) {
    main = (
      <ReviewDetail
        key={viewing.weekStart}
        review={viewing}
        isHistory={viewingHistory}
        onBack={() => setSelectedWeekStart(null)}
        commentaryState={commentaryStates[viewing.weekStart] ?? null}
        onRetryCommentary={() => { void generateCommentary(viewing.weekStart, { retry: true }) }}
      />
    )
  } else if (error) {
    main = <ReviewError error={error} busy={refreshing || loading} onRetry={() => { void onRefresh() }} />
  } else if (!loaded) {
    main = <ReviewSkeleton />
  } else {
    main = <ReviewEmpty />
  }

  // 当前回顾加载失败时不知道 current 的周次，无法可靠地从列表里排除当前周；
  // 此时只展示错误 + 重试，避免把当前周错列进「往期」。正常空周（loaded）仍展示往期。
  const showArchive = viewing !== null || loaded || (error === null && pastReviews.length > 0)

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent
        side="right"
        showCloseButton={false}
        data-testid="weekly-review-sheet"
        onCloseAutoFocus={(event) => {
          // Banner 打开后被卸载，默认的焦点还原会落空：统一还回页头入口
          // （≥640px 桌面「回顾」按钮，<640px 移动端菜单按钮，由 ChatApp 按断点决定）。
          event.preventDefault()
          onRestoreFocus?.()
        }}
        className="weekly-sheet flex w-full max-w-full flex-col gap-0 overflow-hidden border-l border-[var(--weekly-line)] bg-[var(--weekly-paper)] p-0 shadow-[var(--shadow-lift)] sm:max-w-[500px]"
      >
        <header className="weekly-sheet-head relative z-10 shrink-0 border-b border-[var(--weekly-line-soft)] px-5 pb-3.5 pt-[calc(env(safe-area-inset-top,0px)+16px)] sm:px-7 sm:pb-4 sm:pt-[calc(env(safe-area-inset-top,0px)+20px)]">
          <div className="flex items-center justify-between gap-2">
            <div className="flex min-w-0 items-center gap-2">
              <span
                aria-hidden="true"
                className="grid size-8 shrink-0 place-items-center rounded-full border border-[var(--weekly-line)] bg-[var(--weekly-paper)] text-[var(--leaf-700)] shadow-[inset_0_0_0_3px_oklch(98.4%_0.008_125)]"
              >
                <BookOpenText className="size-[15px]" />
              </span>
              <SheetTitle className="font-display text-[24px] font-semibold leading-none tracking-[0.1em] text-[var(--ink-900)]">
                回顾
              </SheetTitle>
            </div>
            <SheetDescription className="sr-only">每周回顾</SheetDescription>
            <div className="flex shrink-0 items-center gap-0.5">
              <button
                type="button"
                data-testid="weekly-refresh"
                onClick={() => { void onRefresh() }}
                disabled={refreshing || loading}
                aria-label={refreshing ? '正在刷新回顾' : '刷新回顾'}
                title="刷新回顾"
                className="grid size-11 place-items-center rounded-full text-[var(--ink-500)] transition-colors hover:bg-[var(--nav-hover)] hover:text-[var(--foreground)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] disabled:pointer-events-none disabled:opacity-45"
              >
                <RefreshCw className={cn('size-[17px]', refreshing && 'animate-spin')} aria-hidden="true" />
              </button>
              <button
                type="button"
                data-testid="weekly-close"
                onClick={() => onOpenChange(false)}
                aria-label="关闭回顾"
                className="grid size-11 place-items-center rounded-full text-[var(--ink-500)] transition-colors hover:bg-[var(--nav-hover)] hover:text-[var(--foreground)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
              >
                <X className="size-[19px]" aria-hidden="true" />
              </button>
            </div>
          </div>
        </header>

        <div
          ref={scrollRef}
          className="chat-scroll relative min-h-0 flex-1 overflow-x-hidden overflow-y-auto overscroll-contain px-4 pb-[calc(env(safe-area-inset-bottom,0px)+24px)] pt-4 sm:px-7 sm:pb-9 sm:pt-5"
        >
          {markSeenError && current && !current.seenAt && (
            <div
              role="status"
              data-testid="weekly-seen-notice"
              className="weekly-paper-85 mb-4 flex flex-wrap items-center justify-between gap-x-2 gap-y-1 rounded-[12px] border border-[var(--weekly-line)] px-3 py-2 text-[11px] leading-[1.7] text-[var(--ink-600)]"
            >
              <span className="min-w-0 flex-1 [overflow-wrap:anywhere]">
                已读状态未同步
              </span>
              <button
                type="button"
                data-testid="weekly-seen-retry"
                onClick={() => { void markSeen(current.weekStart) }}
                className="inline-flex min-h-9 shrink-0 items-center gap-1 rounded-full px-2.5 text-[11px] font-medium text-[var(--leaf-700)] underline decoration-[var(--weekly-line-strong)] underline-offset-[3px] transition-colors hover:text-[var(--leaf-800)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
              >
                再试一次
              </button>
            </div>
          )}

          {main}

          {showArchive && (
            <ArchiveSection
              pastReviews={pastReviews}
              activeWeekStart={viewingHistory ? viewing?.weekStart ?? null : null}
              historyLoading={historyLoading}
              historyLoaded={historyLoaded}
              historyRefreshing={historyRefreshing}
              historyError={historyError}
              onRefresh={() => { void refreshHistory() }}
              onSelect={(item) => setSelectedWeekStart(item.weekStart)}
            />
          )}
        </div>
      </SheetContent>
    </Sheet>
  )
}

// ---------------------------------------------------------------------------
// 当前 / 往期详情
// ---------------------------------------------------------------------------

function ReviewDetail({
  review,
  isHistory,
  onBack,
  commentaryState,
  onRetryCommentary,
}: {
  review: WeeklyReview
  isHistory: boolean
  onBack: () => void
  commentaryState: WeeklyReviewCommentaryState | null
  onRetryCommentary: () => void
}) {
  const weekRange = formatWeekRange(review.weekStart, review.weekEnd)
  const expense = expenseTrend(review.expense)
  const exercise = exerciseTrend(review.exercise)
  const sleep = review.sleep ? sleepTrend(review.sleep) : null
  const totalRecords = review.daily.reduce((sum, day) => sum + day.records, 0)
  const dailyMax = Math.max(1, ...review.daily.map((day) => day.records))
  const hasMarginalia = Boolean(review.sleep || review.workLog || review.otherKinds.length > 0)
  const currency = review.expense.currency || 'CNY'

  return (
    <div className="weekly-rise flex min-w-0 flex-col">
      {isHistory && (
        <div className="mb-4 flex flex-wrap items-center justify-between gap-2">
          <button
            type="button"
            data-testid="weekly-back-to-current"
            onClick={onBack}
              className="weekly-paper-85 weekly-back-button inline-flex min-h-10 items-center gap-1.5 rounded-full border border-[var(--weekly-line)] px-3.5 text-[11.5px] font-medium text-[var(--leaf-700)] transition-colors hover:border-[var(--weekly-line-strong)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--weekly-paper)]"
          >
            <ArrowLeft className="size-3.5" aria-hidden="true" />
            返回当前回顾
          </button>
          <span role="status" className="sr-only">
            正在查看往期回顾：{weekRange}
          </span>
        </div>
      )}

      <article
        aria-labelledby="weekly-cover-title"
        data-testid="weekly-review-detail"
        data-week={review.weekStart}
        className="flex min-w-0 flex-col"
      >
        {/* 封面：日期 + 一句总结 */}
        <div className="relative min-w-0">
          <h3
            id="weekly-cover-title"
            data-testid="weekly-review-range"
            className="font-display break-words text-[29px] font-semibold leading-[1.15] tracking-[0.01em] text-[var(--ink-900)] [overflow-wrap:anywhere] sm:text-[34px]"
          >
            {weekRange}
          </h3>
          <p
            data-testid="weekly-review-summary"
            className="weekly-summary font-display mt-4 break-words text-[19px] font-semibold leading-[1.78] tracking-[0.012em] text-[var(--ink-900)] [overflow-wrap:anywhere] sm:text-[21px]"
          >
            {review.summary}
          </p>
          <div aria-hidden="true" className="mt-5 flex items-center gap-2">
            <span className="h-px flex-1 bg-gradient-to-r from-[var(--weekly-line-strong)] via-[var(--weekly-line)] to-transparent" />
            <span className="size-1 rotate-45 bg-[var(--weekly-line-strong)]" />
          </div>
        </div>

        <WeeklyCommentarySection
          weekStart={review.weekStart}
          commentary={review.commentary ?? null}
          state={commentaryState}
          onRetry={onRetryCommentary}
        />

        {/* 固定展示：支出 / 锻炼 */}
        <div className="weekly-rise mt-5 grid min-w-0 grid-cols-2" style={{ animationDelay: '90ms' }} data-testid="weekly-review-main-stats">
          <div className="min-w-0 pr-3 sm:pr-6">
            <p className="weekly-metric-label">支出</p>
            <p
              data-testid="weekly-review-expense"
              className="weekly-big-number font-display mt-2.5 text-[var(--ink-900)]"
            >
              {formatMoney(review.expense.total, currency)}
            </p>
            <p className="mt-1.5 text-[11px] leading-5 text-[var(--ink-500)]">
              {review.expense.count > 0 ? `${review.expense.count} 笔记录` : '这一周没有支出记录'}
            </p>
            <TrendNote trend={expense} testId="weekly-trend-expense" className="mt-2" />
          </div>
          <div className="min-w-0 border-l border-[var(--weekly-line)] pl-4 sm:pl-6">
            <p className="weekly-metric-label">锻炼</p>
            <p
              data-testid="weekly-review-exercise"
              className="weekly-big-number font-display mt-2.5 text-[var(--ink-900)]"
            >
              {formatMinutes(review.exercise.minutes)}
              {' '}
              <span className="font-display align-baseline text-[13px] font-normal tracking-[0.05em] text-[var(--ink-600)] sm:text-[14px]">
                分钟
              </span>
            </p>
            <p className="mt-1.5 text-[11px] leading-5 text-[var(--ink-500)]">
              {review.exercise.count > 0 ? `${review.exercise.count} 次锻炼` : '这一周没有锻炼记录'}
            </p>
            <TrendNote trend={exercise} testId="weekly-trend-exercise" className="mt-2" />
          </div>
        </div>

        {/* 有数据才展示：睡眠 / 工作日志 / 其它 */}
        {hasMarginalia && (
          <section
            aria-label="睡眠、工作日志与其它"
            className="weekly-rise mt-7"
            style={{ animationDelay: '150ms' }}
          >
            <ul className="border-t border-[var(--weekly-line)]">
              {review.sleep && (
                <li className="weekly-marg-row" data-testid="weekly-review-sleep">
                  <div className="flex min-w-0 items-center gap-2.5">
                    <span
                      aria-hidden="true"
                      className="weekly-leaf-70 grid size-8 shrink-0 place-items-center rounded-full text-[var(--leaf-700)]"
                    >
                      <MoonStar className="size-[15px]" />
                    </span>
                    <span className="font-display text-[14.5px] font-semibold leading-snug tracking-[0.02em] text-[var(--ink-900)]">
                      睡眠
                    </span>
                  </div>
                  <div className="min-w-0 shrink-0 text-right">
                    <p className="whitespace-nowrap">
                      <span className="font-display font-numeric text-[22px] font-semibold leading-none text-[var(--ink-900)]">
                        {formatHours(review.sleep.averageHours)}
                      </span>
                      {' '}
                      <span className="text-[11px] text-[var(--ink-600)]">小时</span>
                    </p>
                    <p className="mt-1.5 text-[10px] leading-4 text-[var(--ink-500)]">
                      平均每晚 · {review.sleep.nights} 晚
                    </p>
                    <TrendNote trend={sleep} testId="weekly-trend-sleep" className="mt-1.5 justify-end" />
                  </div>
                </li>
              )}
              {review.workLog && (
                <li className="weekly-marg-row" data-testid="weekly-review-worklog">
                  <div className="flex min-w-0 items-center gap-2.5">
                    <span
                      aria-hidden="true"
                      className="weekly-leaf-70 grid size-8 shrink-0 place-items-center rounded-full text-[var(--leaf-700)]"
                    >
                      <NotebookPen className="size-[15px]" />
                    </span>
                    <span className="font-display text-[14.5px] font-semibold leading-snug tracking-[0.02em] text-[var(--ink-900)]">
                      工作日志
                    </span>
                  </div>
                  <div className="min-w-0 shrink-0 text-right">
                    <p className="whitespace-nowrap">
                      <span className="font-display font-numeric text-[22px] font-semibold leading-none text-[var(--ink-900)]">
                        {review.workLog.entries}
                      </span>
                      {' '}
                      <span className="text-[11px] text-[var(--ink-600)]">条</span>
                    </p>
                    <p className="mt-1.5 text-[10px] leading-4 text-[var(--ink-500)]">
                      记下 {review.workLog.tasks} 件事项
                    </p>
                  </div>
                </li>
              )}
              {review.otherKinds.length > 0 && (
                <li className="weekly-marg-row" data-testid="weekly-review-other">
                  <div className="flex min-w-0 shrink-0 items-center gap-2.5">
                    <span
                      aria-hidden="true"
                      className="weekly-leaf-70 grid size-8 shrink-0 place-items-center rounded-full text-[var(--leaf-700)]"
                    >
                      <Shapes className="size-[15px]" />
                    </span>
                    <span className="font-display text-[14.5px] font-semibold leading-snug tracking-[0.02em] text-[var(--ink-900)]">
                      其它
                    </span>
                  </div>
                  <div className="flex min-w-0 flex-1 flex-wrap justify-end gap-1.5">
                    {review.otherKinds.map((item) => (
                      <span
                        key={item.kind}
                        className="inline-flex max-w-full items-baseline gap-1 rounded-full border border-[var(--weekly-line)] bg-[var(--weekly-paper)] px-2.5 py-1 text-[11px] leading-4 text-[var(--ink-900)]"
                      >
                        <span className="min-w-0 break-words [overflow-wrap:anywhere]">{item.name}</span>
                        {' '}
                        <span className="shrink-0 font-numeric text-[10px] text-[var(--leaf-700)]">{item.count} 次</span>
                      </span>
                    ))}
                  </div>
                </li>
              )}
            </ul>
          </section>
        )}

        {/* 目标进度：只展示后端返回的 active 目标；无目标不渲染。 */}
        {review.goals && review.goals.length > 0 && (
          <ReviewGoalsSection goals={review.goals} />
        )}

        {/* 七日足迹 */}
        <section
          aria-labelledby="weekly-footprint-heading"
          className="weekly-rise mt-7"
          style={{ animationDelay: '210ms' }}
        >
          <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
            <h3 id="weekly-footprint-heading" className="font-display text-[14.5px] font-semibold tracking-[0.1em] text-[var(--ink-900)]">
              七日足迹
            </h3>
            <span data-testid="weekly-footprint-total" className="font-numeric text-[10.5px] tracking-[0.06em] text-[var(--ink-500)]">
              共 {totalRecords} 条记录
            </span>
          </div>
          <ol key={review.weekStart} className="weekly-footprint mt-4" aria-label="七日足迹：周一至周日每日记录条数与支出">
            {review.daily.map((day, index) => {
              const hasExpense = /[1-9]/.test(day.expenseTotal)
              const percentage = day.records > 0 ? Math.max(18, Math.round((day.records / dailyMax) * 100)) : 0
              const weekday = WEEKDAY_LONG_LABELS[index] ?? ''
              const label = `${formatMonthDay(day.date)} ${weekday}，${day.records} 条记录${
                hasExpense ? `，支出 ${formatMoney(day.expenseTotal, currency)}` : '，没有支出'
              }`
              return (
                <li
                  key={day.date}
                  className="weekly-day"
                  data-testid={`weekly-day-${index}`}
                  data-records={day.records}
                  data-active={day.records > 0 ? 'true' : 'false'}
                  aria-label={label}
                >
                  <span aria-hidden="true" className="weekly-day-count">
                    {day.records > 0 ? day.records : ''}
                  </span>
                  <span aria-hidden="true" className="weekly-day-track">
                    <span
                      className="weekly-day-bar"
                      data-empty={day.records === 0 ? 'true' : 'false'}
                      style={{
                        ...(day.records > 0 ? { height: `${percentage}%` } : {}),
                        animationDelay: `${index * 55}ms`,
                      }}
                    />
                  </span>
                  <span aria-hidden="true" className="weekly-day-label">
                    {WEEKDAY_LABELS[index]}
                  </span>
                  <span aria-hidden="true" className="weekly-day-expense">
                    {hasExpense ? formatMoneyCompact(day.expenseTotal, currency) : '\u00A0'}
                  </span>
                </li>
              )
            })}
          </ol>
        </section>
      </article>
    </div>
  )
}

/**
 * 「一寸点评」：周记页上的暖色便笺，左侧叶绿细线 + Sparkles 标题。
 * 只展示纯文本（React 文本节点，保留换行，不解析 HTML / Markdown）；无点评时显示简短加载态或失败重试。
 */
function WeeklyCommentarySection({
  weekStart,
  commentary,
  state,
  onRetry,
}: {
  weekStart: string
  commentary: WeeklyReviewCommentary | null
  state: WeeklyReviewCommentaryState | null
  onRetry: () => void
}) {
  const text = commentary?.text ?? ''
  const failed = !text && state?.status === 'error'
  const loading = !text && !failed
  const headingId = `weekly-commentary-heading-${weekStart}`
  return (
    <section
      aria-labelledby={headingId}
      aria-busy={loading || undefined}
      data-testid="weekly-review-commentary"
      data-state={text ? 'ready' : failed ? 'error' : 'loading'}
      data-source={text ? commentary?.source : undefined}
      className="weekly-commentary weekly-rise mt-5 min-w-0"
      style={{ animationDelay: '70ms' }}
    >
      <div className="flex min-w-0 items-center gap-2">
        <span
          aria-hidden="true"
          className="weekly-leaf-70 grid size-7 shrink-0 place-items-center rounded-full text-[var(--leaf-700)]"
        >
          <Sparkles className="size-[14px]" />
        </span>
        <h3
          id={headingId}
          className="font-display shrink-0 text-[14px] font-semibold leading-none tracking-[0.14em] text-[var(--leaf-800)]"
        >
          一寸点评
        </h3>
        <span aria-hidden="true" className="h-px min-w-0 flex-1 bg-gradient-to-r from-[var(--weekly-line)] to-transparent" />
      </div>

      {text ? (
        <p
          data-testid="weekly-commentary-text"
          className="weekly-commentary-text font-display mt-3 min-w-0 whitespace-pre-wrap break-words text-[15.5px] leading-[1.95] tracking-[0.008em] text-[var(--ink-900)] [overflow-wrap:anywhere]"
        >
          {text}
        </p>
      ) : failed ? (
        <div className="mt-2.5 flex flex-wrap items-center justify-between gap-x-3 gap-y-1.5">
          <p role="status" data-testid="weekly-commentary-error" className="min-w-0 text-[13px] leading-6 text-[var(--ink-600)]">
            点评没有生成
          </p>
          <button
            type="button"
            data-testid="weekly-commentary-retry"
            onClick={onRetry}
            className="weekly-commentary-retry inline-flex min-h-9 shrink-0 items-center gap-1.5 rounded-full border border-[var(--weekly-line-strong)] px-3.5 text-[12px] font-medium text-[var(--leaf-800)] transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--weekly-paper)]"
          >
            <RefreshCw className="size-3" aria-hidden="true" />
            重试
          </button>
        </div>
      ) : (
        <p
          role="status"
          aria-live="polite"
          data-testid="weekly-commentary-loading"
          className="mt-2.5 flex items-center gap-2 text-[13px] leading-6 text-[var(--ink-600)]"
        >
          <LoaderCircle className="size-3.5 shrink-0 animate-spin text-[var(--leaf-700)] motion-reduce:animate-none" aria-hidden="true" />
          正在写点评…
        </p>
      )}
    </section>
  )
}

function ReviewGoalsSection({ goals }: { goals: GoalProgressItem[] }) {
  return (
    <section
      aria-labelledby="weekly-goals-heading"
      data-testid="weekly-review-goals"
      className="weekly-rise mt-7"
      style={{ animationDelay: '180ms' }}
    >
      <div className="flex flex-wrap items-baseline justify-between gap-x-3 gap-y-1">
        <h3 id="weekly-goals-heading" className="font-display text-[14.5px] font-semibold tracking-[0.1em] text-[var(--ink-900)]">
          目标
        </h3>
        <span className="font-numeric text-[10.5px] tracking-[0.06em] text-[var(--ink-500)]">
          共 {goals.length} 项
        </span>
      </div>
      <ul className="mt-2 border-t border-[var(--weekly-line)]" aria-label="目标进度">
        {goals.map((goal) => {
          const display = describeGoalProgress(goal.type, goal.progress)
          const typeLabel = GOAL_TYPE_LABELS[goal.type] ?? '方向性'
          const statusLabel = GOAL_STATUS_LABELS[goal.status] ?? '进行中'
          const targetDate = formatGoalDate(goal.targetOn)
          const showProgress = goal.type !== 'open' && display.showProgress && display.summary !== null
          return (
            <li
              key={goal.id}
              data-testid="weekly-goal-item"
              data-goal-id={goal.id}
              data-goal-type={goal.type}
              data-goal-status={goal.status}
              data-achieved={display.achieved ? 'true' : 'false'}
              className="border-b border-[var(--weekly-line)] py-3"
            >
              <div className="flex min-w-0 items-start gap-2.5">
                <span
                  aria-hidden="true"
                  className={cn(
                    'grid size-8 shrink-0 place-items-center rounded-full',
                    display.achieved ? 'bg-[var(--leaf-700)] text-[var(--paper-50)]' : 'weekly-leaf-70 text-[var(--leaf-700)]',
                  )}
                >
                  <Target className="size-[15px]" />
                </span>
                <div className="min-w-0 flex-1">
                  <p className="font-display break-words text-[14px] font-semibold leading-snug tracking-[0.01em] text-[var(--ink-900)] [overflow-wrap:anywhere]">
                    {goal.title}
                  </p>
                  <p className="mt-1 flex flex-wrap items-center gap-x-1.5 gap-y-0.5 text-[11px] leading-4 text-[var(--ink-500)]">
                    <span>{typeLabel}</span>
                    {targetDate && (
                      <>
                        <span aria-hidden="true" className="size-1 rounded-full bg-[var(--line-strong)]" />
                        <span>目标日期 {targetDate}</span>
                      </>
                    )}
                  </p>
                </div>
                {!showProgress && (
                  <span
                    data-testid="weekly-goal-status"
                    className="inline-flex shrink-0 items-center rounded-full bg-[var(--mint-50)] px-2.5 py-1 text-[10.5px] font-medium leading-4 text-[var(--leaf-700)]"
                  >
                    {statusLabel}
                  </span>
                )}
              </div>
              {showProgress && display.summary && (
                <div className="mt-2 pl-[42px]">
                  <div className="flex flex-wrap items-center justify-between gap-x-2 gap-y-1">
                    <p
                      data-testid="weekly-goal-summary"
                      className={cn(
                        'flex min-w-0 items-start gap-1.5 text-[12.5px] font-medium leading-5',
                        display.achieved ? 'text-[var(--leaf-700)]' : 'text-[var(--ink-900)]',
                      )}
                    >
                      {display.achieved && <Check className="mt-0.5 size-3.5 shrink-0" aria-hidden="true" />}
                      <span className="min-w-0 break-words [overflow-wrap:anywhere]">{display.summary}</span>
                    </p>
                    {display.percent !== null && (
                      <span
                        data-testid="weekly-goal-percent"
                        className={cn(
                          'font-numeric shrink-0 text-[11px] font-semibold leading-5',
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
                      className="mt-1.5"
                    />
                  )}
                </div>
              )}
            </li>
          )
        })}
      </ul>
    </section>
  )
}

function TrendNote({
  trend,
  testId,
  className,
}: {
  trend: WeeklyReviewTrend | null
  testId?: string
  className?: string
}) {
  if (!trend) return null
  return (
    <p
      data-testid={testId}
      data-direction={trend.direction}
      className={cn('inline-flex items-start gap-1.5 text-[11px] leading-[1.6] text-[var(--ink-600)]', className)}
    >
      <span
        aria-hidden="true"
        className="mt-[1.5px] grid size-[15px] shrink-0 place-items-center rounded-full border border-[var(--weekly-line-strong)] text-[9px] leading-none text-[var(--leaf-700)]"
      >
        {trend.direction === 'up' ? '↑' : trend.direction === 'down' ? '↓' : '·'}
      </span>
      <span className="min-w-0 [overflow-wrap:anywhere]">{trend.text}</span>
    </p>
  )
}

// ---------------------------------------------------------------------------
// 往期列表
// ---------------------------------------------------------------------------

function ArchiveSection({
  pastReviews,
  activeWeekStart,
  historyLoading,
  historyLoaded,
  historyRefreshing,
  historyError,
  onRefresh,
  onSelect,
}: {
  pastReviews: WeeklyReview[]
  activeWeekStart: string | null
  historyLoading: boolean
  historyLoaded: boolean
  historyRefreshing: boolean
  historyError: string | null
  onRefresh: () => void
  onSelect: (review: WeeklyReview) => void
}) {
  return (
    <section
      aria-labelledby="weekly-archive-heading"
      className="mt-8 border-t border-[var(--weekly-line)] pt-5"
      data-testid="weekly-review-archive"
    >
      <div className="flex items-baseline justify-between gap-3">
        <h3 id="weekly-archive-heading" className="font-display text-[14.5px] font-semibold tracking-[0.1em] text-[var(--ink-900)]">
          往期回顾
        </h3>
        {historyRefreshing && (
          <LoaderCircle className="size-3.5 animate-spin text-[var(--ink-500)] motion-reduce:animate-none" aria-hidden="true" />
        )}
      </div>

      {historyError && (
        <div
          role="alert"
          data-testid="weekly-history-error"
          className="mt-3 flex flex-wrap items-center justify-between gap-2 rounded-[12px] bg-[var(--danger-soft)] px-3 py-2 text-[11px] leading-5 text-[var(--danger)]"
        >
          <span className="min-w-0 flex-1 [overflow-wrap:anywhere]">
            往期没有读出来：{historyError}
          </span>
          <button
            type="button"
            data-testid="weekly-history-retry"
            onClick={onRefresh}
            disabled={historyRefreshing}
            className="inline-flex min-h-9 shrink-0 items-center gap-1 rounded-full bg-[var(--surface)] px-3 text-[11px] font-medium text-[var(--danger)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--danger)] disabled:opacity-50"
          >
            <RefreshCw className={cn('size-3', historyRefreshing && 'animate-spin')} aria-hidden="true" />
            重试
          </button>
        </div>
      )}

      {historyLoading && !historyLoaded ? (
        <div role="status" aria-live="polite" className="mt-3 grid gap-2">
          <span className="sr-only">正在翻往期的周记…</span>
          {[0, 1, 2].map((item) => (
            <div key={item} className="weekly-skeleton h-[56px] animate-pulse rounded-[14px] motion-reduce:animate-none" />
          ))}
        </div>
      ) : pastReviews.length > 0 ? (
        <ol className="mt-3 grid gap-1.5" aria-label="往期回顾列表">
          {pastReviews.map((item) => {
            const active = activeWeekStart === item.weekStart
            const range = formatWeekRange(item.weekStart, item.weekEnd)
            return (
              <li key={item.weekStart}>
                <button
                  type="button"
                  data-testid="weekly-past-item"
                  data-week={item.weekStart}
                  data-active={active ? 'true' : 'false'}
                  aria-current={active ? 'true' : undefined}
                  aria-label={`查看 ${range} 的回顾：${item.summary}`}
                  onClick={() => onSelect(item)}
                  className={cn(
                    'weekly-archive-item group flex min-h-[56px] w-full min-w-0 items-center gap-2.5 rounded-[14px] border px-3 py-2.5 text-left transition-all duration-200 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--weekly-paper)]',
                    active
                  ? 'weekly-leaf-55 border-[var(--weekly-line-strong)]'
                  : 'border-transparent',
                  )}
                >
                  <span className="min-w-0 flex-1">
                    <span className="flex flex-wrap items-baseline gap-x-2 gap-y-0.5">
                      <span className="font-display font-numeric text-[14.5px] font-semibold leading-none tracking-[0.01em] text-[var(--ink-900)]">
                        {range}
                      </span>
                      {active && (
                        <span className="rounded-full bg-[var(--leaf-700)] px-1.5 py-0.5 text-[8.5px] leading-none tracking-[0.04em] text-[var(--paper-50)]">
                          正在看
                        </span>
                      )}
                    </span>
                    <span className="mt-1.5 block text-[11.5px] leading-[1.7] text-[var(--ink-600)] [overflow-wrap:anywhere]">
                      {item.summary}
                    </span>
                  </span>
                  <ChevronRight
                    className="size-4 shrink-0 text-[var(--ink-500)] transition-transform duration-200 group-hover:translate-x-0.5 group-hover:text-[var(--leaf-700)]"
                    aria-hidden="true"
                  />
                </button>
              </li>
            )
          })}
        </ol>
      ) : (
        <p className="mt-3 text-[11.5px] leading-6 text-[var(--ink-500)]">
          暂无往期
        </p>
      )}
    </section>
  )
}

// ---------------------------------------------------------------------------
// 加载 / 错误 / 空状态
// ---------------------------------------------------------------------------

function ReviewSkeleton() {
  return (
    <div role="status" aria-live="polite" data-testid="weekly-review-loading" className="animate-pulse motion-reduce:animate-none">
      <span className="sr-only">正在翻开上周的回顾…</span>
      <div className="flex items-center justify-between gap-3">
        <div className="h-2.5 w-28 rounded-full bg-[var(--paper-200)]" />
        <div className="h-2.5 w-16 rounded-full bg-[var(--paper-100)]" />
      </div>
      <div className="mt-5 h-9 w-52 max-w-[70%] rounded-full bg-[var(--paper-200)]" />
      <div className="mt-5 space-y-2.5">
        <div className="h-[18px] w-full rounded-full bg-[var(--paper-100)]" />
        <div className="h-[18px] w-4/5 rounded-full bg-[var(--paper-100)]" />
      </div>
      <div className="mt-8 grid grid-cols-2 gap-5">
        <div>
          <div className="h-2.5 w-16 rounded-full bg-[var(--paper-100)]" />
          <div className="mt-3 h-8 w-28 max-w-full rounded-full bg-[var(--paper-200)]" />
          <div className="mt-3 h-2.5 w-20 rounded-full bg-[var(--paper-100)]" />
          <div className="mt-3 h-2.5 w-24 rounded-full bg-[var(--paper-100)]" />
        </div>
        <div>
          <div className="h-2.5 w-16 rounded-full bg-[var(--paper-100)]" />
          <div className="mt-3 h-8 w-28 max-w-full rounded-full bg-[var(--paper-200)]" />
          <div className="mt-3 h-2.5 w-20 rounded-full bg-[var(--paper-100)]" />
          <div className="mt-3 h-2.5 w-24 rounded-full bg-[var(--paper-100)]" />
        </div>
      </div>
      <div className="mt-9">
        <div className="h-2.5 w-24 rounded-full bg-[var(--paper-100)]" />
        <div className="mt-5 flex h-24 items-end gap-3">
          {[38, 58, 30, 76, 48, 86, 40].map((height, index) => (
            <div key={index} className="flex-1 rounded-t-full bg-[var(--paper-100)]" style={{ height: `${height}%` }} />
          ))}
        </div>
      </div>
    </div>
  )
}

function ReviewError({ error, busy, onRetry }: { error: string; busy: boolean; onRetry: () => void }) {
  return (
    <div
      role="alert"
      data-testid="weekly-review-error"
      className="weekly-rise weekly-paper-70 flex flex-col items-center rounded-[22px] border border-dashed border-[var(--weekly-line-strong)] px-5 py-9 text-center"
    >
      <span aria-hidden="true" className="grid size-12 place-items-center rounded-full bg-[var(--danger-soft)] text-[var(--danger)]">
        <AlertCircle className="size-5" />
      </span>
      <p className="font-display mt-3.5 text-[19px] font-semibold leading-snug text-[var(--ink-900)]">
        回顾暂时没有加载出来
      </p>
      <p className="mt-2 max-w-[19rem] break-words text-[12px] leading-[1.9] text-[var(--ink-600)] [overflow-wrap:anywhere]">
        {error}
      </p>
      <button
        type="button"
        data-testid="weekly-review-retry"
        aria-label="重试加载回顾"
        onClick={onRetry}
        disabled={busy}
        aria-busy={busy || undefined}
        className={cn(PRIMARY_BUTTON, 'mt-4')}
      >
        {busy
          ? <LoaderCircle className="size-4 animate-spin" aria-hidden="true" />
          : <RefreshCw className="size-3.5" aria-hidden="true" />}
        {busy ? '正在重试…' : '重试'}
      </button>
    </div>
  )
}

function ReviewEmpty() {
  return (
    <div
      data-testid="weekly-review-empty"
      className="weekly-rise weekly-paper-60 flex items-center justify-center rounded-[22px] border border-dashed border-[var(--weekly-line-strong)] px-5 py-10 text-center"
    >
      <p className="font-display text-[15.5px] font-semibold leading-snug tracking-[0.04em] text-[var(--ink-600)]">
        上周没有记录
      </p>
    </div>
  )
}
