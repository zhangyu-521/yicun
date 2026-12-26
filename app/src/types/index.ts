/** 一寸 · 聊天式通用记录：前端领域类型。 */

export interface User {
  id: string
  username: string
  displayName: string
  isActive: boolean
  createdAt: string
  updatedAt: string
}

export interface AuthSession {
  token: string
  tokenType: 'Bearer'
  expiresAt: string
  user: User
}

export type RecordStatus = 'active' | 'voided'

/** 聊天输入框的两种模式：普通聊天 / 感想（后端确定性保存为 reflection 记录）。 */
export type ChatMode = 'chat' | 'reflection'

export interface RecordPrimary {
  value: string
  unit: string
  display: string
}

export interface RecordMetricSummary {
  key: string
  label?: string
  value: string
  unit: string
  display?: string
}

export interface RecordAction {
  name: string
  label: string
  style?: string
}

/** 后端规范化的 record_card.props。 */
export interface RecordCardProps {
  recordId: string
  kind: string
  title: string
  tags: string[]
  /** 可选只读事项：仅来自 data.tasks 的净化字符串列表（最多 20 条，每条不超过 200 字符）。 */
  tasks?: string[]
  /**
   * 可选只读正文：仅 reflection 记录会由后端从 data.content 派生。
   * 纯文本（可含换行），前端只按文本渲染，不解释 HTML。
   */
  content?: string
  occurredOn: string
  status: RecordStatus
  version: number
  primary?: RecordPrimary
  metrics?: RecordMetricSummary[]
  category?: string
  actions: RecordAction[]
  /** 可选：服务端更新时间，用于标注“已修改”。 */
  updatedAt?: string
  createdAt?: string
  /** 可选：服务端可给出种类展示名。 */
  kindLabel?: string
}

export type ConfirmStatus = 'pending' | 'confirmed' | 'cancelled' | 'expired' | 'executed'

/** 后端规范化的 confirm.props。 */
export interface ConfirmProps {
  confirmId: string
  title: string
  summary: string
  confirmLabel: string
  cancelLabel: string
  expiresAt: string
  status: ConfirmStatus
  /** 可选：服务端补充的终态说明。 */
  message?: string
}

export type ReminderStatus = 'scheduled' | 'sent' | 'read' | 'cancelled' | 'failed'

export interface ReminderAction {
  name: 'cancel_notification' | 'edit_notification' | string
  label?: string
}

/** 后端规范化的 reminder_card.props。 */
export interface ReminderCardProps {
  notificationId: string
  title: string
  body?: string
  deliverAt: string
  timezone: string
  displayTime: string
  status: ReminderStatus
  actions?: ReminderAction[]
  version?: number
  /** 可选：仅用于编辑表单回填的本地日/时刻。 */
  deliverOn?: string
  localTime?: string
  updatedAt?: string
}

export interface Suggestion {
  label: string
  prompt: string
}

export interface SuggestionChipsProps {
  suggestions: Suggestion[]
}

/** 服务端返回的原始块；props 在渲染时逐块运行时校验。 */
export interface RawAssistantBlock {
  id: string
  type: string
  schemaVersion?: number
  props: unknown
}

export type ProgressStatus = 'active' | 'done' | 'failed'

export interface ProgressStep {
  key: string
  label: string
  status: ProgressStatus
}

export interface AssistantMessage {
  id: string
  role: 'assistant'
  text: string
  status: string
  blocks: RawAssistantBlock[]
  replyToMessageId: string | null
  createdAt: string
  trace?: ProgressStep[]
}

export interface UserMessage {
  id: string
  role: 'user'
  content: string
  clientMessageId?: string | null
  createdAt: string
  /** 发送这条消息时使用的模式；后端可回传，缺省时前端保留本地乐观消息上的值。 */
  mode?: ChatMode
  /** 仅前端使用：发送状态。 */
  delivery?: 'sending' | 'sent' | 'failed'
  error?: string
}

export type ChatMessage = UserMessage | AssistantMessage

/** 点击通知但没有可定位的历史消息时，在同一时间线追加的站内通知消息（仅本地展示）。 */
export interface NoticeMessage {
  kind: 'notice'
  id: string
  sourceNotificationId: string
  title: string
  body: string
  createdAt: string
  /** 追加时锚定在哪条聊天消息之后；null 表示当时没有消息，排在最前。 */
  afterMessageId: string | null
  /** 本地追加时间（毫秒），用于同一锚点下的先后顺序。 */
  appendedAt: number
  /** 是否为新到达的提醒（用于视觉强调）。 */
  unread?: boolean
  blocks: RawAssistantBlock[]
}

export type TimelineEntry = ChatMessage | NoticeMessage

export interface ChatPageData {
  messages: ChatMessage[]
  hasMore: boolean
  nextCursor: string | null
}

/** 站内通知（NotificationView）。payload 保持 unknown，按安全解析器读取。 */
export interface NotificationView {
  id: string
  title: string
  body: string
  payload: Record<string, unknown>
  deliverAt: string
  timezone: string
  status: string
  createdAt: string
  sentAt?: string | null
  readAt?: string | null
  version?: number
}

export interface NotificationFeed {
  notifications: NotificationView[]
  unreadCount: number
}

/** GET /api/v1/push/config 的 data。未启用/配置不完整时 enabled=false、publicKey=null。 */
export interface PushConfig {
  enabled: boolean
  publicKey: string | null
}

/** POST /api/v1/push/subscriptions 的请求体（camelCase，与后端契约一致）。 */
export interface PushSubscriptionPayload {
  endpoint: string
  p256dh: string
  auth: string
  /** 订阅过期时间（ISO8601）；浏览器未给出时为 null。 */
  expiresAt?: string | null
}

export interface RecordMetricFull {
  key: string
  label?: string
  value: string
  unit: string
}

/** GET /records/{id} 返回的完整可编辑记录。 */
export interface RecordFull {
  id: string
  kind: string
  title: string
  tags: string[]
  occurredOn: string
  localTime?: string | null
  category?: string | null
  primaryValue?: string | null
  primaryUnit?: string | null
  data: Record<string, unknown>
  metrics: RecordMetricFull[]
  version: number
  status: RecordStatus
  createdAt?: string
  updatedAt?: string
}

export interface RecordKindInfo {
  code: string
  name: string
  schemaConfig: Record<string, unknown> | null
  statsConfig: Record<string, unknown> | null
  isBuiltin?: boolean
}

export interface RecordDetail {
  record: RecordFull
  kind: RecordKindInfo | null
}

/** 编辑表单字段错误，键为表单字段名。 */
export type FieldErrors = Record<string, string>

export interface RecordEditResult {
  ok: boolean
  error?: string
  fieldErrors?: FieldErrors
}

export type AssistantActionName =
  | 'void_record'
  | 'cancel_notification'
  | 'confirm_pending_action'
  | 'cancel_pending_action'
  | 'edit_notification'

// ---------------------------------------------------------------------------
// 目标（通用目标系统 v1）
// 契约见 docs/superpowers/specs/2026-12-25-goals-system-design.md 第 2 / 6 节。
// 进度由服务端实时计算；金额 / 数值一律保留十进制字符串，前端只做展示格式化。
// ---------------------------------------------------------------------------

export type GoalType = 'metric' | 'milestones' | 'open'
export type GoalStatus = 'active' | 'paused' | 'achieved' | 'abandoned'
export type GoalRecurrence = 'none' | 'weekly' | 'monthly'
export type GoalComparator = 'gte' | 'lte'
export type GoalAggregation = 'count' | 'sum' | 'average'
export type GoalStatusFilter = GoalStatus | 'all'

/** 仅 metric 目标有配置；`target` 是十进制字符串。 */
export interface GoalMetricConfig {
  kind: string
  aggregation: GoalAggregation
  unit: string
  comparator: GoalComparator
  target: string
}

export interface GoalMilestone {
  id: string
  title: string
  done: boolean
}

/** 服务端实时计算的目标进度；open 目标各字段均为 null（前端不渲染假进度）。 */
export interface GoalProgress {
  current: string | null
  target: string | null
  unit: string | null
  comparator: GoalComparator | null
  achieved: boolean | null
  percent: number | null
  periodStart: string | null
  periodEnd: string | null
}

/** GET /api/v1/goals 的 GoalView（camelCase）。 */
export interface GoalView {
  id: string
  title: string
  description: string | null
  type: GoalType
  status: GoalStatus
  startOn: string
  targetOn: string | null
  recurrence: GoalRecurrence
  metric: GoalMetricConfig | null
  milestones: GoalMilestone[] | null
  progress: GoalProgress
  createdAt: string
  updatedAt: string
  version: number
}

/** 目标表单可用的记录种类（由 GET /api/v1/record-kinds 或前端回退列表生成）。 */
export interface GoalKindOption {
  code: string
  name: string
  /** 该种类是否配置了主数值；sum / average 需要主数值（最终仍由后端校验）。 */
  hasPrimary: boolean
  primaryUnit: string | null
  unitOptions: string[]
  /** stats_config.unitConversions 中出现过的单位代码（source 与 target）。 */
  conversionUnits: string[]
}

/** POST/PATCH /api/v1/goals 的里程碑输入：编辑时保留已有 id，新增项不带 id。 */
export interface GoalMilestoneInput {
  id?: string
  title: string
  done: boolean
}

/** POST /api/v1/goals 的请求体（扁平字段，不接受 status / expectedVersion）。 */
export interface GoalCreatePayload {
  title: string
  type: GoalType
  description: string | null
  startOn: string
  targetOn: string | null
  /** 仅 metric 目标携带。 */
  recurrence?: GoalRecurrence
  metric?: GoalMetricConfig
  /** 仅 milestones 目标携带。 */
  milestones?: GoalMilestoneInput[]
}

/** PATCH /api/v1/goals/{id} 的请求体：expectedVersion + 需要修改的扁平字段；不包含 type。 */
export interface GoalUpdatePayload {
  expectedVersion: number
  title?: string
  description?: string | null
  status?: GoalStatus
  startOn?: string
  targetOn?: string | null
  recurrence?: GoalRecurrence
  metric?: GoalMetricConfig
  milestones?: GoalMilestoneInput[]
}

/** 目标表单提交给 GoalsSheet 的数据（由 GoalsSheet 负责实际网络请求）。 */
export type GoalFormSubmission =
  | { mode: 'create'; payload: GoalCreatePayload }
  | { mode: 'edit'; goalId: string; payload: GoalUpdatePayload }

export interface GoalSubmitResult {
  ok: boolean
  error?: string
  fieldErrors?: FieldErrors
  /** 409 GOAL_VERSION_CONFLICT：提示刷新后重试。 */
  conflict?: boolean
}

export interface GoalRefreshResult {
  ok: boolean
  /** 编辑冲突刷新成功后返回的最新版本号；创建模式没有版本号。 */
  version?: number
  message?: string
}

/** 周报附带的目标进度条目：仅 active 目标；无完整配置与描述。 */
export interface GoalProgressItem {
  id: string
  title: string
  type: GoalType
  status: GoalStatus
  progress: GoalProgress
  /** 目标日期（YYYY-MM-DD）或 null。 */
  targetOn?: string | null
}

// ---------------------------------------------------------------------------
// 周末回顾（站内周报）
// 契约见 docs/superpowers/specs/2026-12-24-weekly-review-design.md 第 4 节。
// 金额/分钟/小时一律保留十进制字符串，前端只做展示格式化，不用浮点做金额运算。
// ---------------------------------------------------------------------------

export interface WeeklyReviewExpensePrevious {
  total: string
  count: number
}

export interface WeeklyReviewExpense {
  total: string
  currency: string
  count: number
  /** 仅当上一周该板块有可用数据时非空。 */
  previous: WeeklyReviewExpensePrevious | null
}

export interface WeeklyReviewExercisePrevious {
  count: number
  minutes: string
}

export interface WeeklyReviewExercise {
  count: number
  minutes: string
  /** 仅当上一周该板块有可用数据时非空。 */
  previous: WeeklyReviewExercisePrevious | null
}

export interface WeeklyReviewSleepPrevious {
  nights: number
  averageHours: string
}

export interface WeeklyReviewSleep {
  nights: number
  averageHours: string
  /** 仅当上一周该板块有可用数据时非空。 */
  previous: WeeklyReviewSleepPrevious | null
}

export interface WeeklyReviewWorkLog {
  entries: number
  tasks: number
}

export interface WeeklyReviewOtherKind {
  kind: string
  name: string
  count: number
}

export interface WeeklyReviewDaily {
  /** 用户本地日历日 YYYY-MM-DD（周一 → 周日，固定 7 条）。 */
  date: string
  records: number
  expenseTotal: string
}

/**
 * 周报附带的点评（GET 只读缓存；POST commentary 生成或读取缓存）。
 * 只用于展示，不是周报数据源；`source` 为 'llm' | 'fallback'（前端不据此分支展示）。
 */
export interface WeeklyReviewCommentary {
  text: string
  source: string
  model?: string | null
  createdAt?: string | null
}

export interface WeeklyReview {
  /** 周一，YYYY-MM-DD */
  weekStart: string
  /** 周日，YYYY-MM-DD */
  weekEnd: string
  timezone: string
  summary: string
  expense: WeeklyReviewExpense
  exercise: WeeklyReviewExercise
  /** 没有睡眠记录 / 无数值时由接口返回 null，前端不展示该板块。 */
  sleep: WeeklyReviewSleep | null
  /** 没有工作日志时由接口返回 null，前端不展示该板块。 */
  workLog: WeeklyReviewWorkLog | null
  otherKinds: WeeklyReviewOtherKind[]
  daily: WeeklyReviewDaily[]
  /**
   * 周报「目标」区块：后端仅返回 active 目标的进度；没有目标时为空数组。
   * 旧响应缺省该字段时按空数组处理（不渲染目标区块）。
   */
  goals?: GoalProgressItem[]
  /** 服务端缓存的点评；没有缓存 / 指纹已变化时为 null。旧响应缺省时按 null 处理。 */
  commentary?: WeeklyReviewCommentary | null
  /** UTC ISO（Z）或 null；只对当前回顾展示未读。 */
  seenAt: string | null
}

/** GET /api/v1/weekly-reviews 的 data.reviews（新→旧）。 */
export interface WeeklyReviewFeed {
  reviews: WeeklyReview[]
}
