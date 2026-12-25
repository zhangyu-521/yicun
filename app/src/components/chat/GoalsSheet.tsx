import { useCallback, useEffect, useRef, useState, type ReactNode } from 'react'
import {
  AlertCircle,
  Flag,
  RefreshCw,
  Target,
  X,
} from 'lucide-react'
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetTitle,
} from '@/components/ui/sheet'
import { cn } from '@/lib/utils'
import type { GoalView } from '@/types'
import { fetchGoalsRequest } from '@/lib/api'
import { sortGoalsActiveFirst } from '@/lib/goals'
import { GoalCardView } from '@/components/goals/GoalCardView'

interface GoalsSheetProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  token: string | null
  /** Sheet 关闭后把焦点还给对应入口：≥640px 桌面「目标」，<640px 页头菜单按钮（由 ChatApp 按断点决定）。 */
  onRestoreFocus?: () => void
  /** 成功加载全部目标后回传，供 ChatApp 更新移动端菜单的可选 active 数量徽标。 */
  onGoalsLoaded?: (goals: GoalView[]) => void
}

const PRIMARY_BUTTON =
  'inline-flex min-h-11 items-center justify-center gap-1.5 rounded-full bg-[var(--primary)] px-5 text-[13px] font-medium text-[var(--primary-foreground)] transition-all hover:bg-[var(--leaf-700)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--weekly-paper)] disabled:pointer-events-none disabled:opacity-55'

/**
 * 目标面板（右侧抽屉，与回顾 / 通知面板同一套纸感 Sheet 语言）。
 *
 * 打开时 GET /api/v1/goals?status=all，列出全部目标：active 在前，其余保持服务端顺序。
 * 只读：没有新建 / 编辑表单或勾选动作；顶部只有刷新与关闭。创建与更新走聊天工具。
 * 状态：加载骨架 / 错误 + 重试 / 空状态「暂无目标」；刷新失败时保留已加载列表并在顶部提示重试。
 */
export function GoalsSheet({ open, onOpenChange, token, onRestoreFocus, onGoalsLoaded }: GoalsSheetProps) {
  const [goals, setGoals] = useState<GoalView[]>([])
  const [loaded, setLoaded] = useState(false)
  const [loading, setLoading] = useState(false)
  const [refreshing, setRefreshing] = useState(false)
  const [error, setError] = useState<string | null>(null)

  const scrollRef = useRef<HTMLDivElement>(null)
  const loadedRef = useRef(false)
  const requestIdRef = useRef(0)
  const tokenRef = useRef(token)
  tokenRef.current = token
  const onGoalsLoadedRef = useRef(onGoalsLoaded)
  onGoalsLoadedRef.current = onGoalsLoaded

  const load = useCallback(async () => {
    const currentToken = tokenRef.current
    if (!currentToken) return
    const requestId = ++requestIdRef.current
    const initial = !loadedRef.current
    setError(null)
    if (initial) setLoading(true)
    else setRefreshing(true)
    try {
      const list = await fetchGoalsRequest(currentToken, 'all')
      if (requestIdRef.current !== requestId) return
      loadedRef.current = true
      setGoals(list)
      setLoaded(true)
      onGoalsLoadedRef.current?.(list)
    } catch (err) {
      if (requestIdRef.current !== requestId) return
      const message = err instanceof Error && err.message.trim()
        ? err.message
        : '目标暂时没有加载出来，请稍后重试。'
      setError(message)
    } finally {
      if (requestIdRef.current === requestId) {
        setLoading(false)
        setRefreshing(false)
      }
    }
  }, [])

  // 每次打开都拉取全部目标；关闭时作废在途请求（避免旧响应/旧错误回流），再次打开重新加载。
  useEffect(() => {
    if (!open || !token) return
    const element = scrollRef.current
    if (element) element.scrollTop = 0
    void load()
    return () => {
      requestIdRef.current += 1
    }
  }, [open, token, load])

  const ordered = sortGoalsActiveFirst(goals)
  const busy = loading || refreshing

  let main: ReactNode
  if (loaded && ordered.length > 0) {
    main = (
      <ul data-testid="goals-list" aria-label="全部目标" className="flex min-w-0 flex-col gap-3">
        {ordered.map((goal) => (
          <li key={goal.id} className="min-w-0">
            <GoalCardView goal={goal} testId="goal-item" />
          </li>
        ))}
      </ul>
    )
  } else if (loaded && !loading) {
    main = <GoalsEmpty />
  } else if (error && !loading) {
    main = <GoalsError error={error} onRetry={() => { void load() }} />
  } else {
    main = <GoalsSkeleton />
  }

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent
        side="right"
        showCloseButton={false}
        data-testid="goals-sheet"
        onCloseAutoFocus={(event) => {
          // 统一由 ChatApp 按断点回焦：桌面「目标」按钮 / 手机页头菜单按钮。
          event.preventDefault()
          onRestoreFocus?.()
        }}
        className="weekly-sheet flex w-full max-w-full flex-col gap-0 overflow-hidden border-l border-[var(--weekly-line)] bg-[var(--weekly-paper)] p-0 shadow-[var(--shadow-lift)] sm:max-w-[500px]"
      >
        <header className="weekly-sheet-head relative z-10 shrink-0 border-b border-[var(--weekly-line-soft)] px-5 pb-3.5 pt-[calc(env(safe-area-inset-top,0px)+16px)] sm:px-7 sm:pb-4 sm:pt-[calc(env(safe-area-inset-top,0px)+20px)]">
          <div className="flex items-center justify-between gap-2">
            <div className="flex min-w-0 items-center gap-2">
              <span
                aria-hidden="true"
                className="grid size-8 shrink-0 place-items-center rounded-full border border-[var(--weekly-line)] bg-[var(--weekly-paper)] text-[var(--leaf-700)] shadow-[inset_0_0_0_3px_oklch(98.4%_0.008_125)]"
              >
                <Target className="size-[15px]" />
              </span>
              <SheetTitle className="font-display text-[24px] font-semibold leading-none tracking-[0.1em] text-[var(--ink-900)]">
                目标
              </SheetTitle>
            </div>
            <SheetDescription className="sr-only">全部目标与进度</SheetDescription>
            <div className="flex shrink-0 items-center gap-0.5">
              <button
                type="button"
                data-testid="goals-refresh"
                onClick={() => { void load() }}
                disabled={busy}
                aria-label={refreshing ? '正在刷新目标' : '刷新目标'}
                aria-busy={busy || undefined}
                title="刷新目标"
                className="grid size-11 place-items-center rounded-full text-[var(--ink-500)] transition-colors hover:bg-[var(--nav-hover)] hover:text-[var(--foreground)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] disabled:pointer-events-none disabled:opacity-45"
              >
                <RefreshCw className={cn('size-[17px]', busy && 'animate-spin motion-reduce:animate-none')} aria-hidden="true" />
              </button>
              <button
                type="button"
                data-testid="goals-close"
                onClick={() => onOpenChange(false)}
                aria-label="关闭目标"
                className="grid size-11 place-items-center rounded-full text-[var(--ink-500)] transition-colors hover:bg-[var(--nav-hover)] hover:text-[var(--foreground)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
              >
                <X className="size-[19px]" aria-hidden="true" />
              </button>
            </div>
          </div>
        </header>

        <div
          ref={scrollRef}
          className="chat-scroll relative min-h-0 flex-1 overflow-x-hidden overflow-y-auto overscroll-contain px-4 pb-[calc(env(safe-area-inset-bottom,0px)+24px)] pt-4 sm:px-7 sm:pb-9 sm:pt-5"
        >
          {loaded && error && (
            <div
              role="alert"
              data-testid="goals-refresh-error"
              className="mb-3 flex flex-wrap items-center justify-between gap-2 rounded-[12px] bg-[var(--danger-soft)] px-3 py-2 text-[12px] leading-5 text-[var(--danger)]"
            >
              <span className="min-w-0 flex-1 [overflow-wrap:anywhere]">目标没有刷新出来：{error}</span>
              <button
                type="button"
                data-testid="goals-retry"
                onClick={() => { void load() }}
                disabled={refreshing}
                className="inline-flex min-h-9 shrink-0 items-center gap-1 rounded-full bg-[var(--surface)] px-3 text-[11px] font-medium text-[var(--danger)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--danger)] disabled:opacity-50"
              >
                <RefreshCw className={cn('size-3', refreshing && 'animate-spin motion-reduce:animate-none')} aria-hidden="true" />
                重试
              </button>
            </div>
          )}
          {main}
        </div>
      </SheetContent>
    </Sheet>
  )
}

function GoalsSkeleton() {
  return (
    <div role="status" aria-live="polite" data-testid="goals-loading" className="animate-pulse motion-reduce:animate-none">
      <span className="sr-only">正在翻开你的目标…</span>
      {[0, 1, 2].map((item) => (
        <div key={item} className="weekly-skeleton mb-3 h-[142px] rounded-[22px]" />
      ))}
    </div>
  )
}

function GoalsError({ error, onRetry }: { error: string; onRetry: () => void }) {
  return (
    <div
      role="alert"
      data-testid="goals-error"
      className="weekly-rise weekly-paper-70 flex flex-col items-center rounded-[22px] border border-dashed border-[var(--weekly-line-strong)] px-5 py-9 text-center"
    >
      <span aria-hidden="true" className="grid size-12 place-items-center rounded-full bg-[var(--danger-soft)] text-[var(--danger)]">
        <AlertCircle className="size-5" />
      </span>
      <p className="font-display mt-3.5 text-[19px] font-semibold leading-snug text-[var(--ink-900)]">
        目标暂时没有加载出来
      </p>
      <p className="mt-2 max-w-[19rem] break-words text-[12px] leading-[1.9] text-[var(--ink-600)] [overflow-wrap:anywhere]">
        {error}
      </p>
      <button
        type="button"
        data-testid="goals-retry"
        aria-label="重试加载目标"
        onClick={onRetry}
        className={cn(PRIMARY_BUTTON, 'mt-4')}
      >
        <RefreshCw className="size-3.5" aria-hidden="true" />
        重试
      </button>
    </div>
  )
}

function GoalsEmpty() {
  return (
    <div
      data-testid="goals-empty"
      className="weekly-rise weekly-paper-60 flex flex-col items-center justify-center rounded-[22px] border border-dashed border-[var(--weekly-line-strong)] px-5 py-10 text-center"
    >
      <span aria-hidden="true" className="grid size-11 place-items-center rounded-full bg-[var(--leaf-100)] text-[var(--leaf-700)]">
        <Flag className="size-[18px]" />
      </span>
      <p className="font-display mt-3 text-[15.5px] font-semibold leading-snug tracking-[0.04em] text-[var(--ink-600)]">
        暂无目标
      </p>
    </div>
  )
}
