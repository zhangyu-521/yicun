import { z } from 'zod'
import type { GoalView, RawAssistantBlock, RecordAction } from '@/types'
import { isRecord, normalizeGoalCard, normalizeRecordContent, normalizeRecordTasks } from '@/lib/normalize'

/**
 * Generative UI 的前端块契约（与后端 schemaVersion=1 对齐）。
 * 所有块在渲染前都必须通过对应 Zod schema；失败或未知类型一律降级为只读通用卡。
 */

export const SUPPORTED_SCHEMA_VERSION = 1

export const BLOCK_TYPES = [
  'record_card',
  'stat_card',
  'chart',
  'calendar',
  'confirm',
  'reminder_card',
  'suggestion_chips',
  'goal_card',
] as const

export type BlockType = (typeof BLOCK_TYPES)[number]

export function isBlockType(value: string): value is BlockType {
  return (BLOCK_TYPES as readonly string[]).includes(value)
}

export const BLOCK_FALLBACKS: Record<BlockType, string> = {
  record_card: '这张记录卡片暂时无法显示。',
  stat_card: '这张统计卡片暂时无法显示。',
  chart: '这张图表暂时无法显示。',
  calendar: '这张日历暂时无法显示。',
  confirm: '这条确认暂时无法显示，请回到对话里再确认一次。',
  reminder_card: '这张提醒卡暂时无法显示，可以在对话里问我提醒的状态。',
  suggestion_chips: '这些建议暂时无法显示，你可以直接输入想说的话。',
  goal_card: '这张目标卡片暂时无法显示，可以在对话里问我目标的状态。',
}

const valueText = z.union([z.string(), z.number().finite()]).transform((value) => String(value))

const periodSchema = z.looseObject({
  from: z.string().min(1),
  to: z.string().min(1),
  timezone: z.string().optional(),
})

// ---------------------------------------------------------------------------
// record_card
// ---------------------------------------------------------------------------

const recordPrimarySchema = z.looseObject({
  value: valueText,
  unit: z.string(),
  display: z.string().optional().default(''),
})

const recordMetricSchema = z.looseObject({
  key: z.string().min(1).max(80),
  label: z.string().max(80).optional(),
  value: valueText,
  unit: z.string(),
  display: z.string().max(160).optional(),
})

export const recordCardSchema = z.looseObject({
  recordId: z.string().min(1).max(128),
  kind: z.string().min(1).max(64),
  title: z.string().min(1).max(240),
  tags: z.array(z.string().max(80)).max(24).optional().default([]),
  /** 可选只读事项（仅由 data.tasks 净化为字符串列表）；非法或空值忽略，不牵连同卡其他内容。 */
  tasks: z.unknown().transform((value) => {
    const tasks = normalizeRecordTasks(value)
    return tasks.length > 0 ? tasks : undefined
  }),
  /** 可选只读正文（仅 reflection 记录的 data.content 派生）：纯文本，非字符串忽略，默认空。 */
  content: z.unknown().transform((value) => normalizeRecordContent(value)),
  occurredOn: z.string().min(1).max(64),
  status: z.enum(['active', 'voided']),
  version: z.number().finite(),
  primary: recordPrimarySchema.nullish().transform((value) => value ?? undefined),
  metrics: z.array(recordMetricSchema).max(32).nullish().transform((value) => value ?? undefined),
  category: z.string().max(80).nullish().transform((value) => value ?? undefined),
  actions: z.array(z.unknown()).max(24).optional().default([]),
  updatedAt: z.string().nullish().transform((value) => value ?? undefined),
  createdAt: z.string().nullish().transform((value) => value ?? undefined),
  kindLabel: z.string().max(80).nullish().transform((value) => value ?? undefined),
  /** 后端新形状使用 kindName；保留 kindLabel 兼容旧字段。 */
  kindName: z.string().max(80).nullish().transform((value) => value ?? undefined),
})

export type RecordCardModel = z.infer<typeof recordCardSchema>

export const RECORD_ACTION_ALLOWLIST = ['edit_record', 'void_record'] as const

export const RECORD_ACTION_DEFAULTS: Record<(typeof RECORD_ACTION_ALLOWLIST)[number], string> = {
  edit_record: '修改',
  void_record: '撤销',
}

/** 动作只能来自后端；丢弃未知动作、外链或伪造文案，并按状态二次过滤。 */
export function safeRecordActions(raw: unknown, status: RecordCardModel['status']): RecordAction[] {
  if (status !== 'active' || !Array.isArray(raw)) return []
  const seen = new Set<string>()
  const actions: RecordAction[] = []
  for (const item of raw) {
    if (!isRecord(item)) continue
    const name = typeof item.name === 'string' ? item.name : ''
    if (!(RECORD_ACTION_ALLOWLIST as readonly string[]).includes(name) || seen.has(name)) continue
    seen.add(name)
    const key = name as (typeof RECORD_ACTION_ALLOWLIST)[number]
    const label = typeof item.label === 'string' && item.label.trim() && item.label.length <= 24
      ? item.label
      : RECORD_ACTION_DEFAULTS[key]
    actions.push({ name, label, ...(typeof item.style === 'string' ? { style: item.style } : {}) })
  }
  return actions
}

// ---------------------------------------------------------------------------
// stat_card
// ---------------------------------------------------------------------------

const comparisonSchema = z.union([
  z.string(),
  z.number().finite(),
  z.looseObject({
    label: z.string().optional(),
    display: z.string().optional(),
    value: z.union([z.string(), z.number().finite()]).optional(),
    trend: z.enum(['up', 'down', 'flat']).optional(),
  }),
])

export const statCardSchema = z.looseObject({
  title: z.string().min(1).max(200),
  displayValue: z.string().max(160).optional(),
  value: valueText.nullish().transform((value) => value ?? undefined),
  unit: z.string().max(48).nullish().transform((value) => value ?? undefined),
  unitLabel: z.string().max(48).nullish().transform((value) => value ?? undefined),
  period: periodSchema.nullish().transform((value) => value ?? undefined),
  generatedAt: z.string().optional(),
  subtitle: z.string().max(300).optional(),
  comparison: comparisonSchema.nullish().transform((value) => value ?? undefined),
  empty: z.boolean().optional(),
  message: z.string().max(400).nullish().transform((value) => value ?? undefined),
  recordCount: z.number().finite().optional(),
  metricLabel: z.string().optional(),
  aggregation: z.string().optional(),
}).refine((data) => {
  const display = data.displayValue?.trim()
  const value = data.value?.trim()
  return Boolean(display || value || data.empty === true || data.message?.trim())
}, { message: '统计卡缺少数值' })

export type StatCardModel = z.infer<typeof statCardSchema>

// ---------------------------------------------------------------------------
// chart
// ---------------------------------------------------------------------------

const numericValue = z.union([
  z.number().finite(),
  z.string().trim().regex(/^-?\d+(\.\d+)?$/).transform(Number),
])

const chartPointSchema = z.looseObject({
  label: z.string().optional(),
  value: numericValue,
  display: z.string().max(160).optional(),
  /** 后端新形状：displayValue；保留 display 兼容。 */
  displayValue: z.string().max(160).optional(),
})

const chartSeriesSchema = z.looseObject({
  name: z.string().optional().default(''),
  unit: z.string().max(48).nullish().optional(),
  points: z.array(chartPointSchema).max(400).optional(),
  /** 后端新形状：series[].data；兼容旧 points。 */
  data: z.array(chartPointSchema).max(400).optional(),
})

export const chartBlockSchema = z.looseObject({
  chartType: z.enum(['bar', 'line', 'pie']),
  title: z.string().min(1).max(200),
  xLabel: z.string().max(80).optional(),
  unit: z.string().max(48).nullish().transform((value) => value ?? undefined),
  unitLabel: z.string().max(48).nullish().transform((value) => value ?? undefined),
  labels: z.array(z.string()).max(400).optional(),
  series: z.array(chartSeriesSchema).max(8).optional(),
  data: z.array(chartPointSchema).max(400).optional(),
  period: periodSchema.nullish().transform((value) => value ?? undefined),
  generatedAt: z.string().optional(),
  total: z.union([z.string(), z.number().finite()]).nullish().transform((value) => value ?? undefined),
  empty: z.boolean().optional(),
  message: z.string().max(400).nullish().transform((value) => value ?? undefined),
  recordCount: z.number().finite().optional(),
})

export type ChartBlockModel = z.infer<typeof chartBlockSchema>

// ---------------------------------------------------------------------------
// calendar
// ---------------------------------------------------------------------------

const calendarDaySchema = z.looseObject({
  date: z.string().regex(/^\d{4}-\d{2}-\d{2}$/),
  value: z.union([z.string(), z.number().finite()]).optional(),
  display: z.string().max(120).optional(),
  level: z.number().finite().optional(),
})

export const calendarBlockSchema = z.looseObject({
  month: z.string().regex(/^\d{4}-(0[1-9]|1[0-2])$/),
  timezone: z.string().optional(),
  title: z.string().max(200).optional(),
  metric: z.string().max(80).optional(),
  unit: z.string().max(48).optional(),
  unitLabel: z.string().max(48).nullish().transform((value) => value ?? undefined),
  days: z.array(calendarDaySchema).max(366).optional(),
  legend: z.unknown().optional(),
  generatedAt: z.string().optional(),
  counts: z.unknown().optional(),
  marks: z.unknown().optional(),
  empty: z.boolean().optional(),
  message: z.string().max(400).nullish().transform((value) => value ?? undefined),
  recordCount: z.number().finite().optional(),
})

export type CalendarBlockModel = z.infer<typeof calendarBlockSchema>

// ---------------------------------------------------------------------------
// confirm
// ---------------------------------------------------------------------------

export const confirmBlockSchema = z.looseObject({
  confirmId: z.string().min(1).max(128),
  title: z.string().min(1).max(240),
  summary: z.string().max(2000),
  confirmLabel: z.string().min(1).max(40),
  cancelLabel: z.string().min(1).max(40),
  expiresAt: z.string().min(1).max(80),
  status: z.enum(['pending', 'confirmed', 'cancelled', 'expired', 'executed']),
  message: z.string().max(500).optional(),
})

export type ConfirmBlockModel = z.infer<typeof confirmBlockSchema>

export const CONFIRM_STATUS_META: Record<ConfirmBlockModel['status'], { label: string; description: string }> = {
  pending: { label: '待确认', description: '确认后才会执行，取消不会改动任何记录。' },
  confirmed: { label: '已确认', description: '已确认，正在等结果落定。' },
  cancelled: { label: '已取消', description: '这次操作已取消，没有改动任何记录。' },
  expired: { label: '已过期', description: '确认已过期，没有执行任何改动。' },
  executed: { label: '已完成', description: '这次操作已完成。' },
}

// ---------------------------------------------------------------------------
// reminder_card
// ---------------------------------------------------------------------------

export const reminderBlockSchema = z.looseObject({
  notificationId: z.string().min(1).max(128),
  title: z.string().min(1).max(200),
  body: z.string().max(1000).optional(),
  deliverAt: z.string().min(1).max(80),
  timezone: z.string().min(1).max(64),
  displayTime: z.string().max(120).optional().default(''),
  status: z.enum(['scheduled', 'sent', 'read', 'cancelled', 'failed']),
  actions: z.array(z.unknown()).max(12).optional().default([]),
  version: z.number().finite().optional(),
  deliverOn: z.string().optional(),
  localTime: z.string().optional(),
  updatedAt: z.string().optional(),
})

export type ReminderBlockModel = z.infer<typeof reminderBlockSchema>

export const REMINDER_ACTION_ALLOWLIST = ['cancel_notification', 'edit_notification'] as const

export const REMINDER_ACTION_DEFAULTS: Record<(typeof REMINDER_ACTION_ALLOWLIST)[number], string> = {
  cancel_notification: '取消提醒',
  edit_notification: '修改',
}

export const REMINDER_STATUS_META: Record<ReminderBlockModel['status'], { label: string; description: string }> = {
  scheduled: { label: '待提醒', description: '到点后会在这里提醒你。' },
  sent: { label: '已提醒', description: '提醒已送达，不再支持改时间。' },
  read: { label: '已读', description: '这条提醒已经读过了。' },
  cancelled: { label: '已取消', description: '已取消，到点不会再提醒。' },
  failed: { label: '未送达', description: '提醒没有成功送达，可以重新设置一条。' },
}

/** 仅 scheduled 状态展示后端允许的动作；已发送/已读/已取消/失败一律不展示。 */
export function safeReminderActions(raw: unknown, status: ReminderBlockModel['status']): Array<{ name: string; label: string }> {
  if (status !== 'scheduled' || !Array.isArray(raw)) return []
  const seen = new Set<string>()
  const actions: Array<{ name: string; label: string }> = []
  for (const item of raw) {
    if (!isRecord(item)) continue
    const name = typeof item.name === 'string' ? item.name : ''
    if (!(REMINDER_ACTION_ALLOWLIST as readonly string[]).includes(name) || seen.has(name)) continue
    seen.add(name)
    const key = name as (typeof REMINDER_ACTION_ALLOWLIST)[number]
    const label = typeof item.label === 'string' && item.label.trim() && item.label.length <= 24
      ? item.label
      : REMINDER_ACTION_DEFAULTS[key]
    actions.push({ name, label })
  }
  return actions
}

// ---------------------------------------------------------------------------
// suggestion_chips
// ---------------------------------------------------------------------------

const suggestionItemSchema = z.union([
  z.string().min(1).max(200),
  z.looseObject({
    label: z.string().min(1).max(200),
    prompt: z.string().max(200).optional(),
  }),
])

export const suggestionChipsSchema = z.looseObject({
  suggestions: z.array(suggestionItemSchema).min(1).max(12),
}).transform((data) => ({
  suggestions: data.suggestions
    .map((item) => {
      if (typeof item === 'string') {
        const label = item.trim()
        return { label, prompt: label }
      }
      const label = item.label.trim()
      return { label, prompt: (item.prompt ?? '').trim() || label }
    })
    .filter((item) => item.label.length > 0 && item.prompt.length > 0)
    .slice(0, 6),
})).refine((data) => data.suggestions.length > 0, { message: '推荐问题为空' })

export type SuggestionChipsModel = z.infer<typeof suggestionChipsSchema>

// ---------------------------------------------------------------------------
// goal_card
// 后端契约（已与 goals-backend 对齐）：props = { goal: GoalView 卡片子集 }，始终嵌套。
// 卡片子集包含 id,title,type,status,startOn,targetOn,recurrence,metric,progress,...
// 不包含 description / milestones；这里仍兼容扁平 props 与缺失字段，避免旧数据/异常块白屏。
// 只读渲染，无任何受控动作。
// ---------------------------------------------------------------------------

export const goalCardSchema = z.unknown()
  .transform((value) => normalizeGoalCard(value))
  .refine((value): value is GoalView => value !== null, { message: '目标卡缺少目标标题' })

export type GoalCardModel = z.infer<typeof goalCardSchema>

// ---------------------------------------------------------------------------
// 公共工具
// ---------------------------------------------------------------------------

export interface BlockContext {
  token: string | null
  /** 发送中或已有受控动作进行时禁用可执行按钮。 */
  disabled: boolean
  onVoidRecord: (recordId: string, expectedVersion: number) => Promise<{ ok: boolean; message?: string }>
  onEditRecord: (recordId: string) => void
  onCancelReminder: (notificationId: string, previous?: ReminderBlockModel) => Promise<{ ok: boolean; message?: string }>
  onEditReminder: (props: ReminderBlockModel) => void
  onConfirmAction: (confirmId: string, action: 'confirm' | 'cancel', previous?: ConfirmBlockModel) => Promise<{ ok: boolean; message?: string }>
  onSuggestion: (prompt: string) => void
}

export function fallbackTextFor(type: string): string {
  if (isBlockType(type)) return BLOCK_FALLBACKS[type]
  return '暂不支持此卡片'
}

/** 从非法/未知 props 中只取少量可读的标题类文本用于降级卡，不展示任意 JSON，也不执行动作。 */
export function safeTitleOf(props: unknown): string | null {
  if (!isRecord(props)) return null
  for (const key of ['title', 'label', 'summary', 'displayTime']) {
    const value = props[key]
    if (typeof value === 'string') {
      const compact = value.replace(/\s+/g, ' ').trim()
      if (compact) return compact.length > 64 ? `${compact.slice(0, 63)}…` : compact
    }
  }
  return null
}

/** 检查块版本：缺省按 1 处理；未来/不兼容版本走只读降级。 */
export function isSupportedVersion(block: RawAssistantBlock): boolean {
  return block.schemaVersion === undefined || block.schemaVersion === SUPPORTED_SCHEMA_VERSION
}
