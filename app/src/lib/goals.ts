import type {
  GoalAggregation,
  GoalComparator,
  GoalKindOption,
  GoalProgress,
  GoalProgressItem,
  GoalRecurrence,
  GoalStatus,
  GoalType,
  GoalView,
  RecordKindInfo,
} from '@/types'
import { isRecord } from '@/lib/normalize'
import { formatMoney } from '@/lib/weeklyReview'

/**
 * 目标系统的纯展示 helper：类型 / 状态文案、进度摘要与百分比。
 *
 * 约定：
 * - 进度由服务端实时计算，前端不伪造进度：open 目标永远不显示进度条与百分比；
 * - metric 的金额（元 / CNY / ¥ 等）用固定两位小数的 ¥ 展示，其它单位保留十进制字符串（去掉无意义尾零）；
 * - 里程碑按「已完成 / 总数 项」展示；
 * - achieved 仅在服务端明确给出 true 时成立（不用浮点自行比较金额）。
 */

export const GOAL_TYPE_LABELS: Record<GoalType, string> = {
  metric: '量化',
  milestones: '里程碑',
  open: '方向性',
}

export const GOAL_STATUS_LABELS: Record<GoalStatus, string> = {
  active: '进行中',
  paused: '已暂停',
  achieved: '已达成',
  abandoned: '已放弃',
}

export const GOAL_COMPARATOR_LABELS: Record<GoalComparator, string> = {
  gte: '至少',
  lte: '不超过',
}

const CURRENCY_UNITS = new Set(['CNY', 'RMB', 'YUAN', '¥', '元', '人民币'])

function isCurrencyUnit(unit: string | null): boolean {
  if (!unit) return false
  const raw = unit.trim()
  if (!raw) return false
  return CURRENCY_UNITS.has(raw) || CURRENCY_UNITS.has(raw.toUpperCase()) || raw.startsWith('¥')
}

/** 去掉无意义尾零（`3.00` → `3`、`7.20` → `7.2`），不改变数值。 */
function trimDecimal(value: string): string {
  if (!value.includes('.')) return value
  const trimmed = value.replace(/0+$/, '').replace(/\.$/, '')
  if (trimmed === '' || trimmed === '-' || trimmed === '+') return '0'
  if (trimmed === '-0' || trimmed === '+0') return '0'
  return trimmed
}

/** 按单位格式化单个数值；货币单位统一成 `¥356.00`（不参与任何金额运算）。 */
export function formatGoalValue(value: string, unit: string | null): string {
  if (isCurrencyUnit(unit)) return formatMoney(value, 'CNY').replace(/,/g, '')
  return trimDecimal(value)
}

/** 目标日期只接受 YYYY-MM-DD；其余返回 null。 */
export function formatGoalDate(date: string | null | undefined): string | null {
  if (typeof date !== 'string') return null
  return /^\d{4}-\d{2}-\d{2}$/.test(date) ? date : null
}

export interface GoalProgressDisplay {
  /** 是否展示进度区（进度条 + 摘要）；open 目标一律 false。 */
  showProgress: boolean
  /** 例：`3 / 3 次 · 已达成`、`¥356.00 / ¥2000.00`、`2 / 5 项`；无可用进度时为 null。 */
  summary: string | null
  /** 0..100 整数；open 或无可用进度时为 null。 */
  percent: number | null
  /** 仅服务端 progress.achieved === true 时为 true。 */
  achieved: boolean
  /** 量化目标的比较方式（至少 / 不超过）；里程碑与方向性为 null。 */
  comparatorLabel: string | null
}

const HIDDEN_PROGRESS: GoalProgressDisplay = {
  showProgress: false,
  summary: null,
  percent: null,
  achieved: false,
  comparatorLabel: null,
}

function clampPercent(value: number | null): number | null {
  if (value === null || !Number.isFinite(value)) return null
  return Math.min(100, Math.max(0, Math.round(value)))
}

/**
 * 把 GoalProgress 收敛成可直接展示的摘要 / 百分比。
 * 后端始终给出 percent；仅在 percent 缺失时按 current / target 做展示层兜底（不用于金额判定）。
 */
export function describeGoalProgress(
  type: GoalType,
  progress: GoalProgress,
): GoalProgressDisplay {
  // 方向性目标没有数值进度：即使后端/历史数据误带了 progress 字段，也不显示假进度。
  if (type === 'open') return HIDDEN_PROGRESS

  const current = progress.current
  const target = progress.target
  const unit = progress.unit && progress.unit.trim() ? progress.unit.trim() : null
  const achieved = progress.achieved === true
  const comparatorLabel = type === 'metric' && progress.comparator
    ? GOAL_COMPARATOR_LABELS[progress.comparator] ?? null
    : null

  let percent = clampPercent(progress.percent)
  if (percent === null && current !== null && target !== null) {
    const cur = Number(current)
    const tar = Number(target)
    if (Number.isFinite(cur) && Number.isFinite(tar)) {
      if (tar === 0) {
        // 与后端一致：target=0 时 gte 视为达成；lte 仅在 current<=0 时达成。
        percent = progress.comparator === 'lte' ? (cur <= 0 ? 100 : 0) : 100
      } else {
        percent = clampPercent((cur / tar) * 100)
      }
    }
  }

  let summary: string | null = null
  if (current !== null && target !== null) {
    let base: string
    if (isCurrencyUnit(unit)) {
      base = `${formatGoalValue(current, unit)} / ${formatGoalValue(target, unit)}`
    } else {
      base = `${formatGoalValue(current, unit)} / ${formatGoalValue(target, unit)}${unit ? ` ${unit}` : ''}`
    }
    summary = achieved ? `${base} · 已达成` : base
  }

  return {
    showProgress: summary !== null,
    summary,
    percent: summary === null ? null : percent,
    achieved,
    comparatorLabel,
  }
}

/** 目标列表稳定排序：active 优先，其余保持服务端原有顺序。 */
export function sortGoalsActiveFirst(goals: GoalView[]): GoalView[] {
  const active: GoalView[] = []
  const rest: GoalView[] = []
  for (const goal of goals) {
    if (goal.status === 'active') active.push(goal)
    else rest.push(goal)
  }
  return [...active, ...rest]
}

/** 统计进行中的目标数量（用于菜单可选小徽标）。 */
export function countActiveGoals(goals: Array<Pick<GoalView, 'status'> | Pick<GoalProgressItem, 'status'>>): number {
  return goals.filter((goal) => goal.status === 'active').length
}

/** 目标状态是否以「达成」呈现（状态本身或进度已达成都算，用于叶绿/对勾）。 */
export function isGoalAchieved(type: GoalType, progress: GoalProgress, status: GoalStatus): boolean {
  if (status === 'achieved') return true
  if (type === 'open') return false
  return progress.achieved === true
}

// ---------------------------------------------------------------------------
// 目标编辑（v1.1）：记录种类 / 单位建议 / 表单中文标签
//
// 约定：
// - 种类选项优先来自 GET /api/v1/record-kinds；请求失败或返回空目录时回退常见种类；
// - sum / average 的单位建议来自 kind 的主值单位、unitOptions 与 unitConversions；
//   前端把已知的单位代码展示成后端接受的中文别名（如 minute → 分钟），count 用 次 / 条 等；
// - 单位是否与种类兼容、sum/average 是否有主值最终由后端校验，前端只展示后端错误。
// ---------------------------------------------------------------------------

export const GOAL_KIND_LABELS: Record<string, string> = {
  exercise: '运动',
  expense: '支出',
  sleep: '睡眠',
  reflection: '感想',
  work_log: '工作日志',
}

/** 后端 `UNIT_LABELS` 接受的中文别名（用于把主值单位代码转成中文建议 / 回显）。 */
export const GOAL_UNIT_LABELS: Record<string, string> = {
  minute: '分钟',
  hour: '小时',
  second: '秒',
  day: '天',
  CNY: '元',
  km: '公里',
  meter: '米',
  kcal: '千卡',
  kg: '千克',
  g: '克',
  page: '页',
  record: '条记录',
}

export const GOAL_AGGREGATION_LABELS: Record<GoalAggregation, string> = {
  count: '记录条数',
  sum: '数值合计',
  average: '数值平均',
}

export const GOAL_RECURRENCE_LABELS: Record<GoalRecurrence, string> = {
  none: '不重复',
  weekly: '每周',
  monthly: '每月',
}

/** GET /api/v1/record-kinds 失败时的常见种类回退。 */
function fallbackGoalKinds(): GoalKindOption[] {
  return [
    {
      code: 'exercise',
      name: '运动',
      hasPrimary: true,
      primaryUnit: 'minute',
      unitOptions: ['minute', 'hour'],
      conversionUnits: ['hour', 'minute'],
    },
    {
      code: 'expense',
      name: '支出',
      hasPrimary: true,
      primaryUnit: 'CNY',
      unitOptions: ['CNY'],
      conversionUnits: [],
    },
    {
      code: 'sleep',
      name: '睡眠',
      hasPrimary: true,
      primaryUnit: 'hour',
      unitOptions: ['hour', 'minute'],
      conversionUnits: [],
    },
    {
      code: 'reflection',
      name: '感想',
      hasPrimary: false,
      primaryUnit: null,
      unitOptions: [],
      conversionUnits: [],
    },
    {
      code: 'work_log',
      name: '工作日志',
      hasPrimary: false,
      primaryUnit: null,
      unitOptions: [],
      conversionUnits: [],
    },
  ]
}

function configText(value: unknown): string {
  return typeof value === 'string' ? value.trim() : ''
}

function configTextList(value: unknown): string[] {
  if (!Array.isArray(value)) return []
  const out: string[] = []
  for (const item of value) {
    const text = configText(item)
    if (text && !out.includes(text)) out.push(text)
  }
  return out
}

/** 把 GET /record-kinds 的目录条目收敛成目标表单可用的种类选项。 */
export function goalKindOptionsFromCatalog(kinds: RecordKindInfo[]): GoalKindOption[] {
  const options: GoalKindOption[] = []
  const seen = new Set<string>()
  for (const kind of kinds) {
    const code = typeof kind.code === 'string' ? kind.code.trim() : ''
    if (!code || seen.has(code)) continue
    seen.add(code)
    const schema = isRecord(kind.schemaConfig) ? kind.schemaConfig : {}
    const stats = isRecord(kind.statsConfig) ? kind.statsConfig : {}
    const primary = isRecord(schema.primary) ? schema.primary : null
    const hasPrimary = Boolean(primary && Object.keys(primary).length > 0)
    const conversionUnits: string[] = []
    if (isRecord(stats.unitConversions)) {
      for (const [source, target] of Object.entries(stats.unitConversions)) {
        const from = source.trim()
        if (from && !conversionUnits.includes(from)) conversionUnits.push(from)
        if (isRecord(target)) {
          const to = configText(target.to)
          if (to && !conversionUnits.includes(to)) conversionUnits.push(to)
        }
      }
    }
    const name = configText(kind.name) || GOAL_KIND_LABELS[code] || code
    options.push({
      code,
      name,
      hasPrimary,
      primaryUnit: primary ? configText(primary.unit) || null : null,
      unitOptions: primary ? configTextList(primary.unitOptions) : [],
      conversionUnits,
    })
  }
  return options
}

/**
 * 合并选项：目录为空时回退常见种类；当前目标 / 表单选中的种类不在目录里时补一项，
 * 避免编辑旧目标或目录请求尚未返回时下拉框选中值丢失。
 */
export function mergeGoalKindOptions(options: GoalKindOption[], currentKind?: string | null): GoalKindOption[] {
  const base = options.length > 0 ? options.map((kind) => ({
    ...kind,
    unitOptions: [...kind.unitOptions],
    conversionUnits: [...kind.conversionUnits],
  })) : fallbackGoalKinds()
  if (currentKind && !base.some((kind) => kind.code === currentKind)) {
    base.push({
      code: currentKind,
      name: GOAL_KIND_LABELS[currentKind] ?? currentKind,
      hasPrimary: false,
      primaryUnit: null,
      unitOptions: [],
      conversionUnits: [],
    })
  }
  return base
}

/** 把单位代码转成中文建议 / 回显；未知单位保持原样（后端会按原字符串校验）。 */
export function goalUnitLabel(unit: string | null | undefined): string {
  if (!unit) return ''
  const raw = unit.trim()
  return GOAL_UNIT_LABELS[raw] ?? raw
}

const COUNT_UNIT_SUGGESTIONS: Record<string, string[]> = {
  exercise: ['次'],
  expense: ['笔', '次'],
  sleep: ['晚', '次'],
  reflection: ['篇', '条'],
  work_log: ['条', '次'],
}

/**
 * 单位建议：
 * - count：与目标粒度匹配的计数单位（运动 次 / 支出 笔 / 睡眠 晚 / 感想 篇 / 工作日志 条）；
 * - sum / average：该种类主值单位、unitOptions 与换算涉及的单位（代码转中文别名）。
 */
export function goalUnitSuggestions(kind: GoalKindOption | undefined, aggregation: GoalAggregation): string[] {
  if (!kind) return []
  if (aggregation === 'count') {
    const units = COUNT_UNIT_SUGGESTIONS[kind.code] ?? ['次', '条', '项', '个']
    return Array.from(new Set(units))
  }
  if (!kind.hasPrimary) return []
  const codes = [kind.primaryUnit, ...kind.unitOptions, ...kind.conversionUnits]
    .filter((unit): unit is string => Boolean(unit))
  return Array.from(new Set(codes.map(goalUnitLabel).filter(Boolean)))
}

/** 新建 / 切换种类或聚合方式时的默认单位（无建议时返回空字符串，由表单保留原值）。 */
export function goalDefaultUnit(kind: GoalKindOption | undefined, aggregation: GoalAggregation): string {
  return goalUnitSuggestions(kind, aggregation)[0] ?? ''
}

/** 浏览器本地日历日的 YYYY-MM-DD（新建目标默认开始日期）。 */
export function localTodayDate(now: Date = new Date()): string {
  const year = now.getFullYear()
  const month = String(now.getMonth() + 1).padStart(2, '0')
  const day = String(now.getDate()).padStart(2, '0')
  return `${year}-${month}-${day}`
}

const GOAL_FIELD_LABELS: Record<string, string> = {
  title: '标题',
  description: '描述',
  startOn: '开始日期',
  targetOn: '目标日期',
  status: '状态',
  recurrence: '周期',
  'metric.kind': '记录种类',
  'metric.aggregation': '统计方式',
  'metric.comparator': '比较方式',
  'metric.target': '目标值',
  'metric.unit': '单位',
  metric: '量化配置',
  milestones: '里程碑',
  type: '类型',
  expectedVersion: '版本',
}

/** 后端 VALIDATION_ERROR.fields 的键 → 表单中文标签（用于错误摘要）。 */
export function goalFieldLabel(key: string): string {
  if (GOAL_FIELD_LABELS[key]) return GOAL_FIELD_LABELS[key]
  if (key.startsWith('metric.')) return '量化配置'
  if (key.startsWith('milestones')) return '里程碑'
  return key
}
