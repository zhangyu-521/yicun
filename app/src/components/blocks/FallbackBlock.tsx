import { FileQuestion, ShieldAlert } from 'lucide-react'
import { fallbackTextFor, isBlockType } from '@/lib/blocks'

export type FallbackReason = 'unknown' | 'version' | 'invalid' | 'error'

interface FallbackBlockProps {
  type: string
  reason: FallbackReason
  rawTitle?: string | null
}

/** 未知类型、未来版本、非法 props 或组件异常时的只读降级卡：不显示任何动作。 */
export function FallbackBlock({ type, reason, rawTitle }: FallbackBlockProps) {
  const known = isBlockType(type)
  const title = reason === 'unknown'
    ? '暂不支持此卡片'
    : reason === 'version'
      ? '这张卡片版本较新，暂时无法显示'
      : reason === 'invalid'
        ? known ? fallbackTextFor(type) : '这张卡片暂时无法显示'
        : known ? fallbackTextFor(type) : '这张卡片暂时无法显示'
  const description = reason === 'unknown'
    ? '它可能来自更新的版本，不影响你继续聊天。'
    : reason === 'version'
      ? '稍后升级一寸后再回来看看。'
      : reason === 'invalid'
        ? '卡片内容不完整，已按只读摘要显示，没有执行任何操作。'
        : '卡片渲染时遇到问题，已按只读摘要显示，没有执行任何操作。'
  return (
    <div
      role="note"
      data-block-fallback={reason}
      aria-label={`${title}${rawTitle ? `：${rawTitle}` : ''}`}
      className="block-fallback msg-rise flex min-w-0 items-start gap-3 px-4 py-3.5"
    >
      <span
        aria-hidden="true"
        className="grid size-9 shrink-0 place-items-center rounded-[12px] bg-[var(--paper-100)] text-[var(--ink-500)]"
      >
        {reason === 'unknown' || reason === 'version'
          ? <FileQuestion className="size-[17px]" />
          : <ShieldAlert className="size-[17px]" />}
      </span>
      <div className="min-w-0 flex-1">
        <p className="break-words text-sm font-medium leading-6 text-[var(--ink-900)]">{title}</p>
        {rawTitle && (
          <p className="font-display mt-0.5 break-words text-[15px] font-medium leading-6 text-[var(--ink-600)]">
            {rawTitle}
          </p>
        )}
        <p className="mt-0.5 break-words text-xs leading-5 text-[var(--ink-500)]">{description}</p>
      </div>
      <span className="shrink-0 rounded-full bg-[var(--paper-100)] px-2 py-0.5 text-[10.5px] leading-4 tracking-[0.06em] text-[var(--ink-500)]">
        只读
      </span>
    </div>
  )
}
