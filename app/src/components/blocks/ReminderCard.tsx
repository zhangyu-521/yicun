import { useState } from 'react'
import {
  BellOff,
  BellRing,
  CircleAlert,
  Clock3,
  LoaderCircle,
  MailCheck,
  PencilLine,
  X,
} from 'lucide-react'
import {
  REMINDER_STATUS_META,
  reminderBlockSchema,
  safeReminderActions,
  type BlockContext,
  type ReminderBlockModel,
} from '@/lib/blocks'
import {
  formatDateTime,
  shouldEmphasizeTimeZone,
} from '@/lib/format'
import { cn } from '@/lib/utils'

interface ReminderCardProps {
  props: unknown
  ctx: BlockContext
}

export function ReminderCard({ props, ctx }: ReminderCardProps) {
  const parsed = reminderBlockSchema.safeParse(props)
  if (!parsed.success) return null
  return <ReminderCardView data={parsed.data} ctx={ctx} />
}

function ReminderCardView({ data, ctx }: { data: ReminderBlockModel; ctx: BlockContext }) {
  const actions = safeReminderActions(data.actions, data.status)
  const editAction = actions.find((action) => action.name === 'edit_notification')
  const cancelAction = actions.find((action) => action.name === 'cancel_notification')
  const meta = REMINDER_STATUS_META[data.status]
  const stateKey = `${data.notificationId}:${data.status}:${data.deliverAt}`
  const [pendingKey, setPendingKey] = useState<string | null>(null)
  const [failure, setFailure] = useState<{ key: string; message: string } | null>(null)
  const pending = pendingKey === stateKey
  const error = failure?.key === stateKey ? failure.message : ''
  const disabled = ctx.disabled || pending
  const emphasizeZone = shouldEmphasizeTimeZone(data.timezone)
  const timeText = data.displayTime?.trim() || formatDateTime(data.deliverAt, data.timezone) || formatDateTime(data.deliverAt)
  const isScheduled = data.status === 'scheduled'
  const isInactive = data.status === 'cancelled' || data.status === 'failed'
  const Icon = data.status === 'scheduled'
    ? BellRing
    : data.status === 'read'
      ? MailCheck
      : data.status === 'cancelled'
        ? BellOff
        : data.status === 'failed'
          ? CircleAlert
          : BellRing

  async function handleCancel() {
    if (disabled) return
    setPendingKey(stateKey)
    setFailure(null)
    const result = await ctx.onCancelReminder(data.notificationId, data)
    setPendingKey((current) => (current === stateKey ? null : current))
    if (!result.ok) {
      setFailure({ key: stateKey, message: result.message || '取消提醒没有成功，请稍后重试。' })
    }
  }

  return (
    <article
      aria-label={`提醒：${data.title}，${timeText}，${meta.label}`}
      aria-busy={pending || undefined}
      className={cn(
        'msg-rise paper-card relative min-w-0 overflow-hidden px-4 py-4 sm:px-5 sm:py-5',
        isInactive && 'border-dashed bg-[var(--paper-50)]/75 shadow-none',
      )}
    >
      {isScheduled && (
        <span
          aria-hidden="true"
          className="absolute inset-y-5 left-0 w-[3px] rounded-r-full bg-gradient-to-b from-[var(--clay-500)] to-[var(--leaf-700)] opacity-75"
        />
      )}
      <div className="flex items-start gap-3">
        <span
          aria-hidden="true"
          className={cn(
            'grid size-10 shrink-0 place-items-center rounded-[13px]',
            isScheduled
              ? 'bg-[var(--warning-soft)] text-[var(--clay-600)]'
              : isInactive
                ? 'bg-[var(--paper-100)] text-[var(--ink-500)]'
                : 'bg-[var(--leaf-100)] text-[var(--leaf-700)]',
          )}
        >
          <Icon className={cn('size-[18px]', data.status === 'scheduled' && 'motion-safe:animate-[bell-sway_2.8s_ease-in-out_infinite]')} />
        </span>
        <div className="min-w-0 flex-1 pt-0.5">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-[11px] font-medium leading-5 tracking-[0.08em] text-[var(--ink-500)]">
            <span>提醒</span>
            <span aria-hidden="true" className="size-1 rounded-full bg-[var(--line-strong)]" />
            <span className={cn(isScheduled ? 'text-[var(--clay-600)]' : 'text-[var(--ink-600)]')}>{meta.label}</span>
          </div>
          <h3
            className={cn(
              'font-display mt-1 break-words text-[19px] font-semibold leading-[1.45] tracking-[0.01em]',
              isInactive ? 'text-[var(--ink-600)]' : 'text-[var(--foreground)]',
            )}
          >
            {data.title}
          </h3>
          {data.body && (
            <p className="mt-1.5 whitespace-pre-wrap break-words text-sm leading-7 text-[var(--ink-600)]">
              {data.body}
            </p>
          )}
        </div>
        <span
          className={cn(
            'shrink-0 rounded-full px-2.5 py-1 text-[11px] font-medium leading-4 tracking-[0.04em]',
            isScheduled
              ? 'bg-[var(--leaf-100)] text-[var(--leaf-700)]'
              : isInactive
                ? 'bg-[var(--clay-100)] text-[var(--danger)]'
                : 'bg-[var(--mint-50)] text-[var(--leaf-700)]',
          )}
        >
          {meta.label}
        </span>
      </div>

      <div
        className={cn(
          'mt-3 flex flex-wrap items-center gap-x-2.5 gap-y-1 rounded-[15px] border px-3.5 py-2.5',
          isScheduled
            ? 'border-[var(--line-soft)] bg-[var(--mint-50)]'
            : 'border-[var(--line-soft)] bg-[var(--paper-100)]/45',
        )}
      >
        <Clock3 className="size-4 shrink-0 text-[var(--leaf-700)]" aria-hidden="true" />
        <span className={cn(
          'font-numeric font-display break-words text-[19px] font-semibold leading-tight',
          isInactive ? 'text-[var(--ink-600)]' : 'text-[var(--ink-900)]',
        )}>
          {timeText}
        </span>
        {emphasizeZone && (
          <span className="rounded-full bg-[var(--surface)] px-2 py-0.5 text-[11px] leading-5 text-[var(--ink-500)]">
            {data.timezone}
          </span>
        )}
        {!isScheduled && !emphasizeZone && data.timezone && data.status === 'sent' && (
          <span className="sr-only">时区：{data.timezone}</span>
        )}
      </div>

      {!isScheduled && (
        <p className="mt-2.5 text-xs leading-5 text-[var(--ink-500)]">
          {meta.description}
          {data.status === 'failed' ? '可以再让我设一条新的提醒。' : ''}
        </p>
      )}

      {error && (
        <p role="alert" className="mt-3 rounded-[12px] bg-[var(--danger-soft)] px-3 py-2 text-[13px] leading-5 text-[var(--danger)]">
          {error}
        </p>
      )}

      {isScheduled && (editAction || cancelAction) && (
        <div className="mt-3.5 flex flex-wrap items-center justify-end gap-2">
          {editAction && (
            <button
              type="button"
              disabled={disabled}
              onClick={() => ctx.onEditReminder(data)}
              aria-label={`${editAction.label}：${data.title}`}
              className="inline-flex min-h-11 items-center justify-center gap-1.5 rounded-full border border-[var(--line)] bg-[var(--surface)] px-4 text-[13px] font-medium text-[var(--ink-900)] transition-all duration-150 hover:border-[var(--line-strong)] hover:bg-[var(--paper-100)] active:scale-[0.97] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--surface)] disabled:pointer-events-none disabled:opacity-45"
            >
              <PencilLine className="size-3.5" aria-hidden="true" />
              {editAction.label}
            </button>
          )}
          {cancelAction && (
            <button
              type="button"
              disabled={disabled}
              aria-busy={pending || undefined}
              onClick={handleCancel}
              aria-label={pending ? `正在取消提醒：${data.title}` : `${cancelAction.label}：${data.title}`}
              className="inline-flex min-h-11 items-center justify-center gap-1.5 rounded-full border border-[var(--clay-500)]/30 bg-[var(--clay-100)]/55 px-4 text-[13px] font-medium text-[var(--danger)] transition-all duration-150 hover:bg-[var(--danger-soft)] active:scale-[0.97] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--danger)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--surface)] disabled:pointer-events-none disabled:opacity-50"
            >
              {pending
                ? <LoaderCircle className="size-3.5 animate-spin" aria-hidden="true" />
                : <X className="size-3.5" aria-hidden="true" />}
              {pending ? '正在取消…' : cancelAction.label}
            </button>
          )}
        </div>
      )}
    </article>
  )
}
