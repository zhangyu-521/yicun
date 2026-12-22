export type EnergyLevel = 'low' | 'steady' | 'good' | 'high'

export interface Goal {
  id: string
  title: string
  why: string
  targetDate?: string
  progress: number
  createdAt: string
  nextAction: string
}

export interface ActionItem {
  id: string
  title: string
  date: string
  goalId?: string
  completed: boolean
  createdAt: string
  completedAt?: string
  isDailyFocus?: boolean
  fromGoalNextAction?: boolean
}

export interface Reflection {
  date: string
  win: string
  lesson: string
  nextStep: string
  updatedAt: string
}

export type AddressKind = 'hotel' | 'company' | 'other'

export interface AddressEntry {
  id: string
  kind: AddressKind
  name: string
  phone: string
  address: string
  note: string
  createdAt: string
  updatedAt: string
}

export type AddressDraft = Omit<AddressEntry, 'id' | 'createdAt' | 'updatedAt'>

export interface User {
  id: string
  username: string
  displayName: string
  isActive: boolean
  createdAt: string
  updatedAt: string
}

export interface AuthSession {
  token: string
  tokenType: 'Bearer'
  expiresAt: string
  user: User
}

export interface AppState {
  version: 3
  goals: Goal[]
  actions: ActionItem[]
  addresses: AddressEntry[]
  reflections: Reflection[]
  energy: {
    date: string
    value: EnergyLevel
  } | null
}

/** 完成关键进展或来源目标下一步后，交给界面接续的下一步信息。 */
export interface NextStepFollowUp {
  kind: 'focus' | 'source'
  actionId: string
  actionTitle: string
  goalId: string
  goalTitle: string
  /** 输入框的初始内容：旧下一步已清空时为空字符串，否则保留目标当前的新值。 */
  initialNextAction: string
  clearedOldNextAction: boolean
}

export interface RestoredNextStep {
  goalId: string
  goalTitle: string
  nextAction: string
}

export type SetGoalNextActionResult =
  | { ok: true; nextAction: string }
  | { ok: false; error: string }

export type AddGoalNextActionToTodayResult =
  | { status: 'added'; action: ActionItem }
  | { status: 'duplicate'; action: ActionItem }
  | { status: 'unavailable'; reason: 'empty' | 'missing-goal' }

export type DailyFocusResult =
  | { ok: true; actionId: string; replacedActionId?: string }
  | { ok: false; error: string }

export type ToggleActionResult =
  | { ok: false }
  | { ok: true; actionId: string; completed: false; restoredNextAction?: RestoredNextStep }
  | { ok: true; actionId: string; completed: true; followUp?: NextStepFollowUp }

export type WorkspaceSyncStatus = 'guest' | 'syncing' | 'synced' | 'local-only' | 'conflict' | 'error'

export interface SyncConflict {
  kind: 'first-link' | 'stale-revision'
  remoteRevision: number
  /** 已转换为本地形状的云端工作区，仅用于计数与展示。 */
  remote: {
    goals: Goal[]
    actions: ActionItem[]
    reflections: Reflection[]
  }
}

export type SyncConflictChoice = 'use-cloud' | 'use-local'
