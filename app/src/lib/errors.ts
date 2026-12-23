import { ApiError } from '@/lib/api'

/** 只展示可读错误，不透出堆栈、SQL、上游响应或密钥。 */
export function readableError(error: unknown, fallback = '出了点小问题，请稍后重试。'): string {
  if (error instanceof ApiError) return error.message || fallback
  if (error instanceof Error && error.message) {
    // 浏览器原生 TypeError（如 Failed to fetch）统一转为中文提示。
    if (/failed to fetch|networkerror|load failed/i.test(error.message)) return '无法连接服务器，请检查网络后重试。'
    return error.message
  }
  return fallback
}
