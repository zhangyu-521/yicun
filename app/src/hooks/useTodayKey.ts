import { useEffect, useState } from 'react'
import { getDateKey } from '@/lib/date'

/** 距离下一个本地午夜还有多少毫秒（加一点缓冲，避免定时器提前于日期切换触发）。 */
export function millisecondsUntilNextMidnight(now = new Date()) {
  const nextMidnight = new Date(now.getFullYear(), now.getMonth(), now.getDate() + 1, 0, 0, 0, 0)
  return Math.max(0, nextMidnight.getTime() - now.getTime()) + 40
}

/**
 * 当前本地日期键（YYYY-MM-DD）。在本地午夜自动刷新，并在页面重新可见或重新获得焦点时校正，
 * 让今日、复盘与动作归属始终使用当前日期，而不是组件首次渲染时的日期。
 */
export function useTodayKey() {
  const [todayKey, setTodayKey] = useState(() => getDateKey())

  useEffect(() => {
    let timer: number | undefined
    let active = true

    const sync = () => {
      if (!active) return
      const current = getDateKey()
      setTodayKey((previous) => (previous === current ? previous : current))
    }

    const schedule = () => {
      window.clearTimeout(timer)
      timer = window.setTimeout(() => {
        if (!active) return
        sync()
        schedule()
      }, millisecondsUntilNextMidnight())
    }

    const handleWake = () => {
      if (document.visibilityState === 'visible') {
        sync()
        schedule()
      }
    }

    schedule()
    window.addEventListener('focus', handleWake)
    document.addEventListener('visibilitychange', handleWake)

    return () => {
      active = false
      window.clearTimeout(timer)
      window.removeEventListener('focus', handleWake)
      document.removeEventListener('visibilitychange', handleWake)
    }
  }, [])

  return todayKey
}
