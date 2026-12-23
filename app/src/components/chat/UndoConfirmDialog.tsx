import * as AlertDialog from '@radix-ui/react-alert-dialog'
import { LoaderCircle, ShieldAlert, X } from 'lucide-react'

interface UndoConfirmDialogProps {
  open: boolean
  kind: 'record' | 'reminder'
  title: string
  displayTime?: string
  busy: boolean
  error: string | null
  onClose: () => void
  onConfirm: () => void
}

export function UndoConfirmDialog({
  open,
  kind,
  title,
  displayTime,
  busy,
  error,
  onClose,
  onConfirm,
}: UndoConfirmDialogProps) {
  const record = kind === 'record'
  const heading = record ? '撤销这条记录？' : '取消这条提醒？'
  const safeLabel = record ? '保留记录' : '保留提醒'
  const confirmLabel = record ? '撤销记录' : '取消提醒'
  return (
    <AlertDialog.Root open={open} onOpenChange={(next) => { if (!next && !busy) onClose() }}>
      <AlertDialog.Portal>
        <AlertDialog.Overlay className="undo-confirm-overlay" />
        <AlertDialog.Content className="undo-confirm-surface" data-testid="undo-confirm-dialog">
          <div className="flex items-start gap-3">
            <span aria-hidden="true" className="grid size-10 shrink-0 place-items-center rounded-[14px] bg-[var(--warning-soft)] text-[var(--clay-600)]">
              <ShieldAlert className="size-[19px]" />
            </span>
            <div className="min-w-0 flex-1 pt-0.5">
              <AlertDialog.Title className="font-display text-[21px] font-semibold leading-snug text-[var(--foreground)]">
                {heading}
              </AlertDialog.Title>
              <AlertDialog.Description className="mt-2 text-[14px] leading-7 text-[var(--ink-600)]">
                {record ? (
                  <>将撤销「<strong className="font-medium text-[var(--ink-900)]">{title || '这条记录'}</strong>」。记录会标记为已撤销，不再计入统计；目前不能恢复。</>
                ) : (
                  <>{displayTime ? `${displayTime} ` : ''}将不再提醒你「<strong className="font-medium text-[var(--ink-900)]">{title || '这条提醒'}</strong>」。取消后不能恢复。</>
                )}
              </AlertDialog.Description>
            </div>
            <button
              type="button"
              onClick={onClose}
              disabled={busy}
              aria-label="关闭确认框"
              className="-mr-1 -mt-1 grid size-11 shrink-0 place-items-center rounded-full text-[var(--ink-500)] transition-colors hover:bg-[var(--paper-100)] hover:text-[var(--foreground)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] disabled:opacity-40"
            >
              <X className="size-4" aria-hidden="true" />
            </button>
          </div>
          {error && (
            <p role="alert" className="mt-4 rounded-[12px] bg-[var(--danger-soft)] px-3.5 py-2.5 text-[13px] leading-6 text-[var(--danger)]">
              {error}
            </p>
          )}
          <div className="mt-5 flex flex-col gap-2 sm:flex-row sm:justify-end">
            <AlertDialog.Cancel asChild>
              <button
                type="button"
                autoFocus
                disabled={busy}
                className="inline-flex min-h-12 items-center justify-center rounded-full border border-[var(--line)] bg-[var(--surface)] px-5 text-[14px] font-medium text-[var(--ink-900)] transition-colors hover:border-[var(--line-strong)] hover:bg-[var(--paper-100)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] disabled:opacity-45"
              >
                {safeLabel}
              </button>
            </AlertDialog.Cancel>
            <button
              type="button"
              onClick={onConfirm}
              disabled={busy}
              aria-busy={busy || undefined}
              className="inline-flex min-h-12 items-center justify-center gap-1.5 rounded-full border border-[var(--clay-500)]/30 bg-[var(--danger)] px-5 text-[14px] font-medium text-[var(--paper-50)] transition-all hover:brightness-95 active:scale-[0.98] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--danger)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--surface)] disabled:pointer-events-none disabled:opacity-55"
            >
              {busy && <LoaderCircle className="size-4 animate-spin" aria-hidden="true" />}
              {busy ? (record ? '正在撤销…' : '正在取消…') : confirmLabel}
            </button>
          </div>
        </AlertDialog.Content>
      </AlertDialog.Portal>
    </AlertDialog.Root>
  )
}
