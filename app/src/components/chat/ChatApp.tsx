import {
  useCallback,
  useEffect,
  useLayoutEffect,
  useRef,
  useState,
} from 'react'
import {
  Bell,
  BellRing,
  CloudOff,
  Dumbbell,
  LoaderCircle,
  LogIn,
  LogOut,
  NotebookTabs,
  ReceiptText,
  RefreshCw,
  Target,
  UserRound,
} from 'lucide-react'
import { toast } from 'sonner'
import { useAuth } from '@/store/AuthContext'
import { useChat } from '@/hooks/useChat'
import { useNotifications } from '@/hooks/useNotifications'
import { usePushNotifications } from '@/hooks/usePushNotifications'
import { useWeeklyReview } from '@/hooks/useWeeklyReview'
import { AuthDialog } from '@/components/AuthDialog'
import { Composer } from '@/components/chat/Composer'
import { MessageItem } from '@/components/chat/MessageItem'
import { ThinkingIndicator } from '@/components/chat/ThinkingIndicator'
import { MobileMenuSheet } from '@/components/chat/MobileMenuSheet'
import { NotificationSheet } from '@/components/chat/NotificationSheet'
import { WeeklyReviewBanner } from '@/components/chat/WeeklyReviewBanner'
import { WeeklyReviewSheet } from '@/components/chat/WeeklyReviewSheet'
import { GoalsSheet } from '@/components/chat/GoalsSheet'
import { RecordEditDialog } from '@/components/chat/RecordEditDialog'
import { ReminderEditDialog } from '@/components/chat/ReminderEditDialog'
import { UndoConfirmDialog } from '@/components/chat/UndoConfirmDialog'
import type {
  AuthSession,
  ChatMode,
  NotificationView,
} from '@/types'
import type { BlockContext, ReminderBlockModel } from '@/lib/blocks'
import { isRecord } from '@/lib/normalize'
import { countActiveGoals } from '@/lib/goals'
import { clampText } from '@/lib/format'
import { cn } from '@/lib/utils'

const EXAMPLES = [
  { text: '今天跑步 30 分钟，5 公里', icon: Dumbbell },
  { text: '午饭花了 35 元', icon: ReceiptText },
  { text: '明晚 9 点提醒我记账', icon: BellRing },
] as const

type UndoRequest =
  | { kind: 'record'; recordId: string; expectedVersion: number; title: string }
  | { kind: 'reminder'; notificationId: string; previous?: ReminderBlockModel; title: string; displayTime?: string }

/**
 * 外层只负责登录弹窗与“登录前输入/点击的待发送内容”。
 * 真正的工作区按 userId 重新挂载：切换账号或退出时不会带上上一账号的任何聊天/通知/草稿。
 */
export function ChatApp() {
  const { session } = useAuth()
  const [authOpen, setAuthOpen] = useState(false)
  const [authMode, setAuthMode] = useState<'login' | 'register'>('login')
  const [pendingIntent, setPendingIntent] = useState<string | null>(null)
  // 当前输入模式由外层保存：登录前后、发送完成后都保持选中（默认聊天）。
  const [mode, setMode] = useState<ChatMode>('chat')

  const requestAuth = useCallback((text?: string, mode: 'login' | 'register' = 'login') => {
    if (typeof text === 'string' && text.trim()) setPendingIntent(text)
    setAuthMode(mode)
    setAuthOpen(true)
  }, [])
  const consumePending = useCallback(() => setPendingIntent(null), [])
  const cancelAuth = useCallback(() => setPendingIntent(null), [])

  return (
    <>
      <ChatWorkspace
        key={session?.user.id ?? 'guest'}
        session={session}
        mode={mode}
        onModeChange={setMode}
        pendingIntent={pendingIntent}
        onConsumePending={consumePending}
        onRequestAuth={requestAuth}
      />
      <AuthDialog
        open={authOpen}
        onOpenChange={setAuthOpen}
        onCancel={cancelAuth}
        initialMode={authMode}
      />
    </>
  )
}

interface ChatWorkspaceProps {
  session: AuthSession | null
  mode: ChatMode
  onModeChange: (mode: ChatMode) => void
  pendingIntent: string | null
  onConsumePending: () => void
  onRequestAuth: (text?: string, mode?: 'login' | 'register') => void
}

function ChatWorkspace({ session, mode, onModeChange, pendingIntent, onConsumePending, onRequestAuth }: ChatWorkspaceProps) {
  const { logout } = useAuth()
  const token = session?.token ?? null
  const chat = useChat(token)
  const notifications = useNotifications(token)
  const push = usePushNotifications(token)
  const weekly = useWeeklyReview(token)
  const refreshNotifications = notifications.refresh
  const refreshPush = push.refresh

  const [draft, setDraft] = useState('')
  const [sheetOpen, setSheetOpen] = useState(false)
  const [weeklyOpen, setWeeklyOpen] = useState(false)
  const [goalsOpen, setGoalsOpen] = useState(false)
  const [menuOpen, setMenuOpen] = useState(false)
  /** 面板成功加载后才知道的进行中目标数；仅用于移动端菜单的可选数量徽标。 */
  const [goalsActiveCount, setGoalsActiveCount] = useState(0)
  const [loggingOut, setLoggingOut] = useState(false)
  const [reminderEditing, setReminderEditing] = useState<ReminderBlockModel | null>(null)
  const [undoRequest, setUndoRequest] = useState<UndoRequest | null>(null)
  const [undoBusy, setUndoBusy] = useState(false)
  const [undoError, setUndoError] = useState<string | null>(null)
  const [atBottom, setAtBottom] = useState(true)
  const [unseenCount, setUnseenCount] = useState(0)

  const scrollRef = useRef<HTMLDivElement>(null)
  const nearBottomRef = useRef(true)
  const lastTimelineIdRef = useRef<string | null>(null)
  const initialScrollDoneRef = useRef(false)
  const forceScrollRef = useRef(false)
  const autoSentRef = useRef(false)
  const preserveRef = useRef<{ prevHeight: number; prevTop: number } | null>(null)
  const undoResolveRef = useRef<((result: { ok: boolean; message?: string }) => void) | null>(null)
  const weeklyTriggerRef = useRef<HTMLButtonElement>(null)
  const goalsTriggerRef = useRef<HTMLButtonElement>(null)
  const menuTriggerRef = useRef<HTMLButtonElement>(null)
  // 菜单关闭后是否把焦点还给页头菜单按钮：Esc / 遮罩 / 关闭按钮为 true；
  // 选择菜单项后焦点交给接下来打开的面板或新的未登录界面，置 false。
  const menuRestoreFocusRef = useRef(true)
  // 本次打开回顾面板期间已经尝试过标记已读的周：失败后不因 refresh 自动反复 POST；再次打开时重试。
  const weeklySeenAttemptRef = useRef<string | null>(null)
  const weeklyCurrent = weekly.current
  const weeklyMarkSeen = weekly.markSeen

  const timeline = chat.timeline
  const timelineLength = timeline.length
  const lastEntry = timeline[timelineLength - 1] ?? null
  const lastId = lastEntry?.id ?? null

  function cardText(id: string, type: 'record_card' | 'reminder_card'): { title: string; displayTime?: string } {
    for (const entry of timeline) {
      if (!('role' in entry) || entry.role !== 'assistant') continue
      for (const block of entry.blocks) {
        if (block.type !== type || !isRecord(block.props)) continue
        if (type === 'record_card' && block.props.recordId === id) {
          return { title: typeof block.props.title === 'string' ? block.props.title : '' }
        }
        if (type === 'reminder_card' && block.props.notificationId === id) {
          return {
            title: typeof block.props.title === 'string' ? block.props.title : '',
            displayTime: typeof block.props.displayTime === 'string' ? block.props.displayTime : undefined,
          }
        }
      }
    }
    return { title: '' }
  }

  function requestUndo(request: UndoRequest): Promise<{ ok: boolean; message?: string }> {
    undoResolveRef.current?.({ ok: false })
    return new Promise((resolve) => {
      undoResolveRef.current = resolve
      setUndoError(null)
      setUndoBusy(false)
      setUndoRequest(request)
    })
  }

  function closeUndoRequest() {
    if (undoBusy) return
    undoResolveRef.current?.({ ok: false })
    undoResolveRef.current = null
    setUndoRequest(null)
    setUndoError(null)
  }

  async function confirmUndoRequest() {
    if (!undoRequest || undoBusy) return
    setUndoBusy(true)
    setUndoError(null)
    const result = undoRequest.kind === 'record'
      ? await chat.voidRecord(undoRequest.recordId, undoRequest.expectedVersion)
      : await chat.cancelReminder(undoRequest.notificationId, undoRequest.previous)
    if (result.ok) {
      undoResolveRef.current?.({ ok: true, message: result.message })
      undoResolveRef.current = null
      setUndoRequest(null)
      setUndoError(null)
      setUndoBusy(false)
      return
    }
    setUndoError(result.message || (undoRequest.kind === 'record' ? '撤销没有成功，请稍后重试。' : '取消提醒没有成功，请稍后重试。'))
    setUndoBusy(false)
  }

  function smoothBehavior(): ScrollBehavior {
    try {
      return window.matchMedia('(prefers-reduced-motion: reduce)').matches ? 'auto' : 'smooth'
    } catch {
      return 'smooth'
    }
  }

  function scrollToBottom(behavior?: ScrollBehavior) {
    const element = scrollRef.current
    if (!element) return
    nearBottomRef.current = true
    setAtBottom(true)
    setUnseenCount(0)
    element.scrollTo({ top: element.scrollHeight, behavior: behavior ?? smoothBehavior() })
  }

  function handleScroll() {
    const element = scrollRef.current
    if (!element) return
    const near = element.scrollHeight - element.scrollTop - element.clientHeight < 140
    nearBottomRef.current = near
    setAtBottom((current) => (current === near ? current : near))
    if (near) setUnseenCount((count) => (count === 0 ? count : 0))
  }

  // 初始加载完成后滚到最近消息；新用户消息/通知到达时滚到底；助手回复仅在用户接近底部时跟随。
  useEffect(() => {
    if (forceScrollRef.current) {
      forceScrollRef.current = false
      lastTimelineIdRef.current = lastId
      scrollToBottom()
      return
    }
    if (lastId === lastTimelineIdRef.current) return
    lastTimelineIdRef.current = lastId
    if (!lastEntry || chat.highlight) return
    if (!initialScrollDoneRef.current) {
      initialScrollDoneRef.current = true
      const element = scrollRef.current
      if (element) element.scrollTop = element.scrollHeight
      nearBottomRef.current = true
      return
    }
    if ('kind' in lastEntry) {
      scrollToBottom()
      return
    }
    if (lastEntry.role === 'user') {
      if (lastEntry.delivery === 'sending') {
        scrollToBottom()
        return
      }
      return
    }
    if (lastEntry.role === 'assistant') {
      if (nearBottomRef.current) scrollToBottom()
      else setUnseenCount((count) => count + 1)
    }
    // scrollToBottom 只读写 ref 与滚动容器，不参与依赖比较。
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [timeline, chat.highlight])

  // 通知定位到某条消息时：滚动到该消息并短暂高亮。
  useEffect(() => {
    if (!chat.highlight) return
    const container = scrollRef.current
    if (!container) return
    const target = container.querySelector<HTMLElement>(`[data-timeline-id="${CSS.escape(chat.highlight.id)}"]`)
    target?.scrollIntoView({ block: 'center', behavior: smoothBehavior() })
  }, [chat.highlight, timeline])

  // 加载更早历史后恢复阅读位置（不跳回底部）。
  useLayoutEffect(() => {
    const preserve = preserveRef.current
    const element = scrollRef.current
    if (!preserve || !element) return
    preserveRef.current = null
    element.scrollTop = preserve.prevTop + (element.scrollHeight - preserve.prevHeight)
  }, [chat.messages])

  // 登录成功后，自动发送登录前输入/点击的那句话。
  useEffect(() => {
    if (!token || chat.loading || !pendingIntent || autoSentRef.current) return
    autoSentRef.current = true
    const text = pendingIntent
    onConsumePending()
    setDraft('')
    forceScrollRef.current = true
    nearBottomRef.current = true
    chat.send(text, mode)
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [token, chat.loading, pendingIntent, mode, onConsumePending])

  function submitText(raw: string, options: { clearDraft: boolean }) {
    const text = raw.trim()
    if (!text) return
    if (!session) {
      setDraft(raw)
      onRequestAuth(text, 'login')
      return
    }
    if (chat.sending) return
    forceScrollRef.current = true
    nearBottomRef.current = true
    const accepted = chat.send(text, mode)
    if (accepted && options.clearDraft) setDraft('')
    if (!accepted) forceScrollRef.current = false
  }

  function handleExample(text: string) {
    if (!session) {
      setDraft(text)
      onRequestAuth(text, 'login')
      return
    }
    // 直接发送示例；保留用户自己在输入框里打了一半的草稿。
    submitText(text, { clearDraft: false })
  }

  function handleComposerSend(raw: string) {
    submitText(raw, { clearDraft: true })
  }

  function handleRetry(clientMessageId: string) {
    if (chat.sending || !chat.online) return
    forceScrollRef.current = true
    nearBottomRef.current = true
    scrollToBottom()
    chat.retryMessage(clientMessageId)
  }

  async function handleLoadEarlier() {
    if (chat.loadingEarlier) return
    const element = scrollRef.current
    if (!element) return
    const preserve = { prevHeight: element.scrollHeight, prevTop: element.scrollTop }
    preserveRef.current = preserve
    const ok = await chat.loadEarlier()
    if (!ok) {
      if (preserveRef.current === preserve) preserveRef.current = null
      return
    }
    window.setTimeout(() => {
      if (preserveRef.current === preserve) preserveRef.current = null
    }, 500)
  }

  function handleSuggestion(prompt: string) {
    if (chat.sending || chat.acting || !chat.online) return
    if (!session) {
      setDraft(prompt)
      onRequestAuth(prompt, 'login')
      return
    }
    forceScrollRef.current = true
    nearBottomRef.current = true
    const accepted = chat.send(prompt, mode)
    if (!accepted) forceScrollRef.current = false
  }

  function openWeekly() {
    menuRestoreFocusRef.current = false
    setMenuOpen(false)
    setSheetOpen(false)
    setGoalsOpen(false)
    setWeeklyOpen(true)
    weeklySeenAttemptRef.current = null
    // 打开面板时同时刷新 current 与往期（跨周后上一周要立刻进入往期）。
    void weekly.refresh()
  }

  function openMenu() {
    // 菜单、通知面板、回顾面板不同时打开：打开菜单前先收起其他面板。
    menuRestoreFocusRef.current = true
    setSheetOpen(false)
    setWeeklyOpen(false)
    setGoalsOpen(false)
    setMenuOpen(true)
  }

  // 目标面板：与菜单 / 通知 / 回顾互斥；打开即由 GoalsSheet 拉取全部目标。
  function openGoals() {
    menuRestoreFocusRef.current = false
    setMenuOpen(false)
    setSheetOpen(false)
    setWeeklyOpen(false)
    setGoalsOpen(true)
  }

  // 页头通知铃铛与移动端菜单共用：收起回顾 / 目标 / 菜单，再打开通知面板并刷新通知与浏览器提醒状态。
  function openNotifications() {
    menuRestoreFocusRef.current = false
    setMenuOpen(false)
    setWeeklyOpen(false)
    setGoalsOpen(false)
    setSheetOpen(true)
    void notifications.refresh()
    void push.refresh()
  }

  function handleLogoutFromMenu() {
    // 先关菜单再走现有退出流程；退出后工作区按 guest 重新挂载，菜单与登录态一并清空。
    menuRestoreFocusRef.current = false
    setMenuOpen(false)
    void handleLogout()
  }

  // 用户显式刷新/重试：清掉本次打开的已读重试防抖，刷新成功后若当前回顾仍未读会重新尝试标记。
  // 轮询/自动刷新不经过这里，避免已读失败后后台反复 POST。
  function handleWeeklyRefresh() {
    weeklySeenAttemptRef.current = null
    return weekly.refresh()
  }

  function handleWeeklyOpenChange(next: boolean) {
    setWeeklyOpen(next)
  }

  // 打开即标记已读：只有当前回顾未读时才 POST；成功后 current.seenAt 更新 → Banner 收起、页头未读点消失。
  // 失败时保持未读、面板照常可读；本次打开不自动重试，关闭再打开（或点面板里的「再试一次」）会重试。
  useEffect(() => {
    if (!weeklyOpen) {
      weeklySeenAttemptRef.current = null
      return
    }
    if (!weeklyCurrent || weeklyCurrent.seenAt) return
    if (weeklySeenAttemptRef.current === weeklyCurrent.weekStart) return
    weeklySeenAttemptRef.current = weeklyCurrent.weekStart
    void weeklyMarkSeen(weeklyCurrent.weekStart)
  }, [weeklyOpen, weeklyCurrent, weeklyMarkSeen])

  // Service Worker 在 notificationclick 里聚焦已有窗口后 postMessage；这里打开通知面板并刷新。
  // 只承诺“回到通知列表”，不承诺精确定位到某条聊天消息。
  useEffect(() => {
    if (!token) return
    const container = typeof navigator !== 'undefined' ? navigator.serviceWorker : undefined
    if (!container || typeof container.addEventListener !== 'function') return
    const onServiceWorkerMessage = (event: MessageEvent) => {
      const data: unknown = event.data
      if (!isRecord(data) || typeof data.type !== 'string') return
      if (data.type === 'yicun:notification-click') {
        // 通知面板与回顾 / 目标面板、移动端菜单互斥，避免两个 Sheet 同时打开。
        menuRestoreFocusRef.current = false
        setMenuOpen(false)
        setWeeklyOpen(false)
        setGoalsOpen(false)
        setSheetOpen(true)
        void refreshNotifications()
        void refreshPush()
      } else if (data.type === 'yicun:push-subscription-change') {
        // 浏览器轮换了 push subscription：重新读取并同步到当前账号。
        void refreshPush()
      }
    }
    container.addEventListener('message', onServiceWorkerMessage)
    return () => container.removeEventListener('message', onServiceWorkerMessage)
  }, [token, refreshNotifications, refreshPush])

  async function handleLogout() {
    if (loggingOut) return
    // 退出重置：先收起所有面板与本地目标徽标；工作区随后按 guest 重新挂载，状态彻底清空。
    setMenuOpen(false)
    setSheetOpen(false)
    setWeeklyOpen(false)
    setGoalsOpen(false)
    setGoalsActiveCount(0)
    setLoggingOut(true)
    try {
      // 显式退出：在清 token 前 best-effort 退订（本机退订 + DELETE endpoint）。
      // 最多等 2.5 秒，避免网络慢时把用户卡在登录态；超时后请求仍会用已捕获的 token 继续。
      // 401 过期/自动登出不走这里，本地 subscription 会保留，下次登录重新同步。
      const pending = push.unsubscribe({ silent: true }).catch(() => ({ ok: false as const }))
      const timeout = new Promise<{ ok: boolean }>((resolve) => {
        window.setTimeout(() => resolve({ ok: false }), 2_500)
      })
      await Promise.race([pending, timeout])
    } finally {
      setLoggingOut(false)
    }
    // 退出后回到默认聊天模式，避免下一位登录用户沿用上一个账号的「感想」选择。
    onModeChange('chat')
    logout()
    toast.success('已退出登录。')
  }

  async function handleOpenNotification(notification: NotificationView) {
    setWeeklyOpen(false)
    setGoalsOpen(false)
    setSheetOpen(false)
    const located = await chat.revealNotification(notification)
    if (located) {
      const body = notification.body.trim()
      toast.message(notification.title, {
        description: body ? clampText(body, 96) : '已回到聊天，相关记录已为你定位。',
      })
    }
  }

  const ctx: BlockContext = {
    token,
    disabled: chat.sending || chat.acting || !chat.online || chat.loading,
    onVoidRecord: (recordId, expectedVersion) => requestUndo({
      kind: 'record',
      recordId,
      expectedVersion,
      title: cardText(recordId, 'record_card').title,
    }),
    onEditRecord: (recordId) => { void chat.openEditor(recordId) },
    onCancelReminder: (notificationId, previous) => {
      const meta = cardText(notificationId, 'reminder_card')
      return requestUndo({
        kind: 'reminder',
        notificationId,
        previous,
        title: meta.title || previous?.title || '',
        displayTime: meta.displayTime || previous?.displayTime,
      })
    },
    onEditReminder: (props) => setReminderEditing(props),
    onConfirmAction: async (confirmId, action, previous) => chat.confirmAction(confirmId, action, previous),
    onSuggestion: handleSuggestion,
  }

  const unreadCount = notifications.unreadCount
  const hasMenuUnread = weekly.hasUnread || unreadCount > 0
  const hasMessages = chat.messages.length > 0
  const showEmpty = !chat.loading && !chat.loadError && timelineLength === 0
  const showInitialLoading = Boolean(token) && chat.loading && timelineLength === 0
  const showInitialError = Boolean(token) && !chat.loading && Boolean(chat.loadError) && timelineLength === 0

  return (
    <div className="relative mx-auto flex h-dvh w-full max-w-[860px] flex-col overflow-hidden">
      <header className="header-fade relative z-20 shrink-0 border-b border-[var(--line-soft)]">
        <div className="flex min-h-[50px] w-full items-center justify-between gap-2 px-3.5 pb-1 pt-[calc(env(safe-area-inset-top,0px)+5px)] sm:px-5">
          <div className="flex min-w-0 shrink-0 items-center">
            <h1 className="brand-wordmark font-display text-[21px] font-semibold leading-none tracking-[0.06em] text-[var(--foreground)]">
              一寸
            </h1>
          </div>

          <div className="flex min-w-0 shrink-0 items-center gap-0.5 sm:gap-1.5">
            {session ? (
              <>
                {/* ≥640px：保留原有桌面快捷入口；<640px 整组隐藏，不可见也不可聚焦。 */}
                <div className="hidden min-w-0 shrink-0 items-center gap-0.5 sm:flex sm:gap-1.5">
                  <button
                    ref={weeklyTriggerRef}
                    type="button"
                    data-testid="weekly-review-trigger"
                    data-unread={weekly.hasUnread ? 'true' : 'false'}
                    onClick={openWeekly}
                    aria-label={weekly.hasUnread ? '回顾，有未读的上周回顾' : '回顾'}
                    aria-haspopup="dialog"
                    title="回顾"
                    className="relative inline-flex min-h-11 shrink-0 items-center justify-center gap-1.5 rounded-full px-2.5 text-[13px] font-medium text-[var(--ink-600)] transition-colors hover:bg-[var(--nav-hover)] hover:text-[var(--foreground)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] sm:px-3"
                  >
                    <NotebookTabs className="size-[18px]" aria-hidden="true" />
                    <span className="hidden sm:inline">回顾</span>
                    {weekly.hasUnread && (
                      <span
                        data-testid="weekly-review-unread-dot"
                        aria-hidden="true"
                        className="weekly-unread-dot absolute right-1 top-1.5 size-2 rounded-full"
                      />
                    )}
                  </button>
                  <button
                    ref={goalsTriggerRef}
                    type="button"
                    data-testid="goals-trigger"
                    onClick={openGoals}
                    aria-label="目标"
                    aria-haspopup="dialog"
                    title="目标"
                    className="relative inline-flex min-h-11 shrink-0 items-center justify-center gap-1.5 rounded-full px-2.5 text-[13px] font-medium text-[var(--ink-600)] transition-colors hover:bg-[var(--nav-hover)] hover:text-[var(--foreground)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] sm:px-3"
                  >
                    <Target className="size-[18px]" aria-hidden="true" />
                    <span className="hidden sm:inline">目标</span>
                  </button>
                  <button
                    type="button"
                    onClick={openNotifications}
                    aria-label={unreadCount > 0 ? `通知，${unreadCount} 条未读` : '通知，没有未读'}
                    aria-haspopup="dialog"
                    title="通知"
                    className="relative grid size-11 shrink-0 place-items-center rounded-full text-[var(--ink-600)] transition-colors hover:bg-[var(--nav-hover)] hover:text-[var(--foreground)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
                  >
                    <Bell className="size-[19px]" aria-hidden="true" />
                    {unreadCount > 0 && (
                      <span
                        key={unreadCount}
                        aria-hidden="true"
                        className="badge-pop absolute right-0 top-0.5 grid h-[18px] min-w-[18px] place-items-center rounded-full bg-[var(--clay-600)] px-1 text-[10px] font-semibold leading-none text-[var(--paper-50)] shadow-[0_0_0_2px_var(--background)]"
                      >
                        {unreadCount > 99 ? '99+' : unreadCount}
                      </span>
                    )}
                  </button>
                  <span
                    className="inline-flex min-h-11 min-w-0 max-w-[4.2rem] items-center gap-1 rounded-full px-1 text-[13px] text-[var(--ink-600)] sm:max-w-[12rem] sm:px-2"
                    title={`当前账号：${session.user.displayName}（@${session.user.username}）`}
                    aria-label={`当前账号：${session.user.displayName}（@${session.user.username}）`}
                  >
                    <UserRound className="size-3.5 shrink-0" aria-hidden="true" />
                    <span className="truncate font-medium text-[var(--ink-900)]">{session.user.displayName}</span>
                  </span>
                  <button
                    type="button"
                    onClick={() => { void handleLogout() }}
                    disabled={loggingOut}
                    aria-busy={loggingOut || undefined}
                    aria-label="退出登录"
                    title="退出登录"
                    className="inline-flex min-h-11 shrink-0 items-center gap-1 rounded-full px-2 text-[13px] font-medium text-[var(--ink-600)] transition-colors hover:bg-[var(--nav-hover)] hover:text-[var(--danger)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] disabled:pointer-events-none disabled:opacity-50 sm:px-2.5"
                  >
                    <LogOut className="size-4" aria-hidden="true" />
                    <span>退出</span>
                  </button>
                </div>
                {/* <640px：页头唯一入口；有未读回顾或未读通知时带小圆点。 */}
                <button
                  ref={menuTriggerRef}
                  type="button"
                  data-testid="mobile-menu-trigger"
                  data-unread={hasMenuUnread ? 'true' : 'false'}
                  onClick={openMenu}
                  aria-label={hasMenuUnread ? '打开菜单，有未读内容' : '打开菜单'}
                  aria-haspopup="dialog"
                  aria-expanded={menuOpen}
                  title="菜单"
                  className="relative grid size-11 shrink-0 place-items-center rounded-full text-[var(--ink-600)] transition-colors hover:bg-[var(--nav-hover)] hover:text-[var(--foreground)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] sm:hidden"
                >
                  <UserRound className="size-[20px]" aria-hidden="true" />
                  {hasMenuUnread && (
                    <span
                      data-testid="mobile-menu-unread-dot"
                      aria-hidden="true"
                      className="weekly-unread-dot absolute right-1.5 top-1.5 size-2 rounded-full"
                    />
                  )}
                </button>
              </>
            ) : (
              <button
                type="button"
                onClick={() => onRequestAuth(undefined, 'login')}
                aria-label="登录或注册"
                className="inline-flex min-h-11 shrink-0 items-center gap-1.5 rounded-full bg-[var(--primary)] px-4 text-[13px] font-medium text-[var(--primary-foreground)] shadow-[0_10px_20px_-14px_oklch(30%_0.07_155/0.8)] transition-all duration-200 hover:bg-[var(--leaf-700)] active:scale-[0.97] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--background)]"
              >
                <LogIn className="size-4" aria-hidden="true" />
                登录
              </button>
            )}
          </div>
        </div>
      </header>

      {session && weekly.current && !weekly.current.seenAt && (
        <WeeklyReviewBanner review={weekly.current} onOpen={openWeekly} />
      )}

      <div
        ref={scrollRef}
        onScroll={handleScroll}
        tabIndex={-1}
        role="log"
        aria-label="与一寸的聊天记录"
        aria-live="polite"
        aria-relevant="additions text"
        className="chat-scroll relative min-h-0 flex-1 overflow-y-auto overflow-x-hidden focus:outline-none"
      >
        <div className="mx-auto flex min-h-full w-full flex-col px-3.5 pb-4 pt-3 sm:px-6 sm:pb-6 sm:pt-5">
          {!session && (
            <WelcomeState
              authenticated={false}
              onExample={handleExample}
              onRequestAuth={() => onRequestAuth(undefined, 'login')}
            />
          )}

          {session && showInitialLoading && <HistorySkeleton />}

          {session && showInitialError && (
            <div className="flex flex-1 items-center justify-center px-2 py-10">
              <div role="alert" className="paper-card flex w-full max-w-[400px] flex-col items-center gap-3 px-6 py-8 text-center">
                <span aria-hidden="true" className="grid size-12 place-items-center rounded-full bg-[var(--danger-soft)] text-[var(--danger)]">
                  <CloudOff className="size-5" />
                </span>
                <p className="font-display text-[21px] font-semibold leading-snug text-[var(--foreground)]">聊天记录暂时没有加载出来</p>
                <p className="break-words text-[13px] leading-6 text-[var(--ink-600)]">
                  {chat.loadError || '可能是网络不太稳，稍后再试一次。'}
                </p>
                <button
                  type="button"
                  onClick={() => { void chat.reload() }}
                  className="mt-1 inline-flex min-h-11 items-center justify-center gap-1.5 rounded-full bg-[var(--primary)] px-5 text-sm font-medium text-[var(--primary-foreground)] transition-all hover:bg-[var(--leaf-700)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--surface)]"
                >
                  <RefreshCw className="size-3.5" aria-hidden="true" />
                  重新加载
                </button>
              </div>
            </div>
          )}

          {session && !chat.loading && !showInitialError && (
            <>
              {(hasMessages || chat.hasMore || chat.loadingEarlier || chat.earlierError) && timelineLength > 0 && (
                <div className="mb-5 flex flex-col items-center gap-2">
                  {chat.earlierError ? (
                    <div role="alert" className="flex max-w-full flex-wrap items-center justify-center gap-x-3 gap-y-1.5 rounded-[14px] bg-[var(--danger-soft)] px-3.5 py-2 text-xs leading-5 text-[var(--danger)]">
                      <span className="min-w-0 break-words">更早的消息没有加载出来：{chat.earlierError}</span>
                      <button
                        type="button"
                        onClick={() => { void handleLoadEarlier() }}
                        disabled={chat.loadingEarlier}
                        className="inline-flex min-h-11 shrink-0 items-center gap-1 rounded-full bg-[var(--surface)] px-3.5 text-xs font-medium text-[var(--danger)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--danger)] disabled:opacity-50"
                      >
                        <RotateIcon spinning={chat.loadingEarlier} />
                        重试
                      </button>
                    </div>
                  ) : chat.hasMore ? (
                    <button
                      type="button"
                      onClick={() => { void handleLoadEarlier() }}
                      disabled={chat.loadingEarlier || chat.loading}
                      aria-busy={chat.loadingEarlier || undefined}
                      className="inline-flex min-h-11 items-center justify-center gap-1.5 rounded-full border border-[var(--line)] bg-[var(--surface)]/80 px-4 text-xs font-medium text-[var(--ink-600)] backdrop-blur-sm transition-all hover:border-[var(--line-strong)] hover:bg-[var(--surface)] hover:text-[var(--foreground)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--background)] disabled:pointer-events-none disabled:opacity-55"
                    >
                      {chat.loadingEarlier
                        ? <LoaderCircle className="size-3.5 animate-spin" aria-hidden="true" />
                        : <RefreshCw className="size-3.5" aria-hidden="true" />}
                      {chat.loadingEarlier ? '正在加载更早的消息…' : '加载更早的消息'}
                    </button>
                  ) : (
                    <span className="inline-flex items-center gap-2 text-[11px] leading-5 tracking-[0.06em] text-[var(--ink-500)]">
                      <span aria-hidden="true" className="h-px w-8 bg-[var(--line)]" />
                      已经翻到最早的一页了
                      <span aria-hidden="true" className="h-px w-8 bg-[var(--line)]" />
                    </span>
                  )}
                </div>
              )}

              {showEmpty && (
                <WelcomeState
                  authenticated={Boolean(session)}
                  onExample={handleExample}
                />
              )}

              {timelineLength > 0 && (
                <div className="flex flex-col gap-4 sm:gap-5">
                  {timeline.map((entry) => (
                    <MessageItem
                      key={entry.id}
                      entry={entry}
                      ctx={ctx}
                      highlighted={chat.highlight?.id === entry.id}
                      onRetry={handleRetry}
                    />
                  ))}
                  {chat.sending && <ThinkingIndicator steps={chat.progress} />}
                </div>
              )}
            </>
          )}
        </div>
      </div>

      <div className="composer-dock relative z-20 shrink-0">
        {!atBottom && (
          <div className="pointer-events-none absolute inset-x-0 -top-14 flex justify-center px-4">
            <button
              type="button"
              onClick={() => scrollToBottom()}
              className="pointer-events-auto inline-flex min-h-11 items-center gap-1.5 rounded-full border border-[var(--line)] bg-[var(--surface-raised)]/95 px-4 text-xs font-medium text-[var(--leaf-700)] shadow-[var(--shadow-soft)] backdrop-blur-md transition-all hover:-translate-y-px hover:border-[var(--line-strong)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
            >
              {unseenCount > 0 ? (
                <>
                  <BellRing className="size-3.5" aria-hidden="true" />
                  有 {unseenCount} 条新回复 · 回到最新
                </>
              ) : (
                <>
                  <span aria-hidden="true">↓</span>
                  回到最新
                </>
              )}
            </button>
          </div>
        )}
        <Composer
          value={draft}
          onChange={setDraft}
          onSend={handleComposerSend}
          sending={chat.sending}
          sendingMode={chat.sendingMode}
          online={chat.online}
          authenticated={Boolean(session)}
          mode={mode}
          onModeChange={onModeChange}
        />
      </div>

      {session && (
        <>
          <MobileMenuSheet
            open={menuOpen}
            onOpenChange={setMenuOpen}
            user={session.user}
            weeklyUnread={weekly.hasUnread}
            goalsActiveCount={goalsActiveCount}
            notificationUnreadCount={unreadCount}
            loggingOut={loggingOut}
            onOpenWeekly={openWeekly}
            onOpenGoals={openGoals}
            onOpenNotifications={openNotifications}
            onLogout={handleLogoutFromMenu}
            onRestoreFocus={() => {
              if (menuRestoreFocusRef.current) menuTriggerRef.current?.focus({ preventScroll: true })
            }}
          />
          <NotificationSheet
            open={sheetOpen}
            onOpenChange={setSheetOpen}
            notifications={notifications.notifications}
            unreadCount={unreadCount}
            loading={notifications.loading}
            refreshing={notifications.refreshing}
            loaded={notifications.loaded}
            error={notifications.error}
            onRefresh={notifications.refresh}
            onRead={notifications.markRead}
            onOpenNotification={handleOpenNotification}
            push={push}
          />
          <WeeklyReviewSheet
            open={weeklyOpen}
            onOpenChange={handleWeeklyOpenChange}
            weekly={weekly}
            onRefresh={handleWeeklyRefresh}
            onRestoreFocus={() => {
              // ≥640px 回焦桌面「回顾」入口；<640px 桌面入口隐藏，回焦页头唯一的菜单按钮。
              const desktop = typeof window !== 'undefined'
                && typeof window.matchMedia === 'function'
                && window.matchMedia('(min-width: 640px)').matches
              if (desktop) weeklyTriggerRef.current?.focus({ preventScroll: true })
              else menuTriggerRef.current?.focus({ preventScroll: true })
            }}
          />
          <GoalsSheet
            open={goalsOpen}
            onOpenChange={setGoalsOpen}
            token={token}
            onGoalsLoaded={(list) => setGoalsActiveCount(countActiveGoals(list))}
            onRestoreFocus={() => {
              // ≥640px 回焦桌面「目标」入口；<640px 回焦页头菜单按钮（桌面入口隐藏）。
              const desktop = typeof window !== 'undefined'
                && typeof window.matchMedia === 'function'
                && window.matchMedia('(min-width: 640px)').matches
              if (desktop) goalsTriggerRef.current?.focus({ preventScroll: true })
              else menuTriggerRef.current?.focus({ preventScroll: true })
            }}
          />
        </>
      )}

      <RecordEditDialog
        editor={chat.editor}
        online={chat.online}
        onClose={chat.closeEditor}
        onReload={chat.reloadEditor}
        onSave={chat.saveRecordEdit}
      />

      <ReminderEditDialog
        reminder={reminderEditing}
        online={chat.online}
        onClose={() => setReminderEditing(null)}
        onSubmit={async (previous, changes) => {
          const result = await chat.saveReminderEdit(previous, changes)
          if (result.ok) setReminderEditing(null)
          return result
        }}
      />

      <UndoConfirmDialog
        open={undoRequest !== null}
        kind={undoRequest?.kind ?? 'record'}
        title={undoRequest?.title ?? ''}
        displayTime={undoRequest?.kind === 'reminder' ? undoRequest.displayTime : undefined}
        busy={undoBusy}
        error={undoError}
        onClose={closeUndoRequest}
        onConfirm={() => { void confirmUndoRequest() }}
      />
    </div>
  )
}

function RotateIcon({ spinning }: { spinning: boolean }) {
  return <RefreshCw className={cn('size-3.5', spinning && 'animate-spin')} aria-hidden="true" />
}

function HistorySkeleton() {
  return (
    <div role="status" aria-live="polite" className="flex flex-1 flex-col gap-6 py-2">
      <span className="sr-only">正在翻开你的聊天记录…</span>
      <div className="flex items-start gap-2.5">
        <span aria-hidden="true" className="leaf-seal grid size-8 shrink-0 place-items-center rounded-full opacity-70">
          <span className="font-display text-[15px] font-semibold leading-none text-[var(--paper-50)]">寸</span>
        </span>
        <div className="min-w-0 flex-1 sm:max-w-[560px]">
          <div className="h-3.5 w-2/3 animate-pulse rounded-full bg-[var(--paper-200)] motion-reduce:animate-none" />
          <div className="mt-2.5 h-3 w-1/2 animate-pulse rounded-full bg-[var(--paper-100)] motion-reduce:animate-none" />
        </div>
      </div>
      <div className="flex justify-end">
        <div className="h-11 w-1/2 animate-pulse rounded-[22px] rounded-br-[7px] bg-[var(--leaf-100)]/80 motion-reduce:animate-none" />
      </div>
      <div className="flex items-start gap-2.5">
        <span aria-hidden="true" className="leaf-seal grid size-8 shrink-0 place-items-center rounded-full opacity-70">
          <span className="font-display text-[15px] font-semibold leading-none text-[var(--paper-50)]">寸</span>
        </span>
        <div className="paper-card min-w-0 flex-1 motion-reduce:animate-none sm:max-w-[620px]">
          <div className="animate-pulse px-4 py-5 motion-reduce:animate-none">
            <div className="h-3 w-1/3 rounded-full bg-[var(--paper-200)]" />
            <div className="mt-4 h-5 w-3/5 rounded-full bg-[var(--paper-100)]" />
            <div className="mt-4 h-16 w-full rounded-[14px] bg-[var(--paper-100)]/80" />
          </div>
        </div>
      </div>
    </div>
  )
}

function WelcomeState({
  authenticated,
  onExample,
  onRequestAuth,
}: {
  authenticated: boolean
  onExample: (text: string) => void
  onRequestAuth?: () => void
}) {
  return (
    <div className="flex flex-1 flex-col items-center justify-center px-1 py-6 text-center sm:py-10">
      <h2 className="font-display max-w-[19rem] break-words text-[28px] font-semibold leading-[1.3] tracking-[0.04em] text-[var(--foreground)] sm:max-w-none sm:text-[34px]">
        {authenticated ? '说一句，就记下了。' : '把今天的事，说给一寸听。'}
      </h2>

      <ul className="mt-6 grid w-full max-w-[440px] gap-2" aria-label="可以这样对我说">
        {EXAMPLES.map(({ text, icon: Icon }, index) => (
          <li key={text} className="msg-rise" style={{ animationDelay: `${80 + index * 70}ms` }}>
            <button
              type="button"
              onClick={() => onExample(text)}
              aria-label={authenticated ? `直接发送：${text}` : `示例：${text}，点击后登录`}
              className="group flex min-h-[52px] w-full items-center gap-3 rounded-[16px] border border-[var(--line)] bg-[var(--surface)]/82 px-4 py-2.5 text-left shadow-[0_10px_24px_-24px_oklch(29%_0.035_155/0.4)] transition-all duration-200 hover:-translate-y-px hover:border-[var(--leaf-700)]/25 hover:bg-[var(--surface-raised)] hover:shadow-[var(--shadow-soft)] active:translate-y-0 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--background)]"
            >
              <span aria-hidden="true" className="grid size-8 shrink-0 place-items-center rounded-[11px] bg-[var(--leaf-100)] text-[var(--leaf-700)] transition-colors group-hover:bg-[var(--leaf-700)] group-hover:text-[var(--paper-50)]">
                <Icon className="size-4" />
              </span>
              <span className="min-w-0 flex-1 break-words text-[14.5px] font-medium leading-6 text-[var(--ink-900)]">
                「{text}」
              </span>
              <span aria-hidden="true" className="shrink-0 text-[16px] leading-none text-[var(--ink-500)] opacity-0 transition-all duration-200 group-hover:translate-x-0.5 group-hover:opacity-100">→</span>
            </button>
          </li>
        ))}
      </ul>

      {!authenticated && onRequestAuth && (
        <button
          type="button"
          onClick={onRequestAuth}
          className="mt-4 inline-flex min-h-11 items-center justify-center gap-1.5 rounded-full border border-[var(--leaf-700)]/22 bg-[var(--surface)]/80 px-5 text-[13px] font-medium text-[var(--leaf-700)] transition-all hover:border-[var(--leaf-700)]/35 hover:bg-[var(--mint-50)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--background)]"
        >
          <LogIn className="size-3.5" aria-hidden="true" />
          登录 / 注册
        </button>
      )}
    </div>
  )
}
