import { useCallback, useEffect, useMemo, useRef, useState } from 'react'
import { toast } from 'sonner'
import { createId } from '@/lib/uuid'
import {
  ApiError,
  fetchMessagesRequest,
  fetchRecordRequest,
  patchNotificationRequest,
  patchRecordRequest,
  payloadBlocks,
  postAssistantActionRequest,
  referencedMessageIds,
  sendMessageStreamRequest,
} from '@/lib/api'
import {
  cardFromRecord,
  isRecord,
  normalizeNotification,
  normalizeRecordFull,
} from '@/lib/normalize'
import { readableError } from '@/lib/errors'
import {
  confirmBlockSchema,
  recordCardSchema,
  reminderBlockSchema,
  safeRecordActions,
  safeReminderActions,
  type ConfirmBlockModel,
  type ReminderBlockModel,
} from '@/lib/blocks'
import { formatDateTime } from '@/lib/format'
import type {
  ChatMode,
  ChatMessage,
  ConfirmProps,
  FieldErrors,
  NoticeMessage,
  NotificationView,
  ProgressStep,
  RawAssistantBlock,
  RecordCardProps,
  RecordEditResult,
  RecordFull,
  RecordKindInfo,
  ReminderCardProps,
  ReminderStatus,
  TimelineEntry,
  UserMessage,
} from '@/types'

const PAGE_SIZE = 30

export interface ChatEditorState {
  open: boolean
  recordId: string | null
  loading: boolean
  error: string | null
  record: RecordFull | null
  kind: RecordKindInfo | null
}

export interface ReminderEditChanges {
  title?: string
  deliverOn?: string
  localTime?: string
}

const INITIAL_EDITOR: ChatEditorState = {
  open: false,
  recordId: null,
  loading: false,
  error: null,
  record: null,
  kind: null,
}

const REMINDER_STATUSES: ReminderStatus[] = ['scheduled', 'sent', 'read', 'cancelled', 'failed']
const CONFIRM_STATUSES: ConfirmProps['status'][] = ['pending', 'confirmed', 'cancelled', 'expired', 'executed']

function mapReminderStatus(raw: unknown): ReminderStatus | null {
  return typeof raw === 'string' && (REMINDER_STATUSES as string[]).includes(raw) ? (raw as ReminderStatus) : null
}

function mapConfirmStatus(raw: unknown): ConfirmProps['status'] | null {
  return typeof raw === 'string' && (CONFIRM_STATUSES as string[]).includes(raw) ? (raw as ConfirmProps['status']) : null
}

function sanitizeRecordCard(raw: unknown): RecordCardProps | null {
  const parsed = recordCardSchema.safeParse(raw)
  if (!parsed.success) return null
  const d = parsed.data
  return {
    recordId: d.recordId,
    kind: d.kind,
    title: d.title,
    tags: d.tags ?? [],
    ...(d.tasks && d.tasks.length > 0 ? { tasks: d.tasks } : {}),
    occurredOn: d.occurredOn,
    status: d.status,
    version: d.version,
    actions: safeRecordActions(d.actions, d.status),
    ...(d.primary ? { primary: { value: d.primary.value, unit: d.primary.unit, display: d.primary.display ?? '' } } : {}),
    ...(d.metrics ? { metrics: d.metrics } : {}),
    ...(d.category !== undefined ? { category: d.category } : {}),
    ...(d.updatedAt ? { updatedAt: d.updatedAt } : {}),
    ...(d.createdAt ? { createdAt: d.createdAt } : {}),
    ...(d.kindName || d.kindLabel ? { kindLabel: d.kindName || d.kindLabel } : {}),
    ...(d.content ? { content: d.content } : {}),
  }
}

function sanitizeReminder(raw: ReminderBlockModel): ReminderCardProps {
  return {
    notificationId: raw.notificationId,
    title: raw.title,
    ...(raw.body ? { body: raw.body } : {}),
    deliverAt: raw.deliverAt,
    timezone: raw.timezone,
    displayTime: raw.displayTime ?? '',
    status: raw.status,
    actions: safeReminderActions(raw.actions, raw.status),
    ...(raw.version !== undefined ? { version: raw.version } : {}),
    ...(raw.deliverOn ? { deliverOn: raw.deliverOn } : {}),
    ...(raw.localTime ? { localTime: raw.localTime } : {}),
    ...(raw.updatedAt ? { updatedAt: raw.updatedAt } : {}),
  }
}

function sanitizeConfirm(raw: ConfirmBlockModel): ConfirmProps {
  return {
    confirmId: raw.confirmId,
    title: raw.title,
    summary: raw.summary,
    confirmLabel: raw.confirmLabel,
    cancelLabel: raw.cancelLabel,
    expiresAt: raw.expiresAt,
    status: raw.status,
    ...(raw.message ? { message: raw.message } : {}),
  }
}

function mapFieldErrors(fields?: Record<string, string>): FieldErrors | undefined {
  if (!fields) return undefined
  const allowed = new Set(['title', 'occurredOn', 'localTime', 'category', 'primaryValue', 'primaryUnit', 'data', 'metrics'])
  const out: FieldErrors = {}
  for (const [rawKey, message] of Object.entries(fields)) {
    if (typeof message !== 'string' || !message) continue
    const key = rawKey.replace(/^changes\./, '').replace(/^record\./, '')
    const top = key.split('.')[0].split('[')[0]
    if (allowed.has(top)) {
      if (!out[top]) out[top] = message
    } else {
      out._form = out._form ? `${out._form}；${message}` : message
    }
  }
  return Object.keys(out).length > 0 ? out : undefined
}

function mapReminderFieldErrors(fields?: Record<string, string>): FieldErrors | undefined {
  if (!fields) return undefined
  const allowed = new Set(['title', 'deliverOn', 'localTime', 'timezone', 'deliverAt'])
  const out: FieldErrors = {}
  for (const [rawKey, message] of Object.entries(fields)) {
    if (typeof message !== 'string' || !message) continue
    const key = rawKey.replace(/^changes\./, '')
    const top = key.split('.')[0].split('[')[0]
    if (allowed.has(top)) {
      if (top === 'deliverAt' || top === 'timezone') out.localTime = out.localTime || message
      else if (top === 'deliverOn') out.deliverOn = out.deliverOn || message
      else if (!out[top]) out[top] = message
    } else {
      out._form = out._form ? `${out._form}；${message}` : message
    }
  }
  return Object.keys(out).length > 0 ? out : undefined
}

const FALLBACK_REMINDER_ACTIONS = [
  { name: 'edit_notification', label: '修改时间' },
  { name: 'cancel_notification', label: '取消提醒' },
]

function buildReminderFromNotification(
  notification: NotificationView,
  previous: ReminderBlockModel | undefined,
  fallbackStatus?: ReminderStatus,
): ReminderCardProps | null {
  // 优先使用 payload.blocks 里的规范 reminder_card；否则由 NotificationView 重建。
  for (const raw of payloadBlocks(notification.payload)) {
    if (raw.type !== 'reminder_card') continue
    const parsed = reminderBlockSchema.safeParse(raw.props)
    if (parsed.success && parsed.data.notificationId === notification.id) return sanitizeReminder(parsed.data)
  }
  const status = mapReminderStatus(notification.status) ?? fallbackStatus ?? previous?.status
  if (!status) return null
  const timezone = notification.timezone || previous?.timezone || 'Asia/Shanghai'
  const deliverAt = notification.deliverAt || previous?.deliverAt || ''
  if (!deliverAt) return null
  const displayTime = formatDateTime(deliverAt, timezone) || previous?.displayTime || deliverAt
  const body = notification.body || previous?.body || ''
  const previousActions = previous ? safeReminderActions(previous.actions, 'scheduled') : []
  return {
    notificationId: notification.id,
    title: notification.title || previous?.title || '提醒',
    ...(body ? { body } : {}),
    deliverAt,
    timezone,
    displayTime,
    status,
    actions: status === 'scheduled'
      ? (previousActions.length > 0 ? previousActions : FALLBACK_REMINDER_ACTIONS)
      : [],
    ...(notification.version !== undefined ? { version: notification.version } : previous?.version !== undefined ? { version: previous.version } : {}),
  }
}

export function useChat(token: string | null) {
  const [messages, setMessages] = useState<ChatMessage[]>([])
  const [notices, setNotices] = useState<NoticeMessage[]>([])
  const [loading, setLoading] = useState(Boolean(token))
  const [loadError, setLoadError] = useState<string | null>(null)
  const [hasMore, setHasMore] = useState(false)
  const [nextCursor, setNextCursor] = useState<string | null>(null)
  const [loadingEarlier, setLoadingEarlier] = useState(false)
  const [earlierError, setEarlierError] = useState<string | null>(null)
  const [sending, setSending] = useState(false)
  // 在途请求使用的模式：发送期间用户仍可切换下一条的模式，但状态文案要对应正在进行的这条。
  const [sendingMode, setSendingMode] = useState<ChatMode>('chat')
  const [progress, setProgress] = useState<ProgressStep[]>([])
  const [actingCount, setActingCount] = useState(0)
  const [online, setOnline] = useState(() => (typeof navigator === 'undefined' ? true : navigator.onLine !== false))
  const [editor, setEditor] = useState<ChatEditorState>(INITIAL_EDITOR)
  const [highlight, setHighlight] = useState<{ id: string; nonce: number } | null>(null)

  const initialSeqRef = useRef(0)
  const sendingRef = useRef(false)
  const editorSeqRef = useRef(0)
  const editPromiseRef = useRef<Promise<RecordEditResult> | null>(null)
  const actionPromisesRef = useRef(new Map<string, Promise<{ ok: boolean; message?: string }>>())

  // 通知消息锚定在追加时的最后一条聊天消息之后；之后的新消息与助手回复仍排在它后面。
  const timeline = useMemo<TimelineEntry[]>(() => {
    const byAnchor = new Map<string | null, NoticeMessage[]>()
    for (const notice of notices) {
      const list = byAnchor.get(notice.afterMessageId)
      if (list) list.push(notice)
      else byAnchor.set(notice.afterMessageId, [notice])
    }
    const result: TimelineEntry[] = []
    const leading = byAnchor.get(null)
    if (leading) {
      leading.sort((a, b) => a.appendedAt - b.appendedAt)
      result.push(...leading)
      byAnchor.delete(null)
    }
    for (const message of messages) {
      result.push(message)
      const anchored = byAnchor.get(message.id)
      if (anchored) {
        anchored.sort((a, b) => a.appendedAt - b.appendedAt)
        result.push(...anchored)
        byAnchor.delete(message.id)
      }
    }
    const remaining: NoticeMessage[] = []
    for (const list of byAnchor.values()) remaining.push(...list)
    remaining.sort((a, b) => a.appendedAt - b.appendedAt)
    result.push(...remaining)
    return result
  }, [messages, notices])

  useEffect(() => {
    const goOnline = () => setOnline(true)
    const goOffline = () => setOnline(false)
    window.addEventListener('online', goOnline)
    window.addEventListener('offline', goOffline)
    return () => {
      window.removeEventListener('online', goOnline)
      window.removeEventListener('offline', goOffline)
    }
  }, [])

  // 高亮定位后约 3 秒自动褪去。
  useEffect(() => {
    if (!highlight) return
    const timer = window.setTimeout(() => {
      setHighlight((current) => (current && current.id === highlight.id && current.nonce === highlight.nonce ? null : current))
    }, 3200)
    return () => window.clearTimeout(timer)
  }, [highlight])

  const loadInitial = useCallback(async () => {
    if (!token) return
    const seq = ++initialSeqRef.current
    setLoading(true)
    setLoadError(null)
    try {
      const page = await fetchMessagesRequest(token, { limit: PAGE_SIZE })
      if (seq !== initialSeqRef.current) return
      setMessages(page.messages.map((item) => (item.role === 'user' ? { ...item, delivery: 'sent' as const } : item)))
      setHasMore(page.hasMore)
      setNextCursor(page.nextCursor)
    } catch (error) {
      if (seq !== initialSeqRef.current) return
      setLoadError(readableError(error, '消息暂时没有加载出来，请稍后重试。'))
    } finally {
      if (seq === initialSeqRef.current) setLoading(false)
    }
  }, [token])

  useEffect(() => {
    if (!token) return
    void loadInitial()
    return () => {
      initialSeqRef.current += 1
    }
  }, [token, loadInitial])

  // -------------------------------------------------------------------------
  // 发送 / 失败重试
  // -------------------------------------------------------------------------

  async function performSend(content: string, clientMessageId: string, mode: ChatMode) {
    if (!token) return
    sendingRef.current = true
    setSending(true)
    setSendingMode(mode)
    setProgress([])
    try {
      const result = await sendMessageStreamRequest(token, { content, clientMessageId, mode }, {
        onProgress: (step) => {
          setProgress((prev) => {
            const next = prev.filter((item) => item.key !== step.key)
            next.push(step)
            return next.slice(-8)
          })
        },
      })
      setMessages((prev) => {
        const next = [...prev]
        const index = next.findIndex((item) => item.role === 'user' && (item.clientMessageId === clientMessageId || item.id === `local-${clientMessageId}`))
        const confirmed: UserMessage = result.userMessage
          ? {
              ...result.userMessage,
              delivery: 'sent',
              clientMessageId: result.userMessage.clientMessageId || clientMessageId,
              // 后端回传 mode 时以它为准；未回传时保留本次请求使用的模式。
              mode: result.userMessage.mode ?? mode,
            }
          : { id: `local-${clientMessageId}`, role: 'user', content, clientMessageId, mode, createdAt: new Date().toISOString(), delivery: 'sent' }
        const finalUser: UserMessage = { ...confirmed, content: confirmed.content || content, mode: confirmed.mode ?? mode, delivery: 'sent', error: undefined }
        if (index >= 0) next[index] = finalUser
        else next.push(finalUser)
        if (!next.some((item) => item.id === result.assistantMessage.id)) next.push(result.assistantMessage)
        return next
      })
    } catch (error) {
      const message = readableError(error, '发送没有成功，请重试。')
      setMessages((prev) => prev.map((item) => (
        item.role === 'user' && item.clientMessageId === clientMessageId
          ? { ...item, delivery: 'failed', error: message }
          : item
      )))
    } finally {
      sendingRef.current = false
      setSending(false)
      setProgress([])
    }
  }

  /** 新发送：立刻乐观显示用户气泡，失败保留并允许以同一 clientMessageId 重试。 */
  function send(raw: string, mode: ChatMode = 'chat'): boolean {
    const content = raw.trim()
    if (!content || !token || sendingRef.current) return false
    const clientMessageId = createId()
    const optimistic: UserMessage = {
      id: `local-${clientMessageId}`,
      role: 'user',
      content,
      clientMessageId,
      mode,
      createdAt: new Date().toISOString(),
      delivery: 'sending',
    }
    setMessages((prev) => [...prev, optimistic])
    void performSend(content, clientMessageId, mode)
    return true
  }

  function retryMessage(clientMessageId: string) {
    if (sendingRef.current || !token) return
    const target = messages.find((item) => item.role === 'user' && item.clientMessageId === clientMessageId)
    if (!target || target.role !== 'user' || !target.clientMessageId) return
    if (target.delivery !== 'failed') return
    setMessages((prev) => prev.map((item) => (
      item.role === 'user' && item.clientMessageId === clientMessageId
        ? { ...item, delivery: 'sending', error: undefined }
        : item
    )))
    // 重试必须沿用这条消息自己的模式（即使当前输入框已切到别的模式）。
    void performSend(target.content, target.clientMessageId, target.mode ?? 'chat')
  }

  // -------------------------------------------------------------------------
  // 加载更早历史：合并去重，由界面负责保持滚动位置
  // -------------------------------------------------------------------------

  async function loadEarlier(): Promise<boolean> {
    if (!token || loadingEarlier || !hasMore || loading) return false
    const cursor = nextCursor ?? messages[0]?.id ?? null
    if (!cursor) return false
    setLoadingEarlier(true)
    setEarlierError(null)
    try {
      const page = await fetchMessagesRequest(token, { limit: PAGE_SIZE, before: cursor })
      setMessages((prev) => {
        const ids = new Set(prev.map((item) => item.id))
        const clientIds = new Set(prev.filter((item) => item.role === 'user').map((item) => item.clientMessageId).filter(Boolean))
        const older = page.messages
          .map((item) => (item.role === 'user' ? { ...item, delivery: 'sent' as const } : item))
          .filter((item) => !ids.has(item.id) && !(item.role === 'user' && item.clientMessageId && clientIds.has(item.clientMessageId)))
        return [...older, ...prev]
      })
      setHasMore(page.hasMore)
      setNextCursor(page.nextCursor ?? page.messages[0]?.id ?? null)
      return true
    } catch (error) {
      setEarlierError(readableError(error, '更早的消息暂时没有加载出来，请重试。'))
      return false
    } finally {
      setLoadingEarlier(false)
    }
  }

  // -------------------------------------------------------------------------
  // 通用块更新
  // -------------------------------------------------------------------------

  function patchBlocks(type: string, patch: (block: RawAssistantBlock) => RawAssistantBlock | null) {
    const apply = (blocks: RawAssistantBlock[]) => blocks.map((block) => (block.type === type ? (patch(block) ?? block) : block))
    setMessages((prev) => prev.map((item) => (item.role === 'assistant' ? { ...item, blocks: apply(item.blocks) } : item)))
    setNotices((prev) => prev.map((notice) => ({ ...notice, blocks: apply(notice.blocks) })))
  }

  function applyRecordCards(cards: RecordCardProps[]) {
    if (cards.length === 0) return
    const byId = new Map(cards.map((card) => [card.recordId, card]))
    patchBlocks('record_card', (block) => {
      if (!isRecord(block.props)) return null
      const recordId = typeof block.props.recordId === 'string' ? block.props.recordId : ''
      const next = byId.get(recordId)
      return next ? { ...block, type: 'record_card', schemaVersion: 1, props: next } : null
    })
  }

  function applyReminderCards(cards: ReminderCardProps[]) {
    if (cards.length === 0) return
    const byId = new Map(cards.map((card) => [card.notificationId, card]))
    patchBlocks('reminder_card', (block) => {
      if (!isRecord(block.props)) return null
      const id = typeof block.props.notificationId === 'string' ? block.props.notificationId : ''
      const next = byId.get(id)
      return next ? { ...block, type: 'reminder_card', schemaVersion: 1, props: next } : null
    })
  }

  function applyConfirmProps(confirmId: string, next: ConfirmProps) {
    patchBlocks('confirm', (block) => {
      if (!isRecord(block.props) || block.props.confirmId !== confirmId) return null
      return { ...block, type: 'confirm', schemaVersion: 1, props: next }
    })
  }

  function applyReminderFallback(notificationId: string, status: ReminderStatus) {
    patchBlocks('reminder_card', (block) => {
      if (!isRecord(block.props) || block.props.notificationId !== notificationId) return null
      const parsed = reminderBlockSchema.safeParse({ ...block.props, status, actions: [] })
      if (!parsed.success) return null
      return { ...block, type: 'reminder_card', schemaVersion: 1, props: sanitizeReminder(parsed.data) }
    })
  }

  function extractRecordCards(data: Record<string, unknown>): RecordCardProps[] {
    const raws: unknown[] = []
    // 后端实际契约：data.card（单条）/ data.cards（批量）是规范 RecordCardProps；
    // data.record / data.records 是完整记录（编辑用），只在前者缺失时作为兜底。
    if (isRecord(data.card)) raws.push(data.card)
    if (Array.isArray(data.cards)) raws.push(...data.cards)
    if (isRecord(data.record)) raws.push(data.record)
    if (Array.isArray(data.records)) raws.push(...data.records)
    const cards: RecordCardProps[] = []
    const seen = new Set<string>()
    for (const raw of raws) {
      let card = sanitizeRecordCard(raw)
      if (!card) {
        const full = normalizeRecordFull(raw)
        if (full) card = cardFromRecord(full)
      }
      if (card && !seen.has(card.recordId)) {
        seen.add(card.recordId)
        cards.push(card)
      }
    }
    return cards
  }

  // -------------------------------------------------------------------------
  // 受控动作守卫：同 key 并发点击复用同一 Promise（防双击/重放重复提交）
  // -------------------------------------------------------------------------

  function runGuarded(
    key: string,
    run: () => Promise<{ ok: boolean; message?: string }>,
    onError?: (error: unknown) => { ok: boolean; message?: string } | null,
  ): Promise<{ ok: boolean; message?: string }> {
    const existing = actionPromisesRef.current.get(key)
    if (existing) return existing
    if (!online) return Promise.resolve({ ok: false, message: '当前没有网络，联网后再试。' })
    const promise = (async () => {
      setActingCount((count) => count + 1)
      try {
        return await run()
      } catch (error) {
        const handled = onError?.(error)
        if (handled) return handled
        return { ok: false, message: readableError(error) }
      } finally {
        actionPromisesRef.current.delete(key)
        setActingCount((count) => Math.max(0, count - 1))
      }
    })()
    actionPromisesRef.current.set(key, promise)
    return promise
  }

  // -------------------------------------------------------------------------
  // 单条撤销
  // -------------------------------------------------------------------------

  function voidRecord(recordId: string, expectedVersion: number): Promise<{ ok: boolean; message?: string }> {
    if (!token) return Promise.resolve({ ok: false, message: '请先登录后再撤销记录。' })
    return runGuarded(`void:${recordId}`, async () => {
      const data = await postAssistantActionRequest(token, {
        action: 'void_record',
        targetId: recordId,
        clientActionId: createId(),
        expectedVersion,
      })
      const cards = extractRecordCards(data)
      if (cards.length > 0) {
        applyRecordCards(cards)
      } else {
        // 后端成功但未返回规范卡片时的安全兜底：只把该记录标为已撤销并移除动作。
        const fallback: RecordCardProps = {
          recordId,
          kind: '',
          title: '',
          tags: [],
          occurredOn: '',
          status: 'voided',
          version: expectedVersion + 1,
          actions: [],
          updatedAt: new Date().toISOString(),
        }
        patchBlocks('record_card', (block) => {
          if (!isRecord(block.props) || block.props.recordId !== recordId) return null
          const merged = { ...block.props, status: 'voided', actions: [], version: fallback.version, updatedAt: fallback.updatedAt }
          const parsed = recordCardSchema.safeParse(merged)
          return parsed.success ? { ...block, type: 'record_card', schemaVersion: 1, props: sanitizeRecordCard(parsed.data) ?? merged } : null
        })
      }
      const message = typeof data.message === 'string' && data.message.trim() ? data.message.trim() : '已撤销这条记录。'
      toast.success(message)
      return { ok: true, message }
    })
  }

  // -------------------------------------------------------------------------
  // 聊天内编辑完整记录
  // -------------------------------------------------------------------------

  async function openEditor(recordId: string) {
    if (!token) return
    const seq = ++editorSeqRef.current
    setEditor({ open: true, recordId, loading: true, error: null, record: null, kind: null })
    try {
      const detail = await fetchRecordRequest(token, recordId)
      if (seq !== editorSeqRef.current) return
      setEditor({ open: true, recordId, loading: false, error: null, record: detail.record, kind: detail.kind })
    } catch (error) {
      if (seq !== editorSeqRef.current) return
      setEditor({
        open: true,
        recordId,
        loading: false,
        error: readableError(error, '记录详情暂时没有加载出来，请重试。'),
        record: null,
        kind: null,
      })
    }
  }

  function closeEditor() {
    editorSeqRef.current += 1
    setEditor((prev) => ({ ...prev, open: false }))
  }

  function reloadEditor() {
    if (editor.recordId) void openEditor(editor.recordId)
  }

  function saveRecordEdit(recordId: string, expectedVersion: number, changes: Record<string, unknown>): Promise<RecordEditResult> {
    if (!token) return Promise.resolve({ ok: false, message: '请先登录后再修改记录。' })
    if (editPromiseRef.current) return editPromiseRef.current
    const promise = (async (): Promise<RecordEditResult> => {
      setActingCount((count) => count + 1)
      try {
        const result = await patchRecordRequest(token, recordId, { expectedVersion, changes })
        const card = (result.card ? sanitizeRecordCard(result.card) : null) ?? cardFromRecord(result.record)
        applyRecordCards([card])
        editorSeqRef.current += 1
        setEditor((prev) => (prev.recordId === recordId ? { ...prev, open: false, record: result.record, error: null, loading: false } : prev))
        toast.success('已保存修改。')
        return { ok: true }
      } catch (error) {
        const message = readableError(error, '保存没有成功，请稍后重试。')
        const fieldErrors = error instanceof ApiError ? mapFieldErrors(error.fields) : undefined
        return { ok: false, error: message, ...(fieldErrors ? { fieldErrors } : {}) }
      } finally {
        editPromiseRef.current = null
        setActingCount((count) => Math.max(0, count - 1))
      }
    })()
    editPromiseRef.current = promise
    return promise
  }

  // -------------------------------------------------------------------------
  // 提醒：取消 / 修改
  // -------------------------------------------------------------------------

  function cancelReminder(notificationId: string, previous?: ReminderBlockModel): Promise<{ ok: boolean; message?: string }> {
    if (!token) return Promise.resolve({ ok: false, message: '请先登录后再管理提醒。' })
    return runGuarded(`cancel-reminder:${notificationId}`, async () => {
      const data = await postAssistantActionRequest(token, {
        action: 'cancel_notification',
        targetId: notificationId,
        clientActionId: createId(),
      })
      const notification = isRecord(data.notification) ? normalizeNotification(data.notification) : null
      let next: ReminderCardProps | null = null
      if (notification) next = buildReminderFromNotification(notification, previous, 'cancelled')
      if (!next && isRecord(data.notificationCard)) {
        const parsed = reminderBlockSchema.safeParse(data.notificationCard)
        if (parsed.success) next = sanitizeReminder(parsed.data)
      }
      if (!next) {
        const status = mapReminderStatus(data.status) ?? (notification ? mapReminderStatus(notification.status) : null) ?? 'cancelled'
        applyReminderFallback(notificationId, status)
      } else {
        applyReminderCards([next])
      }
      const message = typeof data.message === 'string' && data.message.trim() ? data.message.trim() : '已取消提醒，到点不会再通知你。'
      if (notification && notification.status !== 'cancelled' && notification.status !== 'sent') {
        toast.message(message)
      } else {
        toast.success(message)
      }
      return { ok: true, message }
    })
  }

  function saveReminderEdit(previous: ReminderBlockModel, changes: ReminderEditChanges): Promise<RecordEditResult> {
    if (!token) return Promise.resolve({ ok: false, message: '请先登录后再修改提醒。' })
    return runGuarded(`edit-reminder:${previous.notificationId}`, async () => {
      try {
        const notification = await patchNotificationRequest(token, previous.notificationId, {
          ...(previous.version !== undefined ? { expectedVersion: previous.version } : {}),
          changes: {
            ...(changes.title !== undefined ? { title: changes.title } : {}),
            ...(changes.deliverOn ? { deliverOn: changes.deliverOn } : {}),
            ...(changes.localTime ? { localTime: changes.localTime } : {}),
          },
        })
        const next = buildReminderFromNotification(notification, previous, 'scheduled')
        if (!next) return { ok: false, message: '提醒已提交，但暂时读不到最新内容，请稍后刷新查看。' }
        applyReminderCards([next])
        toast.success('已修改提醒。')
        return { ok: true }
      } catch (error) {
        const message = readableError(error, '修改提醒没有成功，请稍后重试。')
        const fieldErrors = error instanceof ApiError ? mapReminderFieldErrors(error.fields) : undefined
        return { ok: false, error: message, ...(fieldErrors ? { fieldErrors } : {}) }
      }
    })
  }

  // -------------------------------------------------------------------------
  // 待确认动作：确认 / 取消
  // -------------------------------------------------------------------------

  function confirmAction(
    confirmId: string,
    action: 'confirm' | 'cancel',
    previous?: ConfirmBlockModel,
  ): Promise<{ ok: boolean; message?: string }> {
    if (!token) return Promise.resolve({ ok: false, message: '请先登录后再确认。' })
    return runGuarded(`confirm:${confirmId}:${action}`, async () => {
      const data = await postAssistantActionRequest(token, {
        action: action === 'confirm' ? 'confirm_pending_action' : 'cancel_pending_action',
        confirmId,
        clientActionId: createId(),
      })
      const cards = extractRecordCards(data)
      if (cards.length > 0) applyRecordCards(cards)
      const message = typeof data.message === 'string' && data.message.trim() ? data.message.trim() : undefined
      let next: ConfirmProps | null = null
      if (previous) {
        const candidates: unknown[] = [data.confirm, isRecord(data.block) ? data.block.props : undefined, data.confirmCard]
        for (const raw of candidates) {
          if (!isRecord(raw)) continue
          const parsed = confirmBlockSchema.safeParse(raw)
          if (parsed.success && parsed.data.confirmId === previous.confirmId) {
            next = sanitizeConfirm(parsed.data)
            break
          }
        }
        if (!next) {
          const explicit = mapConfirmStatus(data.status)
          const derived: ConfirmProps['status'] = explicit ?? (action === 'cancel'
            ? 'cancelled'
            : cards.some((card) => card.status === 'voided') ? 'executed' : 'confirmed')
          next = { ...previous, status: derived, ...(message ? { message } : {}) }
        }
      }
      if (next) applyConfirmProps(confirmId, next)
      const finalStatus = next?.status
      const finalMessage = message || (action === 'cancel'
        ? '已取消，这次不会改动任何记录。'
        : finalStatus === 'executed' ? '已确认并完成。' : '已确认。')
      if (finalStatus === 'executed' || finalStatus === 'confirmed') toast.success(finalMessage)
      else toast.message(finalMessage)
      return { ok: true, message: finalMessage }
    }, (error) => {
      // 409 终态：按后端错误码更新同一 confirmId 的卡片，显示可理解结果，不重复执行。
      if (!(error instanceof ApiError) || !previous) return null
      const message = error.message || '这次确认已经无法继续。'
      const code = error.code ?? ''
      if (code === 'CONFIRM_EXPIRED' || code === 'CONFIRM_CANCELLED' || code === 'CONFIRM_ALREADY_PROCESSED') {
        const status: ConfirmProps['status'] = code === 'CONFIRM_EXPIRED' ? 'expired' : code === 'CONFIRM_CANCELLED' ? 'cancelled' : 'executed'
        applyConfirmProps(confirmId, { ...previous, status, message })
        if (status === 'executed') toast.message(message)
        else toast.error(message)
        return { ok: false, message }
      }
      return null
    })
  }

  // -------------------------------------------------------------------------
  // 通知 → 同一聊天时间线
  // -------------------------------------------------------------------------

  function findMessageById(list: TimelineEntry[], id: string): TimelineEntry | null {
    return list.find((item) => item.id === id) ?? null
  }

  function locateReference(list: TimelineEntry[], refs: string[]): string | null {
    if (refs.length === 0) return null
    for (const ref of refs) {
      if (findMessageById(list, ref)) return ref
    }
    for (const item of list) {
      if (!('role' in item) || item.role !== 'assistant') continue
      if (item.replyToMessageId && refs.includes(item.replyToMessageId)) return item.id
    }
    return null
  }

  function pushNotice(notification: NotificationView, afterMessageId: string | null) {
    const blocks = payloadBlocks(notification.payload)
    const createdAt = notification.sentAt || notification.deliverAt || notification.createdAt || new Date().toISOString()
    const appendedAt = Date.now()
    setNotices((prev) => {
      if (prev.some((item) => item.sourceNotificationId === notification.id)) return prev
      return [...prev, {
        kind: 'notice',
        id: `notice-${notification.id}`,
        sourceNotificationId: notification.id,
        title: notification.title || '站内通知',
        body: notification.body,
        createdAt,
        afterMessageId,
        appendedAt,
        unread: notification.status === 'sent',
        blocks,
      }]
    })
  }

  /**
   * 点击通知后调用：优先定位/刷新聊天消息并高亮；无法定位时在同一时间线追加只读站内通知消息。
   * 返回值表示是否定位到了已有消息。
   */
  async function revealNotification(notification: NotificationView): Promise<boolean> {
    if (!token) return false
    const refs = referencedMessageIds(notification.payload)
    let target = locateReference([...messages, ...notices], refs)
    let lastKnownId: string | null = messages[messages.length - 1]?.id ?? null
    if (!target && refs.length > 0) {
      try {
        const page = await fetchMessagesRequest(token, { limit: PAGE_SIZE })
        const latest: ChatMessage[] = page.messages.map((item) => (item.role === 'user' ? { ...item, delivery: 'sent' as const } : item))
        if (latest.length > 0) lastKnownId = latest[latest.length - 1].id
        setMessages((prev) => {
          // 用最新规范消息刷新已有消息；保留本地发送中/失败的乐观气泡；追加新消息。
          const refreshed = prev.map((item) => {
            if (item.role === 'user' && (item.delivery === 'sending' || item.delivery === 'failed')) return item
            const fresh = latest.find((entry) => entry.id === item.id)
            if (!fresh) return item
            // 后端未回传 mode 时，保留本地已记录的发送模式。
            if (fresh.role === 'user' && item.role === 'user' && !fresh.mode && item.mode) {
              return { ...fresh, mode: item.mode }
            }
            return fresh
          })
          const existing = new Set(refreshed.map((item) => item.id))
          return [...refreshed, ...latest.filter((item) => !existing.has(item.id))]
        })
        target = locateReference([...messages, ...notices, ...latest], refs)
      } catch {
        // 刷新失败不阻塞：下面仍会追加通知摘要。
      }
    }
    if (target) {
      setHighlight({ id: target, nonce: Date.now() })
      return true
    }
    pushNotice(notification, lastKnownId)
    return false
  }

  return {
    token,
    timeline,
    messages,
    notices,
    loading,
    loadError,
    hasMore,
    nextCursor,
    loadingEarlier,
    earlierError,
    sending,
    sendingMode,
    progress,
    acting: actingCount > 0,
    online,
    editor,
    highlight,
    reload: loadInitial,
    send,
    retryMessage,
    loadEarlier,
    voidRecord,
    openEditor,
    closeEditor,
    reloadEditor,
    saveRecordEdit,
    cancelReminder,
    saveReminderEdit,
    confirmAction,
    revealNotification,
  }
}

export type ChatController = ReturnType<typeof useChat>
