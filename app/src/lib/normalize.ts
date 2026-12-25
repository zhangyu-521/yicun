import type {
  AssistantMessage,
  ChatMessage,
  ChatPageData,
  ChatMode,
  GoalAggregation,
  GoalComparator,
  GoalMetricConfig,
  GoalMilestone,
  GoalProgress,
  GoalProgressItem,
  GoalRecurrence,
  GoalStatus,
  GoalType,
  GoalView,
  NotificationFeed,
  NotificationView,
  ProgressStatus,
  ProgressStep,
  RawAssistantBlock,
  RecordAction,
  RecordCardProps,
  RecordDetail,
  RecordFull,
  RecordKindInfo,
  RecordMetricFull,
  UserMessage,
} from '@/types'

/** 响应数据的防御式归一化：后端字段缺失或类型漂移时不白屏。 */

export function isRecord(value: unknown): value is Record<string, unknown> {
  return typeof value === 'object' && value !== null && !Array.isArray(value)
}

function text(value: unknown): string {
  return typeof value === 'string' ? value : ''
}

function optionalText(value: unknown): string | null {
  return typeof value === 'string' && value ? value : null
}

function decimalText(value: unknown): string | undefined {
  if (typeof value === 'string') return value
  if (typeof value === 'number' && Number.isFinite(value)) return String(value)
  return undefined
}

function finiteNumber(value: unknown): number | null {
  if (typeof value === 'number' && Number.isFinite(value)) return value
  if (typeof value === 'string' && value.trim() !== '' && Number.isFinite(Number(value))) return Number(value)
  return null
}

function stringList(value: unknown): string[] {
  if (!Array.isArray(value)) return []
  return value.filter((item): item is string => typeof item === 'string')
}

export const RECORD_TASKS_MAX_ITEMS = 20
export const RECORD_TASK_MAX_LENGTH = 200
export const RECORD_CONTENT_MAX_LENGTH = 2000

/**
 * work_log 等记录的只读事项：只接受 data.tasks 里的字符串项。
 * 忽略非法/空白项，最多 20 条，每条截断到 200 字符；其他 data 字段不会进入卡片。
 */
export function normalizeRecordTasks(raw: unknown): string[] {
  if (!Array.isArray(raw)) return []
  const tasks: string[] = []
  for (const item of raw) {
    if (typeof item !== 'string') continue
    const trimmed = item.trim()
    if (!trimmed) continue
    const chars = Array.from(trimmed)
    tasks.push(
      chars.length > RECORD_TASK_MAX_LENGTH
        ? `${chars.slice(0, RECORD_TASK_MAX_LENGTH - 1).join('')}…`
        : trimmed,
    )
    if (tasks.length >= RECORD_TASKS_MAX_ITEMS) break
  }
  return tasks
}

/**
 * record_card 的可选正文（仅由后端从 reflection 记录的 data.content 派生）：
 * 只接受字符串，纯文本展示；非字符串忽略为空，超长时保留前 2000 字符并加省略号。
 */
export function normalizeRecordContent(raw: unknown): string {
  if (typeof raw !== 'string') return ''
  const chars = Array.from(raw)
  if (chars.length <= RECORD_CONTENT_MAX_LENGTH) return raw
  return `${chars.slice(0, RECORD_CONTENT_MAX_LENGTH - 1).join('')}…`
}

/** 只认后端约定的两种模式；其它值视为未提供。 */
export function normalizeChatMode(raw: unknown): ChatMode | undefined {
  return raw === 'chat' || raw === 'reflection' ? raw : undefined
}

export function malformed(message = '服务器返回的内容格式异常，请稍后重试。'): Error & { code?: string } {
  const error = new Error(message) as Error & { code?: string }
  error.name = 'MalformedResponseError'
  error.code = 'BAD_RESPONSE'
  return error
}

function normalizeRawBlock(raw: unknown, index: number): RawAssistantBlock | null {
  if (!isRecord(raw)) return null
  const type = text(raw.type).trim()
  if (!type) return null
  const id = text(raw.id) || `blk-${index}-${type}`
  const schemaVersion = finiteNumber(raw.schemaVersion)
  return {
    id,
    type,
    ...(schemaVersion !== null ? { schemaVersion } : {}),
    props: raw.props,
  }
}

export function normalizeUserMessage(raw: unknown, now = new Date().toISOString()): UserMessage | null {
  if (!isRecord(raw) || raw.role !== 'user') return null
  const id = text(raw.id)
  if (!id) return null
  const mode = normalizeChatMode(raw.mode)
  return {
    id,
    role: 'user',
    content: text(raw.content) || text(raw.text),
    createdAt: text(raw.createdAt) || now,
    clientMessageId: optionalText(raw.clientMessageId),
    ...(mode ? { mode } : {}),
  }
}

export function normalizeAssistantMessage(raw: unknown, now = new Date().toISOString()): AssistantMessage | null {
  if (!isRecord(raw) || raw.role !== 'assistant') return null
  const id = text(raw.id)
  if (!id) return null
  const blocks = Array.isArray(raw.blocks)
    ? raw.blocks.map((item, index) => normalizeRawBlock(item, index)).filter((item): item is RawAssistantBlock => item !== null)
    : []
  return {
    id,
    role: 'assistant',
    text: text(raw.text) || text(raw.content),
    status: text(raw.status) || 'completed',
    blocks,
    replyToMessageId: optionalText(raw.replyToMessageId),
    createdAt: text(raw.createdAt) || now,
    trace: normalizeProgressTrace(raw.trace),
  }
}

export function normalizeProgressStep(raw: unknown): ProgressStep | null {
  if (!isRecord(raw)) return null
  const key = text(raw.key).trim()
  const label = text(raw.label).trim()
  const status = text(raw.status)
  if (!key || !label || label.length > 80) return null
  if (status !== 'active' && status !== 'done' && status !== 'failed') return null
  return { key, label, status: status as ProgressStatus }
}

export function normalizeProgressTrace(raw: unknown): ProgressStep[] {
  if (!Array.isArray(raw)) return []
  const steps: ProgressStep[] = []
  for (const item of raw) {
    const step = normalizeProgressStep(item)
    if (!step) continue
    const existing = steps.findIndex((old) => old.key === step.key)
    if (existing >= 0) steps[existing] = step
    else steps.push(step)
    if (steps.length >= 8) break
  }
  return steps
}

export function normalizeChatMessage(raw: unknown): ChatMessage | null {
  if (!isRecord(raw)) return null
  if (raw.role === 'user') return normalizeUserMessage(raw)
  if (raw.role === 'assistant') return normalizeAssistantMessage(raw)
  return null
}

export function normalizeChatPage(rawData: unknown): ChatPageData {
  if (!isRecord(rawData) || !Array.isArray(rawData.messages)) throw malformed()
  const messages = rawData.messages.map(normalizeChatMessage).filter((item): item is ChatMessage => item !== null)
  const first = messages[0]
  const nextCursor = optionalText(rawData.nextCursor) ?? (typeof rawData.nextCursor === 'undefined' ? (first?.id ?? null) : null)
  return {
    messages,
    hasMore: rawData.hasMore === true,
    nextCursor: rawData.hasMore ? nextCursor : null,
  }
}

export function normalizeNotification(raw: unknown): NotificationView | null {
  if (!isRecord(raw)) return null
  const id = text(raw.id)
  if (!id) return null
  return {
    id,
    title: text(raw.title) || '站内通知',
    body: text(raw.body),
    payload: isRecord(raw.payload) ? raw.payload : {},
    deliverAt: text(raw.deliverAt),
    timezone: text(raw.timezone) || 'Asia/Shanghai',
    status: text(raw.status) || 'sent',
    createdAt: text(raw.createdAt),
    sentAt: optionalText(raw.sentAt),
    readAt: optionalText(raw.readAt),
    version: finiteNumber(raw.version) ?? undefined,
  }
}

export function normalizeNotificationFeed(rawData: unknown): NotificationFeed {
  if (!isRecord(rawData) || !Array.isArray(rawData.notifications)) throw malformed('通知列表暂时无法读取，请稍后重试。')
  const notifications = rawData.notifications
    .map(normalizeNotification)
    .filter((item): item is NotificationView => item !== null)
  const serverCount = finiteNumber(rawData.unreadCount)
  const unreadCount = serverCount !== null
    ? Math.max(0, Math.floor(serverCount))
    : notifications.filter((item) => item.status === 'sent').length
  return { notifications, unreadCount }
}

export function normalizeRecordFull(raw: unknown): RecordFull | null {
  if (!isRecord(raw)) return null
  const id = text(raw.id)
  if (!id) return null
  const status = raw.status === 'voided' ? 'voided' : 'active'
  const metrics: RecordMetricFull[] = []
  if (Array.isArray(raw.metrics)) {
    for (const item of raw.metrics) {
      if (!isRecord(item)) continue
      const key = text(item.key)
      const value = decimalText(item.value)
      if (!key || value === undefined) continue
      const label = optionalText(item.label)
      metrics.push({ key, ...(label ? { label } : {}), value, unit: text(item.unit) })
    }
  }
  return {
    id,
    kind: text(raw.kind),
    title: text(raw.title),
    tags: stringList(raw.tags),
    occurredOn: text(raw.occurredOn),
    localTime: optionalText(raw.localTime),
    category: optionalText(raw.category),
    primaryValue: decimalText(raw.primaryValue) ?? null,
    primaryUnit: optionalText(raw.primaryUnit),
    data: isRecord(raw.data) ? raw.data : {},
    metrics,
    version: finiteNumber(raw.version) ?? 1,
    status,
    createdAt: optionalText(raw.createdAt) ?? undefined,
    updatedAt: optionalText(raw.updatedAt) ?? undefined,
  }
}

export function normalizeKind(raw: unknown): RecordKindInfo | null {
  if (!isRecord(raw)) return null
  const code = text(raw.code)
  if (!code) return null
  return {
    code,
    name: text(raw.name) || code,
    schemaConfig: isRecord(raw.schemaConfig) ? raw.schemaConfig : null,
    statsConfig: isRecord(raw.statsConfig) ? raw.statsConfig : null,
    isBuiltin: typeof raw.isBuiltin === 'boolean' ? raw.isBuiltin : undefined,
  }
}

export function normalizeRecordDetail(rawData: unknown): RecordDetail {
  if (!isRecord(rawData)) throw malformed('记录详情暂时无法读取，请稍后重试。')
  const record = normalizeRecordFull(rawData.record)
  if (!record) throw malformed('记录详情暂时无法读取，请稍后重试。')
  return { record, kind: normalizeKind(rawData.kind) }
}

// ---------------------------------------------------------------------------
// 目标（通用目标系统 v1）
// 后端字段缺失 / 类型漂移（字符串、数字、null 混用）时收敛到可安全渲染的形状：
// - current / target 统一为十进制字符串或 null；
// - percent 收敛为 0..100 整数或 null；
// - open 目标即使误带 progress 也不在 UI 层渲染成假进度（由 lib/goals.ts 判断）。
// ---------------------------------------------------------------------------

const GOAL_TYPES: readonly GoalType[] = ['metric', 'milestones', 'open']
const GOAL_STATUSES: readonly GoalStatus[] = ['active', 'paused', 'achieved', 'abandoned']
const GOAL_COMPARATORS: readonly GoalComparator[] = ['gte', 'lte']
const GOAL_AGGREGATIONS: readonly GoalAggregation[] = ['count', 'sum', 'average']
const GOAL_RECURRENCES: readonly GoalRecurrence[] = ['none', 'weekly', 'monthly']
const GOAL_DATE_RE = /^\d{4}-\d{2}-\d{2}$/
const GOAL_DECIMAL_RE = /^[+-]?(?:\d+(?:\.\d*)?|\.\d+)$/
const GOAL_MILESTONES_MAX_ITEMS = 50
const GOAL_TITLE_MAX_LENGTH = 200
const GOAL_DESCRIPTION_MAX_LENGTH = 2000

/** 去掉首尾空白并按字符（非 UTF-16 码元）截断；非字符串视为空。 */
function goalClippedText(value: unknown, max: number): string {
  if (typeof value !== 'string') return ''
  const chars = Array.from(value.trim())
  return chars.length > max ? chars.slice(0, max).join('') : chars.join('')
}

function goalDecimalOrNull(value: unknown): string | null {
  if (typeof value === 'string') {
    const raw = value.trim()
    return GOAL_DECIMAL_RE.test(raw) ? raw : null
  }
  if (typeof value === 'number' && Number.isFinite(value)) return String(value)
  return null
}

function goalDateOrNull(value: unknown): string | null {
  if (typeof value !== 'string') return null
  const raw = value.trim()
  return GOAL_DATE_RE.test(raw) ? raw : null
}

function goalTypeOf(value: unknown): GoalType | null {
  return typeof value === 'string' && (GOAL_TYPES as readonly string[]).includes(value) ? (value as GoalType) : null
}

function goalStatusOf(value: unknown): GoalStatus | null {
  return typeof value === 'string' && (GOAL_STATUSES as readonly string[]).includes(value) ? (value as GoalStatus) : null
}

/** 进度：缺省 / 非法值一律收敛为 null，不抛错、不让面板白屏。 */
export function normalizeGoalProgress(raw: unknown): GoalProgress {
  const source = isRecord(raw) ? raw : {}
  const comparator = typeof source.comparator === 'string' && (GOAL_COMPARATORS as readonly string[]).includes(source.comparator)
    ? (source.comparator as GoalComparator)
    : null
  const percentRaw = finiteNumber(source.percent)
  const unit = typeof source.unit === 'string' && source.unit.trim() ? source.unit.trim() : null
  return {
    current: goalDecimalOrNull(source.current),
    target: goalDecimalOrNull(source.target),
    unit,
    comparator,
    achieved: typeof source.achieved === 'boolean' ? source.achieved : null,
    percent: percentRaw === null ? null : Math.min(100, Math.max(0, Math.round(percentRaw))),
    periodStart: goalDateOrNull(source.periodStart),
    periodEnd: goalDateOrNull(source.periodEnd),
  }
}

function normalizeGoalMetric(raw: unknown): GoalMetricConfig | null {
  if (!isRecord(raw)) return null
  const aggregation = typeof raw.aggregation === 'string' && (GOAL_AGGREGATIONS as readonly string[]).includes(raw.aggregation)
    ? (raw.aggregation as GoalAggregation)
    : null
  const comparator = typeof raw.comparator === 'string' && (GOAL_COMPARATORS as readonly string[]).includes(raw.comparator)
    ? (raw.comparator as GoalComparator)
    : null
  const target = goalDecimalOrNull(raw.target)
  if (!aggregation || !comparator || target === null) return null
  return {
    kind: goalClippedText(raw.kind, 80),
    aggregation,
    unit: goalClippedText(raw.unit, 48),
    comparator,
    target,
  }
}

function normalizeGoalMilestones(raw: unknown): GoalMilestone[] | null {
  if (!Array.isArray(raw)) return null
  const milestones: GoalMilestone[] = []
  const seen = new Set<string>()
  for (const item of raw) {
    if (!isRecord(item)) continue
    const title = goalClippedText(item.title, GOAL_TITLE_MAX_LENGTH)
    if (!title) continue
    const baseId = goalClippedText(item.id, 80) || `milestone-${milestones.length + 1}`
    let id = baseId
    let suffix = 1
    while (seen.has(id)) {
      suffix += 1
      id = `${baseId}-${suffix}`
    }
    seen.add(id)
    milestones.push({ id, title, done: item.done === true })
    if (milestones.length >= GOAL_MILESTONES_MAX_ITEMS) break
  }
  return milestones.length > 0 ? milestones : null
}

function buildGoalView(raw: Record<string, unknown>, fallbackId: string | null): GoalView | null {
  const id = goalClippedText(raw.id, 128) || fallbackId || ''
  const title = goalClippedText(raw.title, GOAL_TITLE_MAX_LENGTH)
  if (!id || !title) return null
  const metric = normalizeGoalMetric(raw.metric)
  const milestones = normalizeGoalMilestones(raw.milestones)
  const type = goalTypeOf(raw.type) ?? goalTypeOf(raw.goalType) ?? (metric ? 'metric' : milestones ? 'milestones' : 'open')
  const status = goalStatusOf(raw.status) ?? 'active'
  const recurrence = typeof raw.recurrence === 'string' && (GOAL_RECURRENCES as readonly string[]).includes(raw.recurrence)
    ? (raw.recurrence as GoalRecurrence)
    : 'none'
  // 规范形状是 goal.progress；同时兼容把进度字段摊平在目标对象上的旧/扁平 props。
  const progress = normalizeGoalProgress(isRecord(raw.progress) ? raw.progress : raw)
  const description = goalClippedText(raw.description, GOAL_DESCRIPTION_MAX_LENGTH)
  return {
    id,
    title,
    description: description || null,
    type,
    status,
    startOn: goalDateOrNull(raw.startOn) ?? '',
    targetOn: goalDateOrNull(raw.targetOn),
    recurrence,
    metric,
    milestones,
    progress,
    createdAt: text(raw.createdAt),
    updatedAt: text(raw.updatedAt),
    version: finiteNumber(raw.version) ?? 1,
  }
}

/** GoalView 防御性归一化：缺少 id / title 的条目返回 null（由调用方跳过或降级）。 */
export function normalizeGoal(raw: unknown): GoalView | null {
  if (!isRecord(raw)) return null
  return buildGoalView(raw, null)
}

/**
 * goal_card 块 props 归一化：后端始终给 `{goal: GoalView}`（卡片子集，可能不含 description / milestones）；
 * 同时兼容扁平 props（GoalView 字段直接在 props 顶层、或进度字段摊平）作为防御性兜底。
 * 卡片缺少 id 时补一个稳定占位 id，仅用于 React key / data 属性，不参与任何写操作。
 */
export function normalizeGoalCard(raw: unknown): GoalView | null {
  if (!isRecord(raw)) return null
  if (isRecord(raw.goal)) {
    const nested = buildGoalView(raw.goal, 'goal-card')
    if (nested) return nested
  }
  return buildGoalView(raw, 'goal-card')
}

/** GET /api/v1/goals 的列表归一化：非数组视为格式异常；非法条目忽略、同 id 去重、保留服务端顺序。 */
export function normalizeGoalList(raw: unknown): GoalView[] {
  if (!Array.isArray(raw)) throw malformed('目标列表暂时无法读取，请稍后重试。')
  const goals: GoalView[] = []
  const seen = new Set<string>()
  for (const item of raw) {
    const goal = normalizeGoal(item)
    if (!goal || seen.has(goal.id)) continue
    seen.add(goal.id)
    goals.push(goal)
  }
  return goals
}

/** 周报 goals 条目归一化：合法条目才保留；缺省/非数组一律为空数组（不渲染目标区块）。 */
export function normalizeGoalProgressItems(raw: unknown): GoalProgressItem[] {
  if (!Array.isArray(raw)) return []
  const items: GoalProgressItem[] = []
  const seen = new Set<string>()
  for (const entry of raw) {
    if (!isRecord(entry)) continue
    const id = goalClippedText(entry.id, 128)
    const title = goalClippedText(entry.title, GOAL_TITLE_MAX_LENGTH)
    if (!id || !title || seen.has(id)) continue
    seen.add(id)
    const metric = normalizeGoalMetric(entry.metric)
    const milestones = normalizeGoalMilestones(entry.milestones)
    items.push({
      id,
      title,
      type: goalTypeOf(entry.type) ?? goalTypeOf(entry.goalType) ?? (metric ? 'metric' : milestones ? 'milestones' : 'open'),
      status: goalStatusOf(entry.status) ?? 'active',
      progress: normalizeGoalProgress(isRecord(entry.progress) ? entry.progress : entry),
      targetOn: goalDateOrNull(entry.targetOn),
    })
    if (items.length >= 100) break
  }
  return items
}

const ACTION_FALLBACKS: RecordAction[] = [
  { name: 'edit_record', label: '修改', style: 'default' },
  { name: 'void_record', label: '撤销', style: 'danger' },
]

/** 当 PATCH/动作响应只给了完整记录、没有给出规范 card 时，用最新记录生成卡片并保留原动作配置。 */
export function cardFromRecord(record: RecordFull, previous?: RecordCardProps): RecordCardProps {
  const previousActions = previous?.actions?.filter((action) => action.name === 'edit_record' || action.name === 'void_record')
  const actions: RecordAction[] = record.status === 'voided'
    ? []
    : previousActions && previousActions.length > 0
      ? previousActions
      : ACTION_FALLBACKS
  const tasks = normalizeRecordTasks(record.data.tasks)
  // 仅 reflection 记录允许把 data.content 作为只读正文带到卡片上，不暴露其它 data。
  const content = record.kind === 'reflection' ? normalizeRecordContent(record.data.content) : ''
  const metrics = record.metrics.map((metric) => ({
    key: metric.key,
    ...(metric.label ? { label: metric.label } : {}),
    value: metric.value,
    unit: metric.unit,
  }))
  return {
    recordId: record.id,
    kind: record.kind,
    title: record.title,
    tags: record.tags,
    occurredOn: record.occurredOn,
    status: record.status,
    version: record.version,
    actions,
    ...(record.primaryValue && record.primaryUnit
      ? { primary: { value: record.primaryValue, unit: record.primaryUnit, display: '' } }
      : {}),
    ...(metrics.length > 0 ? { metrics } : {}),
    ...(record.category ? { category: record.category } : {}),
    ...(record.updatedAt ? { updatedAt: record.updatedAt } : {}),
    ...(record.createdAt ? { createdAt: record.createdAt } : {}),
    ...(previous?.kindLabel ? { kindLabel: previous.kindLabel } : {}),
    ...(tasks.length > 0 ? { tasks } : {}),
    ...(content ? { content } : {}),
  }
}
