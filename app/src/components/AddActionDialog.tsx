import { useState, type FormEvent } from 'react'
import { Plus } from 'lucide-react'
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
import { useApp } from '@/store/AppContext'

export function AddActionDialog() {
  const { state, addAction } = useApp()
  const [open, setOpen] = useState(false)
  const [title, setTitle] = useState('')
  const [goalId, setGoalId] = useState('')
  const [error, setError] = useState('')

  function handleSubmit(event: FormEvent) {
    event.preventDefault()
    if (!title.trim()) {
      setError('请输入行动')
      return
    }
    addAction(title, goalId)
    setTitle('')
    setGoalId('')
    setError('')
    setOpen(false)
    toast.success('已添加')
  }

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button aria-label="添加行动" className="min-h-11 rounded-full px-5">
          <Plus aria-hidden="true" />
          添加
        </Button>
      </DialogTrigger>
      <DialogContent className="rounded-3xl border-none bg-[var(--surface)] p-6 shadow-[var(--shadow-soft)] sm:p-8">
        <form onSubmit={handleSubmit}>
          <DialogHeader className="pr-10">
            <DialogTitle className="font-display text-2xl font-medium">添加行动</DialogTitle>
            <DialogDescription className="sr-only">写下一个具体、可完成的小行动。</DialogDescription>
          </DialogHeader>
          <div className="grid gap-5 py-6">
            <div className="grid gap-2">
              <Label htmlFor="action-title">行动</Label>
              <Input
                id="action-title"
                autoFocus
                value={title}
                onChange={(event) => setTitle(event.target.value)}
                className="min-h-12 rounded-xl bg-[var(--field)] px-4 text-base"
                aria-describedby={error ? 'action-error' : undefined}
              />
              {error && <p id="action-error" role="alert" className="text-sm text-[var(--danger)]">{error}</p>}
            </div>
            {state.goals.length > 0 && (
              <div className="grid gap-2">
                <Label htmlFor="action-goal">目标</Label>
                <select
                  id="action-goal"
                  value={goalId}
                  onChange={(event) => setGoalId(event.target.value)}
                  className="min-h-12 w-full rounded-xl border border-[var(--line)] bg-[var(--field)] px-4 text-base outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
                >
                  <option value="">不关联</option>
                  {state.goals.map((goal) => (
                    <option key={goal.id} value={goal.id}>{goal.title}</option>
                  ))}
                </select>
              </div>
            )}
          </div>
          <DialogFooter>
            <Button type="submit" className="min-h-11 rounded-full px-6">添加</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
