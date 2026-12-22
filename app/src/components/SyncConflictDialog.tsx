import { useState } from 'react'
import { CloudCog, HardDrive, ShieldAlert } from 'lucide-react'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { useApp } from '@/store/AppContext'
import type { SyncConflictChoice } from '@/types'

interface SyncConflictDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
}

function WorkspaceCounts({ label, goals, actions, reflections }: {
  label: string
  goals: number
  actions: number
  reflections: number
}) {
  return (
    <div className="min-w-0 rounded-2xl bg-[var(--field)] p-4">
      <p className="text-xs font-semibold tracking-wide text-[var(--primary)]">{label}</p>
      <ul className="mt-2.5 grid gap-1 text-sm leading-6 text-[var(--foreground)]">
        <li>目标 {goals} 个</li>
        <li>行动 {actions} 条</li>
        <li>复盘 {reflections} 篇</li>
      </ul>
    </div>
  )
}

/**
 * 同步冲突选择：首次关联（本机有内容 vs 云端有内容）或 stale revision。
 * 直接关闭 / Esc / 遮罩不改任一边；两个选择都会先 GET 最新云端快照，失败时在对话框内提示且不丢本机数据。
 */
export function SyncConflictDialog({ open, onOpenChange }: SyncConflictDialogProps) {
  const { state, syncConflict, resolveSyncConflict } = useApp()
  const [busy, setBusy] = useState(false)
  const [busyChoice, setBusyChoice] = useState<SyncConflictChoice | null>(null)
  const [error, setError] = useState('')

  if (!syncConflict) return null

  const firstLink = syncConflict.kind === 'first-link'
  const localCounts = { goals: state.goals.length, actions: state.actions.length, reflections: state.reflections.length }
  const remoteCounts = {
    goals: syncConflict.remote.goals.length,
    actions: syncConflict.remote.actions.length,
    reflections: syncConflict.remote.reflections.length,
  }

  function handleOpenChange(nextOpen: boolean) {
    if (!nextOpen && busy) return
    setError('')
    onOpenChange(nextOpen)
  }

  async function handleChoose(choice: SyncConflictChoice) {
    if (busy) return
    setBusy(true)
    setBusyChoice(choice)
    setError('')
    try {
      await resolveSyncConflict(choice)
      onOpenChange(false)
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '处理失败，本机内容仍保留')
    } finally {
      setBusy(false)
      setBusyChoice(null)
    }
  }

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent className="max-h-[min(88dvh,46rem)] w-[calc(100%-2rem)] overflow-y-auto rounded-2xl border border-[var(--line)] bg-[var(--surface)] p-6 shadow-none sm:max-w-lg sm:p-8">
        <DialogHeader className="pr-10">
          <DialogTitle className="font-display text-2xl leading-8 font-medium">
            {firstLink ? '两边都有内容' : '云端有更新'}
          </DialogTitle>
          <DialogDescription className="leading-6">
            {firstLink ? '选一边为准。关闭不会修改。' : '本机有未同步改动。选一边为准。'}
          </DialogDescription>
        </DialogHeader>

        <section aria-label="两边内容计数" className="mt-2 grid grid-cols-2 gap-3">
          <div className="min-w-0">
            <p className="mb-1.5 flex items-center gap-1.5 text-xs font-medium text-[var(--muted-foreground)]">
              <HardDrive className="size-3.5 shrink-0" aria-hidden="true" />
              这台设备
            </p>
            <WorkspaceCounts label="本机" goals={localCounts.goals} actions={localCounts.actions} reflections={localCounts.reflections} />
          </div>
          <div className="min-w-0">
            <p className="mb-1.5 flex items-center gap-1.5 text-xs font-medium text-[var(--muted-foreground)]">
              <CloudCog className="size-3.5 shrink-0" aria-hidden="true" />
              云端
            </p>
            <WorkspaceCounts label="云端" goals={remoteCounts.goals} actions={remoteCounts.actions} reflections={remoteCounts.reflections} />
          </div>
        </section>

        <div className="mt-1 grid gap-3">
          <section aria-labelledby="conflict-use-cloud-heading" className="rounded-2xl border border-[var(--line)] p-4 sm:p-5">
            <h3 id="conflict-use-cloud-heading" className="font-display text-lg font-semibold">用云端</h3>
            <p className="mt-1.5 text-sm leading-6 text-[var(--muted-foreground)]">
              载入云端。先备份本机，旧地址和能量不变。
            </p>
            <Button
              type="button"
              disabled={busy}
              onClick={() => { void handleChoose('use-cloud') }}
              className="mt-3 min-h-11 w-full rounded-full px-5 sm:w-auto"
            >
              用云端内容
            </Button>
          </section>

          <section aria-labelledby="conflict-use-local-heading" className="rounded-2xl border border-[var(--line)] p-4 sm:p-5">
            <h3 id="conflict-use-local-heading" className="font-display text-lg font-semibold">用本机</h3>
            <p className="mt-1.5 text-sm leading-6 text-[var(--muted-foreground)]">
              用本机覆盖云端。
            </p>
            <Button
              type="button"
              variant="outline"
              disabled={busy}
              onClick={() => { void handleChoose('use-local') }}
              className="mt-3 min-h-11 w-full rounded-full border-[var(--line-strong)] bg-[var(--surface)] px-5 text-[var(--primary)] hover:bg-[var(--nav-active)] hover:text-[var(--primary)] sm:w-auto"
            >
              用本机内容
            </Button>
          </section>
        </div>

        {busy && (
          <p role="status" className="flex items-center gap-2 text-sm leading-6 text-[var(--muted-foreground)]">
            <ShieldAlert className="size-4 shrink-0 text-[var(--primary)]" aria-hidden="true" />
            {busyChoice === 'use-cloud' ? '正在载入云端' : '正在更新云端'}
          </p>
        )}
        {error && (
          <p role="alert" className="rounded-2xl bg-[var(--danger-soft)] px-4 py-3 text-sm leading-6 text-[var(--danger)]">{error}</p>
        )}

        <DialogFooter className="mt-2 gap-3">
          <Button
            type="button"
            variant="outline"
            disabled={busy}
            onClick={() => onOpenChange(false)}
            className="min-h-11 rounded-full border-[var(--line-strong)] bg-[var(--surface)] px-5 text-[var(--foreground)] hover:bg-[var(--nav-hover)] hover:text-[var(--foreground)]"
          >
            取消
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
