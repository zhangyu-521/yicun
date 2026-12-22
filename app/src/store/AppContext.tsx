import { createContext, useCallback, useContext, useEffect, useMemo, useRef, useState, type ReactNode } from 'react'
import { toast } from 'sonner'
import { ApiError, getWorkspaceRequest, putWorkspaceRequest, type WorkspaceSnapshot } from '@/lib/api'
import { getDateKey } from '@/lib/date'
import { createId } from '@/lib/uuid'
import {
  ACTIVE_WORKSPACE_KEY,
  buildWorkspacePutPayload,
  readAccountCacheJson,
  readActiveModifiedFlag,
  readGuestModifiedFlag,
  readGuestWorkspaceJson,
  readOwnerId,
  readSyncMeta,
  remoteToLocalWorkspace,
  writeAccountCache,
  writeActiveModifiedFlag,
  writeConflictBackup,
  writeGuestModifiedFlag,
  writeGuestWorkspace,
  writeOwnerId,
  writeSyncMeta,
} from '@/lib/workspaceSync'
import { useAuth } from '@/store/AuthContext'
import type {
  ActionItem,
  AddGoalNextActionToTodayResult,
  AddressDraft,
  AddressEntry,
  AppState,
  DailyFocusResult,
  EnergyLevel,
  Goal,
  NextStepFollowUp,
  Reflection,
  SetGoalNextActionResult,
  SyncConflict,
  SyncConflictChoice,
  ToggleActionResult,
  WorkspaceSyncStatus,
} from '@/types'

const NEXT_ACTION_MAX_LENGTH = 100
const PERSIST_TOAST_ID = 'yicun-persist-status'
const SYNC_DEBOUNCE_MS = 600

function createInitialState(): AppState {
  const today = getDateKey()
  const now = new Date().toISOString()
  const goalId = createId()

  return {
    version: 3,
    addresses: [],
    goals: [
      {
        id: goalId,
        title: '建立属于自己的成长节奏',
        why: '每天向前一小步。',
        progress: 20,
        createdAt: now,
        nextAction: '',
      },
    ],
    actions: [
      {
        id: createId(),
        title: '写下最想推进的一件事',
        date: today,
        goalId,
        completed: false,
        createdAt: now,
        isDailyFocus: false,
        fromGoalNextAction: false,
      },
      {
        id: createId(),
        title: '留出 25 分钟',
        date: today,
        goalId,
        completed: false,
        createdAt: now,
        isDailyFocus: false,
        fromGoalNextAction: false,
      },
      {
        id: createId(),
        title: '睡前记下一点收获',
        date: today,
        goalId,
        completed: false,
        createdAt: now,
        isDailyFocus: false,
        fromGoalNextAction: false,
      },
    ],
    reflections: [],
    energy: null,
  }
}

/**
 * 把版本 1/2/3 的本机数据规范化为版本 3：
 * - 补齐 Goal.nextAction、ActionItem 的两个布尔字段（默认空字符串 / false）
 * - 缺失目标的行动清空 goalId，并取消关键进展与来源标记
 * - 每个日期最多保留一条 isDailyFocus（保留数组中最早出现的有效一条）
 */
function normalizeState(parsed: {
  version?: unknown
  goals?: unknown
  actions?: unknown
  addresses?: unknown
  reflections?: unknown
  energy?: unknown
}): AppState | null {
  if (parsed.version !== 1 && parsed.version !== 2 && parsed.version !== 3) return null
  if (!Array.isArray(parsed.goals) || !Array.isArray(parsed.actions) || !Array.isArray(parsed.reflections)) {
    return null
  }

  const rawGoals = parsed.goals as Goal[]
  const goals: Goal[] = rawGoals.map((goal) => ({
    ...goal,
    nextAction: typeof goal.nextAction === 'string' ? goal.nextAction : '',
  }))
  const goalIds = new Set(goals.map((goal) => goal.id))

  const focusDates = new Set<string>()
  const actions: ActionItem[] = (parsed.actions as ActionItem[]).map((raw) => {
    const hasGoal = typeof raw.goalId === 'string' && goalIds.has(raw.goalId)
    const goalId = hasGoal ? raw.goalId : undefined
    const date = typeof raw.date === 'string' ? raw.date : ''
    let isDailyFocus = hasGoal && raw.isDailyFocus === true
    if (isDailyFocus) {
      if (focusDates.has(date)) isDailyFocus = false
      else focusDates.add(date)
    }
    return {
      ...raw,
      goalId,
      isDailyFocus,
      fromGoalNextAction: hasGoal && raw.fromGoalNextAction === true,
    }
  })

  return {
    version: 3,
    goals,
    actions,
    addresses: Array.isArray(parsed.addresses) ? (parsed.addresses as AddressEntry[]) : [],
    reflections: parsed.reflections as Reflection[],
    energy: (parsed.energy as AppState['energy']) ?? null,
  }
}

interface InitialLoad {
  state: AppState
  modified: boolean
  owner: string | null
}

/** 仅规范化已解析的本机/缓存工作区；无效时返回 null。 */
function normalizeStoredValue(value: unknown): AppState | null {
  if (!value || typeof value !== 'object') return null
  return normalizeState(value as { version?: unknown; goals?: unknown; actions?: unknown; addresses?: unknown; reflections?: unknown; energy?: unknown })
}

function loadInitialState(): InitialLoad {
  let raw: string | null = null
  try {
    raw = localStorage.getItem(ACTIVE_WORKSPACE_KEY)
  } catch {
    raw = null
  }
  let state: AppState
  if (!raw) {
    state = createInitialState()
  } else {
    let normalized: AppState | null = null
    try {
      normalized = normalizeStoredValue(JSON.parse(raw))
    } catch {
      normalized = null
    }
    if (normalized) {
      state = normalized
      try {
        // 加载后立即写回规范化后的版本 3；写失败时保留内存状态，不清理旧数据。
        localStorage.setItem(ACTIVE_WORKSPACE_KEY, JSON.stringify(normalized))
      } catch {
        // 持久化失败的提示由 Provider 的持久化 effect 统一给出。
      }
    } else {
      state = createInitialState()
    }
  }
  // 有本机旧数据但还没有改动标记时，保守地视为需保护的本机内容；全新访客为未改动。
  const storedModified = readActiveModifiedFlag()
  const modified = storedModified ?? raw !== null
  writeActiveModifiedFlag(modified)
  return { state, modified, owner: readOwnerId() }
}

interface AppContextValue {
  state: AppState
  addAction: (title: string, goalId?: string) => ActionItem
  toggleAction: (id: string) => ToggleActionResult
  deleteAction: (id: string) => void
  addGoal: (title: string, why: string, targetDate?: string) => Goal
  updateGoalProgress: (id: string, progress: number) => void
  deleteGoal: (id: string) => void
  setGoalNextAction: (goalId: string, nextAction: string) => SetGoalNextActionResult
  addGoalNextActionToToday: (goalId: string) => AddGoalNextActionToTodayResult
  setDailyFocus: (actionId: string) => DailyFocusResult
  setEnergy: (value: EnergyLevel) => void
  saveReflection: (reflection: Omit<Reflection, 'updatedAt' | 'date'>) => void
  saveAddress: (entry: AddressDraft, id?: string) => void
  deleteAddress: (id: string) => void
  exportData: () => void
  syncStatus: WorkspaceSyncStatus
  syncConflict: SyncConflict | null
  resolveSyncConflict: (choice: SyncConflictChoice) => Promise<void>
  syncNow: () => Promise<void>
}

const AppContext = createContext<AppContextValue | null>(null)

export function AppProvider({ children }: { children: ReactNode }) {
  const { session, logout } = useAuth()
  const [boot] = useState<InitialLoad>(loadInitialState)
  const [state, setState] = useState<AppState>(boot.state)
  const stateRef = useRef(state)
  const persistFailedRef = useRef(false)
  const ownerRef = useRef<string | null>(boot.owner)
  const localModifiedRef = useRef(boot.modified)
  const workspaceVersionRef = useRef(0)
  const sessionRef = useRef(session)
  const syncGenerationRef = useRef(0)
  const syncRunningRef = useRef(false)
  const syncRerunRef = useRef(false)
  const syncTimerRef = useRef<number | undefined>(undefined)
  const resolvingRef = useRef(false)
  const syncConflictRef = useRef<SyncConflict | null>(null)
  const onlineRef = useRef<boolean>(typeof navigator === 'undefined' ? true : navigator.onLine)
  const [syncStatus, setSyncStatus] = useState<WorkspaceSyncStatus>(() => (session ? 'syncing' : 'guest'))
  const [syncConflict, setSyncConflict] = useState<SyncConflict | null>(null)

  useEffect(() => {
    try {
      localStorage.setItem(ACTIVE_WORKSPACE_KEY, JSON.stringify(state))
      if (persistFailedRef.current) {
        persistFailedRef.current = false
        toast.success('本机存储已恢复', { id: PERSIST_TOAST_ID })
      }
    } catch {
      persistFailedRef.current = true
      toast.error('无法保存到本机', {
        id: PERSIST_TOAST_ID,
        duration: Infinity,
      })
    }
  }, [state])

  const applyWorkspaceState = useCallback((next: AppState, modified: boolean) => {
    workspaceVersionRef.current += 1
    stateRef.current = next
    setState(next)
    localModifiedRef.current = modified
    writeActiveModifiedFlag(modified)
  }, [])

  /** 应用云端快照：替换 goals/actions/reflections，保留本机当前 addresses/energy；不标记 dirty。 */
  const applyRemoteState = useCallback((remote: WorkspaceSnapshot) => {
    const local = stateRef.current
    const workspace = remoteToLocalWorkspace(remote)
    const normalized = normalizeState({
      version: 3,
      goals: workspace.goals,
      actions: workspace.actions,
      reflections: workspace.reflections,
      addresses: local.addresses,
      energy: local.energy,
    }) ?? {
      version: 3 as const,
      goals: workspace.goals,
      actions: workspace.actions,
      reflections: workspace.reflections,
      addresses: local.addresses,
      energy: local.energy,
    }
    workspaceVersionRef.current += 1
    stateRef.current = normalized
    setState(normalized)
  }, [])

  const commitLocalOnly = useCallback((updater: (current: AppState) => AppState) => {
    const next = updater(stateRef.current)
    stateRef.current = next
    setState(next)
  }, [])

  const setConflictState = useCallback((conflict: SyncConflict | null) => {
    syncConflictRef.current = conflict
    setSyncConflict(conflict)
  }, [])

  /** 单轮同步：GET 最新快照，再按 revision / meta / dirty 决定载入、推送或进入冲突。 */
  const performSyncRound = useCallback(async (): Promise<void> => {
    const currentSession = sessionRef.current
    const generation = syncGenerationRef.current
    if (!currentSession) return
    const userId = currentSession.user.id
    const token = currentSession.token
    if (ownerRef.current !== userId) return
    if (syncConflictRef.current) return
    const isCurrent = () =>
      syncGenerationRef.current === generation &&
      sessionRef.current?.user.id === userId &&
      sessionRef.current?.token === token &&
      ownerRef.current === userId

    if (!onlineRef.current || (typeof navigator !== 'undefined' && !navigator.onLine)) {
      onlineRef.current = false
      if (isCurrent()) setSyncStatus('local-only')
      return
    }

    setSyncStatus('syncing')
    const versionAtStart = workspaceVersionRef.current
    let remote: WorkspaceSnapshot
    try {
      remote = await getWorkspaceRequest(token)
    } catch (reason) {
      if (!isCurrent()) return
      if (reason instanceof ApiError && reason.status === 401) {
        logout()
        return
      }
      const metaNow = readSyncMeta(userId)
      // meta 存在时以它记录的未推送 dirty 为准；meta 不存在时看本机是否有需保护的用户改动。
      const dirty = metaNow ? metaNow.dirty : localModifiedRef.current
      setSyncStatus(dirty ? 'local-only' : 'error')
      return
    }
    if (!isCurrent()) return
    const meta = readSyncMeta(userId)

    // 云端还没有快照：本机优先，首次上传即完成备份，不需要冲突确认。
    if (remote.revision === 0) {
      const uploadVersion = workspaceVersionRef.current
      const payload = buildWorkspacePutPayload(stateRef.current, 0)
      try {
        const response = await putWorkspaceRequest(token, payload)
        if (!isCurrent()) return
        const changedDuring = workspaceVersionRef.current !== uploadVersion
        writeSyncMeta(userId, { revision: response.revision, dirty: changedDuring })
        if (changedDuring) {
          syncRerunRef.current = true
          setSyncStatus('syncing')
        } else {
          setSyncStatus('synced')
        }
      } catch (reason) {
        if (!isCurrent()) return
        if (reason instanceof ApiError && reason.status === 401) {
          logout()
          return
        }
        if (meta) writeSyncMeta(userId, { revision: meta.revision, dirty: true })
        if (reason instanceof ApiError && reason.status === 409) {
          try {
            const latest = await getWorkspaceRequest(token)
            if (!isCurrent()) return
            setConflictState({
              kind: 'stale-revision',
              remoteRevision: latest.revision,
              remote: remoteToLocalWorkspace(latest),
            })
            setSyncStatus('conflict')
            return
          } catch (again) {
            if (!isCurrent()) return
            if (again instanceof ApiError && again.status === 401) {
              logout()
              return
            }
          }
        }
        setSyncStatus(localModifiedRef.current || meta?.dirty ? 'local-only' : 'error')
      }
      return
    }

    // 云端已有快照，但此浏览器从未与该账号同步过（meta 不存在）。
    if (!meta) {
      if (localModifiedRef.current === false && workspaceVersionRef.current === versionAtStart) {
        applyRemoteState(remote)
        if (!isCurrent()) return
        writeSyncMeta(userId, { revision: remote.revision, dirty: false })
        setSyncStatus('synced')
        return
      }
      const remoteHasContent =
        remote.goals.length > 0 || remote.actions.length > 0 || remote.reflections.length > 0
      if (remoteHasContent) {
        setConflictState({
          kind: 'first-link',
          remoteRevision: remote.revision,
          remote: remoteToLocalWorkspace(remote),
        })
        if (isCurrent()) setSyncStatus('conflict')
        return
      }
      // 云端只是空快照（如曾被清空，revision 仍大于 0）：云端没有可丢失的内容，
      // 本机有需保护的改动时直接以最新 revision 为 base 上传本机，不弹“两边都有内容”的冲突。
      const uploadVersion = workspaceVersionRef.current
      const payload = buildWorkspacePutPayload(stateRef.current, remote.revision)
      try {
        const response = await putWorkspaceRequest(token, payload)
        if (!isCurrent()) return
        const changedDuring = workspaceVersionRef.current !== uploadVersion
        writeSyncMeta(userId, { revision: response.revision, dirty: changedDuring })
        if (changedDuring) {
          syncRerunRef.current = true
          setSyncStatus('syncing')
        } else {
          setSyncStatus('synced')
        }
      } catch (reason) {
        if (!isCurrent()) return
        if (reason instanceof ApiError && reason.status === 401) {
          logout()
          return
        }
        if (reason instanceof ApiError && reason.status === 409) {
          try {
            const latest = await getWorkspaceRequest(token)
            if (!isCurrent()) return
            setConflictState({
              kind: 'stale-revision',
              remoteRevision: latest.revision,
              remote: remoteToLocalWorkspace(latest),
            })
            setSyncStatus('conflict')
            return
          } catch (again) {
            if (!isCurrent()) return
            if (again instanceof ApiError && again.status === 401) {
              logout()
              return
            }
          }
        }
        setSyncStatus(localModifiedRef.current ? 'local-only' : 'error')
      }
      return
    }

    // 此浏览器同步过、本机没有未推送改动：直接载入云端最新快照。
    if (meta.dirty === false && workspaceVersionRef.current === versionAtStart) {
      applyRemoteState(remote)
      if (!isCurrent()) return
      writeSyncMeta(userId, { revision: remote.revision, dirty: false })
      setSyncStatus('synced')
      return
    }

    // 本机有未推送改动（或 GET 期间本机又改了）：以最新 baseRevision 推送本机快照。
    if (meta.dirty === false) writeSyncMeta(userId, { revision: meta.revision, dirty: true })
    // 刚 GET 到的最新 revision 已经不同于本机上次同步的 baseRevision：
    // 此时 PUT 必然 409。直接以刚取回的最新云端快照进入 stale 冲突，不发送注定失败的请求。
    if (remote.revision !== meta.revision) {
      setConflictState({
        kind: 'stale-revision',
        remoteRevision: remote.revision,
        remote: remoteToLocalWorkspace(remote),
      })
      if (isCurrent()) setSyncStatus('conflict')
      return
    }
    const uploadVersion = workspaceVersionRef.current
    const payload = buildWorkspacePutPayload(stateRef.current, meta.revision)
    try {
      const response = await putWorkspaceRequest(token, payload)
      if (!isCurrent()) return
      const changedDuring = workspaceVersionRef.current !== uploadVersion
      writeSyncMeta(userId, { revision: response.revision, dirty: changedDuring })
      if (changedDuring) {
        syncRerunRef.current = true
        setSyncStatus('syncing')
      } else {
        setSyncStatus('synced')
      }
    } catch (reason) {
      if (!isCurrent()) return
      if (reason instanceof ApiError && reason.status === 401) {
        logout()
        return
      }
      writeSyncMeta(userId, { revision: meta.revision, dirty: true })
      if (reason instanceof ApiError && reason.status === 409) {
        try {
          const latest = await getWorkspaceRequest(token)
          if (!isCurrent()) return
          setConflictState({
            kind: 'stale-revision',
            remoteRevision: latest.revision,
            remote: remoteToLocalWorkspace(latest),
          })
          setSyncStatus('conflict')
        } catch (again) {
          if (!isCurrent()) return
          if (again instanceof ApiError && again.status === 401) {
            logout()
            return
          }
          setSyncStatus('local-only')
        }
        return
      }
      setSyncStatus('local-only')
    }
  }, [applyRemoteState, logout, setConflictState])

  /** 串行化同步；同步期间再次触发则在本轮结束后立即补跑一轮。 */
  const runSync = useCallback(async (): Promise<void> => {
    if (syncRunningRef.current) {
      syncRerunRef.current = true
      return
    }
    syncRunningRef.current = true
    try {
      do {
        syncRerunRef.current = false
        await performSyncRound()
        if (syncConflictRef.current) {
          syncRerunRef.current = false
          break
        }
      } while (syncRerunRef.current)
    } finally {
      syncRunningRef.current = false
    }
  }, [performSyncRound])

  const scheduleSync = useCallback((delay = SYNC_DEBOUNCE_MS) => {
    if (syncTimerRef.current !== undefined) {
      window.clearTimeout(syncTimerRef.current)
      syncTimerRef.current = undefined
    }
    const currentSession = sessionRef.current
    if (!currentSession || ownerRef.current !== currentSession.user.id) return
    if (syncConflictRef.current) return
    syncTimerRef.current = window.setTimeout(() => {
      syncTimerRef.current = undefined
      void runSync()
    }, delay)
  }, [runSync])

  /**
   * 所有业务操作都从同步的 stateRef 计算下一条状态与返回值，
   * 这样同一事件里连续调用（先加入今天、再设为关键进展）也能看到最新结果。
   * 工作区业务改动会标记本机 dirty，并在登录用户在线时 debounce 推送；
   * 地址与能量走 commitLocalOnly，不触发工作区 dirty。
   */
  const commit = useCallback((updater: (current: AppState) => AppState) => {
    const next = updater(stateRef.current)
    stateRef.current = next
    workspaceVersionRef.current += 1
    setState(next)
    localModifiedRef.current = true
    writeActiveModifiedFlag(true)
    const currentSession = sessionRef.current
    if (!currentSession || ownerRef.current !== currentSession.user.id) return
    const meta = readSyncMeta(currentSession.user.id)
    if (meta && !meta.dirty) {
      writeSyncMeta(currentSession.user.id, { revision: meta.revision, dirty: true })
    }
    if (syncConflictRef.current) return
    if (!onlineRef.current) {
      setSyncStatus('local-only')
      return
    }
    setSyncStatus('syncing')
    scheduleSync()
  }, [scheduleSync])

  const addAction = useCallback((title: string, goalId?: string): ActionItem => {
    const current = stateRef.current
    const validGoalId = goalId && current.goals.some((goal) => goal.id === goalId) ? goalId : undefined
    const action: ActionItem = {
      id: createId(),
      title: title.trim(),
      date: getDateKey(),
      goalId: validGoalId,
      completed: false,
      createdAt: new Date().toISOString(),
      isDailyFocus: false,
      fromGoalNextAction: false,
    }
    commit((now) => ({ ...now, actions: [...now.actions, action] }))
    return action
  }, [commit])

  const toggleAction = useCallback((id: string): ToggleActionResult => {
    const current = stateRef.current
    const action = current.actions.find((item) => item.id === id)
    if (!action) return { ok: false }

    if (!action.completed) {
      const goal = action.goalId ? current.goals.find((item) => item.id === action.goalId) : undefined
      const isSourceNextStep = action.fromGoalNextAction === true && Boolean(goal)
      const shouldClear = isSourceNextStep && goal !== undefined && goal.nextAction.trim() === action.title.trim()
      const nowIso = new Date().toISOString()
      const goals = shouldClear && goal
        ? current.goals.map((item) => (item.id === goal.id ? { ...item, nextAction: '' } : item))
        : current.goals
      const actions = current.actions.map((item) =>
        item.id === id ? { ...item, completed: true, completedAt: nowIso } : item,
      )
      commit((latest) => ({ ...latest, goals, actions }))

      let followUp: NextStepFollowUp | undefined
      if (goal) {
        if (action.isDailyFocus === true) {
          followUp = {
            kind: 'focus',
            actionId: action.id,
            actionTitle: action.title,
            goalId: goal.id,
            goalTitle: goal.title,
            initialNextAction: shouldClear ? '' : goal.nextAction,
            clearedOldNextAction: shouldClear,
          }
        } else if (shouldClear) {
          followUp = {
            kind: 'source',
            actionId: action.id,
            actionTitle: action.title,
            goalId: goal.id,
            goalTitle: goal.title,
            initialNextAction: '',
            clearedOldNextAction: true,
          }
        }
      }
      return { ok: true, actionId: id, completed: true, followUp }
    }

    // 撤销完成：保留用户已经填写的新 nextAction；只有来源行动的旧下一步仍为空时才恢复标题。
    const goal = action.goalId ? current.goals.find((item) => item.id === action.goalId) : undefined
    const shouldRestore =
      action.fromGoalNextAction === true &&
      goal !== undefined &&
      goal.nextAction.trim() === ''
    const actions = current.actions.map((item) =>
      item.id === id ? { ...item, completed: false, completedAt: undefined } : item,
    )
    const goals = shouldRestore && goal
      ? current.goals.map((item) => (item.id === goal.id ? { ...item, nextAction: action.title } : item))
      : current.goals
    commit((latest) => ({ ...latest, actions, goals }))
    return {
      ok: true,
      actionId: id,
      completed: false,
      restoredNextAction: shouldRestore && goal
        ? { goalId: goal.id, goalTitle: goal.title, nextAction: action.title }
        : undefined,
    }
  }, [commit])

  const deleteAction = useCallback((id: string) => {
    commit((current) => ({
      ...current,
      actions: current.actions.filter((action) => action.id !== id),
    }))
  }, [commit])

  const addGoal = useCallback((title: string, why: string, targetDate?: string): Goal => {
    const goal: Goal = {
      id: createId(),
      title: title.trim(),
      why: why.trim(),
      targetDate: targetDate || undefined,
      progress: 0,
      createdAt: new Date().toISOString(),
      nextAction: '',
    }
    commit((current) => ({ ...current, goals: [...current.goals, goal] }))
    return goal
  }, [commit])

  const updateGoalProgress = useCallback((id: string, progress: number) => {
    commit((current) => ({
      ...current,
      goals: current.goals.map((goal) => (goal.id === id ? { ...goal, progress } : goal)),
    }))
  }, [commit])

  const deleteGoal = useCallback((id: string) => {
    commit((current) => ({
      ...current,
      goals: current.goals.filter((goal) => goal.id !== id),
      actions: current.actions.map((action) =>
        action.goalId === id
          ? { ...action, goalId: undefined, isDailyFocus: false, fromGoalNextAction: false }
          : action,
      ),
    }))
  }, [commit])

  const setGoalNextAction = useCallback((goalId: string, nextAction: string): SetGoalNextActionResult => {
    const trimmed = nextAction.trim()
    if (trimmed.length > NEXT_ACTION_MAX_LENGTH) {
      return { ok: false, error: '下一步请控制在 100 个字符以内。' }
    }
    const current = stateRef.current
    const goal = current.goals.find((item) => item.id === goalId)
    if (!goal) return { ok: false, error: '这个目标已经不存在了。' }
    if (goal.nextAction !== trimmed) {
      commit((latest) => ({
        ...latest,
        goals: latest.goals.map((item) => (item.id === goalId ? { ...item, nextAction: trimmed } : item)),
      }))
    }
    return { ok: true, nextAction: trimmed }
  }, [commit])

  const addGoalNextActionToToday = useCallback((goalId: string): AddGoalNextActionToTodayResult => {
    const current = stateRef.current
    const today = getDateKey()
    const goal = current.goals.find((item) => item.id === goalId)
    if (!goal) return { status: 'unavailable', reason: 'missing-goal' }
    const title = goal.nextAction.trim()
    if (!title) return { status: 'unavailable', reason: 'empty' }

    const existing = current.actions.find(
      (action) =>
        action.date === today &&
        action.goalId === goalId &&
        !action.completed &&
        action.title === title,
    )
    if (existing) return { status: 'duplicate', action: existing }

    const action: ActionItem = {
      id: createId(),
      title,
      date: today,
      goalId,
      completed: false,
      createdAt: new Date().toISOString(),
      isDailyFocus: false,
      fromGoalNextAction: true,
    }
    commit((latest) => ({ ...latest, actions: [...latest.actions, action] }))
    return { status: 'added', action }
  }, [commit])

  const setDailyFocus = useCallback((actionId: string): DailyFocusResult => {
    const current = stateRef.current
    const today = getDateKey()
    const action = current.actions.find((item) => item.id === actionId)
    if (!action) return { ok: false, error: '这条行动已经不存在了。' }
    if (action.date !== today) return { ok: false, error: '只能把今天的行动设为今日关键进展。' }
    if (action.completed) return { ok: false, error: '已完成的行动不能再设为今日关键进展。' }
    if (!action.goalId || !current.goals.some((goal) => goal.id === action.goalId)) {
      return { ok: false, error: '先为这条行动关联一个仍然存在的目标，再设为关键进展。' }
    }

    const todayFocus = current.actions.find(
      (item) => item.date === today && item.isDailyFocus === true && item.id !== actionId,
    )
    if (todayFocus) {
      if (todayFocus.completed) {
        return { ok: false, error: '今天的关键进展已经完成，今天不再更换。' }
      }
      commit((latest) => ({
        ...latest,
        actions: latest.actions.map((item) => {
          if (item.id === actionId) return { ...item, isDailyFocus: true }
          // 更换只清除旧行动的关键标记，不删除行动，也不改动它的其它字段。
          if (item.id === todayFocus.id) return { ...item, isDailyFocus: false }
          return item
        }),
      }))
      return { ok: true, actionId, replacedActionId: todayFocus.id }
    }

    if (action.isDailyFocus === true) return { ok: true, actionId }
    commit((latest) => ({
      ...latest,
      actions: latest.actions.map((item) =>
        item.id === actionId ? { ...item, isDailyFocus: true } : item,
      ),
    }))
    return { ok: true, actionId }
  }, [commit])

  const setEnergy = useCallback((value: EnergyLevel) => {
    commitLocalOnly((current) => ({ ...current, energy: { date: getDateKey(), value } }))
  }, [commitLocalOnly])

  const saveReflection = useCallback((reflection: Omit<Reflection, 'updatedAt' | 'date'>) => {
    const today = getDateKey()
    commit((current) => {
      const next: Reflection = { ...reflection, date: today, updatedAt: new Date().toISOString() }
      const exists = current.reflections.some((item) => item.date === today)
      return {
        ...current,
        reflections: exists
          ? current.reflections.map((item) => (item.date === today ? next : item))
          : [next, ...current.reflections],
      }
    })
  }, [commit])

  const saveAddress = useCallback((draft: AddressDraft, id?: string) => {
    const now = new Date().toISOString()
    commitLocalOnly((current) => {
      if (id) {
        return {
          ...current,
          addresses: current.addresses.map((entry) =>
            entry.id === id ? { ...entry, ...draft, updatedAt: now } : entry,
          ),
        }
      }
      const entry: AddressEntry = {
        ...draft,
        id: createId(),
        createdAt: now,
        updatedAt: now,
      }
      return { ...current, addresses: [entry, ...current.addresses] }
    })
  }, [commitLocalOnly])

  const deleteAddress = useCallback((id: string) => {
    commitLocalOnly((current) => ({
      ...current,
      addresses: current.addresses.filter((entry) => entry.id !== id),
    }))
  }, [commitLocalOnly])

  const exportData = useCallback(() => {
    const blob = new Blob([JSON.stringify(state, null, 2)], { type: 'application/json' })
    const url = URL.createObjectURL(blob)
    const anchor = document.createElement('a')
    anchor.href = url
    anchor.download = `一寸-${getDateKey()}.json`
    anchor.click()
    URL.revokeObjectURL(url)
  }, [state])

  /** 处理首次关联 / stale 冲突：先拿云端最新 revision，再按用户选择保留云端或本机。 */
  const resolveSyncConflict = useCallback(async (choice: SyncConflictChoice): Promise<void> => {
    const currentSession = sessionRef.current
    const conflict = syncConflictRef.current
    if (!currentSession || !conflict) return
    const userId = currentSession.user.id
    const token = currentSession.token
    if (ownerRef.current !== userId || resolvingRef.current) return
    if (!onlineRef.current || (typeof navigator !== 'undefined' && !navigator.onLine)) {
      throw new Error('当前没有网络，联网后再试一次。')
    }
    const generation = syncGenerationRef.current
    const isCurrent = () =>
      syncGenerationRef.current === generation &&
      sessionRef.current?.token === token &&
      sessionRef.current?.user.id === userId &&
      ownerRef.current === userId
    resolvingRef.current = true
    const versionAtStart = workspaceVersionRef.current
    try {
      let latest: WorkspaceSnapshot
      try {
        latest = await getWorkspaceRequest(token)
      } catch (reason) {
        if (!isCurrent()) return
        if (reason instanceof ApiError && reason.status === 401) {
          logout()
          return
        }
        throw new Error(reason instanceof Error ? reason.message : '无法连接云端，请检查网络后重试。')
      }
      if (!isCurrent()) return

      if (choice === 'use-cloud') {
        if (workspaceVersionRef.current !== versionAtStart) {
          throw new Error('本机内容刚刚有更新，请确认后再选择。')
        }
        // 先用云端内容覆盖本机之前，备份本机未同步的工作区（best-effort）。
        writeConflictBackup(stateRef.current)
        applyRemoteState(latest)
        writeSyncMeta(userId, { revision: latest.revision, dirty: false })
        if (syncTimerRef.current !== undefined) {
          window.clearTimeout(syncTimerRef.current)
          syncTimerRef.current = undefined
        }
        syncRerunRef.current = false
        if (isCurrent()) {
          setConflictState(null)
          setSyncStatus('synced')
        }
        return
      }

      // 用本机内容更新云端：用户已明确授权，先记录目标 revision 与 dirty，再 PUT 本机现有快照。
      writeSyncMeta(userId, { revision: latest.revision, dirty: true })
      const uploadVersion = workspaceVersionRef.current
      const payload = buildWorkspacePutPayload(stateRef.current, latest.revision)
      try {
        const response = await putWorkspaceRequest(token, payload)
        if (!isCurrent()) return
        const changedDuring = workspaceVersionRef.current !== uploadVersion
        writeSyncMeta(userId, { revision: response.revision, dirty: changedDuring })
        setConflictState(null)
        if (changedDuring) {
          setSyncStatus('syncing')
          void runSync()
        } else {
          setSyncStatus('synced')
        }
      } catch (reason) {
        if (!isCurrent()) return
        if (reason instanceof ApiError && reason.status === 401) {
          logout()
          return
        }
        writeSyncMeta(userId, { revision: latest.revision, dirty: true })
        if (reason instanceof ApiError && reason.status === 409) {
          try {
            const newer = await getWorkspaceRequest(token)
            if (!isCurrent()) return
            setConflictState({
              kind: 'stale-revision',
              remoteRevision: newer.revision,
              remote: remoteToLocalWorkspace(newer),
            })
            setSyncStatus('conflict')
            throw new Error('云端又有了新的更新，请确认后再选择一次。')
          } catch (inner) {
            if (!isCurrent()) return
            if (inner instanceof ApiError && inner.status === 401) {
              logout()
              return
            }
            if (inner instanceof Error && inner.message === '云端又有了新的更新，请确认后再选择一次。') {
              throw inner
            }
            setSyncStatus('conflict')
            throw new Error('本机内容已保留，但暂时无法读取云端最新状态，请稍后再试。')
          }
        }
        // 冲突仍未解决且本机内容已保留；恢复 conflict 状态，避免误显示为会自动同步。
        setSyncStatus('conflict')
        throw new Error(reason instanceof Error ? reason.message : '暂时无法更新云端，请稍后再试。')
      }
    } finally {
      resolvingRef.current = false
    }
  }, [applyRemoteState, logout, runSync, setConflictState])

  const syncNow = useCallback(async (): Promise<void> => {
    await runSync()
  }, [runSync])

  // 会话 / 账号切换：保存归属、恢复游客或账号缓存、清理冲突，然后触发登录用户同步。
  useEffect(() => {
    syncGenerationRef.current += 1
    sessionRef.current = session
    if (syncTimerRef.current !== undefined) {
      window.clearTimeout(syncTimerRef.current)
      syncTimerRef.current = undefined
    }
    setConflictState(null)
    const nextUserId = session?.user.id ?? null
    const owner = ownerRef.current

    if (nextUserId) {
      if (owner !== nextUserId) {
        if (owner !== null) {
          // 从另一个账号切来：先把这个账号的活动工作区放进它自己的缓存。
          writeAccountCache(owner, stateRef.current)
        } else {
          // 从游客/本机旧数据登录：游客工作区与改动标记另存，当前 state 继续作为候选。
          writeGuestWorkspace(stateRef.current)
          writeGuestModifiedFlag(localModifiedRef.current)
        }
        const cached = normalizeStoredValue(readAccountCacheJson(nextUserId))
        if (cached) {
          const meta = readSyncMeta(nextUserId)
          applyWorkspaceState(cached, meta ? meta.dirty : true)
        } else if (owner !== null) {
          // 刚从另一个账号切来且此账号无缓存：给干净初始状态，避免看到上一个账号的数据。
          applyWorkspaceState(createInitialState(), false)
        }
        // owner 为 null 且无缓存时保持当前（游客/初始）state，作为 first-link 候选。
        writeOwnerId(nextUserId)
        ownerRef.current = nextUserId
      }
      setSyncStatus('syncing')
      void runSync()
    } else {
      if (owner !== null) {
        // 退出登录 / 会话失效：先保存该账号的缓存，再恢复游客工作区。
        writeAccountCache(owner, stateRef.current)
        const guest = normalizeStoredValue(readGuestWorkspaceJson())
        const guestModified = readGuestModifiedFlag() ?? (guest !== null)
        writeOwnerId(null)
        ownerRef.current = null
        if (guest) applyWorkspaceState(guest, guestModified)
        else applyWorkspaceState(createInitialState(), false)
      }
      setSyncStatus('guest')
    }

    return () => {
      syncGenerationRef.current += 1
      if (syncTimerRef.current !== undefined) {
        window.clearTimeout(syncTimerRef.current)
        syncTimerRef.current = undefined
      }
    }
  }, [session, runSync, applyWorkspaceState, setConflictState])

  // 断网 / 恢复联网：离线只改状态提示，线上自动重新触发同步。
  useEffect(() => {
    const handleOnline = () => {
      onlineRef.current = true
      const currentSession = sessionRef.current
      if (!currentSession || ownerRef.current !== currentSession.user.id) return
      if (syncConflictRef.current) return
      void runSync()
    }
    const handleOffline = () => {
      onlineRef.current = false
      const currentSession = sessionRef.current
      if (!currentSession || ownerRef.current !== currentSession.user.id) return
      if (syncConflictRef.current) return
      setSyncStatus('local-only')
    }
    window.addEventListener('online', handleOnline)
    window.addEventListener('offline', handleOffline)
    return () => {
      window.removeEventListener('online', handleOnline)
      window.removeEventListener('offline', handleOffline)
    }
  }, [runSync])

  const value = useMemo(
    () => ({
      state,
      addAction,
      toggleAction,
      deleteAction,
      addGoal,
      updateGoalProgress,
      deleteGoal,
      setGoalNextAction,
      addGoalNextActionToToday,
      setDailyFocus,
      setEnergy,
      saveReflection,
      saveAddress,
      deleteAddress,
      exportData,
      syncStatus,
      syncConflict,
      resolveSyncConflict,
      syncNow,
    }),
    [state, addAction, toggleAction, deleteAction, addGoal, updateGoalProgress, deleteGoal, setGoalNextAction, addGoalNextActionToToday, setDailyFocus, setEnergy, saveReflection, saveAddress, deleteAddress, exportData, syncStatus, syncConflict, resolveSyncConflict, syncNow],
  )

  return <AppContext.Provider value={value}>{children}</AppContext.Provider>
}

// Provider and hook intentionally share the app's public data module.
// eslint-disable-next-line react-refresh/only-export-components
export function useApp() {
  const context = useContext(AppContext)
  if (!context) throw new Error('useApp must be used inside AppProvider')
  return context
}
