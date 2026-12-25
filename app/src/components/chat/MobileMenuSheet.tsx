import {
  Bell,
  ChevronRight,
  LoaderCircle,
  LogOut,
  NotebookTabs,
  Target,
  X,
} from 'lucide-react'
import {
  Sheet,
  SheetClose,
  SheetContent,
  SheetDescription,
  SheetTitle,
} from '@/components/ui/sheet'
import { cn } from '@/lib/utils'
import type { User } from '@/types'

interface MobileMenuSheetProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  user: Pick<User, 'displayName' | 'username'>
  /** 当前回顾未读（只在菜单项上标「新」）。 */
  weeklyUnread: boolean
  /** 已知的进行中目标数量（面板成功加载后回传）；为 0 时不显示徽标。 */
  goalsActiveCount?: number
  /** 站内通知未读数（>99 显示 99+）。 */
  notificationUnreadCount: number
  /** 正在退出登录：退出项禁用并显示进行中的图标。 */
  loggingOut: boolean
  onOpenWeekly: () => void
  onOpenGoals: () => void
  onOpenNotifications: () => void
  onLogout: () => void
  /**
   * 关闭（Esc / 遮罩 / 关闭按钮）后是否把焦点还给页头菜单按钮。
   * 由 ChatApp 统一回焦：选择菜单动作时焦点交给接下来打开的面板，不回到触发器。
   */
  onRestoreFocus?: () => void
}

const MENU_ROW =
  'mobile-menu-row group flex min-h-[56px] w-full min-w-0 items-center gap-3 rounded-[18px] px-2.5 py-2 text-left focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-inset focus-visible:ring-[var(--ring)]'

const MENU_ICON =
  'grid size-10 shrink-0 place-items-center rounded-full bg-[var(--leaf-100)] text-[var(--leaf-700)] transition-colors'

const MENU_LABEL =
  'min-w-0 flex-1 truncate text-left font-display text-[16.5px] font-semibold leading-snug tracking-[0.04em] text-[var(--ink-900)]'

/**
 * 移动端（<640px）底部菜单：账号名 + 回顾 / 目标 / 通知 / 退出登录。
 *
 * 只承载入口与未读状态，不写任何说明文字；纸感与通知、回顾面板同一套语言：
 * 米白纸面、顶部圆角、底部安全区留白，图标收在叶绿色圆章里。
 * 打开后由 Radix 负责焦点圈定与 Esc / 遮罩关闭；关回页头按钮的时机交给 onRestoreFocus。
 */
export function MobileMenuSheet({
  open,
  onOpenChange,
  user,
  weeklyUnread,
  goalsActiveCount = 0,
  notificationUnreadCount,
  loggingOut,
  onOpenWeekly,
  onOpenGoals,
  onOpenNotifications,
  onLogout,
  onRestoreFocus,
}: MobileMenuSheetProps) {
  const displayName = user.displayName.trim()
  const initial = Array.from(displayName)[0] ?? '寸'
  const hasNotifications = notificationUnreadCount > 0

  return (
    <Sheet open={open} onOpenChange={onOpenChange}>
      <SheetContent
        side="bottom"
        showCloseButton={false}
        data-testid="mobile-menu-sheet"
        overlayClassName="mobile-menu-overlay"
        onCloseAutoFocus={(event) => {
          // 不交给 Radix 自动还原：选择菜单动作时焦点应落到接下来的面板，而不是被拉回已隐藏的触发器。
          event.preventDefault()
          onRestoreFocus?.()
        }}
        className="mobile-menu-sheet mx-auto w-full max-w-[460px] gap-0 overflow-hidden border-t border-[var(--weekly-line)] p-0 shadow-none"
      >
        <SheetDescription className="sr-only">菜单</SheetDescription>
        <div className="px-4 pb-[calc(env(safe-area-inset-bottom,0px)+14px)] pt-2.5 sm:px-5">
          <span
            aria-hidden="true"
            className="mx-auto mb-3 block h-1 w-9 rounded-full bg-[var(--weekly-line-strong)] opacity-45"
          />

          <div className="flex items-center gap-3 px-1">
            <span
              aria-hidden="true"
              className="leaf-seal grid size-11 shrink-0 place-items-center rounded-full font-display text-[18px] font-semibold leading-none text-[var(--paper-50)]"
            >
              {initial}
            </span>
            <div className="min-w-0 flex-1">
              <SheetTitle
                title={displayName}
                className="truncate font-display text-[19px] font-semibold leading-tight tracking-[0.02em] text-[var(--ink-900)]"
              >
                {displayName}
              </SheetTitle>
              <p
                title={`@${user.username}`}
                className="mt-1 truncate text-[12.5px] leading-4 tracking-[0.02em] text-[var(--ink-500)]"
              >
                @{user.username}
              </p>
            </div>
            <SheetClose
              data-testid="mobile-menu-close"
              aria-label="关闭菜单"
              className="grid size-11 shrink-0 place-items-center rounded-full text-[var(--ink-500)] transition-colors hover:bg-[var(--nav-hover)] hover:text-[var(--foreground)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
            >
              <X className="size-[19px]" aria-hidden="true" />
            </SheetClose>
          </div>

          <nav aria-label="菜单" className="mt-4">
            <ul className="flex flex-col gap-0.5">
              <li>
                <button
                  type="button"
                  data-testid="mobile-menu-weekly"
                  data-unread={weeklyUnread ? 'true' : 'false'}
                  onClick={onOpenWeekly}
                  className={MENU_ROW}
                >
                  <span aria-hidden="true" className={MENU_ICON}>
                    <NotebookTabs className="size-[18px]" />
                  </span>
                  <span className={MENU_LABEL}>回顾</span>
                  {weeklyUnread && (
                    <span
                      data-testid="mobile-menu-weekly-unread"
                      className="inline-flex h-[22px] shrink-0 items-center justify-center rounded-full bg-[var(--leaf-100)] px-2 text-[11px] font-semibold leading-none tracking-[0.08em] text-[var(--leaf-700)]"
                    >
                      新
                    </span>
                  )}
                  <ChevronRight className="size-4 shrink-0 text-[var(--ink-500)] opacity-70" aria-hidden="true" />
                </button>
              </li>
              <li>
                <button
                  type="button"
                  data-testid="mobile-menu-goals"
                  data-active-count={goalsActiveCount}
                  onClick={onOpenGoals}
                  className={MENU_ROW}
                >
                  <span aria-hidden="true" className={MENU_ICON}>
                    <Target className="size-[18px]" />
                  </span>
                  <span className={MENU_LABEL}>目标</span>
                  {goalsActiveCount > 0 && (
                    <span
                      data-testid="mobile-menu-goals-badge"
                      aria-hidden="true"
                      className="badge-pop inline-flex h-[20px] min-w-[20px] shrink-0 items-center justify-center rounded-full bg-[var(--leaf-700)] px-1.5 text-[11px] font-semibold leading-none text-[var(--paper-50)]"
                    >
                      {goalsActiveCount > 99 ? '99+' : goalsActiveCount}
                    </span>
                  )}
                  <ChevronRight className="size-4 shrink-0 text-[var(--ink-500)] opacity-70" aria-hidden="true" />
                </button>
              </li>
              <li>
                <button
                  type="button"
                  data-testid="mobile-menu-notifications"
                  data-unread={hasNotifications ? 'true' : 'false'}
                  onClick={onOpenNotifications}
                  className={MENU_ROW}
                >
                  <span aria-hidden="true" className={MENU_ICON}>
                    <Bell className="size-[18px]" />
                  </span>
                  <span className={MENU_LABEL}>通知</span>
                  {hasNotifications && (
                    <span
                      key={notificationUnreadCount}
                      data-testid="mobile-menu-notifications-badge"
                      className="badge-pop inline-flex h-[20px] min-w-[20px] shrink-0 items-center justify-center rounded-full bg-[var(--clay-600)] px-1.5 text-[11px] font-semibold leading-none text-[var(--paper-50)]"
                    >
                      {notificationUnreadCount > 99 ? '99+' : notificationUnreadCount}
                    </span>
                  )}
                  <ChevronRight className="size-4 shrink-0 text-[var(--ink-500)] opacity-70" aria-hidden="true" />
                </button>
              </li>
            </ul>
          </nav>

          <div aria-hidden="true" className="mx-2 my-2 h-px bg-[var(--line-soft)]" />

          <button
            type="button"
            data-testid="mobile-menu-logout"
            data-tone="danger"
            onClick={onLogout}
            disabled={loggingOut}
            aria-busy={loggingOut || undefined}
            className={cn(MENU_ROW, 'disabled:cursor-not-allowed disabled:opacity-50')}
          >
            <span
              aria-hidden="true"
              className="grid size-10 shrink-0 place-items-center rounded-full bg-[var(--danger-soft)] text-[var(--danger)]"
            >
              {loggingOut
                ? <LoaderCircle className="size-[18px] animate-spin motion-reduce:animate-none" />
                : <LogOut className="size-[18px]" />}
            </span>
            <span className="min-w-0 flex-1 truncate text-left font-display text-[16.5px] font-semibold leading-snug tracking-[0.04em] text-[var(--danger)]">
              退出登录
            </span>
          </button>
        </div>
      </SheetContent>
    </Sheet>
  )
}
