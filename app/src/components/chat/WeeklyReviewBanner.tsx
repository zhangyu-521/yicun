import type { WeeklyReview } from '@/types'
import {
  formatHours,
  formatMinutes,
  formatMoney,
  formatWeekNumber,
  formatWeekRange,
  formatWeekYear,
} from '@/lib/weeklyReview'

interface WeeklyReviewBannerProps {
  review: WeeklyReview
  /** 打开独立回顾面板；打开成功即由 ChatApp 标记已读，Banner 随 seenAt 更新而收起。 */
  onOpen: () => void
}

/**
 * 顶部未读回顾卡片：`<header>` 之下、消息滚动区之外，打开 App 第一眼就能看到。
 *
 * 整张卡是单一 `<button>`（内部「翻开回顾 →」只是 span，绝不嵌套按钮）；
 * 视觉是一页从周记本上裁下来的纸：装订钉线、折角、宋体摘要、衬线数字与一枚叶绿主按钮。
 */
export function WeeklyReviewBanner({ review, onOpen }: WeeklyReviewBannerProps) {
  const weekRange = formatWeekRange(review.weekStart, review.weekEnd)
  const weekNumber = formatWeekNumber(review.weekStart)
  const weekYear = formatWeekYear(review.weekStart)
  const money = formatMoney(review.expense.total, review.expense.currency)
  const minutes = formatMinutes(review.exercise.minutes)
  const hours = review.sleep ? formatHours(review.sleep.averageHours) : null
  const label = `${weekRange} 的上周回顾：${review.summary} 支出 ${money}，锻炼 ${review.exercise.count} 次、${minutes} 分钟${
    hours !== null ? `，平均睡眠 ${hours} 小时` : ''
  }。翻开查看。`

  return (
    <div className="mx-auto w-full max-w-[860px] shrink-0 px-3.5 pb-1 pt-3 sm:px-6 sm:pt-4">
      <button
        type="button"
        data-testid="weekly-review-banner"
        aria-label={label}
        aria-haspopup="dialog"
        onClick={onOpen}
        className="weekly-banner-card group block w-full min-w-0 cursor-pointer text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--background)]"
      >
        <span className="relative z-[1] flex min-w-0 flex-col gap-3 sm:gap-3.5">
          <span className="flex flex-wrap items-center justify-between gap-x-3 gap-y-1.5">
            <span className="flex min-w-0 items-center gap-2">
              <span className="weekly-eyebrow">Weekly Review</span>
              <span aria-hidden="true" className="h-3 w-px bg-[var(--weekly-line-strong)]" />
              <span className="font-display text-[13.5px] font-semibold leading-none tracking-[0.16em] text-[var(--leaf-700)]">
                上周回顾
              </span>
              {weekNumber && (
                <span className="hidden font-numeric text-[9px] tracking-[0.18em] text-[var(--ink-500)] sm:inline">
                  {weekYear} · {weekNumber}
                </span>
              )}
            </span>
            <span className="inline-flex shrink-0 items-center gap-1.5 font-numeric text-[11.5px] tracking-[0.1em] text-[var(--ink-600)]">
              <span
                aria-hidden="true"
                className="size-1.5 rounded-full bg-[var(--weekly-dot)] shadow-[0_0_0_3px_oklch(88%_0.06_140/0.55)]"
              />
              {weekRange}
            </span>
          </span>

          <span className="flex min-w-0 flex-col gap-3 sm:flex-row sm:items-end sm:justify-between sm:gap-5">
            <span className="min-w-0 flex-1">
              <span className="weekly-summary block min-w-0 font-display text-[18px] font-semibold leading-[1.62] tracking-[0.012em] text-[var(--ink-900)] [overflow-wrap:anywhere] sm:text-[20.5px] sm:leading-[1.55]">
                {review.summary}
              </span>
              <span className="mt-3 flex flex-wrap items-center gap-x-3.5 gap-y-1.5 text-[11.5px] leading-5 text-[var(--ink-600)] sm:mt-3.5 sm:gap-x-4">
                <span className="inline-flex items-baseline gap-1.5">
                  <span className="text-[10px] tracking-[0.16em] text-[var(--ink-500)]">支出</span>
                  <span className="font-display font-numeric text-[15px] font-semibold leading-none tracking-[0.01em] text-[var(--ink-900)]">
                    {money}
                  </span>
                </span>
                <span aria-hidden="true" className="hidden h-3 w-px bg-[var(--weekly-line)] sm:inline-block" />
                <span className="inline-flex items-baseline gap-1.5">
                  <span className="text-[10px] tracking-[0.16em] text-[var(--ink-500)]">锻炼</span>
                  <span className="font-display font-numeric text-[15px] font-semibold leading-none tracking-[0.01em] text-[var(--ink-900)]">
                    {review.exercise.count} 次 · {minutes} 分钟
                  </span>
                </span>
                {hours !== null && (
                  <>
                    <span aria-hidden="true" className="hidden h-3 w-px bg-[var(--weekly-line)] sm:inline-block" />
                    <span className="inline-flex items-baseline gap-1.5">
                      <span className="text-[10px] tracking-[0.16em] text-[var(--ink-500)]">睡眠</span>
                      <span className="font-display font-numeric text-[15px] font-semibold leading-none tracking-[0.01em] text-[var(--ink-900)]">
                        {hours} 小时
                      </span>
                    </span>
                  </>
                )}
              </span>
            </span>

            <span className="inline-flex min-h-10 shrink-0 items-center justify-center gap-1.5 self-end rounded-full bg-[var(--leaf-700)] px-4 text-[12.5px] font-medium tracking-[0.05em] text-[var(--paper-50)] shadow-[0_12px_24px_-16px_oklch(30%_0.07_155/0.9)] transition-all duration-200 group-hover:bg-[var(--leaf-800)] sm:min-h-11 sm:self-auto sm:px-5 sm:text-[13px]">
              翻开回顾
              <span aria-hidden="true" className="weekly-cta-arrow inline-block text-[14px] leading-none transition-transform duration-200">
                →
              </span>
            </span>
          </span>
        </span>
      </button>
    </div>
  )
}
