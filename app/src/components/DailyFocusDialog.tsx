import { useState } from 'react'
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
import { getDailyFocusCandidates, type DailyFocusCandidate } from '@/lib/closure'
import { useApp } from '@/store/AppContext'

interface DailyFocusDialogProps {
  today: string
  replacing: boolean
  onClose: () => void
}

/** 选择 / 更换今日关键进展。候选来自当天已有关联目标的未完成行动，或仍有关联目标下一步的目标。 */
export function DailyFocusDialog({ today, replacing, onClose }: DailyFocusDialogProps) {
  const { state, setDailyFocus, addGoalNextActionToToday } = useApp()
  const [error, setError] = useState('')
  const candidates = getDailyFocusCandidates(state, today)
  const existingActions = candidates.filter((candidate) => candidate.kind === 'action')
  const goalNextSteps = candidates.filter((candidate) => candidate.kind === 'goal-next')

  function handlePick(candidate: DailyFocusCandidate) {
    setError('')
    let actionId = candidate.actionId
    let addedFromGoal = false
    if (candidate.kind === 'goal-next') {
      const added = addGoalNextActionToToday(candidate.goalId)
      if (added.status === 'unavailable') {
        setError(added.reason === 'empty' ? '下一步已为空' : '目标不存在')
        return
      }
      actionId = added.action.id
      addedFromGoal = added.status === 'added'
    }
    if (!actionId) return

    const result = setDailyFocus(actionId)
    if (!result.ok) {
      setError(result.error)
      return
    }
    if (result.replacedActionId) {
      toast.success('已更换')
    } else if (addedFromGoal) {
      toast.success('已设为关键')
    } else {
      toast.success('已设为关键')
    }
    onClose()
  }

  function renderCandidate(candidate: DailyFocusCandidate) {
    return (
      <button
        key={candidate.key}
        type="button"
        onClick={() => handlePick(candidate)}
        className="flex min-h-14 w-full cursor-pointer items-start justify-between gap-3 rounded-2xl border border-[var(--line)] bg-[var(--surface)] px-4 py-3 text-left transition-colors hover:border-[var(--line-strong)] hover:bg-[var(--nav-hover)] focus-visible:outline-none focus-visible:ring-2 focus-visible:ring-[var(--ring)]"
      >
        <span className="min-w-0 flex-1">
          <span className="block text-[15px] leading-6 font-medium break-words">{candidate.title}</span>
          <span className="mt-0.5 block text-xs leading-5 text-[var(--muted-foreground)] break-words">{candidate.goalTitle}</span>
        </span>
        <span className="mt-0.5 flex shrink-0 items-center gap-1 rounded-full bg-[var(--nav-active)] px-2.5 py-1 text-[11px] leading-4 font-medium text-[var(--primary)]">
          {candidate.kind === 'goal-next' ? '下一步' : '今天'}
        </span>
      </button>
    )
  }

  return (
    <Dialog open onOpenChange={(open) => { if (!open) onClose() }}>
      <DialogContent className="max-h-[min(88dvh,42rem)] w-[calc(100%-2rem)] overflow-y-auto rounded-3xl border-none bg-[var(--surface)] p-6 shadow-[var(--shadow-soft)] sm:max-w-lg sm:p-8">
        <DialogHeader className="pr-10">
          <DialogTitle className="font-display text-2xl font-medium">{replacing ? '换一项' : '选一项'}</DialogTitle>
          <DialogDescription className="sr-only">从今天未完成的关联行动或目标下一步中选择一件关键进展。</DialogDescription>
        </DialogHeader>

        <div className="mt-2 grid gap-6">
          {existingActions.length > 0 && (
            <section aria-labelledby="focus-existing-heading" className="grid">
              <h3 id="focus-existing-heading" className="mb-2 text-[11px] font-medium tracking-[0.08em] text-[var(--muted-foreground)]">今天的行动</h3>
              {existingActions.map(renderCandidate)}
            </section>
          )}
          {goalNextSteps.length > 0 && (
            <section aria-labelledby="focus-goal-next-heading" className="grid">
              <h3 id="focus-goal-next-heading" className="mb-2 text-[11px] font-medium tracking-[0.08em] text-[var(--muted-foreground)]">目标下一步</h3>
              {goalNextSteps.map(renderCandidate)}
            </section>
          )}
          {candidates.length === 0 && (
            <p className="rounded-2xl bg-[var(--nav-hover)] px-5 py-8 text-center text-sm leading-6 text-[var(--muted-foreground)]">没有可选项</p>
          )}
          {error && <p role="alert" className="text-sm leading-6 text-[var(--danger)]">{error}</p>}
        </div>

        <DialogFooter className="mt-2">
          <Button
            type="button"
            variant="outline"
            onClick={onClose}
            className="min-h-11 rounded-full border-[var(--line-strong)] bg-[var(--surface)] px-5 text-[var(--foreground)] hover:bg-[var(--nav-hover)] hover:text-[var(--foreground)]"
          >
            取消
          </Button>
        </DialogFooter>
      </DialogContent>
    </Dialog>
  )
}
