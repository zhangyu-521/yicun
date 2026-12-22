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
import { Textarea } from '@/components/ui/textarea'
import { useApp } from '@/store/AppContext'

export function AddGoalDialog() {
  const { addGoal } = useApp()
  const [open, setOpen] = useState(false)
  const [title, setTitle] = useState('')
  const [why, setWhy] = useState('')
  const [targetDate, setTargetDate] = useState('')
  const [error, setError] = useState('')

  function handleSubmit(event: FormEvent) {
    event.preventDefault()
    if (!title.trim()) {
      setError('请输入名称')
      return
    }
    addGoal(title, why, targetDate)
    setTitle('')
    setWhy('')
    setTargetDate('')
    setError('')
    setOpen(false)
    toast.success('已创建')
  }

  return (
    <Dialog open={open} onOpenChange={setOpen}>
      <DialogTrigger asChild>
        <Button aria-label="新目标" className="min-h-11 rounded-full px-5">
          <Plus aria-hidden="true" />
          新建
        </Button>
      </DialogTrigger>
      <DialogContent className="rounded-3xl border-none bg-[var(--surface)] p-6 shadow-[var(--shadow-soft)] sm:p-8">
        <form onSubmit={handleSubmit}>
          <DialogHeader className="pr-10">
            <DialogTitle className="font-display text-2xl font-medium">新建目标</DialogTitle>
            <DialogDescription className="sr-only">写下一个想持续推进的方向。</DialogDescription>
          </DialogHeader>
          <div className="grid gap-5 py-6">
            <div className="grid gap-2">
              <Label htmlFor="goal-title">名称</Label>
              <Input
                id="goal-title"
                autoFocus
                value={title}
                onChange={(event) => setTitle(event.target.value)}
                className="min-h-12 rounded-xl bg-[var(--field)] px-4 text-base"
                aria-describedby={error ? 'goal-error' : undefined}
              />
              {error && <p id="goal-error" role="alert" className="text-sm text-[var(--danger)]">{error}</p>}
            </div>
            <div className="grid gap-2">
              <Label htmlFor="goal-why">为什么</Label>
              <Textarea
                id="goal-why"
                value={why}
                onChange={(event) => setWhy(event.target.value)}
                className="min-h-24 rounded-xl bg-[var(--field)] px-4 py-3 text-base"
              />
            </div>
            <div className="grid gap-2">
              <Label htmlFor="goal-date">日期（可选）</Label>
              <Input
                id="goal-date"
                type="date"
                value={targetDate}
                onChange={(event) => setTargetDate(event.target.value)}
                className="min-h-12 rounded-xl bg-[var(--field)] px-4 text-base"
              />
            </div>
          </div>
          <DialogFooter>
            <Button type="submit" className="min-h-11 rounded-full px-6">创建</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
