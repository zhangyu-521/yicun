import { useState } from 'react'
import { Check, Clock3, LoaderCircle, PencilLine, Undo2 } from 'lucide-react'
import { cn } from '@/lib/utils'
import {
  formatDateTime,
  formatMeasure,
  formatOccurredOn,
  formatUnit,
} from '@/lib/format'
import {
  recordCardSchema,
  safeRecordActions,
  type BlockContext,
  type RecordCardModel,
} from '@/lib/blocks'
import { kindVisual } from '@/components/blocks/meta'

interface RecordCardProps {
  props: unknown
  ctx: BlockContext
}

export function RecordCard({ props, ctx }: RecordCardProps) {
  const parsed = recordCardSchema.safeParse(props)
  if (!parsed.success) return null
  return <RecordCardView data={parsed.data} ctx={ctx} />
}

function RecordCardView({ data, ctx }: { data: RecordCardModel; ctx: BlockContext }) {
  const { Icon, label: kindLabel } = kindVisual(data.kind, data.kindName || data.kindLabel)
  const actions = safeRecordActions(data.actions, data.status)
  const editAction = actions.find((action) => action.name === 'edit_record')
  const voidAction = actions.find((action) => action.name === 'void_record')
  const voided = data.status === 'voided'
  const stateKey = `${data.recordId}:${data.version}:${data.status}`
  const [pendingKey, setPendingKey] = useState<string | null>(null)
  const [failure, setFailure] = useState<{ key: string; message: string } | null>(null)
  const pending = pendingKey === stateKey
  const error = failure?.key === stateKey ? failure.message : ''
  const disabled = ctx.disabled || pending
  const primary = data.primary
  const metrics = data.metrics ?? []
  const tags = data.tags ?? []
  const tasks = data.tasks ?? []
  // 感想正文：仅当后端给出非空 content 时展示（纯文本，换行安全）；无 content 的既有卡片不受影响。
  const content = data.content?.trim() ?? ''
  const wasEdited = data.version > 1 || Boolean(data.updatedAt && data.createdAt && data.updatedAt !== data.createdAt)

  async function handleVoid() {
    if (disabled) return
    setPendingKey(stateKey)
    setFailure(null)
    const result = await ctx.onVoidRecord(data.recordId, data.version)
    setPendingKey((current) => (current === stateKey ? null : current))
    if (!result.ok && result.message) {
      setFailure({ key: stateKey, message: result.message })
    }
  }

  return (
    <article
      aria-label={`记录：${data.title}${voided ? '，已撤销' : ''}`}
      className={cn(
        'msg-rise paper-card relative min-w-0 overflow-hidden px-4 pb-4 pt-4 sm:px-5 sm:pb-5 sm:pt-5',
        voided && 'border-dashed bg-[var(--paper-50)]/70 shadow-none',
      )}
    >
      {!voided && (
        <span
          aria-hidden="true"
          className="absolute inset-y-5 left-0 w-[3px] rounded-r-full bg-gradient-to-b from-[var(--leaf-300)] to-[var(--leaf-700)] opacity-80"
        />
      )}

      <div className="flex items-start gap-3">
        <span
          aria-hidden="true"
          className={cn(
            'grid size-10 shrink-0 place-items-center rounded-[13px]',
            voided
              ? 'bg-[var(--paper-100)] text-[var(--ink-500)]'
              : 'bg-[var(--leaf-100)] text-[var(--leaf-700)]',
          )}
        >
          <Icon className="size-[18px]" />
        </span>
        <div className="min-w-0 flex-1 pt-0.5">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-1 text-xs leading-5">
            <span className="font-medium tracking-[0.08em] text-[var(--leaf-700)]">{kindLabel}</span>
            <span aria-hidden="true" className="size-1 rounded-full bg-[var(--line-strong)]" />
            <span className="inline-flex items-center gap-1 text-[var(--ink-600)]">
              <Clock3 className="size-3.5" aria-hidden="true" />
              <span>{formatOccurredOn(data.occurredOn)}</span>
            </span>
          </div>
        </div>
        <span
          className={cn(
            'inline-flex shrink-0 items-center gap-1 rounded-full px-2.5 py-1 text-[11px] font-medium leading-4 tracking-[0.04em]',
            voided
              ? 'bg-[var(--clay-100)] text-[var(--danger)]'
              : 'bg-[var(--mint-50)] text-[var(--leaf-700)]',
          )}
        >
          {voided ? <Undo2 className="size-3" aria-hidden="true" /> : <Check className="size-3" aria-hidden="true" />}
          {voided ? '已撤销' : '已记录'}
        </span>
      </div>

      <h3
        className={cn(
          'font-display mt-2.5 break-words text-[19px] font-semibold leading-[1.45] tracking-[0.01em] sm:text-[20px]',
          voided ? 'text-[var(--ink-600)]' : 'text-[var(--foreground)]',
        )}
      >
        {data.title}
      </h3>

      {content && (
        <section
          aria-label="感想正文"
          data-testid="reflection-content"
          className={cn('reflection-note mt-3 px-4 py-3.5 sm:px-5', voided && 'reflection-note-voided')}
        >
          <p
            className={cn(
              'whitespace-pre-wrap break-words font-display text-[15.5px] leading-[1.95] tracking-[0.01em] [overflow-wrap:anywhere]',
              voided ? 'text-[var(--ink-600)]' : 'text-[var(--ink-900)]',
            )}
          >
            {content}
          </p>
        </section>
      )}

      {tasks.length > 0 && (
        <section
          aria-label="事项"
          className={cn(
            'mt-3 rounded-[16px] border border-[var(--line-soft)] px-4 py-3',
            voided ? 'bg-[var(--paper-100)]/35' : 'bg-[var(--paper-100)]/55',
          )}
        >
          <h4 className="text-[11px] font-medium tracking-[0.12em] text-[var(--ink-500)]">事项</h4>
          <ol className="mt-1.5 grid list-none gap-1.5 p-0">
            {tasks.map((task, index) => (
              <li key={`${index}-${task}`} className="flex min-w-0 items-start gap-2">
                <span
                  aria-hidden="true"
                  className="font-numeric mt-0.5 w-5 shrink-0 text-right text-[11px] font-medium leading-5 text-[var(--leaf-700)]"
                >
                  {index + 1}.
                </span>
                <span
                  className={cn(
                    'min-w-0 flex-1 whitespace-pre-wrap [overflow-wrap:anywhere] text-[13.5px] leading-6',
                    voided ? 'text-[var(--ink-600)]' : 'text-[var(--ink-900)]',
                  )}
                >
                  {task}
                </span>
              </li>
            ))}
          </ol>
        </section>
      )}

      {(primary || metrics.length > 0) && (
        <div
          className={cn(
            'mt-3 flex flex-wrap items-end gap-x-6 gap-y-3 rounded-[16px] border px-4 py-3',
            voided
              ? 'border-[var(--line)] bg-[var(--paper-100)]/50'
              : 'border-[var(--line-soft)] bg-[linear-gradient(135deg,var(--mint-50),oklch(98%_0.008_125))]',
          )}
        >
          {primary && (
            <div className="min-w-0">
              <p className="text-[11px] font-medium tracking-[0.12em] text-[var(--ink-500)]">主数值</p>
              <p
                className={cn(
                  'font-numeric mt-0.5 break-words font-display text-[30px] font-semibold leading-[1.2] sm:text-[32px]',
                  voided ? 'text-[var(--ink-600)]' : 'text-[var(--leaf-800)]',
                )}
              >
                {formatMeasure(primary)}
              </p>
              {!primary.display && (
                <span className="sr-only">{formatUnit(primary.unit)}</span>
              )}
            </div>
          )}
          {metrics.length > 0 && (
            <dl className="flex min-w-0 flex-1 flex-wrap items-end gap-x-5 gap-y-2.5">
              {metrics.map((metric) => (
                <div key={metric.key} className="min-w-0">
                  <dt className="text-[11px] leading-4 text-[var(--ink-500)]">{metric.label || metric.key}</dt>
                  <dd className={cn(
                    'font-numeric mt-0.5 break-words text-[15px] font-medium leading-6',
                    voided ? 'text-[var(--ink-600)]' : 'text-[var(--foreground)]',
                  )}
                  >
                    {formatMeasure({ value: metric.value, unit: metric.unit, ...(metric.display ? { display: metric.display } : {}) })}
                  </dd>
                </div>
              ))}
            </dl>
          )}
        </div>
      )}

      {(data.category || tags.length > 0) && (
        <div className="mt-3 flex flex-wrap items-center gap-1.5">
          {data.category && (
            <span className="inline-flex max-w-full min-w-0 items-center break-words rounded-full border border-[var(--line)] bg-[var(--surface)] px-2.5 py-1 text-xs leading-5 text-[var(--ink-600)] [overflow-wrap:anywhere]">
              <span className="sr-only">分类：</span>{data.category}
            </span>
          )}
          {tags.slice(0, 8).map((tag, index) => (
            <span
              key={`${tag}-${index}`}
              className="inline-flex min-w-0 max-w-full items-center break-words rounded-full bg-[var(--paper-100)] px-2.5 py-1 text-xs leading-5 text-[var(--ink-600)] [overflow-wrap:anywhere]"
            >
              <span className="sr-only">标签：</span>{tag}
            </span>
          ))}
          {tags.length > 8 && (
            <span className="px-1 text-xs text-[var(--ink-500)]">+{tags.length - 8}</span>
          )}
        </div>
      )}

      {wasEdited && (
        <p className="mt-3 flex flex-wrap items-center gap-x-1.5 text-[11px] leading-5 text-[var(--ink-500)]">
          <PencilLine className="size-3 shrink-0" aria-hidden="true" />
          {data.updatedAt
            ? `已修改 · 更新于 ${formatDateTime(data.updatedAt)}`
            : `已修改 · 第 ${data.version} 版`}
        </p>
      )}

      {error && (
        <p role="alert" className="mt-3 rounded-[12px] bg-[var(--danger-soft)] px-3 py-2 text-[13px] leading-5 text-[var(--danger)]">
          {error}
        </p>
      )}

      {!voided && (editAction || voidAction) && (
        <div className="mt-3.5 flex flex-wrap items-center justify-end gap-2">
          {editAction && (
            <button
              type="button"
              disabled={disabled}
              onClick={() => ctx.onEditRecord(data.recordId)}
              aria-label={`${editAction.label}记录：${data.title}`}
              className="inline-flex min-h-11 items-center justify-center gap-1.5 rounded-full border border-[var(--line)] bg-[var(--surface)] px-4 text-[13px] font-medium text-[var(--ink-900)] transition-all duration-150 hover:border-[var(--line-strong)] hover:bg-[var(--paper-100)] active:scale-[0.97] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--surface)] disabled:pointer-events-none disabled:opacity-45"
            >
              <PencilLine className="size-3.5" aria-hidden="true" />
              {editAction.label}
            </button>
          )}
          {voidAction && (
            <button
              type="button"
              disabled={disabled}
              aria-busy={pending || undefined}
              onClick={handleVoid}
              aria-label={pending ? `正在撤销记录：${data.title}` : `${voidAction.label}记录：${data.title}`}
              className="inline-flex min-h-11 items-center justify-center gap-1.5 rounded-full border border-[var(--clay-500)]/30 bg-[var(--clay-100)]/55 px-4 text-[13px] font-medium text-[var(--danger)] transition-all duration-150 hover:bg-[var(--danger-soft)] active:scale-[0.97] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--danger)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--surface)] disabled:pointer-events-none disabled:opacity-50"
            >
              {pending
                ? <LoaderCircle className="size-3.5 animate-spin" aria-hidden="true" />
                : <Undo2 className="size-3.5" aria-hidden="true" />}
              {pending ? '正在撤销…' : voidAction.label}
            </button>
          )}
        </div>
      )}
    </article>
  )
}
