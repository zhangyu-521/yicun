import { ArrowDownRight, ArrowUpRight, CalendarRange, Leaf, Minus, Sparkles } from 'lucide-react'
import { statCardSchema, type StatCardModel } from '@/lib/blocks'
import { cn } from '@/lib/utils'
import {
  asDisplayText,
  formatGeneratedAt,
  formatPeriod,
  formatUnit,
} from '@/lib/format'

export function StatCard({ props }: { props: unknown }) {
  const parsed = statCardSchema.safeParse(props)
  if (!parsed.success) return null
  return <StatCardView data={parsed.data} />
}

function StatCardView({ data }: { data: StatCardModel }) {
  const rawDisplay = data.displayValue?.trim() || asDisplayText(data.value) || '—'
  const unitLabel = data.unitLabel?.trim() || formatUnit(data.unit)
  const unitAlreadyShown = Boolean(
    unitLabel
    && (rawDisplay.includes(unitLabel)
      || (data.unit ? rawDisplay.includes(data.unit) : false)
      || (unitLabel === '元' && /[¥￥元]/.test(rawDisplay))),
  )
  const display = rawDisplay
  const unit = unitAlreadyShown ? '' : unitLabel
  const periodText = formatPeriod(data.period)
  const generatedText = formatGeneratedAt(data.generatedAt)
  const comparison = comparisonParts(data.comparison)
  const isEmpty = data.empty === true || (data.value === undefined && !data.displayValue?.trim())
  const note = data.subtitle || data.message || ''

  return (
    <section
      aria-label={`统计：${data.title}，${display}${unit ? ` ${unit}` : ''}`}
      className="stat-card-surface msg-rise min-w-0"
    >
      <div aria-hidden="true" className="sheen-sweep pointer-events-none absolute inset-0 z-0 opacity-70" />
      <div className="relative z-[1] px-5 py-5 sm:px-6 sm:py-6">
        <div className="flex items-start gap-3">
          <span
            aria-hidden="true"
            className="grid size-9 shrink-0 place-items-center rounded-[12px] border border-[oklch(90%_0.06_140/0.16)] bg-[oklch(96%_0.03_140/0.10)] text-[var(--leaf-300)]"
          >
            <Leaf className="size-4" />
          </span>
          <div className="min-w-0 flex-1">
            <p className="text-[11px] font-medium uppercase tracking-[0.2em] text-[var(--leaf-300)]/85">一寸统计</p>
            <h3 className="font-display mt-0.5 break-words text-[17px] font-medium leading-relaxed tracking-[0.02em] text-[var(--paper-50)] sm:text-[18px]">
              {data.title}
            </h3>
          </div>
        </div>

        <div className="mt-4 flex flex-wrap items-end gap-x-3 gap-y-2">
          <p className={cn(
            'font-numeric font-display min-w-0 break-words font-semibold leading-[1.08] tracking-[-0.01em] text-[var(--paper-50)]',
            isEmpty ? 'text-[30px] sm:text-[34px]' : 'text-[38px] sm:text-[44px]',
          )}>
            {display}
          </p>
          {unit && (
            <p className="mb-1.5 text-[15px] font-medium leading-none text-[var(--paper-100)]/80">{unit}</p>
          )}
          {comparison.text && (
            <span className="mb-1.5 inline-flex items-center gap-1 rounded-full border border-[oklch(92%_0.05_140/0.18)] bg-[oklch(98%_0.02_140/0.08)] px-2.5 py-1 text-xs leading-5 text-[var(--paper-100)]">
              {comparison.trend === 'up' && <ArrowUpRight className="size-3.5" aria-hidden="true" />}
              {comparison.trend === 'down' && <ArrowDownRight className="size-3.5" aria-hidden="true" />}
              {comparison.trend === 'flat' && <Minus className="size-3.5" aria-hidden="true" />}
              {comparison.text}
            </span>
          )}
        </div>

        {note && (
          <p className="mt-2.5 break-words text-sm leading-6 text-[var(--paper-100)]/78">{note}</p>
        )}

        {(periodText || generatedText) && (
          <div className="mt-4 flex flex-wrap items-center gap-x-4 gap-y-1.5 border-t border-[oklch(92%_0.04_140/0.14)] pt-3 text-[11.5px] leading-5 text-[var(--paper-100)]/68">
            {periodText && (
              <span className="inline-flex items-center gap-1.5">
                <CalendarRange className="size-3.5 shrink-0" aria-hidden="true" />
                <span>统计区间：{periodText}</span>
              </span>
            )}
            {generatedText && (
              <span className="inline-flex items-center gap-1.5">
                <Sparkles className="size-3.5 shrink-0" aria-hidden="true" />
                <span>数据生成于 {generatedText}</span>
              </span>
            )}
          </div>
        )}
      </div>
    </section>
  )
}

function comparisonParts(comparison: StatCardModel['comparison']): { text: string; trend?: 'up' | 'down' | 'flat' } {
  if (comparison === undefined) return { text: '' }
  if (typeof comparison === 'string' || typeof comparison === 'number') {
    return { text: asDisplayText(comparison) ?? '' }
  }
  const parts = [comparison.label, comparison.display ?? asDisplayText(comparison.value)].filter(Boolean)
  return { text: parts.join(' '), ...(comparison.trend ? { trend: comparison.trend } : {}) }
}
