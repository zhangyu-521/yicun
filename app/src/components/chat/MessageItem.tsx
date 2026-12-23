import { BellRing, CircleAlert, Clock3, LoaderCircle, RotateCw } from 'lucide-react'
import type { TimelineEntry } from '@/types'
import type { BlockContext } from '@/lib/blocks'
import { formatDateTime, formatMessageStamp } from '@/lib/format'
import { cn } from '@/lib/utils'
import { BlockRenderer } from '@/components/blocks/BlockRenderer'
import { ProcessingTrace } from '@/components/chat/ProcessingTrace'
import { ReplyNote, ReplyText } from '@/components/chat/ReplyText'

interface MessageItemProps {
  entry: TimelineEntry
  ctx: BlockContext
  highlighted: boolean
  onRetry: (clientMessageId: string) => void
}

export function MessageItem({ entry, ctx, highlighted, onRetry }: MessageItemProps) {
  if ('kind' in entry) {
    return <NoticeItem entry={entry} ctx={ctx} highlighted={highlighted} />
  }
  if (entry.role === 'user') {
    const failed = entry.delivery === 'failed'
    const pending = entry.delivery === 'sending'
    return (
      <div
        data-timeline-id={entry.id}
        className={cn('msg-rise flex w-full min-w-0 justify-end', highlighted && 'msg-highlight')}
      >
        <div className="flex min-w-0 max-w-[88%] flex-col items-end sm:max-w-[76%]">
          <div
            className={cn(
              'user-bubble max-w-full whitespace-pre-wrap break-words px-4 py-2.5 text-[15px] leading-7 text-[var(--ink-900)]',
              failed && 'border-[var(--clay-500)]/35 bg-[var(--clay-100)]/55',
              pending && 'opacity-90',
            )}
          >
            {entry.content || '（空消息）'}
          </div>
          <div className="mt-1 flex min-h-5 items-center gap-1.5 px-1 text-[11px] leading-5 text-[var(--ink-500)]">
            {pending ? (
              <>
                <LoaderCircle className="size-3 animate-spin" aria-hidden="true" />
                <span>发送中…</span>
              </>
            ) : failed ? (
              <span className="inline-flex items-center gap-1 text-[var(--danger)]">
                <CircleAlert className="size-3" aria-hidden="true" />
                未发送
              </span>
            ) : (
              <span>{formatMessageStamp(entry.createdAt)}</span>
            )}
          </div>
          {failed && (
            <div
              role="alert"
              className="mt-0.5 flex max-w-full flex-wrap items-center justify-end gap-x-3 gap-y-1.5 rounded-[14px] border border-[var(--clay-500)]/18 bg-[var(--clay-100)]/45 px-3 py-2 text-xs leading-5 text-[var(--danger)]"
            >
              <span className="min-w-0 break-words">{entry.error || '发送没有成功，请重试。'}</span>
              <button
                type="button"
                disabled={ctx.disabled || !entry.clientMessageId}
                onClick={() => { if (entry.clientMessageId) onRetry(entry.clientMessageId) }}
                aria-label="重试发送这条消息"
                className="inline-flex min-h-11 shrink-0 items-center justify-center gap-1.5 rounded-full border border-[var(--clay-500)]/30 bg-[var(--surface)] px-3.5 text-xs font-medium text-[var(--danger)] transition-all duration-150 hover:bg-[var(--surface-raised)] active:scale-[0.97] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--danger)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--background)] disabled:pointer-events-none disabled:opacity-45"
              >
                <RotateCw className="size-3.5" aria-hidden="true" />
                重试
              </button>
            </div>
          )}
        </div>
      </div>
    )
  }

  const hasText = entry.text.trim().length > 0
  const hasBlocks = entry.blocks.length > 0
  const trace = entry.trace ?? []
  return (
    <div
      data-timeline-id={entry.id}
      className={cn('msg-rise flex w-full min-w-0 items-start gap-2.5', highlighted && 'msg-highlight')}
    >
      <span
        aria-hidden="true"
        className="leaf-seal mt-0.5 grid size-8 shrink-0 place-items-center rounded-full"
      >
        <span className="font-display text-[15px] font-semibold leading-none text-[var(--paper-50)]">寸</span>
      </span>
      <div className="min-w-0 flex-1 sm:max-w-[690px]">
        {hasText && !hasBlocks && <ReplyNote text={entry.text} />}
        {hasText && hasBlocks && (
          <div className="reply-lead msg-rise">
            <ReplyText text={entry.text} />
          </div>
        )}
        {hasBlocks && (
          <div className={cn('grid min-w-0 gap-2.5', hasText && 'mt-2.5')}>
            {entry.blocks.map((block) => (
              <BlockRenderer key={block.id} block={block} ctx={ctx} />
            ))}
          </div>
        )}
        {!hasText && !hasBlocks && (
          <p className="rounded-[16px] border border-dashed border-[var(--line-strong)] bg-[var(--surface)]/60 px-3.5 py-2.5 text-sm leading-6 text-[var(--ink-600)]">
            这一条回复没有可显示的内容，可以再问我一次。
          </p>
        )}
        {trace.length > 0 && <ProcessingTrace steps={trace} />}
      </div>
    </div>
  )
}

function NoticeItem({
  entry,
  ctx,
  highlighted,
}: {
  entry: Extract<TimelineEntry, { kind: 'notice' }>
  ctx: BlockContext
  highlighted: boolean
}) {
  return (
    <div
      data-timeline-id={entry.id}
      className={cn('msg-rise flex w-full min-w-0 items-start gap-2.5', highlighted && 'msg-highlight')}
    >
      <span
        aria-hidden="true"
        className="mt-0.5 grid size-8 shrink-0 place-items-center rounded-full border border-[var(--clay-500)]/22 bg-[var(--warning-soft)] text-[var(--clay-600)]"
      >
        <BellRing className="size-4" />
      </span>
      <div className="min-w-0 flex-1 sm:max-w-[690px]">
        <div className="rounded-[18px] rounded-tl-[7px] border border-[var(--leaf-700)]/14 bg-[var(--surface)]/82 px-3.5 py-3 shadow-[var(--shadow-soft)] sm:px-4">
          <div className="flex flex-wrap items-center gap-x-2 gap-y-0.5 text-[11px] leading-5 text-[var(--ink-500)]">
            <span className="font-medium tracking-[0.1em] text-[var(--leaf-700)]">站内通知</span>
            <span aria-hidden="true" className="size-1 rounded-full bg-[var(--line-strong)]" />
            <span className="inline-flex items-center gap-1">
              <Clock3 className="size-3" aria-hidden="true" />
              {formatDateTime(entry.createdAt)}
            </span>
          </div>
          <p className="font-display mt-1 break-words text-[17px] font-semibold leading-snug tracking-[0.01em] text-[var(--foreground)]">
            {entry.title}
          </p>
          {entry.body && (
            <p className="mt-1 whitespace-pre-wrap break-words text-sm leading-7 text-[var(--ink-600)]">
              {entry.body}
            </p>
          )}
        </div>
        {entry.blocks.length > 0 && (
          <div className="mt-2.5 grid min-w-0 gap-2.5">
            {entry.blocks.map((block) => (
              <BlockRenderer key={block.id} block={block} ctx={ctx} />
            ))}
          </div>
        )}
      </div>
    </div>
  )
}
