import type {
  WeeklyReview,
  WeeklyReviewCommentary,
  WeeklyReviewDaily,
  WeeklyReviewExpense,
  WeeklyReviewExpensePrevious,
  WeeklyReviewExercise,
  WeeklyReviewExercisePrevious,
  WeeklyReviewOtherKind,
  WeeklyReviewSleep,
  WeeklyReviewSleepPrevious,
  WeeklyReviewWorkLog,
} from '@/types'
import { isRecord, malformed, normalizeGoalProgressItems } from '@/lib/normalize'

/**
 * 周末回顾的防御性归一化 + 纯展示格式化。
 *
 * 约定：
 * - 金额 / 分钟 / 小时一律保留十进制字符串；本文件里的加减、比较、取整都用 BigInt / 字符串完成，
 *   只在展示层四舍五入，绝不把金额转成 float 再做运算。
 * - 日期是「用户本地日历日」YYYY-MM-DD，不经过浏览器时区换算（统一用 UTC 构造，避免跨时区偏移一天）。
 * - 归一化只负责把字段收敛到安全形状；接口结构非法时由 api.ts 抛出 malformed / ApiError。
 */

const DATE_RE = /^(\d{4})-(\d{2})-(\d{2})$/
const DECIMAL_RE = /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$/

export const WEEKDAY_LABELS = ['一', '二', '三', '四', '五', '六', '日'] as const
export const WEEKDAY_LONG_LABELS = ['周一', '周二', '周三', '周四', '周五', '周六', '周日'] as const

function text(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function pad2(value: number): string {
  return String(value).padStart(2, '0')
}

function parseDateParts(raw: string): [number, number, number] | null {
  const match = DATE_RE.exec(raw)
  if (!match) return null
  const year = Number(match[1])
  const month = Number(match[2])
  const day = Number(match[3])
  const date = new Date(Date.UTC(year, month - 1, day))
  if (
    date.getUTCFullYear() !== year
    || date.getUTCMonth() !== month - 1
    || date.getUTCDate() !== day
  ) {
    return null
  }
  return [year, month, day]
}

function dateOnly(value: unknown): string | null {
  const raw = text(value)
  return parseDateParts(raw) ? raw : null
}

function utcDate(date: string): Date {
  const parts = parseDateParts(date)
  if (!parts) return new Date(Number.NaN)
  return new Date(Date.UTC(parts[0], parts[1] - 1, parts[2]))
}

/** YYYY-MM-DD 加/减天数（按日历日，不受本地时区影响）。 */
export function addDays(date: string, days: number): string {
  const value = utcDate(date)
  if (Number.isNaN(value.getTime())) return date
  value.setUTCDate(value.getUTCDate() + days)
  return `${value.getUTCFullYear()}-${pad2(value.getUTCMonth() + 1)}-${pad2(value.getUTCDate())}`
}

/** 该日期是周几：周一 = 0 … 周日 = 6。非法日期返回 -1。 */
export function weekdayIndex(date: string): number {
  const value = utcDate(date)
  if (Number.isNaN(value.getTime())) return -1
  return (value.getUTCDay() + 6) % 7
}

/** ISO 周序号（周一起始），用于周记「第 N 周 / W51」的点缀。 */
export function isoWeekInfo(weekStart: string): { year: number; week: number } | null {
  const value = utcDate(weekStart)
  if (Number.isNaN(value.getTime())) return null
  const day = value.getUTCDay() || 7
  value.setUTCDate(value.getUTCDate() + 4 - day)
  const year = value.getUTCFullYear()
  const yearStart = new Date(Date.UTC(year, 0, 1))
  const week = Math.ceil((((value.getTime() - yearStart.getTime()) / 86_400_000) + 1) / 7)
  return { year, week }
}

// ---------------------------------------------------------------------------
// 十进制字符串（BigInt 定点）
// ---------------------------------------------------------------------------

function decimalOrNull(value: unknown): string | null {
  if (typeof value === 'string') {
    const raw = value.trim()
    return DECIMAL_RE.test(raw) ? raw : null
  }
  if (typeof value === 'number' && Number.isFinite(value)) return String(value)
  return null
}

function decimalOr(value: unknown, fallback: string): string {
  return decimalOrNull(value) ?? fallback
}

function countOr(value: unknown, fallback: number): number {
  if (typeof value === 'number' && Number.isFinite(value)) return Math.max(0, Math.trunc(value))
  if (typeof value === 'string' && /^\d+$/.test(value.trim())) return Math.max(0, Number(value.trim()))
  return fallback
}

/** 十进制字符串 → 放大 10^scale 的 BigInt（第 scale+1 位四舍五入，half-up）。 */
function scaled(value: string, scale: number): bigint {
  const match = /^([+-]?)(\d*)(?:\.(\d*))?$/.exec(value.trim())
  if (!match) return 0n
  const negative = match[1] === '-'
  const integerPart = match[2] || '0'
  const fractionPart = match[3] ?? ''
  const padded = `${fractionPart}${'0'.repeat(scale + 1)}`.slice(0, scale + 1)
  let result = BigInt(`${integerPart}${padded.slice(0, scale)}`)
  if (Number(padded[scale] ?? '0') >= 5) result += 1n
  return negative ? -result : result
}

function absBig(value: bigint): bigint {
  return value < 0n ? -value : value
}

function groupThousands(digits: string): string {
  return digits.replace(/\B(?=(\d{3})+(?!\d))/g, ',')
}

function formatScaled(value: bigint, scale: number): string {
  const negative = value < 0n
  const abs = negative ? -value : value
  const divisor = 10n ** BigInt(scale)
  const integer = (abs / divisor).toString()
  const fraction = (abs % divisor).toString().padStart(scale, '0').replace(/0+$/, '')
  const body = fraction ? `${integer}.${fraction}` : integer
  return negative && body !== '0' ? `-${body}` : body
}

function currencySymbol(currency: string): string {
  const code = (currency || '').trim().toUpperCase()
  if (code === 'CNY' || code === 'RMB' || code === 'YUAN' || code === '¥') return '¥'
  if (code === 'USD') return '$'
  if (code === 'EUR') return '€'
  if (code === 'JPY') return '¥'
  if (code === 'GBP') return '£'
  if (code === 'HKD') return 'HK$'
  return code ? `${code} ` : '¥'
}

function formatMoneyScaled(cents: bigint, currency: string): string {
  const negative = cents < 0n
  const abs = negative ? -cents : cents
  const integer = (abs / 100n).toString()
  const fraction = (abs % 100n).toString().padStart(2, '0')
  return `${negative ? '-' : ''}${currencySymbol(currency)}${groupThousands(integer)}.${fraction}`
}

/** 金额：`¥356.00` / `¥1,234.50`；未知币种退化为 `CODE 356.00`。 */
export function formatMoney(value: string, currency = 'CNY'): string {
  return formatMoneyScaled(scaled(decimalOr(value, '0'), 2), currency || 'CNY')
}

/**
 * 390px 紧凑金额：去掉无意义的 `.00`，四位数以内保留千分位（`¥356`、`¥1,234.50`），
 * 五位数起折算为「万」（`¥1.23万`）。只用于七日足迹等小字号辅助信息；主统计仍用完整格式。
 */
export function formatMoneyCompact(value: string, currency = 'CNY'): string {
  const cents = scaled(decimalOr(value, '0'), 2)
  const abs = absBig(cents)
  const sign = cents < 0n ? '-' : ''
  const symbol = currencySymbol(currency || 'CNY')
  if (abs >= 1_000_000n) {
    // 以「万」为单位、保留最多 2 位小数（四舍五入，整数运算）。
    const hundredths = (abs * 100n + 500_000n) / 1_000_000n
    const integer = hundredths / 100n
    const fraction = hundredths % 100n
    const fractionText = fraction === 0n ? '' : `.${fraction.toString().padStart(2, '0').replace(/0+$/, '')}`
    return `${sign}${symbol}${groupThousands(integer.toString())}${fractionText}万`
  }
  const integer = (abs / 100n).toString()
  const fraction = (abs % 100n).toString().padStart(2, '0').replace(/0+$/, '')
  return `${sign}${symbol}${groupThousands(integer)}${fraction ? `.${fraction}` : ''}`
}

/** 分钟：去掉无意义尾零（`128`、`90.5`）。 */
export function formatMinutes(value: string): string {
  return formatScaled(scaled(decimalOr(value, '0'), 3), 3)
}

/** 小时：去掉无意义尾零（`7.2`）。 */
export function formatHours(value: string): string {
  return formatScaled(scaled(decimalOr(value, '0'), 3), 3)
}

// ---------------------------------------------------------------------------
// 日期 / 周记文案
// ---------------------------------------------------------------------------

/** `12.14 – 12.20`；跨年时补全年份，避免 `12.29 – 01.04` 产生歧义。 */
export function formatWeekRange(weekStart: string, weekEnd: string): string {
  const start = dateOnly(weekStart)
  const end = dateOnly(weekEnd)
  if (!start || !end) return [weekStart, weekEnd].filter(Boolean).join(' – ')
  const [startYear, startMonth, startDay] = start.split('-')
  const [endYear, endMonth, endDay] = end.split('-')
  if (startYear === endYear) return `${startMonth}.${startDay} – ${endMonth}.${endDay}`
  return `${startYear}.${startMonth}.${startDay} – ${endYear}.${endMonth}.${endDay}`
}

export function formatWeekYear(weekStart: string): string {
  const start = dateOnly(weekStart)
  return start ? start.slice(0, 4) : ''
}

/** `YYYY-MM-DD` → `12.14`（不经过本地时区换算）。 */
export function formatMonthDay(date: string): string {
  const valid = dateOnly(date)
  if (!valid) return date
  const [, month, day] = valid.split('-')
  return `${month}.${day}`
}

/** `W51` 之类的周序号小标。 */
export function formatWeekNumber(weekStart: string): string {
  const info = isoWeekInfo(weekStart)
  return info ? `W${String(info.week).padStart(2, '0')}` : ''
}

export function weekdayLabel(index: number, long = false): string {
  const labels = long ? WEEKDAY_LONG_LABELS : WEEKDAY_LABELS
  return labels[index] ?? ''
}

// ---------------------------------------------------------------------------
// 中性环比：只陈述「比前一周多 / 少 / 持平」，不评判好坏，不制造焦虑。
// ---------------------------------------------------------------------------

export type WeeklyReviewTrendDirection = 'up' | 'down' | 'same'

export interface WeeklyReviewTrend {
  direction: WeeklyReviewTrendDirection
  /** 例：`比前一周少 ¥42.00`、`比前一周多 28 分钟`、`与上一周持平`。 */
  text: string
}

const SAME_TREND_TEXT = '与上一周持平'

export function expenseTrend(expense: WeeklyReviewExpense): WeeklyReviewTrend | null {
  const previous = expense.previous
  if (!previous) return null
  const current = scaled(decimalOr(expense.total, '0'), 2)
  const before = scaled(decimalOr(previous.total, '0'), 2)
  if (current === before) return { direction: 'same', text: SAME_TREND_TEXT }
  const more = current > before
  return {
    direction: more ? 'up' : 'down',
    text: `比前一周${more ? '多' : '少'} ${formatMoneyScaled(absBig(current - before), expense.currency || 'CNY')}`,
  }
}

export function exerciseTrend(exercise: WeeklyReviewExercise): WeeklyReviewTrend | null {
  const previous = exercise.previous
  if (!previous) return null
  const current = scaled(decimalOr(exercise.minutes, '0'), 3)
  const before = scaled(decimalOr(previous.minutes, '0'), 3)
  if (current !== before) {
    const more = current > before
    return {
      direction: more ? 'up' : 'down',
      text: `比前一周${more ? '多' : '少'} ${formatScaled(absBig(current - before), 3)} 分钟`,
    }
  }
  if (exercise.count !== previous.count) {
    const more = exercise.count > previous.count
    return {
      direction: more ? 'up' : 'down',
      text: `比前一周${more ? '多' : '少'} ${Math.abs(exercise.count - previous.count)} 次`,
    }
  }
  return { direction: 'same', text: SAME_TREND_TEXT }
}

export function sleepTrend(sleep: WeeklyReviewSleep): WeeklyReviewTrend | null {
  const previous = sleep.previous
  if (!previous) return null
  const current = scaled(decimalOr(sleep.averageHours, '0'), 3)
  const before = scaled(decimalOr(previous.averageHours, '0'), 3)
  if (current !== before) {
    const more = current > before
    return {
      direction: more ? 'up' : 'down',
      text: `比前一周${more ? '多' : '少'} ${formatScaled(absBig(current - before), 3)} 小时`,
    }
  }
  if (sleep.nights !== previous.nights) {
    const more = sleep.nights > previous.nights
    return {
      direction: more ? 'up' : 'down',
      text: `比前一周${more ? '多' : '少'} ${Math.abs(sleep.nights - previous.nights)} 晚`,
    }
  }
  return { direction: 'same', text: SAME_TREND_TEXT }
}

// ---------------------------------------------------------------------------
// 归一化
// ---------------------------------------------------------------------------

function normalizeExpensePrevious(raw: unknown): WeeklyReviewExpensePrevious | null {
  if (!isRecord(raw)) return null
  if (raw.total === undefined && raw.count === undefined) return null
  return { total: decimalOr(raw.total, '0'), count: countOr(raw.count, 0) }
}

function normalizeExercisePrevious(raw: unknown): WeeklyReviewExercisePrevious | null {
  if (!isRecord(raw)) return null
  if (raw.minutes === undefined && raw.count === undefined) return null
  return { minutes: decimalOr(raw.minutes, '0'), count: countOr(raw.count, 0) }
}

function normalizeSleepPrevious(raw: unknown): WeeklyReviewSleepPrevious | null {
  if (!isRecord(raw)) return null
  const averageHours = decimalOrNull(raw.averageHours)
  const nights = countOr(raw.nights, 0)
  if (averageHours === null || nights <= 0) return null
  return { nights, averageHours }
}

function normalizeOtherKinds(raw: unknown): WeeklyReviewOtherKind[] {
  if (!Array.isArray(raw)) return []
  const result: WeeklyReviewOtherKind[] = []
  const seen = new Set<string>()
  for (const item of raw) {
    if (!isRecord(item)) continue
    const kind = text(item.kind)
    const count = countOr(item.count, 0)
    if (!kind || count <= 0 || seen.has(kind)) continue
    seen.add(kind)
    result.push({ kind, name: text(item.name) || kind, count })
    if (result.length >= 24) break
  }
  return result
}

function buildFallbackSummary(review: {
  expense: WeeklyReviewExpense
  exercise: WeeklyReviewExercise
  sleep: WeeklyReviewSleep | null
  workLog: WeeklyReviewWorkLog | null
  otherKinds: WeeklyReviewOtherKind[]
  daily: WeeklyReviewDaily[]
}): string {
  const clauses: string[] = []
  if (scaled(decimalOr(review.expense.total, '0'), 2) > 0n) {
    clauses.push(`花了 ${formatMoney(review.expense.total, review.expense.currency || 'CNY')}`)
  }
  if (review.exercise.count > 0) {
    const minutes = formatMinutes(review.exercise.minutes)
    clauses.push(`锻炼了 ${review.exercise.count} 次${minutes !== '0' ? `、共 ${minutes} 分钟` : ''}`)
  }
  if (review.sleep) {
    clauses.push(`睡了 ${review.sleep.nights} 晚、平均 ${formatHours(review.sleep.averageHours)} 小时`)
  }
  if (review.workLog) {
    clauses.push(`写了 ${review.workLog.entries} 条工作日志、记下 ${review.workLog.tasks} 项任务`)
  }
  if (review.otherKinds.length > 0) {
    clauses.push(`还记录了${review.otherKinds.map((item) => `${item.name} ${item.count} 条`).join('、')}`)
  }
  // 与后端一致使用周次中性的「这一周你…」；Banner 标题固定为「上周回顾」，但摘要不假设周次。
  if (clauses.length === 0) {
    const totalRecords = review.daily.reduce((total, day) => total + day.records, 0)
    return `这一周你记下了 ${totalRecords} 条记录。`
  }
  return `这一周你${clauses.join('，')}。`
}

/**
 * 点评归一化：只有非空文本才视为有效点评；缺失、非对象、空串 / 纯空白一律收敛为 null。
 * - 只保留 text / source / model / createdAt 四个字段，其余服务端字段（如内部 fingerprint）不进入前端类型；
 * - source 缺失 / 非字符串时记为 'unknown'（仅作调试属性，不参与展示分支）；
 * - model 去空白后为空省略为 null；createdAt 只接受可解析的日期字符串，否则 null。
 */
export function normalizeWeeklyReviewCommentary(raw: unknown): WeeklyReviewCommentary | null {
  if (!isRecord(raw)) return null
  const commentaryText = text(raw.text)
  if (!commentaryText) return null
  const source = text(raw.source)
  const model = text(raw.model)
  const createdAtRaw = text(raw.createdAt)
  const createdAt = createdAtRaw && !Number.isNaN(Date.parse(createdAtRaw)) ? createdAtRaw : null
  return {
    text: commentaryText,
    source: source || 'unknown',
    model: model || null,
    createdAt,
  }
}

export function normalizeWeeklyReview(raw: unknown): WeeklyReview | null {
  if (!isRecord(raw)) return null
  const weekStart = dateOnly(raw.weekStart)
  if (!weekStart) return null
  const weekEnd = dateOnly(raw.weekEnd) ?? addDays(weekStart, 6)

  const rawExpense = isRecord(raw.expense) ? raw.expense : {}
  const expense: WeeklyReviewExpense = {
    total: decimalOr(rawExpense.total, '0'),
    currency: text(rawExpense.currency) || 'CNY',
    count: countOr(rawExpense.count, 0),
    previous: normalizeExpensePrevious(rawExpense.previous),
  }

  const rawExercise = isRecord(raw.exercise) ? raw.exercise : {}
  const exercise: WeeklyReviewExercise = {
    count: countOr(rawExercise.count, 0),
    minutes: decimalOr(rawExercise.minutes, '0'),
    previous: normalizeExercisePrevious(rawExercise.previous),
  }

  let sleep: WeeklyReviewSleep | null = null
  if (isRecord(raw.sleep)) {
    const nights = countOr(raw.sleep.nights, 0)
    const averageHours = decimalOrNull(raw.sleep.averageHours)
    if (nights > 0 && averageHours !== null) {
      sleep = {
        nights,
        averageHours,
        previous: normalizeSleepPrevious(raw.sleep.previous),
      }
    }
  }

  let workLog: WeeklyReviewWorkLog | null = null
  if (isRecord(raw.workLog)) {
    const entries = countOr(raw.workLog.entries, 0)
    if (entries > 0) {
      workLog = { entries, tasks: countOr(raw.workLog.tasks, 0) }
    }
  }

  const otherKinds = normalizeOtherKinds(raw.otherKinds)

  // daily 固定周一 → 周日 7 条；缺项补零，多余项忽略，不信任服务端顺序。
  const dailyByDate = new Map<string, WeeklyReviewDaily>()
  if (Array.isArray(raw.daily)) {
    for (const item of raw.daily) {
      if (!isRecord(item)) continue
      const date = dateOnly(item.date)
      if (!date) continue
      dailyByDate.set(date, {
        date,
        records: countOr(item.records, 0),
        expenseTotal: decimalOr(item.expenseTotal, '0.00'),
      })
    }
  }
  const daily: WeeklyReviewDaily[] = Array.from({ length: 7 }, (_, index) => {
    const date = addDays(weekStart, index)
    const hit = dailyByDate.get(date)
    return hit ?? { date, records: 0, expenseTotal: '0.00' }
  })

  const rawSeenAt = text(raw.seenAt)
  const seenAt = rawSeenAt && !Number.isNaN(Date.parse(rawSeenAt)) ? rawSeenAt : null
  const summary = text(raw.summary) || buildFallbackSummary({ expense, exercise, sleep, workLog, otherKinds, daily })
  // 目标进度区块：后端仅返回 active 目标；旧响应没有 goals 字段时按空数组处理（不渲染该区块）。
  const goals = normalizeGoalProgressItems(raw.goals)
  // 点评只读缓存：旧响应没有该字段 / 空对象 / 空文本都按 null 处理，不发起任何请求。
  const commentary = normalizeWeeklyReviewCommentary(raw.commentary)

  return {
    weekStart,
    weekEnd,
    timezone: text(raw.timezone) || 'Asia/Shanghai',
    summary,
    expense,
    exercise,
    sleep,
    workLog,
    otherKinds,
    daily,
    goals,
    commentary,
    seenAt,
  }
}

/** 列表响应：必须是数组；非法条目忽略、同周去重、保留服务端的新→旧顺序。 */
export function normalizeWeeklyReviewList(raw: unknown): WeeklyReview[] {
  if (!Array.isArray(raw)) throw malformed('往期回顾暂时无法读取，请稍后重试。')
  const seen = new Set<string>()
  const reviews: WeeklyReview[] = []
  for (const item of raw) {
    const review = normalizeWeeklyReview(item)
    if (!review || seen.has(review.weekStart)) continue
    seen.add(review.weekStart)
    reviews.push(review)
  }
  return reviews
}
