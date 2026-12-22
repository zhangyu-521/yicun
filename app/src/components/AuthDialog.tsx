import { useState, type FormEvent } from 'react'
import { LogOut, UserRound } from 'lucide-react'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
  DialogTrigger,
} from '@/components/ui/dialog'
import { Input } from '@/components/ui/input'
import { Label } from '@/components/ui/label'
import { cn } from '@/lib/utils'
import { useAuth } from '@/store/AuthContext'

export function AuthDialog({ compact = false, primary = false }: { compact?: boolean; primary?: boolean }) {
  const { session, login, register, logout } = useAuth()
  const [open, setOpen] = useState(false)
  const [mode, setMode] = useState<'login' | 'register'>('login')
  const [username, setUsername] = useState('')
  const [password, setPassword] = useState('')
  const [displayName, setDisplayName] = useState('')
  const [pending, setPending] = useState(false)
  const [error, setError] = useState('')

  function handleOpenChange(nextOpen: boolean) {
    setOpen(nextOpen)
    if (nextOpen) {
      setUsername('')
      setError('')
    }
  }

  async function handleSubmit(event: FormEvent) {
    event.preventDefault()
    if (!/^[A-Za-z0-9_]{3,32}$/.test(username)) {
      setError('用户名 3～32 位，字母、数字或下划线')
      return
    }
    if (password.length < 8 || password.length > 128) {
      setError('密码 8～128 位')
      return
    }
    setPending(true)
    setError('')
    try {
      if (mode === 'login') {
        await login(username, password)
        toast.success('已登录')
      } else {
        await register(username, password, displayName.trim())
        toast.success('已注册')
      }
      setOpen(false)
      setPassword('')
    } catch (reason) {
      setError(reason instanceof Error ? reason.message : '操作失败')
    } finally {
      setPending(false)
    }
  }

  function handleLogout() {
    logout()
    setOpen(false)
    toast.success('已退出')
  }

  return (
    <Dialog open={open} onOpenChange={handleOpenChange}>
      <DialogTrigger asChild>
        <button
          type="button"
          className={cn(
            compact
              ? 'grid size-11 place-items-center rounded-full text-[var(--muted-foreground)] hover:bg-[var(--nav-hover)] hover:text-[var(--foreground)]'
              : primary
                ? 'inline-flex min-h-11 items-center justify-center gap-2 rounded-full bg-[var(--primary)] px-6 text-sm font-medium text-[var(--primary-foreground)] transition-opacity hover:opacity-90'
                : 'flex min-h-11 w-full cursor-pointer items-center gap-2 rounded-lg px-2 text-left text-sm text-[var(--muted-foreground)] transition-colors hover:text-[var(--foreground)]',
            'cursor-pointer focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]',
          )}
          aria-label={session ? `账号：${session.user.displayName}` : '登录或注册'}
        >
          <UserRound className="size-4 shrink-0" aria-hidden="true" />
          {!compact && <span className="truncate">{session ? session.user.displayName : '登录'}</span>}
        </button>
      </DialogTrigger>
      <DialogContent className="rounded-3xl border-none bg-[var(--surface)] p-6 shadow-[var(--shadow-soft)] sm:p-8">
        {session ? (
          <>
            <DialogHeader className="pr-10">
              <DialogTitle className="font-display text-2xl font-medium">账号</DialogTitle>
              <DialogDescription className="sr-only">账号信息与退出登录。</DialogDescription>
            </DialogHeader>
            <div className="my-6 border-y border-[var(--line)] py-5">
              <p className="font-display text-2xl font-semibold">{session.user.displayName}</p>
              <p className="mt-1 text-sm text-[var(--muted-foreground)]">@{session.user.username}</p>
            </div>
            <DialogFooter>
              <Button type="button" variant="outline" onClick={handleLogout} aria-label="退出登录" className="min-h-11 rounded-full border-[var(--line-strong)] bg-transparent px-6 shadow-none hover:bg-transparent hover:text-[var(--danger)]">
                <LogOut aria-hidden="true" />
                退出
              </Button>
            </DialogFooter>
          </>
        ) : (
          <form onSubmit={handleSubmit}>
            <DialogHeader className="pr-10">
              <DialogTitle className="font-display text-2xl font-medium">
                {mode === 'login' ? '登录' : '注册'}
              </DialogTitle>
              <DialogDescription className="sr-only">登录用于同步地址。</DialogDescription>
            </DialogHeader>
            <div className="mt-6 grid grid-cols-2 rounded-full bg-[var(--nav-hover)] p-1">
              <button
                type="button"
                onClick={() => { setMode('login'); setError('') }}
                aria-pressed={mode === 'login'}
                className={cn(
                  'min-h-11 rounded-full text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]',
                  mode === 'login' ? 'bg-[var(--surface)] text-[var(--primary)]' : 'text-[var(--muted-foreground)]',
                )}
              >
                登录
              </button>
              <button
                type="button"
                onClick={() => { setMode('register'); setError('') }}
                aria-pressed={mode === 'register'}
                className={cn(
                  'min-h-11 rounded-full text-sm font-medium transition-colors focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]',
                  mode === 'register' ? 'bg-[var(--surface)] text-[var(--primary)]' : 'text-[var(--muted-foreground)]',
                )}
              >
                注册
              </button>
            </div>
            <div className="grid gap-5 py-6">
              {mode === 'register' && (
                <div className="grid gap-2">
                  <Label htmlFor="auth-display-name">称呼（可选）</Label>
                  <Input
                    id="auth-display-name"
                    value={displayName}
                    onChange={(event) => setDisplayName(event.target.value)}
                    autoComplete="name"
                    className="min-h-12 rounded-xl bg-[var(--field)] px-4 text-base"
                  />
                </div>
              )}
              <div className="grid gap-2">
                <Label htmlFor="auth-username">用户名</Label>
                <Input
                  id="auth-username"
                  autoFocus
                  value={username}
                  onChange={(event) => setUsername(event.target.value)}
                  autoComplete="username"
                  className="min-h-12 rounded-xl bg-[var(--field)] px-4 text-base"
                />
              </div>
              <div className="grid gap-2">
                <Label htmlFor="auth-password">密码</Label>
                <Input
                  id="auth-password"
                  type="password"
                  value={password}
                  onChange={(event) => setPassword(event.target.value)}
                  autoComplete={mode === 'login' ? 'current-password' : 'new-password'}
                  className="min-h-12 rounded-xl bg-[var(--field)] px-4 text-base"
                />
              </div>
              {error && <p role="alert" className="text-sm leading-6 text-[var(--danger)]">{error}</p>}
            </div>
            <DialogFooter>
              <Button
                type="submit"
                disabled={pending}
                aria-label={mode === 'login' ? '登录并连接地址簿' : '注册并连接地址簿'}
                className="min-h-11 rounded-full px-7"
              >
                {pending ? '请稍候' : mode === 'login' ? '登录' : '注册'}
              </Button>
            </DialogFooter>
          </form>
        )}
      </DialogContent>
    </Dialog>
  )
}
