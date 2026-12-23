import { CornerDownRight } from 'lucide-react'
import { suggestionChipsSchema, type BlockContext } from '@/lib/blocks'

interface SuggestionChipsProps {
  props: unknown
  ctx: BlockContext
}

export function SuggestionChips({ props, ctx }: SuggestionChipsProps) {
  const parsed = suggestionChipsSchema.safeParse(props)
  if (!parsed.success) return null
  const suggestions = parsed.data.suggestions
  return (
    <div
      role="group"
      aria-label="可以接着问"
      className="msg-rise flex min-w-0 flex-wrap gap-2"
    >
      {suggestions.map((suggestion, index) => (
        <button
          key={`${suggestion.label}-${index}`}
          type="button"
          disabled={ctx.disabled}
          onClick={() => ctx.onSuggestion(suggestion.prompt)}
          aria-label={`发送：${suggestion.prompt}`}
          className="group inline-flex min-h-11 max-w-full items-center gap-1.5 rounded-full border border-[var(--leaf-700)]/18 bg-[var(--surface)]/85 px-3.5 py-2 text-left text-[13px] font-medium leading-5 text-[var(--leaf-700)] shadow-[0_6px_14px_-12px_oklch(32%_0.06_155/0.45)] transition-all duration-150 hover:-translate-y-px hover:border-[var(--leaf-700)]/32 hover:bg-[var(--mint-50)] active:translate-y-0 active:scale-[0.98] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--background)] disabled:pointer-events-none disabled:opacity-45 disabled:shadow-none"
        >
          <CornerDownRight className="size-3.5 shrink-0 opacity-65 transition-transform duration-150 group-hover:translate-x-0.5" aria-hidden="true" />
          <span className="min-w-0 break-words">{suggestion.label}</span>
        </button>
      ))}
    </div>
  )
}
