import type {
  AssistantMessage,
  ChatMessage,
  ChatPageData,
  ChatMode,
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
