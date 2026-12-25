import type {
  GoalComparator,
  GoalProgress,
  GoalProgressItem,
  GoalStatus,
  GoalType,
  GoalView,
} from '@/types'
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
