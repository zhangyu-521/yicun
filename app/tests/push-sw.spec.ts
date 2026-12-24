import { readFileSync } from 'node:fs'
import { fileURLToPath } from 'node:url'
import { runInNewContext } from 'node:vm'
import { expect, test } from '@playwright/test'

/**
 * push-sw.js 的无浏览器单元测试：在 ServiceWorkerGlobalScope 形状的 vm 沙箱里加载脚本，
 * 直接驱动 push / notificationclick / pushsubscriptionchange 事件。
 * 另外校验构建产物 dist/sw.js 确实通过 importScripts 引入 push-sw.js，且 API 仍为 NetworkOnly。
 */

const ORIGIN = 'https://yicun.example.test'
const SCOPE = `${ORIGIN}/`
const SOURCE_PATH = fileURLToPath(new URL('../public/push-sw.js', import.meta.url))
const DIST_PUSH_PATH = fileURLToPath(new URL('../dist/push-sw.js', import.meta.url))
const DIST_SW_PATH = fileURLToPath(new URL('../dist/sw.js', import.meta.url))

interface ShownNotification {
  title: string
  options: Record<string, unknown>
}

interface FakeClientSpec {
  url: string
  failFocus?: boolean
}

interface SwHarness {
  listeners: Map<string, Array<(event: Record<string, unknown>) => void>>
  shown: ShownNotification[]
  opened: string[]
  focused: string[]
  posted: Array<{ url: string; message: Record<string, unknown> }>
  matchAllArgs: unknown[]
  subscribeArgs: unknown[]
  closed: number
  dispatch: (type: string, event: Record<string, unknown>) => Promise<unknown[]>
}

function loadPushSw(clientSpecs: FakeClientSpec[] = []): SwHarness {
  const source = readFileSync(SOURCE_PATH, 'utf8')
  const listeners = new Map<string, Array<(event: Record<string, unknown>) => void>>()
  const shown: ShownNotification[] = []
  const opened: string[] = []
  const focused: string[] = []
  const posted: Array<{ url: string; message: Record<string, unknown> }> = []
  const matchAllArgs: unknown[] = []
  const subscribeArgs: unknown[] = []

  const clients = clientSpecs.map((spec) => {
    const client = {
      url: spec.url,
      focus: async () => {
        if (spec.failFocus) throw new Error('focus denied')
        focused.push(spec.url)
        return client
      },
      postMessage: (message: Record<string, unknown>) => {
        posted.push({ url: spec.url, message })
      },
    }
    return client
  })

  const registration = {
    scope: SCOPE,
    showNotification: async (title: string, options: Record<string, unknown>) => {
      shown.push({ title, options })
    },
    pushManager: {
      subscribe: async (options: unknown) => {
        subscribeArgs.push(options)
        return {}
      },
    },
  }

  const self = {
    location: new URL(`${ORIGIN}/sw.js`),
    registration,
    clients: {
      matchAll: async (args: unknown) => {
        matchAllArgs.push(args)
        return [...clients]
      },
      openWindow: async (url: string) => {
        opened.push(url)
        return null
      },
    },
    addEventListener: (type: string, listener: (event: Record<string, unknown>) => void) => {
      const list = listeners.get(type) ?? []
      list.push(listener)
      listeners.set(type, list)
    },
  }

  runInNewContext(source, { self, URL, console }, { filename: 'push-sw.js' })

  const closed = { count: 0 }

  return {
    listeners,
    shown,
    opened,
    focused,
    posted,
    matchAllArgs,
    subscribeArgs,
    get closed() {
      return closed.count
    },
    async dispatch(type: string, event: Record<string, unknown>) {
      const list = listeners.get(type) ?? []
      expect(list.length, `push-sw.js 应注册 ${type} 监听器`).toBeGreaterThan(0)
      const pending: Array<Promise<unknown>> = []
      const augmented = {
        ...event,
        waitUntil: (promise: Promise<unknown>) => {
          pending.push(Promise.resolve(promise))
        },
      }
      for (const listener of list) listener(augmented)
      return Promise.all(pending)
    },
  }
}

function pushData(payload: unknown) {
  return {
    json: () => payload,
    text: () => JSON.stringify(payload),
  }
}

function plainTextData(text: string) {
  return {
    json: () => {
      throw new SyntaxError('not json')
    },
    text: () => text,
  }
}

function brokenData() {
  return {
    json: () => {
      throw new SyntaxError('not json')
    },
    text: () => {
      throw new Error('broken payload')
    },
  }
}

function clickEvent(notification: { data?: Record<string, unknown>; close?: () => void }) {
  const state = { closed: false }
  const event = {
    notification: {
      ...notification,
      close: () => {
        state.closed = true
        notification.close?.()
      },
    },
  }
  return { event, state }
}

test('push：JSON payload 映射为系统通知（标题/正文/图标/标签/同源 URL/notificationId）', async () => {
  const harness = loadPushSw()
  const payload = {
    title: '喝水提醒',
    body: '该喝一杯水啦。',
    url: '/?notificationId=n-42',
    tag: 'yicun-notification-n-42',
    notificationId: 'n-42',
    data: { notificationId: 'n-42', url: '/?notificationId=n-42' },
  }
  await harness.dispatch('push', { data: pushData(payload) })
  expect(harness.shown).toHaveLength(1)
  const shown = harness.shown[0]
  expect(shown.title).toBe('喝水提醒')
  expect(shown.options.body).toBe('该喝一杯水啦。')
  expect(shown.options.icon).toBe(`${ORIGIN}/icons/icon-192.png`)
  expect(shown.options.badge).toBe(`${ORIGIN}/icons/icon-192.png`)
  expect(shown.options.tag).toBe('yicun-notification-n-42')
  expect(shown.options.renotify).toBe(true)
  expect(shown.options.data).toEqual({
    url: `${ORIGIN}/?notificationId=n-42`,
    notificationId: 'n-42',
  })
})

test('push：空标题/空正文、纯文本、损坏 payload 都能兜底，且不把 HTML 当富文本', async () => {
  const harness = loadPushSw()

  await harness.dispatch('push', {
    data: pushData({ title: '   ', body: '', url: '', tag: '', notificationId: '', data: {} }),
  })
  expect(harness.shown[0].title).toBe('一寸提醒')
  expect(harness.shown[0].options.body).toBe('提醒到点了，点开一寸查看详情。')
  expect(harness.shown[0].options.tag).toBe('yicun-notification')
  expect(harness.shown[0].options.data).toEqual({ url: `${ORIGIN}/`, notificationId: '' })

  await harness.dispatch('push', { data: plainTextData('纯文本提醒：记得带伞。') })
  expect(harness.shown[1].title).toBe('一寸提醒')
  expect(harness.shown[1].options.body).toBe('纯文本提醒：记得带伞。')
  expect(harness.shown[1].options.data).toEqual({ url: `${ORIGIN}/`, notificationId: '' })

  await harness.dispatch('push', { data: brokenData() })
  expect(harness.shown[2].title).toBe('一寸提醒')
  expect(harness.shown[2].options.body).toBe('提醒到点了，点开一寸查看详情。')

  await harness.dispatch('push', { data: null })
  expect(harness.shown[3].title).toBe('一寸提醒')
  expect(harness.shown[3].options.body).toBe('提醒到点了，点开一寸查看详情。')

  // 标题/正文只作为纯文本字符串传给 showNotification；不存在 html 字段，也不做任何 DOM 注入。
  const htmlPayload = {
    title: '<img src=x onerror=alert(1)>',
    body: '<script>window.__xss = 1</script>',
    url: 'javascript:alert(1)',
    notificationId: 'n-xss',
  }
  await harness.dispatch('push', { data: pushData(htmlPayload) })
  const htmlShown = harness.shown[4]
  expect(htmlShown.title).toBe('<img src=x onerror=alert(1)>')
  expect(htmlShown.options.body).toBe('<script>window.__xss = 1</script>')
  expect(Object.keys(htmlShown.options)).not.toContain('html')
  // javascript: 协议不是同源 http(s)，URL 回退到应用入口。
  expect(htmlShown.options.data).toEqual({ url: `${ORIGIN}/`, notificationId: 'n-xss' })
  // payload 里的 data.notificationId 在没有顶层 notificationId 时也能读到。
  await harness.dispatch('push', {
    data: pushData({ title: '带嵌套数据', url: '/?notificationId=n-77', data: { notificationId: 'n-77', url: '/?notificationId=n-77' } }),
  })
  expect(harness.shown[5].options.data).toEqual({ url: `${ORIGIN}/?notificationId=n-77`, notificationId: 'n-77' })
})

test('push：url 字段缺失但有查询参数时，可从 url 推出 notificationId 与默认 tag', async () => {
  const harness = loadPushSw()
  await harness.dispatch('push', { data: pushData({ title: '仅 URL', body: '内容', url: '/?notificationId=n-9' }) })
  expect(harness.shown[0].title).toBe('仅 URL')
  expect(harness.shown[0].options.tag).toBe('yicun-notification-n-9')
  expect(harness.shown[0].options.data).toEqual({ url: `${ORIGIN}/?notificationId=n-9`, notificationId: 'n-9' })
})

test('notificationclick：关闭通知，优先聚焦同源窗口并 postMessage（忽略跨源窗口）', async () => {
  const harness = loadPushSw([
    { url: 'https://other.example.test/chat' },
    { url: `${ORIGIN}/#/` },
    { url: `${ORIGIN}/?notificationId=other` },
  ])
  const { event, state } = clickEvent({ data: { url: '/?notificationId=n-7', notificationId: 'n-7' } })
  await harness.dispatch('notificationclick', event)

  expect(state.closed).toBe(true)
  expect(harness.matchAllArgs).toEqual([{ type: 'window', includeUncontrolled: true }])
  expect(harness.focused).toEqual([`${ORIGIN}/#/`])
  expect(harness.opened).toEqual([])
  expect(harness.posted).toHaveLength(1)
  expect(harness.posted[0].url).toBe(`${ORIGIN}/#/`)
  expect(harness.posted[0].message).toEqual({ type: 'yicun:notification-click', notificationId: 'n-7' })
})

test('notificationclick：没有可用同源窗口时 openWindow 打开同源目标；外部/危险 URL 回退到应用入口', async () => {
  // 1) 无窗口：相对 url 解析为同源绝对地址。
  const noWindow = loadPushSw()
  const first = clickEvent({ data: { url: '/?notificationId=n-9', notificationId: 'n-9' } })
  await noWindow.dispatch('notificationclick', first.event)
  expect(first.state.closed).toBe(true)
  expect(noWindow.opened).toEqual([`${ORIGIN}/?notificationId=n-9`])
  expect(noWindow.focused).toEqual([])

  // 2) 同源绝对地址允许。
  const absolute = loadPushSw()
  const second = clickEvent({ data: { url: `${ORIGIN}/?notificationId=n-10`, notificationId: 'n-10' } })
  await absolute.dispatch('notificationclick', second.event)
  expect(absolute.opened).toEqual([`${ORIGIN}/?notificationId=n-10`])

  // 3) 外部 origin、协议相对地址、javascript: 一律回退到应用入口。
  for (const dangerous of ['https://evil.example.test/phish', '//evil.example.test/phish', 'javascript:alert(1)', 'data:text/html,<script>alert(1)</script>']) {
    const harness = loadPushSw()
    const { event } = clickEvent({ data: { url: dangerous, notificationId: 'n-bad' } })
    await harness.dispatch('notificationclick', event)
    expect(harness.opened, `危险 URL 应回退: ${dangerous}`).toEqual([`${ORIGIN}/`])
    expect(harness.focused).toEqual([])
  }

  // 4) 仅有跨源窗口时不能聚焦/发消息，改为 openWindow。
  const crossOnly = loadPushSw([{ url: 'https://other.example.test/' }])
  const fourth = clickEvent({ data: { url: '/?notificationId=n-11', notificationId: 'n-11' } })
  await crossOnly.dispatch('notificationclick', fourth.event)
  expect(crossOnly.focused).toEqual([])
  expect(crossOnly.posted).toEqual([])
  expect(crossOnly.opened).toEqual([`${ORIGIN}/?notificationId=n-11`])
})

test('notificationclick：某个同源窗口聚焦失败时继续尝试下一个；data 缺失时回退入口且 notificationId 为空', async () => {
  const harness = loadPushSw([
    { url: `${ORIGIN}/first`, failFocus: true },
    { url: `${ORIGIN}/second` },
  ])
  const { event, state } = clickEvent({ data: { url: '/?notificationId=n-12' } })
  await harness.dispatch('notificationclick', event)
  expect(state.closed).toBe(true)
  expect(harness.focused).toEqual([`${ORIGIN}/second`])
  expect(harness.opened).toEqual([])
  expect(harness.posted).toHaveLength(1)
  // data.notificationId 缺失时从 data.url 的查询参数兜底。
  expect(harness.posted[0].message).toEqual({ type: 'yicun:notification-click', notificationId: 'n-12' })

  const noData = loadPushSw()
  const fallback = clickEvent({})
  await noData.dispatch('notificationclick', fallback.event)
  expect(fallback.state.closed).toBe(true)
  expect(noData.opened).toEqual([`${ORIGIN}/`])
})

test('pushsubscriptionchange：用旧 applicationServerKey 重订，并通知已打开窗口重新同步', async () => {
  const harness = loadPushSw([{ url: `${ORIGIN}/#/` }])
  expect(harness.listeners.has('pushsubscriptionchange')).toBe(true)
  const key = Uint8Array.from([1, 2, 3, 4])
  await harness.dispatch('pushsubscriptionchange', {
    oldSubscription: { options: { applicationServerKey: key } },
  })
  expect(harness.subscribeArgs).toHaveLength(1)
  expect(harness.subscribeArgs[0]).toMatchObject({ userVisibleOnly: true })
  expect((harness.subscribeArgs[0] as { applicationServerKey: Uint8Array }).applicationServerKey).toEqual(key)
  expect(harness.posted).toEqual([
    { url: `${ORIGIN}/#/`, message: { type: 'yicun:push-subscription-change' } },
  ])
})

test('构建产物：dist/sw.js 通过 importScripts 加载 push-sw.js；precache/NetworkOnly 保持，push-sw.js 不缓存 API', () => {
  const distSw = readFileSync(DIST_SW_PATH, 'utf8')
  const distPush = readFileSync(DIST_PUSH_PATH, 'utf8')
  const publicPush = readFileSync(SOURCE_PATH, 'utf8')

  // generateSW 的 importScripts 必须真实写入生成的 sw.js，而不是只复制了一个孤立文件。
  expect(distSw).toMatch(/importScripts\(["']push-sw\.js["']\)/)
  // push-sw.js 被复制到 dist 且内容与 public 源文件一致；同时进入 precache，离线时 importScripts 也能命中缓存。
  expect(distPush).toBe(publicPush)
  expect(distSw).toContain('push-sw.js')
  expect(distSw).toContain('precacheAndRoute')
  expect(distSw).toContain('skipWaiting')
  expect(distSw).toContain('clientsClaim')

  // 既有 PWA 行为保持不变：API 仍然只走 NetworkOnly，导航回退仍然排除 /api/。
  expect(distSw).toContain('NetworkOnly')
  expect(distSw).toContain('pathname.startsWith("/api/")')
  expect(distSw).toMatch(/denylist:\s*\[\/\^\\\/api\\\/\//)

  // push-sw.js 自身注册了 push / notificationclick；不注册 fetch，不碰 Cache Storage。
  expect(publicPush).toContain("addEventListener('push'")
  expect(publicPush).toContain("addEventListener('notificationclick'")
  expect(publicPush).toMatch(/showNotification\(/)
  expect(publicPush).toMatch(/openWindow\(/)
  expect(publicPush).not.toMatch(/addEventListener\(\s*['"]fetch['"]/)
  expect(publicPush).not.toMatch(/\bfetch\s*\(/)
  expect(publicPush).not.toMatch(/\bcaches\b/)
})

test('push-sw.js 源码：showNotification 总有 waitUntil 包裹，notificationclick 先 close 再处理', () => {
  const source = readFileSync(SOURCE_PATH, 'utf8')
  expect(source).toMatch(/addEventListener\('push',[\s\S]*?waitUntil\(showPush\(event\)\)/)
  expect(source).toMatch(/addEventListener\('notificationclick',[\s\S]*?notification\.close\(\)[\s\S]*?waitUntil\(handleNotificationClick\(event\)\)/)
})
