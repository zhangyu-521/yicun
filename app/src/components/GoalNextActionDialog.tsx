import { useRef, useState, type FormEvent } from 'react'
import { toast } from 'sonner'
import { Button } from '@/components/ui/button'
import {
  Dialog,
  DialogContent,
  DialogDescription,
  DialogFooter,
  DialogHeader,
  DialogTitle,
} from '@/components/ui/dialog'
import { Label } from '@/components/ui/label'
import { Textarea } from '@/components/ui/textarea'
import { useApp } from '@/store/AppContext'
import type { Goal } from '@/types'

const NEXT_ACTION_MAX_LENGTH = 100

interface GoalNextActionDialogProps {
  goal: Goal
  onClose: () => void
}

/** 设定 / 修改目标下一步。挂载即打开，卸载即关闭；每次打开都会从目标当前值重新初始化。 */
export function GoalNextActionDialog({ goal, onClose }: GoalNextActionDialogProps) {
  const { setGoalNextAction } = useApp()
  const [value, setValue] = useState(goal.nextAction)
  const [error, setError] = useState('')
  const inputRef = useRef<HTMLTextAreaElement>(null)
  function handleSubmit(event: FormEvent) {
    event.preventDefault()
    if (value.trim().length > NEXT_ACTION_MAX_LENGTH) {
      setError('最多 100 字')
      return
    }
    const result = setGoalNextAction(goal.id, value)
    if (!result.ok) {
      setError(result.error)
      return
    }
    toast.success(result.nextAction ? '已保存' : '已清空')
    onClose()
  }

  return (
    <Dialog open onOpenChange={(open) => { if (!open) onClose() }}>
      <DialogContent
        className="max-h-[min(88dvh,42rem)] overflow-y-auto rounded-3xl border-none bg-[var(--surface)] p-6 shadow-[var(--shadow-soft)] sm:p-8"
        onOpenAutoFocus={(event) => {
          event.preventDefault()
          inputRef.current?.focus()
        }}
      >
        <form onSubmit={handleSubmit}>
          <DialogHeader className="pr-10">
            <DialogTitle className="font-display text-2xl font-medium">下一步</DialogTitle>
            <DialogDescription className="sr-only">为「{goal.title}」设置下一步，留空可清除。</DialogDescription>
          </DialogHeader>
          <div className="grid gap-2 py-6">
            <Label htmlFor="goal-next-action" className="text-sm font-medium">下一步</Label>
            <Textarea
              ref={inputRef}
              id="goal-next-action"
              value={value}
              onChange={(event) => {
                setValue(event.target.value)
                if (error) setError('')
              }}
              className="min-h-24 rounded-xl bg-[var(--field)] px-4 py-3 text-base leading-7"
              aria-invalid={Boolean(error)}
              aria-describedby={error ? 'goal-next-action-error' : 'goal-next-action-hint'}
            />
            {error ? (
              <p id="goal-next-action-error" role="alert" className="text-sm text-[var(--danger)]">{error}</p>
            ) : (
              <p id="goal-next-action-hint" className="sr-only">最多 100 字，留空保存可清除下一步。</p>
            )}
          </div>
          <DialogFooter className="gap-3">
            <Button
              type="button"
              variant="outline"
              onClick={onClose}
              className="min-h-11 rounded-full border-[var(--line-strong)] bg-[var(--surface)] px-5 text-[var(--foreground)] hover:bg-[var(--nav-hover)] hover:text-[var(--foreground)]"
            >
              取消
            </Button>
            <Button type="submit" aria-label="保存下一步" className="min-h-11 rounded-full px-6">保存</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
