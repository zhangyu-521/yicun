import { useState } from 'react'
import {
  AlertCircle,
  Bell,
  BellOff,
  CheckCheck,
  Clock3,
  LoaderCircle,
  RefreshCw,
  X,
} from 'lucide-react'
import { toast } from 'sonner'
import {
  Sheet,
  SheetContent,
  SheetDescription,
  SheetTitle,
} from '@/components/ui/sheet'
import { cn } from '@/lib/utils'
import {
  formatDateTime,
  shouldEmphasizeTimeZone,
} from '@/lib/format'
import type { NotificationView } from '@/types'
import { isUnreadNotification } from '@/hooks/useNotifications'
import type { NotificationReadResult } from '@/hooks/useNotifications'

interface NotificationSheetProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  notifications: NotificationView[]
  unreadCount: number
  loading: boolean
  refreshing: boolean
  loaded: boolean
  error: string | null
  onRefresh: () => Promise<unknown>
  onRead: (id: string) => Promise<NotificationReadResult>
  onOpenNotification: (notification: NotificationView) => Promise<void>
}

const STATUS_LABELS: Record<string, string> = {
  scheduled: '待提醒',
  sent: '未读',
  read: '已读',
  cancelled: '已取消',
  failed: '未送达',
}

function statusLabel(notification: NotificationView): string {
  if (isUnreadNotification(notification)) return '未读'
  return STATUS_LABELS[notification.status] ?? '通知'
}

export function NotificationSheet({
  open,
  onOpenChange,
  notifications,
  unreadCount,
  loading,
  refreshing,
  loaded,
  error,
  onRefresh,
  onRead,
  onOpenNotification,
}: NotificationSheetProps) {
  const [pendingId, setPendingId] = useState<string | null>(null)
  const [failure, setFailure] = useState<{ id: string; message: string } | null>(null)

  function handleOpenChange(next: boolean) {
    if (!next) {
      setFailure(null)
    }
    onOpenChange(next)
  }

  async function handleClick(notification: NotificationView) {
    if (pendingId) return
    setFailure(null)
    if (isUnreadNotification(notification)) {
      setPendingId(notification.id)
      const result = await onRead(notification.id)
      setPendingId(null)
      if (!result.ok) {
        const message = result.message || '标记已读没有成功，请稍后重试。'
        setFailure({ id: notification.id, message })
        toast.error(message)
        return
      }
    }
    await onOpenNotification(notification)
  }

  const showInitialLoading = loading && !loaded
  const showFullError = !showInitialLoading && notifications.length === 0 && Boolean(error) && !refreshing
  const showListError = Boolean(error) && notifications.length > 0 && !refreshing

  return (
    <Sheet open={open} onOpenChange={handleOpenChange}>
      <SheetContent
        side="right"
        showCloseButton={false}
        className="flex w-full max-w-full flex-col gap-0 border-l border-[var(--line)] bg-[var(--surface)] p-0 shadow-[var(--shadow-lift)] sm:max-w-[420px]"
      >
        <header className="flex shrink-0 items-start justify-between gap-2 border-b border-[var(--line-soft)] px-5 pb-4 pt-[calc(env(safe-area-inset-top,0px)+18px)]">
          <div className="min-w-0 pt-1">
            <div className="flex flex-wrap items-center gap-2">
              <span aria-hidden="true" className="grid size-8 place-items-center rounded-full bg-[var(--leaf-100)] text-[var(--leaf-700)]">
                <Bell className="size-4" />
              </span>
              <SheetTitle className="font-display text-[23px] font-semibold leading-none tracking-[0.06em] text-[var(--foreground)]">
                通知
              </SheetTitle>
              {unreadCount > 0 && (
                <span className="rounded-full bg-[var(--clay-100)] px-2 py-0.5 text-[11px] font-medium leading-5 text-[var(--danger)]">
                  {unreadCount > 99 ? '99+' : unreadCount} 条未读
                </span>
              )}
            </div>
            <SheetDescription className="mt-2 text-xs leading-5 text-[var(--ink-500)]">
              提醒到点时，会在这里轻轻敲你一下。点一条，就回到同一段聊天里。
            </SheetDescription>
          </div>
          <div className="flex shrink-0 items-center gap-1">
            <button
              type="button"
              onClick={() => { void onRefresh() }}
              disabled={refreshing || loading}
              aria-label={refreshing ? '正在刷新通知' : '刷新通知'}
              title="刷新通知"
              className="grid size-11 place-items-center rounded-full text-[var(--ink-500)] transition-colors hover:bg-[var(--nav-hover)] hover:text-[var(--foreground)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] disabled:pointer-events-none disabled:opacity-45"
            >
              <RefreshCw className={cn('size-[18px]', refreshing && 'animate-spin')} aria-hidden="true" />
            </button>
            <button
              type="button"
              onClick={() => handleOpenChange(false)}
              aria-label="关闭通知"
              className="grid size-11 place-items-center rounded-full text-[var(--ink-500)] transition-colors hover:bg-[var(--nav-hover)] hover:text-[var(--foreground)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
            >
              <X className="size-[19px]" aria-hidden="true" />
            </button>
          </div>
        </header>

        <div className="chat-scroll min-h-0 flex-1 overflow-y-auto overscroll-contain px-4 py-4 sm:px-5">
          {showInitialLoading && (
            <div role="status" aria-live="polite" className="grid gap-3">
              <span className="sr-only">正在读取通知…</span>
              {[0, 1, 2].map((item) => (
                <div key={item} className="paper-card animate-pulse px-4 py-4 motion-reduce:animate-none">
                  <div className="h-3 w-1/2 rounded-full bg-[var(--paper-200)]" />
                  <div className="mt-3 h-2.5 w-full rounded-full bg-[var(--paper-100)]" />
                  <div className="mt-2 h-2.5 w-2/3 rounded-full bg-[var(--paper-100)]" />
                  <div className="mt-3 h-2.5 w-1/3 rounded-full bg-[var(--paper-100)]" />
                </div>
              ))}
            </div>
          )}

          {showFullError && (
            <div role="alert" className="paper-card flex flex-col items-center gap-2.5 px-5 py-8 text-center">
              <span aria-hidden="true" className="grid size-11 place-items-center rounded-full bg-[var(--danger-soft)] text-[var(--danger)]">
                <AlertCircle className="size-5" />
              </span>
              <p className="font-display text-[18px] font-semibold leading-snug text-[var(--foreground)]">通知暂时没有加载出来</p>
              <p className="break-words text-xs leading-6 text-[var(--ink-600)]">{error}</p>
              <button
                type="button"
                onClick={() => { void onRefresh() }}
                disabled={refreshing}
                className="mt-2 inline-flex min-h-11 items-center justify-center gap-1.5 rounded-full bg-[var(--primary)] px-5 text-sm font-medium text-[var(--primary-foreground)] transition-all hover:bg-[var(--leaf-700)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--surface)] disabled:pointer-events-none disabled:opacity-50"
              >
                {refreshing ? <LoaderCircle className="size-4 animate-spin" aria-hidden="true" /> : <RefreshCw className="size-3.5" aria-hidden="true" />}
                {refreshing ? '正在重试…' : '重新加载'}
              </button>
            </div>
          )}

          {showListError && (
            <div role="alert" className="mb-3 flex flex-wrap items-center justify-between gap-2 rounded-[14px] bg-[var(--danger-soft)] px-3.5 py-2.5 text-xs leading-5 text-[var(--danger)]">
              <span className="min-w-0 flex-1 break-words">刷新没有成功：{error}</span>
              <button
                type="button"
                onClick={() => { void onRefresh() }}
                disabled={refreshing}
                className="inline-flex min-h-11 shrink-0 items-center gap-1 rounded-full bg-[var(--surface)] px-3.5 text-xs font-medium text-[var(--danger)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--danger)] disabled:opacity-50"
              >
                <RefreshCw className={cn('size-3.5', refreshing && 'animate-spin')} aria-hidden="true" />
                重试
              </button>
            </div>
          )}

          {failure && (
            <div role="alert" className="mb-3 flex flex-wrap items-center justify-between gap-2 rounded-[14px] bg-[var(--danger-soft)] px-3.5 py-2.5 text-xs leading-5 text-[var(--danger)]">
              <span className="min-w-0 flex-1 break-words">{failure.message}</span>
              <button
                type="button"
                onClick={() => { setFailure(null); void onRefresh() }}
                className="inline-flex min-h-11 shrink-0 items-center rounded-full bg-[var(--surface)] px-3.5 text-xs font-medium text-[var(--danger)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--danger)]"
              >
                再试一次
              </button>
            </div>
          )}

          {!showInitialLoading && !showFullError && notifications.length === 0 && (
            <div className="flex flex-col items-center gap-2.5 px-4 py-12 text-center">
              <span aria-hidden="true" className="grid size-12 place-items-center rounded-full bg-[var(--paper-100)] text-[var(--ink-500)]">
                <BellOff className="size-5" />
              </span>
              <p className="font-display text-[18px] font-semibold leading-snug text-[var(--foreground)]">还没有通知</p>
              <p className="max-w-[15rem] text-xs leading-6 text-[var(--ink-600)]">
                让我在某天某时提醒你，到点后会在这里留下一条站内通知。
              </p>
            </div>
          )}

          {!showFullError && notifications.length > 0 && (
            <ul className="grid gap-2.5" aria-label="通知列表">
              {notifications.map((notification) => {
                const unread = isUnreadNotification(notification)
                const pending = pendingId === notification.id
                const otherPending = pendingId !== null && !pending
                const displayTime = formatDateTime(notification.deliverAt || notification.createdAt, notification.timezone)
                const emphasizeZone = shouldEmphasizeTimeZone(notification.timezone)
                const itemFailure = failure?.id === notification.id ? failure.message : ''
                return (
                  <li key={notification.id}>
                    <button
                      type="button"
                      onClick={() => { void handleClick(notification) }}
                      disabled={otherPending}
                      aria-busy={pending || undefined}
                      aria-label={`${unread ? '未读通知' : '通知'}：${notification.title}。${displayTime}。${itemFailure ? `操作失败：${itemFailure}` : ''}`}
                      className={cn(
                        'paper-card group block w-full min-w-0 cursor-pointer px-4 py-3.5 text-left transition-all duration-200 hover:-translate-y-px hover:border-[var(--line-strong)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--surface)] disabled:pointer-events-none disabled:opacity-55',
                        unread
                          ? 'border-[var(--leaf-700)]/20 bg-[linear-gradient(150deg,oklch(98.8%_0.008_125),oklch(96.6%_0.022_140))]'
                          : 'border-[var(--line-soft)] bg-[var(--surface)]/60 shadow-none',
                      )}
                    >
                      <div className="flex items-start gap-2.5">
                        <span className="mt-1.5 flex size-2 shrink-0 items-center justify-center" aria-hidden="true">
                          {unread
                            ? <span className="size-2 rounded-full bg-[var(--clay-600)] shadow-[0_0_0_3px_oklch(94%_0.04_35/0.6)]" />
                            : <span className="size-1.5 rounded-full bg-[var(--line-strong)] opacity-70" />}
                        </span>
                        <div className="min-w-0 flex-1">
                          <div className="flex items-start justify-between gap-2">
                            <p className={cn(
                              'min-w-0 flex-1 font-display text-[16px] font-semibold leading-snug tracking-[0.01em] [overflow-wrap:anywhere]',
                              unread ? 'text-[var(--foreground)]' : 'text-[var(--ink-600)]',
                            )}>
                              {notification.title}
                            </p>
                            <span
                              className={cn(
                                'inline-flex shrink-0 items-center gap-1 rounded-full px-2 py-0.5 text-[10.5px] font-medium leading-5 tracking-[0.03em]',
                                unread
                                  ? 'bg-[var(--clay-100)] text-[var(--danger)]'
                                  : notification.status === 'read'
                                    ? 'bg-[var(--leaf-100)] text-[var(--leaf-700)]'
                                    : 'bg-[var(--paper-100)] text-[var(--ink-500)]',
                              )}
                            >
                              {pending ? (
                                <>
                                  <LoaderCircle className="size-3 animate-spin" aria-hidden="true" />
                                  正在打开…
                                </>
                              ) : (
                                <>
                                  {notification.status === 'read' && <CheckCheck className="size-3" aria-hidden="true" />}
                                  {statusLabel(notification)}
                                </>
                              )}
                            </span>
                          </div>
                          {notification.body && (
                            <p className={cn(
                              'mt-1 whitespace-pre-wrap break-words text-[13px] leading-6 [overflow-wrap:anywhere]',
                              unread ? 'text-[var(--ink-900)]/80' : 'text-[var(--ink-600)]',
                            )}>
                              {notification.body}
                            </p>
                          )}
                          <div className="mt-2 flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px] leading-5 text-[var(--ink-500)]">
                            <span className="inline-flex items-center gap-1">
                              <Clock3 className="size-3" aria-hidden="true" />
                              {displayTime || '时间待定'}
                            </span>
                            {emphasizeZone && (
                              <span className="rounded-full bg-[var(--paper-100)] px-1.5 py-0 text-[10.5px] text-[var(--ink-500)]">
                                {notification.timezone}
                              </span>
                            )}
                            {pending && (
                              <span className="inline-flex items-center gap-1 text-[var(--leaf-700)]">
                                <LoaderCircle className="size-3 animate-spin" aria-hidden="true" />
                                正在打开…
                              </span>
                            )}
                          </div>
                          {itemFailure && (
                            <p role="alert" className="mt-2 rounded-[10px] bg-[var(--danger-soft)] px-2.5 py-1.5 text-[11.5px] leading-5 text-[var(--danger)]">
                              {itemFailure}
                            </p>
                          )}
                        </div>
                      </div>
                    </button>
                  </li>
                )
              })}
            </ul>
          )}
        </div>

        <footer className="shrink-0 border-t border-[var(--line-soft)] px-5 pb-[calc(env(safe-area-inset-bottom,0px)+12px)] pt-3 text-center text-[11px] leading-5 text-[var(--ink-500)]">
          站内通知会保留在这里；是否响铃取决于浏览器的通知权限。
        </footer>
      </SheetContent>
    </Sheet>
  )
}
