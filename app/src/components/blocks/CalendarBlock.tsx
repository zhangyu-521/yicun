import { useMemo } from 'react'
import { CalendarDays, Globe2, Sparkles } from 'lucide-react'
import { calendarBlockSchema, type CalendarBlockModel } from '@/lib/blocks'
import { isRecord } from '@/lib/normalize'
import {
  formatGeneratedAt,
  formatMeasure,
  formatMonthLabel,
  formatShortDay,
  formatUnit,
} from '@/lib/format'

export function CalendarBlock({ props }: { props: unknown }) {
  const parsed = calendarBlockSchema.safeParse(props)
  if (!parsed.success) return null
  return <CalendarBlockView data={parsed.data} />
}

interface CalDay {
  date: string
  /** 有记录：即使数值为 0 也保留；没有记录则不在 map 中。 */
  value?: string
  display?: string
  level?: number
  recorded: boolean
}

const WEEKDAYS = ['一', '二', '三', '四', '五', '六', '日']

function normalizeLegend(raw: unknown): Array<{ label: string; level?: number }> {
  if (typeof raw === 'string' && raw.trim()) return [{ label: raw.trim() }]
  if (Array.isArray(raw)) {
    const items: Array<{ label: string; level?: number }> = []
    for (const item of raw) {
      if (typeof item === 'string' && item.trim()) items.push({ label: item.trim() })
      else if (isRecord(item) && typeof item.label === 'string' && item.label.trim()) {
        items.push({
          label: item.label.trim(),
          ...(typeof item.level === 'number' && Number.isFinite(item.level) ? { level: item.level } : {}),
        })
      }
    }
    return items.slice(0, 8)
  }
  return []
}

function addDay(
  map: Map<string, CalDay>,
  rawDate: unknown,
  rawValue: unknown,
  rawDisplay: unknown,
  rawLevel: unknown,
  rawCount?: unknown,
) {
  if (typeof rawDate !== 'string' || !/^\d{4}-\d{2}-\d{2}$/.test(rawDate)) return
  const valueSource = rawValue !== undefined ? rawValue : rawCount
  const value = typeof valueSource === 'number' && Number.isFinite(valueSource)
    ? String(valueSource)
    : typeof valueSource === 'string' && valueSource.trim()
      ? valueSource.trim()
      : undefined
  const display = typeof rawDisplay === 'string' && rawDisplay.trim() ? rawDisplay.trim() : undefined
  const level = typeof rawLevel === 'number' && Number.isFinite(rawLevel) ? rawLevel : undefined
  if (value === undefined && display === undefined && level === undefined) return
  map.set(rawDate, { date: rawDate, value, display, level, recorded: true })
}

function collectCompat(map: Map<string, CalDay>, raw: unknown) {
  if (Array.isArray(raw)) {
    for (const item of raw) {
      if (typeof item === 'string') {
        if (/^\d{4}-\d{2}-\d{2}$/.test(item)) addDay(map, item, undefined, undefined, 1)
        continue
      }
      if (Array.isArray(item) && typeof item[0] === 'string') {
        addDay(map, item[0], item[1], undefined, item[2])
        continue
      }
      if (isRecord(item)) {
        addDay(map, item.date, item.value, item.display, item.level, item.count)
      }
    }
    return
  }
  if (isRecord(raw)) {
    for (const [date, val] of Object.entries(raw)) {
      if (!/^\d{4}-\d{2}-\d{2}$/.test(date)) continue
      if (isRecord(val)) {
        addDay(map, date, val.value ?? val.count, val.display, val.level)
      } else {
        addDay(map, date, val, undefined, undefined)
      }
    }
  }
}

function buildEntries(data: CalendarBlockModel): CalDay[] {
  const map = new Map<string, CalDay>()
  const prefix = `${data.month}-`
  if (data.days) {
    for (const day of data.days) {
      if (!day.date.startsWith(prefix)) continue
      // 即便 value 为 0 或 "0" 也算“记录了”；没有 value/display/level 的空条目不算。
      const raw = day.value as unknown
      const value = raw === undefined ? undefined : typeof raw === 'number' && Number.isFinite(raw) ? String(raw) : typeof raw === 'string' && raw.trim() ? raw.trim() : undefined
      const display = day.display?.trim() || undefined
      const level = day.level !== undefined && Number.isFinite(day.level) ? day.level : undefined
      if (value === undefined && display === undefined && level === undefined) continue
      map.set(day.date, { date: day.date, value, display, level, recorded: true })
    }
  }
  const compat = new Map<string, CalDay>()
  collectCompat(compat, data.counts)
  collectCompat(compat, data.marks)
  for (const [date, day] of compat) {
    if (date.startsWith(prefix) && !map.has(date)) map.set(date, day)
  }

  // 缺省 level 时按本月数值最大值映射到 1～4；0 仍记录，但不涂深色。
  const numericValues = Array.from(map.values())
    .map((day) => (day.value !== undefined ? Number(day.value) : Number.NaN))
    .filter((value) => Number.isFinite(value))
  const max = numericValues.length > 0 ? Math.max(...numericValues) : 0

  for (const day of map.values()) {
    if (day.level !== undefined) {
      const rounded = Math.round(day.level)
      day.level = Math.max(0, Math.min(4, rounded))
      continue
    }
    const numeric = day.value !== undefined ? Number(day.value) : Number.NaN
    if (Number.isFinite(numeric)) {
      if (max <= 0 || numeric <= 0) day.level = 0
      else {
        const ratio = numeric / max
        day.level = ratio <= 0.25 ? 1 : ratio <= 0.5 ? 2 : ratio <= 0.75 ? 3 : 4
      }
    } else {
      day.level = 1
    }
  }
  return Array.from(map.values())
}

function getTodayLocal(): string {
  const now = new Date()
  const y = now.getFullYear()
  const m = String(now.getMonth() + 1).padStart(2, '0')
  const d = String(now.getDate()).padStart(2, '0')
  return `${y}-${m}-${d}`
}

function CalendarBlockView({ data }: { data: CalendarBlockModel }) {
  const monthLabel = formatMonthLabel(data.month)
  const title = data.title?.trim() || monthLabel
  const unitLabel = data.unitLabel?.trim() || formatUnit(data.unit)
  const days = useMemo(() => buildEntries(data), [data])
  const dayMap = useMemo(() => new Map(days.map((day) => [day.date, day])), [days])
  const legend = useMemo(() => normalizeLegend(data.legend), [data.legend])
  const generatedText = formatGeneratedAt(data.generatedAt)
  const rangeText = data.metric?.trim()
    ? `${data.metric.trim()}${unitLabel ? ` · 单位：${unitLabel}` : ''}`
    : unitLabel ? `单位：${unitLabel}` : ''
  const today = getTodayLocal()

  const [yearStr, monthStr] = data.month.split('-')
  const year = Number(yearStr)
  const month = Number(monthStr)
  const daysInMonth = new Date(Date.UTC(year, month, 0)).getUTCDate()
  const firstWeekday = new Date(Date.UTC(year, month - 1, 1)).getUTCDay()
  const leading = (firstWeekday + 6) % 7
  const totalCells = Math.ceil((leading + daysInMonth) / 7) * 7
  const cells: Array<number | null> = []
  for (let index = 0; index < totalCells; index += 1) {
    const dayNumber = index - leading + 1
    cells.push(dayNumber >= 1 && dayNumber <= daysInMonth ? dayNumber : null)
  }

  function labelFor(dayNumber: number): string {
    const date = `${data.month}-${String(dayNumber).padStart(2, '0')}`
    const entry = dayMap.get(date)
    const dayText = `${month}月${dayNumber}日`
    const parts = [dayText]
    if (entry?.recorded) {
      const valueText = entry.display
        || (entry.value !== undefined ? formatMeasure({ value: entry.value, unit: data.unit ?? '' }) : '有记录')
      parts.push(`有记录：${valueText}`)
    } else {
      parts.push('没有记录')
    }
    if (date === today) parts.push('今天')
    return parts.join('，')
  }

  return (
    <section
      aria-label={`${title}，${monthLabel}日历，本月有记录 ${days.length} 天`}
      className="msg-rise paper-card min-w-0 overflow-hidden px-4 pb-4 pt-4 sm:px-5 sm:pb-5 sm:pt-5"
    >
      <div className="flex items-start gap-3">
        <span aria-hidden="true" className="grid size-10 shrink-0 place-items-center rounded-[13px] bg-[var(--leaf-100)] text-[var(--leaf-700)]">
          <CalendarDays className="size-[18px]" />
        </span>
        <div className="min-w-0 flex-1 pt-0.5">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1">
            <h3 className="font-display break-words text-[18px] font-semibold leading-snug tracking-[0.01em] text-[var(--foreground)] sm:text-[19px]">
              {title}
            </h3>
            {title !== monthLabel && (
              <span className="rounded-full bg-[var(--leaf-100)] px-2.5 py-0.5 text-[11px] font-medium leading-5 tracking-[0.04em] text-[var(--leaf-700)]">
                {monthLabel}
              </span>
            )}
          </div>
          {(rangeText || data.timezone) && (
            <div className="mt-1 flex flex-wrap items-center gap-x-2.5 gap-y-1 text-xs leading-5 text-[var(--ink-500)]">
              {rangeText && <span>{rangeText}</span>}
              {data.timezone && (
                <>
                  {rangeText && <span aria-hidden="true" className="size-1 rounded-full bg-[var(--line-strong)]" />}
                  <span className="inline-flex items-center gap-1">
                    <Globe2 className="size-3.5" aria-hidden="true" />
                    <span>{data.timezone}</span>
                  </span>
                </>
              )}
            </div>
          )}
        </div>
        <span className="font-numeric shrink-0 rounded-full bg-[var(--paper-100)] px-2.5 py-1 text-[11px] font-medium leading-4 text-[var(--ink-600)]">
          {days.length} 天有记录
        </span>
      </div>

      <div className="mt-4" role="group" aria-label={`${monthLabel}月历，周一起始`}>
        <div className="grid grid-cols-7 gap-1.5 px-0.5 pb-1.5" aria-hidden="true">
          {WEEKDAYS.map((weekday) => (
            <span key={weekday} className="text-center text-[11px] font-medium leading-5 tracking-[0.08em] text-[var(--ink-500)]">
              {weekday}
            </span>
          ))}
        </div>
        <div className="grid grid-cols-7 gap-1.5">
          {cells.map((dayNumber, index) => {
            if (dayNumber === null) {
              return <span key={`blank-${index}`} aria-hidden="true" className="aspect-square rounded-[12px]" />
            }
            const date = `${data.month}-${String(dayNumber).padStart(2, '0')}`
            const entry = dayMap.get(date)
            const recorded = entry?.recorded === true
            const level = recorded ? entry?.level ?? 0 : undefined
            return (
              <div
                key={date}
                role="img"
                aria-label={labelFor(dayNumber)}
                title={labelFor(dayNumber)}
                data-recorded={recorded ? 'true' : 'false'}
                data-level={level}
                data-today={date === today ? 'true' : 'false'}
                className="cal-day"
              >
                <span className="text-[13px] font-medium leading-none">{dayNumber}</span>
                {recorded ? (
                  <span aria-hidden="true" className="mt-[1px] block size-1 rounded-full bg-current opacity-65" />
                ) : (
                  <span aria-hidden="true" className="mt-[1px] block h-1 w-1" />
                )}
              </div>
            )
          })}
        </div>
      </div>

      <div className="mt-3.5 flex flex-wrap items-center gap-x-4 gap-y-2 border-t border-[var(--line-soft)] pt-3 text-[11px] leading-5 text-[var(--ink-500)]">
        {legend.length > 0 ? (
          <span className="inline-flex flex-wrap items-center gap-x-3 gap-y-1">
            {legend.map((item, index) => (
              <span key={`${item.label}-${index}`} className="inline-flex items-center gap-1.5">
                <span
                  aria-hidden="true"
                  className="size-2.5 rounded-[3px] border border-black/5"
                  style={{ background: calendarColor(item.level ?? Math.min(4, index + 1)) }}
                />
                {item.label}
              </span>
            ))}
          </span>
        ) : (
          <>
            <span className="inline-flex items-center gap-1.5">
              <span aria-hidden="true" className="size-2 rounded-full bg-[var(--leaf-700)]" />
              有记录（含 0）
            </span>
            <span className="inline-flex items-center gap-1.5">
              <span aria-hidden="true" className="h-2 w-9 rounded-full bg-[linear-gradient(90deg,var(--cal-0-bg),var(--cal-2-bg),var(--cal-4-bg))]" />
              记录由少到多
            </span>
          </>
        )}
      </div>

      <div className="mt-3">
        {days.length > 0 ? (
          <>
            <p className="text-[11px] font-medium tracking-[0.08em] text-[var(--ink-500)]">有记录的日子</p>
            <ul className="mt-1.5 flex flex-wrap gap-1.5" aria-label="本月有记录的日期与数值">
              {days.map((day) => {
                const valueText = day.display
                  || (day.value !== undefined ? formatMeasure({ value: day.value, unit: data.unit ?? '' }) : '有记录')
                return (
                  <li
                    key={day.date}
                    className="inline-flex max-w-full items-baseline gap-1.5 rounded-full border border-[var(--line-soft)] bg-[var(--surface)] px-2.5 py-1 text-xs leading-5"
                  >
                    <span className="shrink-0 font-medium text-[var(--leaf-700)]">{formatShortDay(day.date)}</span>
                    <span className="font-numeric break-words text-[var(--ink-900)]">{valueText}</span>
                  </li>
                )
              })}
            </ul>
          </>
        ) : (
          <p className="rounded-[13px] bg-[var(--paper-100)]/55 px-3 py-2 text-xs leading-5 text-[var(--ink-500)]">
            {data.message?.trim() || '这个月还没有记录。'}
          </p>
        )}
      </div>

      {generatedText && (
        <p className="mt-3 flex items-center gap-1.5 text-[11px] leading-5 text-[var(--ink-500)]">
          <Sparkles className="size-3.5 shrink-0" aria-hidden="true" />
          数据生成于 {generatedText}
        </p>
      )}
    </section>
  )
}

function calendarColor(level: number): string {
  const safe = Math.max(0, Math.min(4, Math.round(level)))
  return [
    'var(--cal-0-bg)',
    'var(--cal-1-bg)',
    'var(--cal-2-bg)',
    'var(--cal-3-bg)',
    'var(--cal-4-bg)',
  ][safe]
}
