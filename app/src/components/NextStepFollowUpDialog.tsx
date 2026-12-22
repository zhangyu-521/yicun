import { useRef, useState, type FormEvent } from 'react'
import { Sprout } from 'lucide-react'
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
import type { NextStepFollowUp } from '@/types'

const NEXT_ACTION_MAX_LENGTH = 100

interface NextStepFollowUpDialogProps {
  followUp: NextStepFollowUp
  onClose: () => void
}

/** “接下来”：关键进展完成时自动打开，也由非关键来源行动完成后的提示打开。只更新目标 nextAction，不新建行动。 */
export function NextStepFollowUpDialog({ followUp, onClose }: NextStepFollowUpDialogProps) {
  const { setGoalNextAction } = useApp()
  const [value, setValue] = useState(followUp.initialNextAction)
  const [error, setError] = useState('')
  const inputRef = useRef<HTMLTextAreaElement>(null)

  function handleSubmit(event: FormEvent) {
    event.preventDefault()
    const trimmed = value.trim()
    if (!trimmed) {
      setError('请输入下一步')
      return
    }
    if (trimmed.length > NEXT_ACTION_MAX_LENGTH) {
      setError('最多 100 字')
      return
    }
    const result = setGoalNextAction(followUp.goalId, value)
    if (!result.ok) {
      setError(result.error)
      return
    }
    toast.success('已保存')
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
            <DialogTitle className="font-display text-2xl font-medium">接下来</DialogTitle>
            <DialogDescription className="sr-only">为所属目标设置下一步，不会新建行动。稍后设置不回滚完成状态。</DialogDescription>
          </DialogHeader>

          <div className="mt-6 rounded-2xl bg-[var(--field)] p-4 sm:p-5">
            <div className="flex items-start gap-3">
              <span className="grid size-9 shrink-0 place-items-center rounded-full bg-[var(--nav-active)] text-[var(--primary)]">
                <Sprout className="size-4" aria-hidden="true" />
              </span>
              <div className="min-w-0 flex-1">
                <p className="text-xs leading-5 text-[var(--muted-foreground)]">{followUp.actionTitle}</p>
                <p className="font-display mt-1 text-lg leading-7 font-medium break-words">{followUp.goalTitle}</p>
              </div>
            </div>
          </div>

          <div className="grid gap-2 py-6">
            <Label htmlFor="follow-up-next-action" className="text-sm font-medium">下一步</Label>
            <Textarea
              ref={inputRef}
              id="follow-up-next-action"
              value={value}
              onChange={(event) => {
                setValue(event.target.value)
                if (error) setError('')
              }}
              className="min-h-24 rounded-xl bg-[var(--field)] px-4 py-3 text-base leading-7"
              aria-invalid={Boolean(error)}
              aria-describedby={error ? 'follow-up-next-action-error' : 'follow-up-next-action-hint'}
            />
            {error ? (
              <p id="follow-up-next-action-error" role="alert" className="text-sm text-[var(--danger)]">{error}</p>
            ) : (
              <p id="follow-up-next-action-hint" className="sr-only">最多 100 字，只更新目标下一步。</p>
            )}
          </div>

          <DialogFooter className="gap-3">
            <Button
              type="button"
              variant="outline"
              onClick={onClose}
              aria-label="稍后设置"
              className="min-h-11 rounded-full border-[var(--line-strong)] bg-[var(--surface)] px-5 text-[var(--foreground)] hover:bg-[var(--nav-hover)] hover:text-[var(--foreground)]"
            >
              稍后
            </Button>
            <Button type="submit" aria-label="保存下一步" className="min-h-11 rounded-full px-6">保存</Button>
          </DialogFooter>
        </form>
      </DialogContent>
    </Dialog>
  )
}
