import { useEffect, useRef, useState, type KeyboardEvent } from 'react'
import { ArrowUp, Keyboard, LoaderCircle } from 'lucide-react'
import { cn } from '@/lib/utils'
import type { ChatMode } from '@/types'

interface ComposerProps {
  value: string
  onChange: (value: string) => void
  onSend: (value: string) => void
  sending: boolean
  online: boolean
  authenticated: boolean
  /** 当前输入模式：普通聊天 / 感想。 */
  mode: ChatMode
  onModeChange: (mode: ChatMode) => void
  /** 在途请求使用的模式（可选）：发送期间切换下一条的模式时，状态文案仍对应正在进行的请求。 */
  sendingMode?: ChatMode
}

const MAX_TEXTAREA_HEIGHT = 168

const MODE_OPTIONS: ReadonlyArray<{ value: ChatMode; label: string }> = [
  { value: 'chat', label: '聊天' },
  { value: 'reflection', label: '感想' },
]

export function Composer({ value, onChange, onSend, sending, online, authenticated, mode, onModeChange, sendingMode }: ComposerProps) {
  const textareaRef = useRef<HTMLTextAreaElement>(null)
  const composingRef = useRef(false)
  const modeRefs = useRef<Record<ChatMode, HTMLButtonElement | null>>({ chat: null, reflection: null })
  const [nearLimit, setNearLimit] = useState(false)

  // 自动增高到上限，超出后在输入框内部滚动。
  useEffect(() => {
    const element = textareaRef.current
    if (!element) return
    element.style.height = '0px'
    const next = Math.min(element.scrollHeight, MAX_TEXTAREA_HEIGHT)
    element.style.height = `${Math.max(28, next)}px`
    element.style.overflowY = element.scrollHeight > MAX_TEXTAREA_HEIGHT ? 'auto' : 'hidden'
  }, [value])

  const reflecting = mode === 'reflection'
  const inFlightReflecting = (sendingMode ?? mode) === 'reflection'
  const canSend = value.trim().length > 0 && !sending
  const statusText = sending
    ? (inFlightReflecting ? '正在记下…' : '正在理解…')
    : !online
      ? '当前离线，联网后再发送'
      : !authenticated
        ? '登录后开始记录'
        : ''
  const placeholder = reflecting
    ? '写下此刻的想法…'
    : authenticated
      ? '说点什么，比如「今天跑步 30 分钟，5 公里」'
      : '登录后，把今天的事说给一寸听…'

  function submit() {
    if (!canSend) return
    onSend(value)
  }

  function handleKeyDown(event: KeyboardEvent<HTMLTextAreaElement>) {
    if (event.key !== 'Enter' || event.shiftKey) return
    // 中文输入法组合输入期间 Enter 不发送；keyCode 229 兼容 Safari/旧浏览器。
    if (event.nativeEvent.isComposing || composingRef.current || event.keyCode === 229) return
    event.preventDefault()
    submit()
  }

  // 两个模式按钮都在 Tab 顺序里；额外支持左右方向键切换并移动焦点。
  function handleModeKeyDown(event: KeyboardEvent<HTMLDivElement>) {
    if (event.key !== 'ArrowLeft' && event.key !== 'ArrowRight') return
    event.preventDefault()
    const next: ChatMode = mode === 'chat' ? 'reflection' : 'chat'
    onModeChange(next)
    modeRefs.current[next]?.focus()
  }

  return (
    <div className="composer-dock relative z-20 shrink-0 px-3 sm:px-6">
      <div className="mx-auto w-full max-w-[812px]">
        <div className="composer-shell px-3 pb-2.5 pt-2 sm:px-4 sm:pb-3 sm:pt-2.5">
          <div
            role="group"
            aria-label="输入模式"
            onKeyDown={handleModeKeyDown}
            className="flex min-w-0 items-center"
          >
            <div className="inline-flex min-w-0 items-center gap-0.5 rounded-full border border-[var(--line-soft)] bg-[var(--paper-100)]/70 p-0.5">
              {MODE_OPTIONS.map((option) => {
                const selected = mode === option.value
                return (
                  <button
                    key={option.value}
                    ref={(node) => { modeRefs.current[option.value] = node }}
                    type="button"
                    aria-pressed={selected}
                    data-testid={`composer-mode-${option.value}`}
                    onClick={() => { if (!selected) onModeChange(option.value) }}
                    className={cn(
                      'inline-flex min-h-9 min-w-[60px] items-center justify-center rounded-full px-4 text-[13px] font-medium leading-none transition-all duration-150 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--surface)]',
                      selected
                        ? 'bg-[var(--primary)] text-[var(--primary-foreground)] shadow-[0_8px_16px_-10px_oklch(30%_0.07_155/0.85)]'
                        : 'text-[var(--ink-600)] hover:bg-[var(--leaf-100)] hover:text-[var(--leaf-700)]',
                    )}
                  >
                    {option.label}
                  </button>
                )
              })}
            </div>
          </div>
          <div className="mt-1.5 flex items-end gap-2 sm:gap-3">
            <textarea
              ref={textareaRef}
              value={value}
              onChange={(event) => {
                onChange(event.target.value)
                setNearLimit(event.target.value.length > 3600)
              }}
              onKeyDown={handleKeyDown}
              onCompositionStart={() => { composingRef.current = true }}
              onCompositionEnd={() => { composingRef.current = false }}
              rows={1}
              maxLength={4000}
              enterKeyHint="send"
              aria-label="给一寸发消息"
              aria-describedby="composer-hint"
              placeholder={placeholder}
              className="composer-input my-1.5 min-w-0 flex-1"
            />
            <button
              type="button"
              onClick={submit}
              disabled={!canSend}
              aria-label={sending ? (inFlightReflecting ? '正在记下，请稍候' : '正在回复，请稍候') : '发送消息'}
              aria-disabled={!canSend}
              title={sending ? (inFlightReflecting ? '上一条还在记下中' : '上一条还在回复中') : '发送'}
              className={cn(
                'mb-0.5 grid size-11 shrink-0 place-items-center rounded-full transition-all duration-200 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--surface)]',
                canSend
                  ? 'bg-[var(--primary)] text-[var(--primary-foreground)] shadow-[0_10px_20px_-12px_oklch(30%_0.07_155/0.85)] hover:-translate-y-px hover:bg-[var(--leaf-700)] active:translate-y-0 active:scale-95'
                  : 'bg-[var(--paper-100)] text-[var(--ink-500)] opacity-80',
              )}
            >
              {sending
                ? <LoaderCircle className="size-[18px] animate-spin" aria-hidden="true" />
                : <ArrowUp className="size-[19px]" strokeWidth={2.2} aria-hidden="true" />}
            </button>
          </div>
        </div>
        <div className="flex min-h-6 items-center justify-between gap-3 px-2 pt-1.5 text-[11px] leading-5 text-[var(--ink-500)]">
          <span id="composer-hint" className="inline-flex min-w-0 items-center gap-1.5">
            <Keyboard className="hidden size-3.5 shrink-0 sm:block" aria-hidden="true" />
            <span className="hidden sm:inline">Enter 发送 · Shift + Enter 换行</span>
            <span className="sm:hidden">{authenticated ? '点右侧按钮发送' : '登录后即可记录'}</span>
            {nearLimit && <span className="ml-1 text-[var(--clay-600)]">还可以输入 {Math.max(0, 4000 - value.length)} 字</span>}
          </span>
          <span aria-live="polite" className={cn('shrink-0', sending ? 'text-[var(--leaf-700)]' : !online ? 'text-[var(--clay-600)]' : '')}>
            {statusText || (authenticated ? '事实只保存在你的账号里' : '不登录不会保存任何内容')}
          </span>
        </div>
      </div>
    </div>
  )
}
