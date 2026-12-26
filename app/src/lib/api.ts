import type {
  AssistantActionName,
  AuthSession,
  ChatMode,
  ChatPageData,
  GoalCreatePayload,
  GoalStatusFilter,
  GoalUpdatePayload,
  GoalView,
  NotificationFeed,
  NotificationView,
  ProgressStep,
  PushConfig,
  PushSubscriptionPayload,
  RawAssistantBlock,
  RecordCardProps,
  RecordDetail,
  RecordFull,
  RecordKindInfo,
  UserMessage,
  WeeklyReview,
  WeeklyReviewCommentary,
} from '@/types'
import {
  isRecord,
  malformed,
  normalizeAssistantMessage,
  normalizeChatPage,
  normalizeGoal,
  normalizeGoalList,
  normalizeNotification,
  normalizeNotificationFeed,
  normalizeProgressStep,
  normalizeRecordDetail,
  normalizeRecordFull,
  normalizeUserMessage,
} from '@/lib/normalize'
import {
  normalizeWeeklyReview,
  normalizeWeeklyReviewCommentary,
  normalizeWeeklyReviewList,
} from '@/lib/weeklyReview'

// Empty/default = same-origin `/api/...`. Production Nginx proxies /api to the
// backend; local `vite`/`vite preview` proxy it to 127.0.0.1:8001. This avoids
// mixed-content and CORS failures after the HTTPS domain cutover.
const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL ?? '').trim().replace(/\/$/, '')

interface ApiErrorBody {
  error?: {
    code?: string
    message?: string
    fields?: Record<string, string>
  }
}

export class ApiError extends Error {
  status: number
  code?: string
  fields?: Record<string, string>

  constructor(status: number, body?: ApiErrorBody, fallbackMessage?: string) {
    super(body?.error?.message || fallbackMessage || `请求失败（${status}）`)
    this.name = 'ApiError'
    this.status = status
    this.code = body?.error?.code
    this.fields = body?.error?.fields
  }
}

export function isUnauthorizedError(error: unknown): boolean {
  return error instanceof ApiError && error.status === 401
}

type UnauthorizedHandler = () => void
let unauthorizedHandler: UnauthorizedHandler | null = null
let lastUnauthorizedAt = 0

/** AuthProvider 注册：带 token 的请求收到 401 时退出登录并提示重新登录。 */
export function setUnauthorizedHandler(handler: UnauthorizedHandler): () => void {
  unauthorizedHandler = handler
  return () => {
    if (unauthorizedHandler === handler) unauthorizedHandler = null
  }
}

function notifyUnauthorized() {
  const now = Date.now()
  if (now - lastUnauthorizedAt < 2500) return
  lastUnauthorizedAt = now
  unauthorizedHandler?.()
}

type Method = 'GET' | 'POST' | 'PATCH' | 'PUT' | 'DELETE'

interface RequestOptions {
  method?: Method
  token?: string
  body?: unknown
  timeoutMs?: number
  /**
   * 401 是否交给全局未授权处理（默认交给，沿用既有行为）。
   * 周末回顾是登录后的后台静默请求：若它单独拿到 401（例如旧 token / 接口未部署），
   * 不应抢在聊天、通知、推送之前把用户登出或弹出全局提示；真正的会话失效仍会由那些请求统一处理。
   */
  silentUnauthorized?: boolean
}

const DEFAULT_TIMEOUT_MS = 20_000
const SEND_TIMEOUT_MS = 90_000
/** 点评可能要等一次模型生成（后端给 provider 的上限是 30s）；比默认 20s 多留余量，避免提前放弃仍在生成的点评。 */
const WEEKLY_COMMENTARY_TIMEOUT_MS = 45_000

async function request<T>(path: string, options: RequestOptions = {}): Promise<T> {
  const controller = new AbortController()
  const timeoutMs = options.timeoutMs ?? DEFAULT_TIMEOUT_MS
  const timer = window.setTimeout(() => controller.abort(), timeoutMs)
  let response: Response
  try {
    response = await fetch(`${API_BASE_URL}${path}`, {
      method: options.method || 'GET',
      headers: {
        Accept: 'application/json',
        ...(options.body !== undefined ? { 'Content-Type': 'application/json; charset=utf-8' } : {}),
        ...(options.token ? { Authorization: `Bearer ${options.token}` } : {}),
      },
      body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
      signal: controller.signal,
    })
  } catch (error) {
    if (error instanceof DOMException && error.name === 'AbortError') {
      throw new ApiError(0, { error: { code: 'TIMEOUT', message: timeoutMs >= SEND_TIMEOUT_MS ? '等待回复的时间有点久，请稍后重试。' : '请求超时，请稍后重试。' } })
    }
    throw new ApiError(0, { error: { code: 'NETWORK_ERROR', message: '无法连接服务器，请检查网络后重试。' } })
  } finally {
    window.clearTimeout(timer)
  }

  const rawText = await response.text().catch(() => '')
  let payload: unknown = null
  if (rawText) {
    try { payload = JSON.parse(rawText) } catch { payload = null }
  }
  if (!response.ok) {
    const body = isRecord(payload) ? (payload as ApiErrorBody) : undefined
    if (response.status === 401 && options.token && !options.silentUnauthorized) notifyUnauthorized()
    throw new ApiError(response.status, body)
  }
  return payload as T
}

function dataOf(payload: unknown): unknown {
  if (!isRecord(payload)) throw malformed()
  return payload.data
}

function recordOf(payload: unknown): Record<string, unknown> {
  const data = dataOf(payload)
  if (!isRecord(data)) throw malformed()
  return data
}

interface AuthResponse {
  data: AuthSession
}

export async function loginRequest(username: string, password: string): Promise<AuthSession> {
  const response = await request<AuthResponse>('/api/v1/auth/login', {
    method: 'POST',
    body: { username, password },
  })
  if (!isRecord(response) || !isRecord(response.data)) throw malformed('登录响应格式异常，请稍后重试。')
  return response.data
}

export async function registerRequest(username: string, password: string, displayName: string): Promise<AuthSession> {
  const response = await request<AuthResponse>('/api/v1/auth/register', {
    method: 'POST',
    body: { username, password, displayName: displayName || username },
  })
  if (!isRecord(response) || !isRecord(response.data)) throw malformed('注册响应格式异常，请稍后重试。')
  return response.data
}

// ---------------------------------------------------------------------------
// 聊天
// ---------------------------------------------------------------------------

export async function fetchMessagesRequest(
  token: string,
  options: { limit?: number; before?: string | null } = {},
): Promise<ChatPageData> {
  const params = new URLSearchParams({ limit: String(options.limit ?? 30) })
  if (options.before) params.set('before', options.before)
  const response = await request<unknown>(`/api/v1/chat/messages?${params.toString()}`, { token })
  return normalizeChatPage(dataOf(response))
}

export interface SendMessageResult {
  userMessage: UserMessage | null
  assistantMessage: NonNullable<ReturnType<typeof normalizeAssistantMessage>>
}

export async function sendMessageRequest(
  token: string,
  payload: { content: string; clientMessageId: string; mode?: ChatMode },
): Promise<SendMessageResult> {
  const response = await request<unknown>('/api/v1/chat/messages', {
    method: 'POST',
    token,
    body: payload,
    timeoutMs: SEND_TIMEOUT_MS,
  })
  const data = recordOf(response)
  const assistantMessage = normalizeAssistantMessage(data.assistantMessage)
  if (!assistantMessage) throw malformed('回复内容暂时无法读取，请重试。')
  return { userMessage: normalizeUserMessage(data.userMessage), assistantMessage }
}

function parseJsonObject(raw: string): Record<string, unknown> | null {
  if (!raw) return null
  try {
    const value: unknown = JSON.parse(raw)
    return isRecord(value) ? value : null
  } catch {
    return null
  }
}

function parseSseBlock(block: string): { event: string; data: unknown } | null {
  let event = 'message'
  const dataLines: string[] = []
  for (const line of block.split(/\r?\n/)) {
    if (line.startsWith('event:')) event = line.slice(6).trim()
    else if (line.startsWith('data:')) dataLines.push(line.slice(5).trimStart())
  }
  if (dataLines.length === 0) return null
  return { event, data: parseJsonObject(dataLines.join('\n')) }
}

export async function sendMessageStreamRequest(
  token: string,
  payload: { content: string; clientMessageId: string; mode?: ChatMode },
  options: { onProgress?: (step: ProgressStep) => void } = {},
): Promise<SendMessageResult> {
  const controller = new AbortController()
  const timer = window.setTimeout(() => controller.abort(), SEND_TIMEOUT_MS)
  let response: Response
  try {
    response = await fetch(`${API_BASE_URL}/api/v1/chat/messages`, {
      method: 'POST',
      headers: {
        Accept: 'text/event-stream',
        'Content-Type': 'application/json; charset=utf-8',
        Authorization: `Bearer ${token}`,
      },
      body: JSON.stringify(payload),
      signal: controller.signal,
    })
  } catch (error) {
    window.clearTimeout(timer)
    if (error instanceof DOMException && error.name === 'AbortError') {
      throw new ApiError(0, { error: { code: 'TIMEOUT', message: '等待回复的时间有点久，请稍后重试。' } })
    }
    throw new ApiError(0, { error: { code: 'NETWORK_ERROR', message: '无法连接服务器，请检查网络后重试。' } })
  }
  try {
    if (!response.ok) {
      const body = parseJsonObject(await response.text()) as ApiErrorBody | null
      if (response.status === 401) notifyUnauthorized()
      throw new ApiError(response.status, body ?? undefined, `请求失败（${response.status}）`)
    }
    const contentType = response.headers.get('content-type') ?? ''
    if (!contentType.includes('text/event-stream')) {
      const data = parseJsonObject(await response.text())
      const inner = data && isRecord(data.data) ? data.data : null
      const assistantMessage = inner ? normalizeAssistantMessage(inner.assistantMessage) : null
      if (!inner || !assistantMessage) throw malformed('回复内容暂时无法读取，请重试。')
      return { userMessage: normalizeUserMessage(inner.userMessage), assistantMessage }
    }
    if (!response.body) throw malformed('回复中断了，请重试。')
    const reader = response.body.getReader()
    const decoder = new TextDecoder()
    let buffer = ''
    let final: SendMessageResult | null = null

    function handleBlock(block: string): SendMessageResult | null {
      const event = parseSseBlock(block)
      if (!event) return null
      if (event.event === 'progress' && isRecord(event.data)) {
        const step = normalizeProgressStep(event.data.progress)
        if (step) {
          try { options.onProgress?.(step) } catch { /* UI observer must not abort transport. */ }
        }
      } else if (event.event === 'done' && isRecord(event.data) && isRecord(event.data.data)) {
        const inner = event.data.data
        const assistantMessage = normalizeAssistantMessage(inner.assistantMessage)
        if (!assistantMessage) throw malformed('回复内容暂时无法读取，请重试。')
        return { userMessage: normalizeUserMessage(inner.userMessage), assistantMessage }
      } else if (event.event === 'error') {
        const body = isRecord(event.data) ? event.data as ApiErrorBody : undefined
        throw new ApiError(400, body, '消息处理没有完成，请稍后重试。')
      }
      return null
    }

    while (true) {
      const { value, done } = await reader.read()
      buffer += decoder.decode(value ?? new Uint8Array(), { stream: !done })
      let match = /\r?\n\r?\n/.exec(buffer)
      while (match) {
        const block = buffer.slice(0, match.index)
        buffer = buffer.slice(match.index + match[0].length)
        const result = handleBlock(block)
        if (result) final = result
        match = /\r?\n\r?\n/.exec(buffer)
      }
      if (done) break
    }
    if (buffer.trim()) {
      const result = handleBlock(buffer)
      if (result) final = result
    }
    if (!final) throw malformed('回复中断了，请重试。')
    return final
  } catch (error) {
    if (error instanceof ApiError) throw error
    if (error instanceof DOMException && error.name === 'AbortError') {
      throw new ApiError(0, { error: { code: 'TIMEOUT', message: '等待回复的时间有点久，请稍后重试。' } })
    }
    throw new ApiError(0, { error: { code: 'NETWORK_ERROR', message: '连接中断了，请重试。' } })
  } finally {
    window.clearTimeout(timer)
  }
}

// ---------------------------------------------------------------------------
// 完整记录（聊天内编辑面板）
// ---------------------------------------------------------------------------

export async function fetchRecordRequest(token: string, recordId: string): Promise<RecordDetail> {
  const response = await request<unknown>(`/api/v1/records/${encodeURIComponent(recordId)}`, { token })
  return normalizeRecordDetail(dataOf(response))
}

export interface PatchRecordResult {
  record: RecordFull
  /** 服务端规范化 card；若缺失，由调用方根据 record 合成并保留旧动作。 */
  card: RecordCardProps | null
}

export async function patchRecordRequest(
  token: string,
  recordId: string,
  payload: { expectedVersion: number; changes: Record<string, unknown> },
): Promise<PatchRecordResult> {
  // 与后端 backend-core 实际契约对齐：PATCH body 为扁平字段 {expectedVersion, ...changes}，拒绝多余 changes 包装。
  const response = await request<unknown>(`/api/v1/records/${encodeURIComponent(recordId)}`, {
    method: 'PATCH',
    token,
    body: { expectedVersion: payload.expectedVersion, ...payload.changes },
  })
  const data = recordOf(response)
  const record = normalizeRecordFull(data.record)
  if (!record) throw malformed('保存结果暂时无法读取，请刷新后查看。')
  const card = isRecord(data.card) ? (data.card as unknown as RecordCardProps) : null
  return { record, card }
}

// ---------------------------------------------------------------------------
// 受控动作：撤销、提醒取消、确认 / 取消待确认动作
// ---------------------------------------------------------------------------

export interface AssistantActionPayload {
  action: AssistantActionName
  targetId?: string
  clientActionId: string
  expectedVersion?: number
  confirmId?: string
}

export async function postAssistantActionRequest(
  token: string,
  payload: AssistantActionPayload,
): Promise<Record<string, unknown>> {
  const response = await request<unknown>('/api/v1/assistant-actions', {
    method: 'POST',
    token,
    body: payload,
  })
  const data = dataOf(response)
  return isRecord(data) ? data : {}
}

// ---------------------------------------------------------------------------
// 浏览器推送订阅（Web Push）
// ---------------------------------------------------------------------------

/** 读取推送配置。服务端未启用/配置不完整时返回 enabled=false、publicKey=null，不视为错误。 */
export async function fetchPushConfigRequest(token: string): Promise<PushConfig> {
  const response = await request<unknown>('/api/v1/push/config', { token })
  const data = recordOf(response)
  const publicKey = typeof data.publicKey === 'string' && data.publicKey.trim() ? data.publicKey.trim() : null
  return { enabled: data.enabled === true, publicKey }
}

/** 把浏览器 PushSubscription 的公开字段（endpoint / p256dh / auth / expiresAt）登记到当前账号。 */
export async function subscribePushRequest(
  token: string,
  payload: PushSubscriptionPayload,
): Promise<{ subscribed: boolean }> {
  const response = await request<unknown>('/api/v1/push/subscriptions', {
    method: 'POST',
    token,
    body: payload,
  })
  const data = recordOf(response)
  return { subscribed: data.subscribed === true }
}

/** 退订当前账号下的这个 endpoint。契约兼容只传 {endpoint}；成功返回 unsubscribed（幂等，可能为 false）。 */
export async function unsubscribePushRequest(
  token: string,
  endpoint: string,
): Promise<{ unsubscribed: boolean }> {
  const response = await request<unknown>('/api/v1/push/subscriptions', {
    method: 'DELETE',
    token,
    body: { endpoint },
  })
  const data = recordOf(response)
  return { unsubscribed: data.unsubscribed === true }
}

// ---------------------------------------------------------------------------
// 通知
// ---------------------------------------------------------------------------

export async function fetchNotificationsRequest(token: string, limit = 20): Promise<NotificationFeed> {
  const response = await request<unknown>(`/api/v1/notifications?limit=${limit}`, { token })
  return normalizeNotificationFeed(dataOf(response))
}

export async function markNotificationReadRequest(token: string, id: string): Promise<Record<string, unknown>> {
  const response = await request<unknown>(`/api/v1/notifications/${encodeURIComponent(id)}/read`, {
    method: 'POST',
    token,
  })
  const data = dataOf(response)
  return isRecord(data) ? data : {}
}

export interface NotificationPatchPayload {
  expectedVersion?: number
  changes: { title?: string; deliverOn?: string; localTime?: string }
}

export async function patchNotificationRequest(
  token: string,
  id: string,
  payload: NotificationPatchPayload,
): Promise<NotificationView> {
  const response = await request<unknown>(`/api/v1/notifications/${encodeURIComponent(id)}`, {
    method: 'PATCH',
    token,
    body: payload,
  })
  const data = recordOf(response)
  const notification = normalizeNotification(data.notification)
  if (!notification) throw malformed('提醒更新结果暂时无法读取，请刷新后查看。')
  return notification
}

/** 供通知点击定位聊天消息时使用：payload 中可能的受控引用键。 */
export function referencedMessageIds(payload: Record<string, unknown>): string[] {
  const ids: string[] = []
  for (const key of ['assistantMessageId', 'chatMessageId', 'messageId', 'replyToMessageId']) {
    const value = payload[key]
    if (typeof value === 'string' && value.trim()) ids.push(value.trim())
  }
  return ids
}

/** 读取 payload.blocks（如存在）；块的合法性仍由前端注册表逐块校验。 */
export function payloadBlocks(payload: Record<string, unknown>): RawAssistantBlock[] {
  if (!Array.isArray(payload.blocks)) return []
  const blocks: RawAssistantBlock[] = []
  payload.blocks.forEach((raw: unknown, index: number) => {
    if (!isRecord(raw)) return
    const type = typeof raw.type === 'string' ? raw.type.trim() : ''
    if (!type) return
    const id = typeof raw.id === 'string' && raw.id ? raw.id : `notice-block-${index}-${type}`
    const schemaVersion = typeof raw.schemaVersion === 'number' && Number.isFinite(raw.schemaVersion) ? raw.schemaVersion : undefined
    blocks.push({ id, type, ...(schemaVersion !== undefined ? { schemaVersion } : {}), props: raw.props })
  })
  return blocks
}

// ---------------------------------------------------------------------------
// 周末回顾（站内周报）
// 均为登录后的后台静默请求：失败只进入 hook 的 error 状态，绝不弹全局错误或触发全局登出。
// ---------------------------------------------------------------------------

/** GET /api/v1/weekly-reviews/current：最近一个已结束完整自然周的回顾；空周返回 null。 */
export async function fetchCurrentWeeklyReviewRequest(token: string): Promise<WeeklyReview | null> {
  const response = await request<unknown>('/api/v1/weekly-reviews/current', {
    token,
    silentUnauthorized: true,
  })
  const data = recordOf(response)
  if (data.review === null || data.review === undefined) return null
  const review = normalizeWeeklyReview(data.review)
  if (!review) throw malformed('上周回顾暂时无法读取，请稍后重试。')
  return review
}

/** GET /api/v1/weekly-reviews?limit=…：最近有记录的周（新→旧，可能包含当前周）。 */
export async function fetchWeeklyReviewsRequest(token: string, limit = 12): Promise<WeeklyReview[]> {
  const safeLimit = Number.isFinite(limit) ? Math.min(52, Math.max(1, Math.trunc(limit))) : 12
  const response = await request<unknown>(`/api/v1/weekly-reviews?limit=${safeLimit}`, {
    token,
    silentUnauthorized: true,
  })
  const data = recordOf(response)
  return normalizeWeeklyReviewList(data.reviews)
}

/** POST /api/v1/weekly-reviews/{weekStart}/seen：幂等标记已读，返回含最新 seenAt 的回顾。 */
export async function markWeeklyReviewSeenRequest(token: string, weekStart: string): Promise<WeeklyReview> {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(weekStart)) {
    throw malformed('回顾的日期格式不正确，请稍后重试。')
  }
  const response = await request<unknown>(`/api/v1/weekly-reviews/${encodeURIComponent(weekStart)}/seen`, {
    method: 'POST',
    token,
    silentUnauthorized: true,
  })
  const data = recordOf(response)
  const review = normalizeWeeklyReview(data.review)
  if (!review) throw malformed('回顾的已读状态暂时无法确认，请稍后重试。')
  return review
}

/**
 * POST /api/v1/weekly-reviews/{weekStart}/commentary：生成或读取该周点评（缓存命中时后端不调用模型）。
 * 与周报其它后台请求一致：静默失败、不触发全局登出；非 2xx 由 request 抛 ApiError。
 */
export async function generateWeeklyReviewCommentaryRequest(
  token: string,
  weekStart: string,
): Promise<WeeklyReviewCommentary> {
  if (!/^\d{4}-\d{2}-\d{2}$/.test(weekStart)) {
    throw malformed('回顾的日期格式不正确，请稍后重试。')
  }
  const response = await request<unknown>(
    `/api/v1/weekly-reviews/${encodeURIComponent(weekStart)}/commentary`,
    {
      method: 'POST',
      token,
      silentUnauthorized: true,
      timeoutMs: WEEKLY_COMMENTARY_TIMEOUT_MS,
    },
  )
  const data = recordOf(response)
  const commentary = normalizeWeeklyReviewCommentary(data.commentary)
  if (!commentary) throw malformed('点评暂时无法读取，请稍后重试。')
  return commentary
}

// ---------------------------------------------------------------------------
// 目标（通用目标系统 v1）
// 面板打开时显式拉取；普通失败只进 GoalsSheet 的错误/重试态，不弹全局错误、不影响聊天/通知/回顾
// （401 仍沿用全局登录失效处理）。
// ---------------------------------------------------------------------------

const GOAL_STATUS_FILTERS: readonly GoalStatusFilter[] = ['all', 'active', 'paused', 'achieved', 'abandoned']

/** GET /api/v1/goals?status=all：全部目标（服务端已按 active 优先排序，前端再做一次稳定排序兜底）。 */
export async function fetchGoalsRequest(
  token: string,
  status: GoalStatusFilter = 'all',
): Promise<GoalView[]> {
  const safeStatus: GoalStatusFilter = GOAL_STATUS_FILTERS.includes(status) ? status : 'all'
  const params = new URLSearchParams({ status: safeStatus })
  const response = await request<unknown>(`/api/v1/goals?${params.toString()}`, { token })
  const data = recordOf(response)
  return normalizeGoalList(data.goals)
}

// ---------------------------------------------------------------------------
// 目标 v1.1：记录种类目录 + 新建 / 更新
// 写入失败由 GoalsSheet 的表单 / 操作区展示（message / fields / 409 / 400），不弹全局错误。
// ---------------------------------------------------------------------------

/**
 * GET /api/v1/record-kinds：记录种类目录（目标表单的 kind 选项）。
 * 只保留 code / name / schemaConfig / statsConfig 等展示与单位建议所需字段；
 * 请求失败或目录为空时由表单回退常见种类，不视为致命错误。
 */
export async function fetchRecordKindsRequest(token: string): Promise<RecordKindInfo[]> {
  const response = await request<unknown>('/api/v1/record-kinds', { token })
  const data = recordOf(response)
  if (!Array.isArray(data.kinds)) throw malformed('记录种类暂时无法读取，请稍后重试。')
  const kinds: RecordKindInfo[] = []
  const seen = new Set<string>()
  for (const raw of data.kinds) {
    if (!isRecord(raw)) continue
    const code = typeof raw.code === 'string' ? raw.code.trim() : ''
    if (!code || seen.has(code)) continue
    seen.add(code)
    kinds.push({
      code,
      name: typeof raw.name === 'string' && raw.name.trim() ? raw.name.trim() : code,
      schemaConfig: isRecord(raw.schemaConfig) ? raw.schemaConfig : null,
      statsConfig: isRecord(raw.statsConfig) ? raw.statsConfig : null,
      ...(typeof raw.isBuiltin === 'boolean' ? { isBuiltin: raw.isBuiltin } : {}),
    })
  }
  return kinds
}

/** POST /api/v1/goals：新建目标（服务端固定 active / version 1，返回带进度的 GoalView）。 */
export async function createGoalRequest(token: string, payload: GoalCreatePayload): Promise<GoalView> {
  const response = await request<unknown>('/api/v1/goals', {
    method: 'POST',
    token,
    body: payload,
  })
  const data = recordOf(response)
  const goal = normalizeGoal(data.goal)
  if (!goal) throw malformed('目标保存结果暂时无法读取，请刷新后查看。')
  return goal
}

/** PATCH /api/v1/goals/{id}：扁平字段 + expectedVersion；409 / 400 原样抛出 ApiError 供表单处理。 */
export async function patchGoalRequest(
  token: string,
  goalId: string,
  payload: GoalUpdatePayload,
): Promise<GoalView> {
  const response = await request<unknown>(`/api/v1/goals/${encodeURIComponent(goalId)}`, {
    method: 'PATCH',
    token,
    body: payload,
  })
  const data = recordOf(response)
  const goal = normalizeGoal(data.goal)
  if (!goal) throw malformed('目标更新结果暂时无法读取，请刷新后查看。')
  return goal
}
