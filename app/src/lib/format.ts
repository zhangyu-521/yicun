/** 展示层格式化：所有用户可见的单位、日期都以中文与本地时区呈现。 */

const UNIT_LABELS: Record<string, string> = {
  minute: '分钟',
  min: '分钟',
  hour: '小时',
  hr: '小时',
  second: '秒',
  day: '天',
  CNY: '元',
  RMB: '元',
  yuan: '元',
  km: '公里',
  m: '米',
  kcal: '千卡',
  page: '页',
  kg: '公斤',
  g: '克',
  ml: '毫升',
  L: '升',
  count: '次',
  cup: '杯',
  step: '步',
  score: '分',
  percent: '%',
}

export function formatUnit(unit: string | null | undefined): string {
  const raw = (unit ?? '').trim()
  if (!raw) return ''
  return UNIT_LABELS[raw] ?? UNIT_LABELS[raw.toLowerCase()] ?? raw
}

export function asDisplayText(value: unknown): string | null {
  if (typeof value === 'string') {
    const trimmed = value.trim()
    return trimmed ? value : null
  }
  if (typeof value === 'number' && Number.isFinite(value)) return String(value)
  return null
}

export function formatMeasure(measure: { value?: string | number; unit?: string; display?: string }): string {
  const display = asDisplayText(measure.display)
  if (display) return display
  const value = asDisplayText(measure.value) ?? ''
  const unit = formatUnit(measure.unit)
  if (!value) return unit
  return unit ? `${value} ${unit}` : value
}

export function getViewerTimeZone(): string {
  try {
    return Intl.DateTimeFormat().resolvedOptions().timeZone || 'Asia/Shanghai'
  } catch {
    return 'Asia/Shanghai'
  }
}

export function isValidTimeZone(timeZone: string | null | undefined): timeZone is string {
  if (!timeZone) return false
  try {
    new Intl.DateTimeFormat('zh-CN', { timeZone }).format(new Date())
    return true
  } catch {
    return false
  }
}

/** 只有服务端时区与浏览器时区确实不同才强调时区。 */
export function shouldEmphasizeTimeZone(timeZone: string | null | undefined): boolean {
  if (!isValidTimeZone(timeZone)) return false
  return timeZone.toLowerCase() !== getViewerTimeZone().toLowerCase()
}

function partsOf(date: Date, timeZone: string | undefined, options: Intl.DateTimeFormatOptions): Record<string, string> {
  const formatter = new Intl.DateTimeFormat('zh-CN', {
    ...options,
    ...(isValidTimeZone(timeZone) ? { timeZone } : {}),
  })
  const parts: Record<string, string> = {}
  for (const part of formatter.formatToParts(date)) {
    if (part.type !== 'literal') parts[part.type] = part.value
  }
  return parts
}

export function formatDateTime(iso: string | null | undefined, timeZone?: string): string {
  if (!iso) return ''
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return iso
  try {
    const p = partsOf(date, timeZone, {
      year: 'numeric', month: 'numeric', day: 'numeric', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
    })
    return `${p.year}年${p.month}月${p.day}日 ${p.hour}:${p.minute}`
  } catch {
    return iso
  }
}

export function formatTimeOnly(iso: string | null | undefined, timeZone?: string): string {
  if (!iso) return ''
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return ''
  try {
    const p = partsOf(date, timeZone, { hour: '2-digit', minute: '2-digit', hourCycle: 'h23' })
    return `${p.hour}:${p.minute}`
  } catch {
    return ''
  }
}

/** 将服务端 UTC 时间换算为用户时区的本地日与 HH:mm（用于提醒修改表单回填）。 */
export function localPartsInTimeZone(iso: string | null | undefined, timeZone?: string): { deliverOn: string; localTime: string } | null {
  if (!iso) return null
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return null
  try {
    const p = partsOf(date, timeZone, {
      year: 'numeric', month: '2-digit', day: '2-digit', hour: '2-digit', minute: '2-digit', hourCycle: 'h23',
    })
    return { deliverOn: `${p.year}-${p.month}-${p.day}`, localTime: `${p.hour}:${p.minute}` }
  } catch {
    return null
  }
}

/** 本地发生日期（服务端给出的 YYYY-MM-DD，不经过本地时区换算）。 */
export function formatOccurredOn(dateStr: string | null | undefined): string {
  const raw = (dateStr ?? '').trim()
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(raw)
  if (!match) return raw
  return `${match[1]}年${Number(match[2])}月${Number(match[3])}日`
}

export function formatShortDay(dateStr: string): string {
  const match = /^(\d{4})-(\d{2})-(\d{2})/.exec(dateStr.trim())
  if (!match) return dateStr
  return `${Number(match[2])}月${Number(match[3])}日`
}

export function formatMonthLabel(month: string): string {
  const match = /^(\d{4})-(\d{2})/.exec(month.trim())
  if (!match) return month
  return `${match[1]}年${Number(match[2])}月`
}

export function formatPeriod(period?: { from: string; to: string; timezone?: string } | null): string {
  if (!period) return ''
  const timezone = period.timezone
  const formatOne = (raw: string, isEnd: boolean) => {
    const value = raw.trim()
    if (/^\d{4}-\d{2}-\d{2}$/.test(value)) {
      const [year, month, day] = value.split('-')
      const nowYear = new Date().getFullYear()
      return Number(year) === nowYear ? `${Number(month)}月${Number(day)}日` : `${year}年${Number(month)}月${Number(day)}日`
    }
    if (/^\d{4}-\d{2}-\d{2}T/.test(value)) {
      const date = new Date(value)
      if (!Number.isNaN(date.getTime())) {
        try {
          const p = partsOf(date, timezone, { month: 'numeric', day: 'numeric' })
          // 结束日期若是零点边界，按自然日展示；其余保留日期即可。
          return `${p.month}月${p.day}日`
        } catch {
          return value
        }
      }
    }
    void isEnd
    return value
  }
  const from = formatOne(period.from, false)
  const to = formatOne(period.to, true)
  if (from && to) return from === to ? from : `${from} 至 ${to}`
  return from || to
}

export function formatGeneratedAt(iso: string | null | undefined): string {
  if (!iso) return ''
  return formatDateTime(iso)
}

/** 聊天气泡下的轻量时间戳：今天只显示 HH:mm，更早显示 M月D日 HH:mm。 */
export function formatMessageStamp(iso: string | null | undefined): string {
  if (!iso) return ''
  const date = new Date(iso)
  if (Number.isNaN(date.getTime())) return ''
  const now = new Date()
  const sameDay = date.getFullYear() === now.getFullYear() && date.getMonth() === now.getMonth() && date.getDate() === now.getDate()
  const time = formatTimeOnly(iso)
  if (sameDay) return time
  return `${date.getMonth() + 1}月${date.getDate()}日 ${time}`
}

export function formatNumberTick(value: number): string {
  if (!Number.isFinite(value)) return ''
  const abs = Math.abs(value)
  if (abs >= 10000) {
    try {
      return new Intl.NumberFormat('zh-CN', { notation: 'compact', maximumFractionDigits: 1 }).format(value)
    } catch {
      return String(value)
    }
  }
  return new Intl.NumberFormat('zh-CN', { maximumFractionDigits: 2 }).format(value)
}

export function clampText(value: string, max = 180): string {
  if (value.length <= max) return value
  return `${value.slice(0, max - 1)}…`
}
