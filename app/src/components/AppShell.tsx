import { useState } from 'react'
import { NavLink, Outlet, useLocation } from 'react-router'
import { Download, Leaf, MapPinned, NotebookPen, ShieldAlert, SunMedium, Target } from 'lucide-react'
import { toast } from 'sonner'
import { cn } from '@/lib/utils'
import { useIsMobile } from '@/hooks/use-mobile'
import { AuthDialog } from '@/components/AuthDialog'
import { SyncConflictDialog } from '@/components/SyncConflictDialog'
import { useApp } from '@/store/AppContext'
import { useAuth } from '@/store/AuthContext'
import type { WorkspaceSyncStatus } from '@/types'

const navigation = [
  { to: '/', label: '今日', icon: SunMedium, end: true },
  { to: '/goals', label: '目标', icon: Target, end: false },
  { to: '/review', label: '复盘', icon: NotebookPen, end: false },
  { to: '/addresses', label: '地址簿', icon: MapPinned, end: false },
]

const syncStatusMeta: Record<WorkspaceSyncStatus, { label: string; full: string; dotClass: string }> = {
  guest: { label: '本机', full: '已在此设备本地保存', dotClass: 'bg-[var(--primary)]' },
  syncing: { label: '同步中', full: '正在同步到云端', dotClass: 'bg-[var(--primary)] animate-pulse' },
  synced: { label: '已同步', full: '本机与云端已同步', dotClass: 'bg-[var(--primary)]' },
  'local-only': { label: '待同步', full: '已保存在本机，联网后自动同步', dotClass: 'bg-[var(--line-strong)]' },
  error: { label: '同步失败', full: '本机已保存，云端同步暂不可用', dotClass: 'bg-[var(--danger)]' },
  conflict: { label: '需处理', full: '本机与云端都有内容，等待你选择', dotClass: 'bg-[var(--danger)]' },
}

export function AppShell() {
  const { exportData, syncStatus, syncConflict } = useApp()
  const { session } = useAuth()
  const isMobile = useIsMobile()
  const { pathname } = useLocation()
  const [dismissedConflictKey, setDismissedConflictKey] = useState<string | null>(null)
  const statusMeta = syncStatusMeta[syncStatus]
  const activeNavIndex = Math.max(0, navigation.findIndex(({ to, end }) => (
    end ? pathname === to : pathname.startsWith(to)
  )))
  const conflictKey = syncConflict
    ? `${session?.user.id ?? ''}:${syncConflict.kind}:${syncConflict.remoteRevision}`
    : null
  // 新冲突自动打开；用户关闭（X/Esc/遮罩/取消）后记住该冲突，可从状态栏的「处理同步冲突」重开。
  const conflictDialogOpen = conflictKey !== null && dismissedConflictKey !== conflictKey

  function openConflictDialog() {
    setDismissedConflictKey(null)
  }

  function handleExport() {
    exportData()
    toast.success('已导出')
  }

  return (
    <div className="min-h-dvh bg-[var(--background)] text-[var(--foreground)]">
      <aside className="fixed inset-y-0 left-0 z-30 hidden w-60 flex-col border-r border-[var(--line)] bg-[var(--sidebar)] px-6 py-8 md:flex">
        <NavLink to="/" className="group flex min-h-11 items-center gap-3 rounded-lg focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]">
          <span className="grid size-10 place-items-center rounded-full bg-[var(--primary)] text-[var(--primary-foreground)] transition-transform duration-200 group-hover:-rotate-6">
            <Leaf className="size-5" aria-hidden="true" />
          </span>
          <span className="font-display block text-2xl leading-none font-semibold tracking-widest">一寸</span>
        </NavLink>

        <nav className="mt-14 grid gap-2" aria-label="主导航">
          {navigation.map(({ to, label, icon: Icon, end }) => (
            <NavLink
              key={to}
              to={to}
              end={end}
              className={({ isActive }) => cn(
                'flex min-h-12 items-center gap-3 rounded-xl px-4 text-[15px] font-medium transition-colors duration-200 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]',
                isActive
                  ? 'bg-[var(--nav-active)] text-[var(--primary)]'
                  : 'text-[var(--muted-foreground)] hover:bg-[var(--nav-hover)] hover:text-[var(--foreground)]',
              )}
            >
              <Icon className="size-5" aria-hidden="true" />
              {label}
            </NavLink>
          ))}
        </nav>

        <div className="mt-auto">
          <div className="flex items-center gap-2 border-t border-[var(--line)] pt-4">
            <div className="min-w-0 flex-1">
              <AuthDialog />
            </div>
            {!isMobile && (
              <p
                role="status"
                aria-live="polite"
                aria-label={statusMeta.full}
                title={statusMeta.full}
                className="flex max-w-[6rem] shrink-0 items-start justify-end gap-1.5 text-right text-xs leading-5 text-[var(--muted-foreground)]"
              >
                <span className={cn('mt-1.5 size-1.5 shrink-0 rounded-full', statusMeta.dotClass)} aria-hidden="true" />
                <span className="min-w-0 break-words">{statusMeta.label}</span>
              </p>
            )}
          </div>
          <button
            type="button"
            onClick={handleExport}
            className="mt-1 flex min-h-11 w-full cursor-pointer items-center gap-2 rounded-lg px-2 text-sm text-[var(--muted-foreground)] transition-colors hover:bg-[var(--nav-hover)] hover:text-[var(--foreground)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
          >
            <Download className="size-4" aria-hidden="true" />
            导出
          </button>
          {!isMobile && syncConflict && (
            <button
              type="button"
              onClick={openConflictDialog}
              aria-label="处理同步冲突"
              className="mt-2 inline-flex min-h-11 w-full cursor-pointer items-center justify-center gap-2 rounded-full border border-[var(--line-strong)] bg-[var(--surface)] px-3 text-xs font-medium text-[var(--danger)] shadow-[var(--shadow-soft)] transition-colors hover:bg-[var(--danger-soft)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
            >
              <ShieldAlert className="size-4 shrink-0" aria-hidden="true" />
              处理
            </button>
          )}
        </div>
      </aside>

      <header className="flex min-h-20 items-center justify-between gap-2 border-b border-[var(--line)] px-5 md:hidden">
        <NavLink to="/" className="flex min-h-11 items-center gap-2 rounded-lg focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]">
          <span className="grid size-9 place-items-center rounded-full bg-[var(--primary)] text-[var(--primary-foreground)]">
            <Leaf className="size-4" aria-hidden="true" />
          </span>
          <span className="font-display text-2xl font-semibold tracking-widest">一寸</span>
        </NavLink>
        <div className="flex min-w-0 items-center gap-1">
          {isMobile && (
            <>
              <p
                role="status"
                aria-live="polite"
                aria-label={statusMeta.full}
                title={statusMeta.full}
                className="flex min-h-11 shrink-0 items-center gap-1.5 whitespace-nowrap text-xs text-[var(--muted-foreground)]"
              >
                <span className={cn('size-1.5 shrink-0 rounded-full', statusMeta.dotClass)} aria-hidden="true" />
                <span>{statusMeta.label}</span>
              </p>
              {syncConflict && (
                <button
                  type="button"
                  onClick={openConflictDialog}
                  aria-label="处理同步冲突"
                  title="处理同步冲突"
                  className="grid size-11 shrink-0 cursor-pointer place-items-center rounded-full border border-[var(--line-strong)] bg-[var(--surface)] text-[var(--danger)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
                >
                  <ShieldAlert className="size-4" aria-hidden="true" />
                </button>
              )}
            </>
          )}
          <AuthDialog compact />
          <button
            type="button"
            onClick={handleExport}
            className="grid size-11 cursor-pointer place-items-center rounded-full text-[var(--muted-foreground)] transition-colors hover:bg-[var(--nav-hover)] hover:text-[var(--foreground)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
            aria-label="导出我的数据"
          >
            <Download className="size-5" aria-hidden="true" />
          </button>
        </div>
      </header>

      <main className="min-w-0 pb-28 md:ml-60 md:pb-0">
        <Outlet />
      </main>

      <nav
        className="fixed inset-x-0 bottom-0 z-40 grid grid-cols-4 border-t border-[var(--line)] bg-[var(--surface)]/95 px-2 pb-[max(0.5rem,env(safe-area-inset-bottom))] pt-2 backdrop-blur md:hidden"
        aria-label="移动端主导航"
      >
        <div className="pointer-events-none absolute inset-x-2 top-0 h-2.5" aria-hidden="true">
          <div
            className="h-full w-1/4 transition-transform duration-500 ease-[cubic-bezier(0.22,1,0.36,1)] motion-reduce:transition-none"
            style={{ transform: `translateX(${activeNavIndex * 100}%)` }}
          >
            <svg viewBox="0 0 100 10" preserveAspectRatio="none" className="h-2.5 w-full overflow-visible">
              <path
                d="M8 5.6 C26 1.8 43 8.4 62 4.7 C76 2.4 89 4.6 94 5.2"
                fill="none"
                stroke="var(--leaf-300)"
                strokeWidth="2.4"
                strokeLinecap="round"
                vectorEffect="non-scaling-stroke"
              />
              <path
                d="M16 6.4 C34 4.2 56 6.2 84 5.4"
                fill="none"
                stroke="var(--primary)"
                strokeOpacity="0.35"
                strokeWidth="1"
                strokeLinecap="round"
                vectorEffect="non-scaling-stroke"
              />
            </svg>
          </div>
        </div>
        {navigation.map(({ to, label, icon: Icon, end }, index) => (
          <NavLink
            key={to}
            to={to}
            end={end}
            className={({ isActive }) => cn(
              'relative flex min-h-14 flex-col items-center justify-center gap-1 rounded-xl text-xs transition-colors duration-300 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]',
              isActive
                ? 'bg-[var(--nav-active)] font-semibold text-[var(--primary)]'
                : 'font-medium text-[var(--muted-foreground)]',
            )}
          >
            <Icon className={cn('size-5 transition-transform duration-300', activeNavIndex === index && '-translate-y-0.5')} aria-hidden="true" />
            {label}
          </NavLink>
        ))}
      </nav>

      {syncConflict && (
        <SyncConflictDialog
          key={conflictKey ?? `${syncConflict.kind}-${syncConflict.remoteRevision}`}
          open={conflictDialogOpen}
          onOpenChange={(nextOpen) => {
            if (!nextOpen && conflictKey) setDismissedConflictKey(conflictKey)
          }}
        />
      )}
    </div>
  )
}
