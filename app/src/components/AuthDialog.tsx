import { useEffect, useRef, useState, type FormEvent } from 'react'
import { LoaderCircle, LockKeyhole } from 'lucide-react'
import { toast } from 'sonner'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { cn } from '@/lib/utils'
import { useAuth } from '@/store/AuthContext'

interface AuthDialogProps {
  open: boolean
  onOpenChange: (open: boolean) => void
  initialMode?: 'login' | 'register'
  /** 用户主动关闭（X / Esc / 遮罩）时回调；成功登录的关闭不会触发。 */
  onCancel?: () => void
  /** 登录/注册成功后回调；用于发送登录前输入的待发送内容。 */
  onAuthenticated?: () => void
}

export function AuthDialog({ open, onOpenChange, initialMode = 'login', onCancel, onAuthenticated }: AuthDialogProps) {
  const { login, register } = useAuth()
  const [mode, setMode] = useState<'login' | 'register'>(initialMode)
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [displayName, setDisplayName] = useState('')
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')
  const usernameRef = useRef<HTMLInputElement>(null)

  useEffect(() => {
    if (!open) return
    setMode(initialMode)
    setUsername('')
    setPassword('')
    setDisplayName('')
    setError('')
    setPending(false)
  }, [open, initialMode])

  useEffect(() => {
    if (!open || pending) return
    const timer = window.setTimeout(() => usernameRef.current?.focus(), 80)
    return () => window.clearTimeout(timer)
  }, [open, pending, mode])

  function handleOpenChange(nextOpen: boolean) {
    if (pending && !nextOpen) return
    if (!nextOpen) {
      setError('')
      onCancel?.()
    }
    onOpenChange(nextOpen)
  }

  function switchMode(next: 'login' | 'register') {
    if (pending || next === mode) return
    setMode(next)
    setError('')
  }

  async function handleSubmit(event: FormEvent<HTMLFormElement>) {
    event.preventDefault()
    if (pending) return
    const name = username.trim()
    if (!/^[A-Za-z0-9_]{3,32}$/.test(name)) {
      setError('用户名需为 3～32 位字母、数字或下划线。')
      return
    }
    if (password.length < 8 || password.length > 128) {
      setError('密码需为 8～128 位。')
      return
    }
    if (mode === 'register' && displayName.trim().length > 32) {
      setError('称呼最多 32 个字。')
      return
    }
    setPending(true)
    setError('')
    try {
      if (mode === 'login') {
        await login(name, password)
        toast.success('已登录，欢迎回来。')
      } else {
        await register(name, password, displayName.trim())
        toast.success('已注册，欢迎来到一寸。')
      }
      setPassword('')
      onOpenChange(false)
      onAuthenticated?.()
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '操作失败，请稍后重试。')
    } finally {
      setPending(false)
    }
  }

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogContent
        className="auth-dialog max-w-[calc(100vw-2rem)] gap-0 overflow-hidden rounded-[28px] border border-[var(--line)] bg-[var(--surface)] p-0 shadow-[var(--shadow-lift)] sm:max-w-[420px]"
        onOpenAutoFocus={(event) => {
          event.preventDefault()
          usernameRef.current?.focus()
        }}
      >
        <div className="relative px-6 pb-6 pt-7 sm:px-8 sm:pb-8 sm:pt-8">
          <div aria-hidden="true" className="auth-dialog-glow pointer-events-none absolute inset-x-0 top-0 h-36" />
          <DialogHeader className="relative pr-10 text-left">
            <span className="mb-4 inline-flex size-11 items-center justify-center rounded-[14px] bg-[var(--primary)] text-[var(--paper-50)] shadow-[0_8px_18px_-10px_oklch(30%_0.06_155/0.7)]">
              <LockKeyhole className="size-5" aria-hidden="true" />
            </span>
            <DialogTitle className="font-display text-[26px] font-semibold leading-tight tracking-[0.06em] text-[var(--foreground)]">
              {mode === 'login' ? '回到一寸' : '在一寸落笔'}
            </DialogTitle>
            <DialogDescription className="mt-1.5 text-sm leading-6 text-[var(--muted-foreground)]">
              登录后，说的每件事都会收进你的账号里。
            </DialogDescription>
          </DialogHeader>

          <div className="relative mt-6 grid grid-cols-2 gap-1 rounded-full bg-[var(--paper-100)] p-1" role="tablist" aria-label="登录或注册">
            {(['login', 'register'] as const).map((item) => (
              <button
                key={item}
                type="button"
                role="tab"
                aria-selected={mode === item}
                disabled={pending}
                onClick={() => switchMode(item)}
                className={cn(
                  'min-h-11 rounded-full text-sm font-medium transition-all duration-200 focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] disabled:cursor-not-allowed disabled:opacity-60',
                  mode === item
                    ? 'bg-[var(--surface)] text-[var(--primary)] shadow-[0_1px_3px_oklch(30%_0.03_150/0.12)]'
                    : 'text-[var(--muted-foreground)] hover:text-[var(--foreground)]',
                )}
              >
                {item === 'login' ? '登录' : '注册'}
              </button>
            ))}
          </div>

          <form onSubmit={handleSubmit} noValidate>
            <div className="grid gap-4 py-6">
              {mode === 'register' && (
                <div className="grid gap-2">
                  <Label htmlFor="auth-display-name" className="text-[13px] font-medium text-[var(--ink-900)]">
                    称呼<span className="ml-1 font-normal text-[var(--muted-foreground)]">（可选）</span>
                  </Label>
                  <Input
                    id="auth-display-name"
                    value={displayName}
                    onChange={(event) => setDisplayName(event.target.value)}
                    autoComplete="name"
                    maxLength={32}
                    placeholder="希望一寸怎么称呼你"
                    disabled={pending}
                    className="min-h-12 rounded-[14px] border-[var(--line)] bg-[var(--field)] px-4 text-base placeholder:text-[var(--muted-foreground)]/60 focus-visible:ring-[var(--ring)]"
                  />
                </div>
              )}
              <div className="grid gap-2">
                <Label htmlFor="auth-username" className="text-[13px] font-medium text-[var(--ink-900)]">用户名</Label>
                <Input
                  id="auth-username"
                  ref={usernameRef}
                  value={username}
                  onChange={(event) => { setUsername(event.target.value); if (error) setError('') }}
                  autoComplete="username"
                  autoCapitalize="none"
                  spellCheck={false}
                  maxLength={32}
                  placeholder="3～32 位字母、数字或下划线"
                  disabled={pending}
                  aria-invalid={Boolean(error) || undefined}
                  className="min-h-12 rounded-[14px] border-[var(--line)] bg-[var(--field)] px-4 text-base placeholder:text-[var(--muted-foreground)]/60 focus-visible:ring-[var(--ring)]"
                />
              </div>
              <div className="grid gap-2">
                <Label htmlFor="auth-password" className="text-[13px] font-medium text-[var(--ink-900)]">密码</Label>
                <Input
                  id="auth-password"
                  type="password"
                  value={password}
                  onChange={(event) => { setPassword(event.target.value); if (error) setError('') }}
                  autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
                  maxLength={128}
                  placeholder={mode === 'register' ? '至少 8 位' : '输入密码'}
                  disabled={pending}
                  aria-invalid={Boolean(error) || undefined}
                  className="min-h-12 rounded-[14px] border-[var(--line)] bg-[var(--field)] px-4 text-base placeholder:text-[var(--muted-foreground)]/60 focus-visible:ring-[var(--ring)]"
                />
              </div>
              {error && (
                <p role="alert" className="rounded-[14px] bg-[var(--danger-soft)] px-3.5 py-2.5 text-sm leading-6 text-[var(--danger)]">
                  {error}
                </p>
              )}
            </div>
            <button
              type="submit"
              disabled={pending}
              className="inline-flex min-h-12 w-full items-center justify-center gap-2 rounded-full bg-[var(--primary)] px-6 text-[15px] font-medium tracking-[0.04em] text-[var(--primary-foreground)] shadow-[0_12px_24px_-14px_oklch(30%_0.07_155/0.8)] transition-all duration-200 hover:bg-[var(--leaf-700)] active:scale-[0.985] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] focus-visible:ring-offset-2 focus-visible:ring-offset-[var(--surface)] disabled:cursor-not-allowed disabled:opacity-60"
            >
              {pending && <LoaderCircle className="size-4 animate-spin" aria-hidden="true" />}
              {pending ? (mode === 'login' ? '正在登录…' : '正在注册…') : mode === 'login' ? '登录' : '注册并开始记录'}
            </button>
            <p className="mt-4 text-center text-xs leading-5 text-[var(--muted-foreground)]">
              {mode === 'login' ? '还没有账号？' : '已经有一寸账号？'}
              <button
                type="button"
                disabled={pending}
                onClick={() => switchMode(mode === 'login' ? 'register' : 'login')}
                className="ml-1 min-h-8 rounded-md px-1 font-medium text-[var(--primary)] underline decoration-[var(--leaf-300)] underline-offset-4 transition-colors hover:text-[var(--leaf-700)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)] disabled:opacity-60"
              >
                {mode === 'login' ? '去注册' : '去登录'}
              </button>
            </p>
          </form>
        </div>
      </DialogContent>
    </Dialog>
  )
}
