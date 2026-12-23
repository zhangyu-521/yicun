import { useEffect, useState } from 'react'
import { Check, Clock3, LoaderCircle, ShieldQuestion, X } from 'lucide-react'
import {
  CONFIRM_STATUS_META,
  confirmBlockSchema,
  type BlockContext,
  type ConfirmBlockModel,
} from '@/lib/blocks'
import { formatDateTime } from '@/lib/format'
import { cn } from '@/lib/utils'

interface ConfirmBlockProps {
  props: unknown
  ctx: BlockContext
}

export function ConfirmBlock({ props, ctx }: ConfirmBlockProps) {
  const parsed = confirmBlockSchema.safeParse(props)
  if (!parsed.success) return null
  return <ConfirmBlockView data={parsed.data} ctx={ctx} />
}

function ConfirmBlockView({ data, ctx }: { data: ConfirmBlockModel; ctx: BlockContext }) {
  const expiresMs = Date.parse(data.expiresAt)
  const [now, setNow] = useState(() => Date.now())
  const [pendingAction, setPendingAction] = useState<'confirm' | 'cancel' | null>(null)
  const [failure, setFailure] = useState<{ key: string; message: string } | null>(null)

  useEffect(() => {
    if (data.status !== 'pending' || !Number.isFinite(expiresMs)) return
    const delay = expiresMs - Date.now()
    if (delay <= 0) return
    const timer = window.setTimeout(() => setNow(Date.now()), Math.min(delay + 30, 2_147_483_647))
    return () => window.clearTimeout(timer)
  }, [data.status, expiresMs])

  const locallyExpired = data.status === 'pending' && Number.isFinite(expiresMs) && now >= expiresMs
  const effectiveStatus: ConfirmBlockModel['status'] = locallyExpired ? 'expired' : data.status
  const pending = effectiveStatus === 'pending'
  const meta = CONFIRM_STATUS_META[effectiveStatus]
  const stateKey = `${data.confirmId}:${data.status}:${data.expiresAt}`
  const error = failure?.key === stateKey ? failure.message : ''
  const busy = pendingAction !== null
  const disabled = ctx.disabled || busy
  const destructive = /撤销|作废|删除/.test(`${data.title}${data.summary}${data.confirmLabel}`)
  const expiresValid = Number.isFinite(expiresMs)
  const terminalMessage = effectiveStatus === 'expired' && locallyExpired && !data.message
    ? '已超过确认时限，这次操作没有执行。'
    : data.message

  async function act(kind: 'confirm' | 'cancel') {
    if (disabled) return
    if (Number.isFinite(expiresMs) && Date.parse(data.expiresAt) <= Date.now()) {
      setNow(Date.now())
      return
    }
    setFailure(null)
    setPendingAction(kind)
    const result = await ctx.onConfirmAction(data.confirmId, kind, data)
    setPendingAction(null)
    if (!result.ok) {
      setFailure({ key: stateKey, message: result.message || (kind === 'confirm' ? '确认没有成功，请稍后重试。' : '取消没有成功，请稍后重试。') })
    }
  }

  return (
    <article
      aria-label={`待确认操作：${data.title}，${meta.label}`}
      aria-busy={busy || undefined}
      className={cn(
        'msg-rise paper-card relative min-w-0 overflow-hidden px-4 py-4 sm:px-5 sm:py-5',
        pending && 'border-[var(--clay-500)]/30 bg-[linear-gradient(150deg,oklch(98.5%_0.014_75),oklch(98%_0.006_125))]',
      )}
    >
      <div className="flex items-start gap-3">
        <span
          aria-hidden="true"
          className={cn(
            'grid size-10 shrink-0 place-items-center rounded-[13px]',
            pending
              ? 'bg-[var(--warning-soft)] text-[var(--clay-600)]'
              : 'bg-[var(--paper-100)] text-[var(--ink-600)]',
          )}
        >
          {pending ? <ShieldQuestion className="size-[18px]" /> : effectiveStatus === 'executed' ? <Check className="size-[18px]" /> : <X className="size-[18px]" />}
        </span>
        <div className="min-w-0 flex-1 pt-0.5">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px] font-medium leading-5 tracking-[0.08em]">
            <span className="text-[var(--clay-600)]">需要你确认</span>
            <span aria-hidden="true" className="size-1 rounded-full bg-[var(--line-strong)]" />
            <span className="text-[var(--ink-500)]">{meta.label}</span>
          </div>
          <h3 className="font-display mt-1 break-words text-[19px] font-semibold leading-[1.45] tracking-[0.01em] text-[var(--foreground)]">
            {data.title}
          </h3>
        </div>
        <span
          className={cn(
            'shrink-0 rounded-full px-2.5 py-1 text-[11px] font-medium leading-4 tracking-[0.04em]',
            pending
              ? 'bg-[var(--warning-soft)] text-[var(--clay-600)]'
              : effectiveStatus === 'executed'
                ? 'bg-[var(--leaf-100)] text-[var(--leaf-700)]'
                : 'bg-[var(--paper-100)] text-[var(--ink-600)]',
          )}
        >
          {meta.label}
        </span>
      </div>

      {data.summary && (
        <p className="mt-2.5 whitespace-pre-wrap break-words text-sm leading-7 text-[var(--ink-600)]">
          {data.summary}
        </p>
      )}

      {expiresValid && (
        <p className="mt-2.5 inline-flex items-center gap-1.5 text-xs leading-5 text-[var(--ink-500)]">
          <Clock3 className="size-3.5 shrink-0" aria-hidden="true" />
          {effectiveStatus === 'pending' || effectiveStatus === 'confirmed'
            ? `请在 ${formatDateTime(data.expiresAt)} 前确认`
            : `确认时限：${formatDateTime(data.expiresAt)}`}
        </p>
      )}

      {!pending && (
        <p
          className={cn(
            'mt-3 rounded-[12px] px-3 py-2 text-xs leading-5',
            effectiveStatus === 'executed'
              ? 'bg-[var(--leaf-100)]/60 text-[var(--leaf-700)]'
              : 'bg-[var(--paper-100)]/70 text-[var(--ink-600)]',
          )}
        >
          {terminalMessage || meta.description}
        </p>
      )}

      {error && (
        <p role="alert" className="mt-3 rounded-[12px] bg-[var(--danger-soft)] px-3 py-2 text-[13px] leading-5 text-[var(--danger)]">
          {error}
        </p>
      )}

      {pending && (
        <div className="mt-4 grid grid-cols-2 gap-2 sm:flex sm:justify-end">
          <button
            type="button"
            disabled={disabled}
            aria-busy={pendingAction === 'cancel' || undefined}
            aria-label={`${data.cancelLabel}：${data.title}`}
            onClick={() => act('cancel')}
            className="inline-flex min-h-11 items-center justify-center gap-1.5 rounded-full border border-[var(--line)] bg-[var(--surface)] px-4 text-sm font-medium text-[var(--ink-900)] transition-all duration-150 hover:border-[var(--line-strong)] hover:bg-[var(--paper-100)] active:scale-[0.97] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--surface)] disabled:pointer-events-none disabled:opacity-50 sm:px-5"
          >
            {pendingAction === 'cancel' && <LoaderCircle className="size-4 animate-spin" aria-hidden="true" />}
            {pendingAction === 'cancel' ? '正在取消…' : data.cancelLabel}
          </button>
          <button
            type="button"
            disabled={disabled}
            aria-busy={pendingAction === 'confirm' || undefined}
            aria-label={`${data.confirmLabel}：${data.title}`}
            onClick={() => act('confirm')}
            className={cn(
              'inline-flex min-h-11 items-center justify-center gap-1.5 rounded-full px-4 text-sm font-medium text-[var(--paper-50)] shadow-[0_10px_20px_-14px_oklch(30%_0.06_155/0.8)] transition-all duration-150 active:scale-[0.97] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--surface)] disabled:pointer-events-none disabled:opacity-55 sm:px-5',
              destructive
                ? 'bg-[var(--clay-600)] hover:bg-[oklch(43%_0.15_30)] focus-visible:ring-[var(--clay-500)]'
                : 'bg-[var(--primary)] hover:bg-[var(--leaf-700)] focus-visible:ring-[var(--ring)]',
            )}
          >
            {pendingAction === 'confirm' ? <LoaderCircle className="size-4 animate-spin" aria-hidden="true" /> : null}
            {pendingAction === 'confirm' ? '正在确认…' : data.confirmLabel}
          </button>
        </div>
      )}
    </article>
  )
}
