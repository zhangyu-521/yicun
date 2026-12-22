import type { AddressDraft, AddressEntry, AuthSession } from '@/types'

const API_BASE_URL = (import.meta.env.VITE_API_BASE_URL || 'http://127.0.0.1:8001').replace(/\/$/, '')

interface ApiErrorBody {
  error?: {
    code?: string
    message?: string
    fields?: Record<string, string>
  }
}

export class ApiError extends Error {
  status: number
  code?: string
  fields?: Record<string, string>

  constructor(status: number, body?: ApiErrorBody) {
    super(body?.error?.message || `请求失败（${status}）`)
    this.name = 'ApiError'
    this.status = status
    this.code = body?.error?.code
    this.fields = body?.error?.fields
  }
}

async function request<T>(path: string, options: {
  method?: 'GET' | 'POST' | 'PUT' | 'DELETE'
  token?: string
  body?: unknown
} = {}): Promise<T> {
  let response: Response
  try {
    response = await fetch(`${API_BASE_URL}${path}`, {
      method: options.method || 'GET',
      headers: {
        Accept: 'application/json',
        ...(options.body !== undefined ? { 'Content-Type': 'application/json; charset=utf-8' } : {}),
        ...(options.token ? { Authorization: `Bearer ${options.token}` } : {}),
      },
      body: options.body !== undefined ? JSON.stringify(options.body) : undefined,
    })
  } catch {
    throw new ApiError(0, { error: { code: 'NETWORK_ERROR', message: '无法连接服务器，请检查网络或后端服务。' } })
  }

  const text = await response.text()
  let payload: unknown = null
  if (text) {
    try { payload = JSON.parse(text) } catch { payload = null }
  }
  if (!response.ok) throw new ApiError(response.status, (payload || undefined) as ApiErrorBody | undefined)
  return payload as T
}

interface AuthResponse {
  data: AuthSession
}

export async function loginRequest(username: string, password: string) {
  const response = await request<AuthResponse>('/api/v1/auth/login', {
    method: 'POST',
    body: { username, password },
  })
  return response.data
}

export async function registerRequest(username: string, password: string, displayName: string) {
  const response = await request<AuthResponse>('/api/v1/auth/register', {
    method: 'POST',
    body: { username, password, displayName: displayName || username },
  })
  return response.data
}

export async function listAddressesRequest(token: string) {
  const response = await request<{ data: AddressEntry[] }>('/api/v1/addresses', { token })
  return response.data
}

export async function createAddressRequest(token: string, draft: AddressDraft) {
  const response = await request<{ data: AddressEntry }>('/api/v1/addresses', {
    method: 'POST', token, body: draft,
  })
  return response.data
}

export async function updateAddressRequest(token: string, id: string, draft: AddressDraft) {
  const response = await request<{ data: AddressEntry }>(`/api/v1/addresses/${id}`, {
    method: 'PUT', token, body: draft,
  })
  return response.data
}

export function deleteAddressRequest(token: string, id: string) {
  return request<null>(`/api/v1/addresses/${id}`, { method: 'DELETE', token })
}

/** 后端 workspace 请求体：严格按契约只包含允许的字段（extra="forbid"）。 */
export interface WorkspaceGoalPayload {
  id: string
  title: string
  why: string
  targetDate?: string
  progress: number
  nextAction: string
  createdAt: string
}

export interface WorkspaceActionPayload {
  id: string
  title: string
  date: string
  goalId?: string
  completed: boolean
  createdAt: string
  completedAt?: string
  isDailyFocus: boolean
  fromGoalNextAction: boolean
}

export interface WorkspaceReflectionPayload {
  date: string
  win: string
  lesson: string
  nextStep: string
}

export interface WorkspacePutPayload {
  baseRevision: number
  goals: WorkspaceGoalPayload[]
  actions: WorkspaceActionPayload[]
  reflections: WorkspaceReflectionPayload[]
}

/** GET/PUT 成功响应的 data：服务端快照（reflection 的 updatedAt 由服务端写入）。 */
export interface WorkspaceSnapshot {
  version: 3
  revision: number
  updatedAt: string | null
  goals: WorkspaceGoalPayload[]
  actions: WorkspaceActionPayload[]
  reflections: Array<WorkspaceReflectionPayload & { updatedAt: string }>
}

export async function getWorkspaceRequest(token: string): Promise<WorkspaceSnapshot> {
  const response = await request<{ data: WorkspaceSnapshot }>('/api/v1/workspace', { token })
  return response.data
}

export async function putWorkspaceRequest(token: string, payload: WorkspacePutPayload): Promise<WorkspaceSnapshot> {
  const response = await request<{ data: WorkspaceSnapshot }>('/api/v1/workspace', {
    method: 'PUT',
    token,
    body: payload,
  })
  return response.data
}
