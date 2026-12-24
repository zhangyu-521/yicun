/*
 * 一寸 · Web Push Service Worker 扩展
 * ---------------------------------------------------------------------------
 * 本文件由 VitePWA generateSW 的 `workbox.importScripts: ['push-sw.js']` 注入到
 * 生成的 dist/sw.js 中，与 Workbox 的 precache / cleanup / skipWaiting 共用同一个
 * Service Worker。这里只处理系统通知的展示与点击：
 *   - 不拦截 fetch，不读写 Cache Storage，也不缓存任何 /api/ 响应；
 *   - 不把 payload 当作 HTML 渲染，title/body 只作为纯文本交给 showNotification；
 *   - 打开/聚焦的 URL 必须同源，外部地址一律回退到应用入口。
 */

(function () {
  'use strict'

  var DEFAULT_TITLE = '一寸提醒'
  var DEFAULT_BODY = '提醒到点了，点开一寸查看详情。'
  var ICON_PATH = './icons/icon-192.png'
  var BADGE_PATH = './icons/icon-192.png'

  /** 取纯文本并做长度兜底；任何非字符串都按空值处理。 */
  function plainText(value, maxLength) {
    if (typeof value !== 'string') return ''
    var trimmed = value.trim()
    if (!trimmed) return ''
    return trimmed.length > maxLength ? trimmed.slice(0, maxLength) : trimmed
  }

  function idText(value) {
    if (typeof value === 'string') return value.trim()
    if (typeof value === 'number' && isFinite(value)) return String(value)
    return ''
  }

  function scopeUrl(path) {
    try {
      return new URL(path, self.registration.scope).href
    } catch (_error) {
      return path
    }
  }

  /** 仅允许同源 http(s) 地址；相对地址按 SW 作用域解析。非法/跨源回退到应用入口。 */
  function safeUrl(raw) {
    var fallback = scopeUrl('./')
    if (typeof raw !== 'string' || !raw.trim()) return fallback
    try {
      var target = new URL(raw.trim(), self.registration.scope)
      if (target.origin !== self.location.origin) return fallback
      if (target.protocol !== 'http:' && target.protocol !== 'https:') return fallback
      return target.href
    } catch (_error) {
      return fallback
    }
  }

  function notificationIdFromUrl(url) {
    try {
      return new URL(url).searchParams.get('notificationId') || ''
    } catch (_error) {
      return ''
    }
  }

  function readObjectPayload(parsed) {
    var nested = parsed && parsed.data && typeof parsed.data === 'object' && !Array.isArray(parsed.data)
      ? parsed.data
      : {}
    var url = typeof parsed.url === 'string' && parsed.url.trim()
      ? parsed.url
      : (typeof nested.url === 'string' && nested.url.trim() ? nested.url : '')
    return {
      title: plainText(parsed.title, 120) || plainText(nested.title, 120),
      body: plainText(parsed.body, 500) || plainText(nested.body, 500),
      url: url,
      tag: plainText(parsed.tag, 120) || plainText(nested.tag, 120),
      notificationId: idText(parsed.notificationId) || idText(nested.notificationId),
    }
  }

  /** 解析 PushMessageData：优先 JSON；纯文本作为正文；损坏数据一律回退到默认文案。 */
  function parsePayload(data) {
    var empty = { title: '', body: '', url: '', tag: '', notificationId: '' }
    if (!data) return empty
    try {
      if (typeof data.json === 'function') {
        var parsed = data.json()
        if (parsed && typeof parsed === 'object' && !Array.isArray(parsed)) {
          return readObjectPayload(parsed)
        }
        if (typeof parsed === 'string') {
          return { title: '', body: plainText(parsed, 500), url: '', tag: '', notificationId: '' }
        }
        if (typeof parsed === 'number' || typeof parsed === 'boolean') {
          return { title: '', body: plainText(String(parsed), 500), url: '', tag: '', notificationId: '' }
        }
      }
    } catch (_error) {
      /* 不是 JSON：继续尝试纯文本。 */
    }
    try {
      if (typeof data.text === 'function') {
        return { title: '', body: plainText(data.text(), 500), url: '', tag: '', notificationId: '' }
      }
    } catch (_error) {
      /* 忽略损坏的 payload，使用默认文案。 */
    }
    return empty
  }

  function buildNotification(payload) {
    var url = safeUrl(payload.url)
    var notificationId = payload.notificationId || notificationIdFromUrl(url)
    var tag = payload.tag || (notificationId ? 'yicun-notification-' + notificationId : 'yicun-notification')
    return {
      title: payload.title || DEFAULT_TITLE,
      options: {
        body: payload.body || DEFAULT_BODY,
        icon: scopeUrl(ICON_PATH),
        badge: scopeUrl(BADGE_PATH),
        tag: tag,
        renotify: true,
        data: {
          url: url,
          notificationId: notificationId,
        },
      },
    }
  }

  async function showPush(event) {
    var notification = buildNotification(parsePayload(event.data))
    try {
      await self.registration.showNotification(notification.title, notification.options)
    } catch (_error) {
      // 个别浏览器可能不支持 renotify 等可选字段：去掉可选字段再试一次。
      try {
        await self.registration.showNotification(notification.title, {
          body: notification.options.body,
          icon: notification.options.icon,
          badge: notification.options.badge,
          tag: notification.options.tag,
          data: notification.options.data,
        })
      } catch (_retryError) {
        // 权限被收回或通知被浏览器禁用时只能放弃；不能影响 SW 其它功能。
      }
    }
  }

  self.addEventListener('push', function (event) {
    event.waitUntil(showPush(event))
  })

  function isSameOriginWindow(client) {
    try {
      return new URL(client.url).origin === self.location.origin
    } catch (_error) {
      return false
    }
  }

  async function handleNotificationClick(event) {
    var raw = event.notification && event.notification.data
    var data = raw && typeof raw === 'object' ? raw : {}
    var targetUrl = safeUrl(data.url)
    var notificationId = idText(data.notificationId) || notificationIdFromUrl(targetUrl)

    var windowClients = []
    try {
      windowClients = await self.clients.matchAll({ type: 'window', includeUncontrolled: true })
    } catch (_error) {
      windowClients = []
    }

    for (var i = 0; i < windowClients.length; i += 1) {
      var client = windowClients[i]
      if (!isSameOriginWindow(client)) continue
      try {
        await client.focus()
        // 已打开的页面负责刷新通知列表并打开通知抽屉；是否定位到原消息由页面决定。
        client.postMessage({ type: 'yicun:notification-click', notificationId: notificationId })
        return
      } catch (_error) {
        // 这个窗口可能已关闭或不可聚焦，继续尝试下一个同源窗口。
      }
    }

    try {
      await self.clients.openWindow(targetUrl)
    } catch (_error) {
      // 浏览器拒绝打开窗口时无更多可做的；不能影响 SW 其它功能。
    }
  }

  self.addEventListener('notificationclick', function (event) {
    event.notification.close()
    event.waitUntil(handleNotificationClick(event))
  })

  // P1：浏览器轮换 push subscription 时尽量自动重订，并通知已打开页面重新同步到后端。
  // 页面监听 `yicun:push-subscription-change` 后调用 push.refresh()；没有打开页面时，
  // 下次登录/打开通知面板时也会用 pushManager.getSubscription() 重新同步。
  self.addEventListener('pushsubscriptionchange', function (event) {
    event.waitUntil((async function () {
      try {
        if (!event.newSubscription && event.oldSubscription) {
          var key = event.oldSubscription.options && event.oldSubscription.options.applicationServerKey
          if (key) {
            await self.registration.pushManager.subscribe({
              userVisibleOnly: true,
              applicationServerKey: key,
            })
          }
        }
        var windowClients = await self.clients.matchAll({ type: 'window', includeUncontrolled: true })
        for (var i = 0; i < windowClients.length; i += 1) {
          windowClients[i].postMessage({ type: 'yicun:push-subscription-change' })
        }
      } catch (_error) {
        // 重新订阅失败时留待下次登录或手动重新开启。
      }
    })())
  })
})()
