import type { ActionItem, AppState, Goal } from '@/types'

export interface DailyFocusCandidate {
  key: string
  kind: 'action' | 'goal-next'
  /** 仅 kind === 'action' 时存在：今天已经加入的关联行动。 */
  actionId?: string
  goalId: string
  goalTitle: string
  title: string
}

export interface PendingNextStepPrompt {
  goalId: string
  goalTitle: string
  actionId: string
  actionTitle: string
}

export interface TodayFacts {
  focus: { action: ActionItem; goalTitle: string } | null
  completedGoalActions: { action: ActionItem; goalTitle: string }[]
  ordinaryCompleted: number
  ordinaryPending: number
  isEmpty: boolean
}

export function findExistingGoal(action: ActionItem, state: AppState): Goal | undefined {
  if (!action.goalId) return undefined
  return state.goals.find((goal) => goal.id === action.goalId)
}

/**
 * 今日关键进展的候选：只包含今天尚未完成、仍关联目标且目标仍存在的行动，
 * 以及仍有关联目标下一步可加入今天的目标。
 * 当天已有关键进展（无论完成与否）时，它自身不会出现在候选里；若它已完成，则没有任何候选。
 */
export function getDailyFocusCandidates(state: AppState, today: string): DailyFocusCandidate[] {
  const goalById = new Map(state.goals.map((goal) => [goal.id, goal]))
  const todayActions = state.actions.filter((action) => action.date === today)
  const currentFocus = todayActions.find((action) => action.isDailyFocus === true)
  if (currentFocus?.completed) return []
  const currentFocusId = currentFocus?.id

  const existing = todayActions.filter(
    (action) =>
      !action.completed &&
      action.id !== currentFocusId &&
      Boolean(action.goalId && goalById.has(action.goalId)),
  )
  const existingKeys = new Set(existing.map((action) => `${action.goalId}\u0000${action.title}`))
  const actionCandidates: DailyFocusCandidate[] = existing.map((action) => {
    const goal = goalById.get(action.goalId!)!
    return {
      key: `action:${action.id}`,
      kind: 'action',
      actionId: action.id,
      goalId: goal.id,
      goalTitle: goal.title,
      title: action.title,
    }
  })

  const goalCandidates: DailyFocusCandidate[] = []
  for (const goal of state.goals) {
    const title = goal.nextAction.trim()
    if (!title) continue
    if (currentFocus && currentFocus.goalId === goal.id && currentFocus.title === title) continue
    if (existingKeys.has(`${goal.id}\u0000${title}`)) continue
    goalCandidates.push({
      key: `goal:${goal.id}`,
      kind: 'goal-next',
      goalId: goal.id,
      goalTitle: goal.title,
      title,
    })
  }

  return [...actionCandidates, ...goalCandidates]
}

/**
 * 非关键的来源目标下一步完成后，若目标当前没有下一步，则保留一条非阻断提示。
 * 只看每个目标最近一次完成的来源行动：若最近一次是今日关键进展，则不主动提示再选。
 */
export function getPendingNextStepPrompts(state: AppState): PendingNextStepPrompt[] {
  const goalById = new Map(state.goals.map((goal) => [goal.id, goal]))
  const latestByGoal = new Map<string, { action: ActionItem; completedAt: string }>()
  for (const action of state.actions) {
    if (!action.completed || action.fromGoalNextAction !== true) continue
    if (!action.goalId || !goalById.has(action.goalId)) continue
    const completedAt = typeof action.completedAt === 'string' ? action.completedAt : ''
    const previous = latestByGoal.get(action.goalId)
    if (!previous || completedAt >= previous.completedAt) {
      latestByGoal.set(action.goalId, { action, completedAt })
    }
  }

  const prompts: PendingNextStepPrompt[] = []
  for (const goal of state.goals) {
    if (goal.nextAction.trim() !== '') continue
    const latest = latestByGoal.get(goal.id)
    if (!latest) continue
    if (latest.action.isDailyFocus === true) continue
    prompts.push({
      goalId: goal.id,
      goalTitle: goal.title,
      actionId: latest.action.id,
      actionTitle: latest.action.title,
    })
  }
  return prompts
}

/** 复盘页的事实摘要：只统计传入的当天。 */
export function getTodayFacts(state: AppState, today: string): TodayFacts {
  const goalById = new Map(state.goals.map((goal) => [goal.id, goal]))
  const todayActions = state.actions.filter((action) => action.date === today)
  const linked = (action: ActionItem) => Boolean(action.goalId && goalById.has(action.goalId))

  const focusAction = todayActions.find((action) => action.isDailyFocus === true && linked(action))
  const focus = focusAction
    ? { action: focusAction, goalTitle: goalById.get(focusAction.goalId!)!.title }
    : null
  const completedGoalActions = todayActions
    .filter((action) => action.completed && linked(action))
    .map((action) => ({ action, goalTitle: goalById.get(action.goalId!)!.title }))
  const ordinary = todayActions.filter((action) => !linked(action))
  const ordinaryCompleted = ordinary.filter((action) => action.completed).length
  const ordinaryPending = ordinary.length - ordinaryCompleted

  return {
    focus,
    completedGoalActions,
    ordinaryCompleted,
    ordinaryPending,
    isEmpty: !focus && completedGoalActions.length === 0 && ordinary.length === 0,
  }
}

/**
 * 为复盘页“今天，什么值得肯定？”生成系统草稿。
 * 只有今天已完成且仍关联着存在目标的行动才会进入草稿；没有任何完成记录时返回空字符串。
 */
export function buildAffirmationDraft(state: AppState, today: string): string {
  const goalById = new Map(state.goals.map((goal) => [goal.id, goal]))
  const completedLinked = state.actions
    .map((action, index) => ({ action, index }))
    .filter(
      ({ action }) =>
        action.date === today &&
        action.completed &&
        Boolean(action.goalId && goalById.has(action.goalId)),
    )
    .sort((left, right) => {
      const leftTime = left.action.completedAt ?? ''
      const rightTime = right.action.completedAt ?? ''
      if (leftTime !== rightTime) return leftTime < rightTime ? -1 : 1
      return left.index - right.index
    })
  if (completedLinked.length === 0) return ''

  const actionTitles: string[] = []
  const goalTitles: string[] = []
  for (const { action } of completedLinked) {
    const title = action.title.trim()
    if (title && !actionTitles.includes(title)) actionTitles.push(title)
    const goalTitle = goalById.get(action.goalId!)!.title.trim()
    if (goalTitle && !goalTitles.includes(goalTitle)) goalTitles.push(goalTitle)
  }
  if (actionTitles.length === 0 || goalTitles.length === 0) return ''
  return `完成了${actionTitles.join('、')}，推进了${goalTitles.join('、')}。`
}
