import type {
  WorkspaceActionPayload,
  WorkspaceGoalPayload,
  WorkspacePutPayload,
  WorkspaceReflectionPayload,
  WorkspaceSnapshot,
} from '@/lib/api'
import type { ActionItem, AppState, Goal, Reflection } from '@/types'

/** 当前活动工作区（沿用 v1 键名）。 */
export const ACTIVE_WORKSPACE_KEY = 'yicun.app-state.v1'
export const OWNER_KEY = 'yicun.app-state-owner.v1'
export const GUEST_WORKSPACE_KEY = 'yicun.app-state-guest.v1'
export const GUEST_MODIFIED_KEY = 'yicun.app-state-guest-modified.v1'
export const ACTIVE_MODIFIED_KEY = 'yicun.app-state-modified.v1'
export const CONFLICT_BACKUP_KEY = 'yicun.workspace-conflict-backup.v1'

export const accountCacheKey = (userId: string) => `yicun.app-state-cache.v1.${userId}`
export const syncMetaKey = (userId: string) => `yicun.workspace-sync.v1.${userId}`

export interface WorkspaceSyncMeta {
  revision: number
  dirty: boolean
}

export interface ConflictBackup {
  savedAt: string
  workspace: {
    goals: Goal[]
    actions: ActionItem[]
    reflections: Reflection[]
  }
}

function safeGet(key: string): string | null {
  try {
    return localStorage.getItem(key)
  } catch {
    return null
  }
}

function safeSet(key: string, value: string): boolean {
  try {
    localStorage.setItem(key, value)
    return true
  } catch {
    return false
  }
}

function safeRemove(key: string): void {
  try {
    localStorage.removeItem(key)
  } catch {
    // 忽略本机存储不可用：同步是 best-effort，不能打断本机操作。
  }
}

function readJson(key: string): unknown | null {
  const raw = safeGet(key)
  if (!raw) return null
  try {
    return JSON.parse(raw)
  } catch {
    return null
  }
}

export function readOwnerId(): string | null {
  const value = safeGet(OWNER_KEY)
  return value && value.trim() ? value : null
}

export function writeOwnerId(userId: string | null) {
  if (userId) safeSet(OWNER_KEY, userId)
  else safeRemove(OWNER_KEY)
}

export function readActiveModifiedFlag(): boolean | null {
  const raw = safeGet(ACTIVE_MODIFIED_KEY)
  if (raw === null) return null
  return raw === '1'
}

export function writeActiveModifiedFlag(modified: boolean) {
  safeSet(ACTIVE_MODIFIED_KEY, modified ? '1' : '0')
}

export function readGuestModifiedFlag(): boolean | null {
  const raw = safeGet(GUEST_MODIFIED_KEY)
  if (raw === null) return null
  return raw === '1'
}

export function writeGuestModifiedFlag(modified: boolean) {
  safeSet(GUEST_MODIFIED_KEY, modified ? '1' : '0')
}

export function readStoredWorkspaceJson(key: string): unknown | null {
  return readJson(key)
}

export function writeStoredAppState(key: string, state: AppState): boolean {
  return safeSet(key, JSON.stringify(state))
}

export function readAccountCacheJson(userId: string): unknown | null {
  return readJson(accountCacheKey(userId))
}

export function writeAccountCache(userId: string, state: AppState): boolean {
  return safeSet(accountCacheKey(userId), JSON.stringify(state))
}

export function readGuestWorkspaceJson(): unknown | null {
  return readJson(GUEST_WORKSPACE_KEY)
}

export function writeGuestWorkspace(state: AppState): boolean {
  return safeSet(GUEST_WORKSPACE_KEY, JSON.stringify(state))
}

export function readSyncMeta(userId: string): WorkspaceSyncMeta | null {
  const parsed = readJson(syncMetaKey(userId))
  if (!parsed || typeof parsed !== 'object') return null
  const candidate = parsed as { revision?: unknown; dirty?: unknown }
  if (
    typeof candidate.revision !== 'number' ||
    !Number.isFinite(candidate.revision) ||
    candidate.revision < 0 ||
    Math.floor(candidate.revision) !== candidate.revision
  ) {
    return null
  }
  return { revision: candidate.revision, dirty: candidate.dirty === true }
}

export function writeSyncMeta(userId: string, meta: WorkspaceSyncMeta): boolean {
  return safeSet(syncMetaKey(userId), JSON.stringify({ revision: meta.revision, dirty: meta.dirty }))
}

/** 选择「使用云端内容」前，把本机未同步的工作区（仅 goals/actions/reflections）备份到独立键。 */
export function writeConflictBackup(state: AppState): boolean {
  const backup: ConflictBackup = {
    savedAt: new Date().toISOString(),
    workspace: {
      goals: state.goals,
      actions: state.actions,
      reflections: state.reflections,
    },
  }
  return safeSet(CONFLICT_BACKUP_KEY, JSON.stringify(backup))
}

export function readConflictBackup(): ConflictBackup | null {
  const parsed = readJson(CONFLICT_BACKUP_KEY)
  if (!parsed || typeof parsed !== 'object') return null
  return parsed as ConflictBackup
}

/**
 * 构造 PUT /api/v1/workspace 的严格请求体：
 * - 只含契约允许的字段；不含 addresses / energy / updatedAt / 同步元数据
 * - 目标的 targetDate 为空时省略
 * - 未完成行动的 completedAt 省略；未关联目标不发送 goalId
 * - 布尔字段始终为真实 JSON 布尔值；复盘不发送 updatedAt
 */
export function buildWorkspacePutPayload(state: AppState, baseRevision: number): WorkspacePutPayload {
  const goalIds = new Set(state.goals.map((goal) => goal.id))

  const goals: WorkspaceGoalPayload[] = state.goals.map((goal) => {
    const payload: WorkspaceGoalPayload = {
      id: goal.id,
      title: goal.title,
      why: typeof goal.why === 'string' ? goal.why : '',
      progress: typeof goal.progress === 'number' && Number.isFinite(goal.progress) ? goal.progress : 0,
      nextAction: typeof goal.nextAction === 'string' ? goal.nextAction : '',
      createdAt: goal.createdAt,
    }
    if (typeof goal.targetDate === 'string' && goal.targetDate) {
      payload.targetDate = goal.targetDate
    }
    return payload
  })

  const actions: WorkspaceActionPayload[] = state.actions.map((action) => {
    const goalId = action.goalId && goalIds.has(action.goalId) ? action.goalId : undefined
    const completed = action.completed === true
    const payload: WorkspaceActionPayload = {
      id: action.id,
      title: action.title,
      date: action.date,
      completed,
      createdAt: action.createdAt,
      isDailyFocus: action.isDailyFocus === true && Boolean(goalId),
      fromGoalNextAction: action.fromGoalNextAction === true,
    }
    if (goalId) payload.goalId = goalId
    if (completed && typeof action.completedAt === 'string' && action.completedAt) {
      payload.completedAt = action.completedAt
    }
    return payload
  })

  const reflections: WorkspaceReflectionPayload[] = state.reflections.map((reflection) => ({
    date: reflection.date,
    win: typeof reflection.win === 'string' ? reflection.win : '',
    lesson: typeof reflection.lesson === 'string' ? reflection.lesson : '',
    nextStep: typeof reflection.nextStep === 'string' ? reflection.nextStep : '',
  }))

  return { baseRevision, goals, actions, reflections }
}

/**
 * 把服务端快照转换为本地工作区形状（仅 goals/actions/reflections）。
 * 只映射本地字段，不携带远端 updatedAt 之外的额外字段；地址与能量由调用方保留本机当前值。
 */
export function remoteToLocalWorkspace(remote: WorkspaceSnapshot): {
  goals: Goal[]
  actions: ActionItem[]
  reflections: Reflection[]
} {
  const goals: Goal[] = (remote.goals ?? []).map((raw) => {
    const goal: Goal = {
      id: raw.id,
      title: raw.title,
      why: typeof raw.why === 'string' ? raw.why : '',
      progress: typeof raw.progress === 'number' ? raw.progress : 0,
      createdAt: raw.createdAt,
      nextAction: typeof raw.nextAction === 'string' ? raw.nextAction : '',
    }
    if (raw.targetDate) goal.targetDate = raw.targetDate
    return goal
  })

  const actions: ActionItem[] = (remote.actions ?? []).map((raw) => {
    const completed = raw.completed === true
    const action: ActionItem = {
      id: raw.id,
      title: raw.title,
      date: raw.date,
      completed,
      createdAt: raw.createdAt,
      isDailyFocus: raw.isDailyFocus === true,
      fromGoalNextAction: raw.fromGoalNextAction === true,
    }
    if (raw.goalId) action.goalId = raw.goalId
    if (completed && raw.completedAt) action.completedAt = raw.completedAt
    return action
  })

  const reflections: Reflection[] = (remote.reflections ?? []).map((raw) => ({
    date: raw.date,
    win: typeof raw.win === 'string' ? raw.win : '',
    lesson: typeof raw.lesson === 'string' ? raw.lesson : '',
    nextStep: typeof raw.nextStep === 'string' ? raw.nextStep : '',
    updatedAt: typeof raw.updatedAt === 'string' && raw.updatedAt ? raw.updatedAt : new Date().toISOString(),
  }))

  return { goals, actions, reflections }
}
