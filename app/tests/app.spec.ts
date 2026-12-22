import { expect, test, type Page } from '@playwright/test'
import type { AddressDraft, AddressEntry, AuthSession } from '../src/types'

const API_BASE_URL = 'http://127.0.0.1:8001'
const TEST_PASSWORD = 'YicunTest123!'

async function getSession(page: Page, username = 'yicun_e2e', password = TEST_PASSWORD): Promise<AuthSession> {
  const response = await page.request.post(`${API_BASE_URL}/api/v1/auth/login`, {
    data: { username, password },
  })
  expect(response.ok()).toBeTruthy()
  return (await response.json()).data
}

async function setAuthSession(page: Page, session: AuthSession) {
  await page.evaluate((value) => localStorage.setItem('yicun.auth-session.v1', JSON.stringify(value)), session)
}

async function createRemoteAddress(page: Page, session: AuthSession, draft: AddressDraft): Promise<AddressEntry> {
  const response = await page.request.post(`${API_BASE_URL}/api/v1/addresses`, {
    headers: { Authorization: `Bearer ${session.token}` },
    data: draft,
  })
  expect(response.status()).toBe(201)
  return (await response.json()).data
}

async function clearRemoteAddresses(page: Page, session: AuthSession) {
  const workspaceResponse = await page.request.get(`${API_BASE_URL}/api/v1/workspace`, {
    headers: { Authorization: `Bearer ${session.token}` },
  })
  expect(workspaceResponse.ok()).toBeTruthy()
  const workspace = (await workspaceResponse.json()).data
  const cleared = await page.request.put(`${API_BASE_URL}/api/v1/workspace`, {
    headers: { Authorization: `Bearer ${session.token}` },
    data: { baseRevision: workspace.revision, goals: [], actions: [], reflections: [] },
  })
  expect(cleared.ok()).toBeTruthy()

  const response = await page.request.get(`${API_BASE_URL}/api/v1/addresses`, {
    headers: { Authorization: `Bearer ${session.token}` },
  })
  expect(response.ok()).toBeTruthy()
  const entries: AddressEntry[] = (await response.json()).data
  for (const entry of entries) {
    const deleted = await page.request.delete(`${API_BASE_URL}/api/v1/addresses/${entry.id}`, {
      headers: { Authorization: `Bearer ${session.token}` },
    })
    expect(deleted.ok()).toBeTruthy()
  }
}

async function clearTemporaryAccount(page: Page, username: string) {
  const response = await page.request.post(`${API_BASE_URL}/api/v1/auth/login`, {
    data: { username, password: TEST_PASSWORD },
  })
  if (!response.ok()) return
  await clearRemoteAddresses(page, (await response.json()).data)
}

function collectRuntimeFailures(page: Page) {
  const errors: string[] = []
  const missing: string[] = []
  page.on('pageerror', (error) => errors.push(error.message))
  page.on('console', (message) => {
    if (message.type() === 'error') errors.push(message.text())
  })
  page.on('response', (response) => {
    if (response.status() === 404) missing.push(response.url())
  })
  return { errors, missing }
}

test('目标、行动、能量与复盘形成可持久化闭环', async ({ page }) => {
  const failures = collectRuntimeFailures(page)
  await page.goto('/')
  await expect(page.getByRole('heading', { name: '今日关键进展' })).toBeVisible()

  await page.getByRole('button', { name: '添加行动' }).click()
  await page.getByRole('button', { name: '加入今天' }).click()
  await expect(page.getByText('写下一个具体、可完成的行动。')).toBeVisible()
  await page.getByLabel('行动内容').fill('验证个人赋能闭环')
  await page.getByLabel('关联目标（可选）').selectOption({ label: '建立属于自己的成长节奏' })
  await page.getByRole('button', { name: '加入今天' }).click()
  await expect(page.getByRole('button', { name: '完成行动：验证个人赋能闭环' })).toBeVisible()

  await page.getByRole('button', { name: '完成行动：验证个人赋能闭环' }).click()
  await expect(page.getByRole('button', { name: '标记为未完成：验证个人赋能闭环' })).toBeVisible()
  await expect(page.getByText('1 / 4 已完成', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: '不错' }).click()
  await expect(page.getByRole('button', { name: '不错' })).toHaveAttribute('aria-pressed', 'true')

  await page.getByRole('link', { name: '目标', exact: true }).click()
  await page.getByRole('button', { name: '新目标' }).click()
  await page.getByLabel('目标名称').fill('完成第一阶段产品底座')
  await page.getByLabel('为什么它对你重要？').fill('让目标、行动和复盘形成可持续的闭环。')
  await page.getByRole('button', { name: '建立目标' }).click()
  await expect(page.getByRole('heading', { name: '完成第一阶段产品底座' })).toBeVisible()

  const slider = page.locator('input[type="range"]').first()
  await slider.evaluate((element: HTMLInputElement) => {
    const setter = Object.getOwnPropertyDescriptor(HTMLInputElement.prototype, 'value')!.set!
    setter.call(element, '65')
    element.dispatchEvent(new Event('input', { bubbles: true }))
    element.dispatchEvent(new Event('change', { bubbles: true }))
  })
  await expect(slider).toHaveValue('65')

  await page.getByRole('link', { name: '复盘', exact: true }).click()
  const winField = page.getByLabel('今天，什么值得肯定？')
  await expect(winField).toHaveValue('完成了验证个人赋能闭环，推进了建立属于自己的成长节奏。')
  await winField.fill('')
  await page.getByRole('button', { name: '保存今日复盘' }).click()
  await expect(page.getByRole('alert')).toHaveText('至少留下一句真实的话，再保存今天。')
  await winField.fill('完成了应用底座的第一轮验证。')
  await page.getByLabel('有什么新的发现？').fill('小闭环比堆叠功能更重要。')
  await page.getByLabel('明天，最小的一步是什么？').fill('明确下一阶段最重要的一个能力。')
  await page.getByRole('button', { name: '保存今日复盘' }).click()

  await page.reload()
  await expect(page.getByLabel('今天，什么值得肯定？')).toHaveValue('完成了应用底座的第一轮验证。')
  await page.getByRole('link', { name: '目标', exact: true }).click()
  await expect(page.getByRole('heading', { name: '完成第一阶段产品底座' })).toBeVisible()
  await expect(page.locator('input[type="range"]').first()).toHaveValue('65')
  await page.locator('a[href="#/"]:visible').first().click()
  await expect(page.getByRole('button', { name: '标记为未完成：验证个人赋能闭环' })).toBeVisible()
  await expect(page.getByRole('button', { name: '不错' })).toHaveAttribute('aria-pressed', 'true')

  const downloadPromise = page.waitForEvent('download')
  await page.getByRole('button', { name: '导出我的数据' }).click()
  const download = await downloadPromise
  expect(download.suggestedFilename()).toMatch(/^一寸-\d{4}-\d{2}-\d{2}\.json$/)

  const stored = await page.evaluate(() => JSON.parse(localStorage.getItem('yicun.app-state.v1')!))
  expect(stored.version).toBe(3)
  expect(stored.addresses).toEqual([])
  expect(stored.goals).toHaveLength(2)
  expect(stored.reflections).toHaveLength(1)
  expect(stored.energy.value).toBe('good')
  expect(failures.errors).toEqual([])
  expect(failures.missing).toEqual([])
})

test('四个页面在桌面和手机视口均无横向溢出', async ({ page }, testInfo) => {
  const failures = collectRuntimeFailures(page)
  const session = await getSession(page)
  await clearRemoteAddresses(page, session)
  await page.goto('/')
  await setAuthSession(page, session)
  await page.reload()
  const visualAddress = await createRemoteAddress(page, session, {
    kind: 'hotel',
    name: '视觉联调联系人',
    phone: '138 0013 8000',
    address: '上海市黄浦区南京东路 100 号 8 楼 806 室',
    note: '前台代收，从东门进入',
  })
  const routes = [
    { hash: '#/', name: 'today', heading: '把今天，过成想要的样子。', nav: '今日' },
    { hash: '#/goals', name: 'goals', heading: '方向，比速度更重要。', nav: '目标' },
    { hash: '#/review', name: 'review', heading: '把经历，变成自己的养分。', nav: '复盘' },
    { hash: '#/addresses', name: 'addresses', heading: '要用的时候', nav: '地址簿' },
  ]
  const viewports = [
    { name: 'desktop', width: 1440, height: 1000 },
    { name: 'mobile', width: 375, height: 812 },
  ]

  try {
    for (const viewport of viewports) {
      await page.setViewportSize(viewport)
      for (const route of routes) {
        await page.goto(`/${route.hash}`)
        await page.locator('main').waitFor()
        await expect(page.getByRole('heading', { level: 1 })).toContainText(route.heading)
        await expect(page.getByRole('link', { name: route.nav, exact: true })).toHaveAttribute('aria-current', 'page')
        if (route.name === 'addresses') {
          await expect(page.getByRole('heading', { name: visualAddress.name })).toBeVisible()
        }
        const dimensions = await page.evaluate(() => ({
          page: document.documentElement.scrollWidth,
          viewport: window.innerWidth,
        }))
        expect(dimensions.page, `${route.name} ${viewport.name} horizontal overflow`).toBeLessThanOrEqual(dimensions.viewport)
        const screenshotPath = testInfo.outputPath(`${route.name}-${viewport.name}.png`)
        await page.screenshot({ path: screenshotPath, fullPage: true, animations: 'disabled' })
        await testInfo.attach(`${route.name}-${viewport.name}`, { path: screenshotPath, contentType: 'image/png' })
      }
    }
    expect(failures.errors).toEqual([])
    expect(failures.missing).toEqual([])
  } finally {
    await page.request.delete(`${API_BASE_URL}/api/v1/addresses/${visualAddress.id}`, {
      headers: { Authorization: `Bearer ${session.token}` },
    })
  }
})


test('应用清单可用，并能在离线状态重新打开', async ({ page }) => {
  const manifestResponse = await page.request.get('/manifest.webmanifest')
  expect(manifestResponse.ok()).toBeTruthy()
  const manifest = await manifestResponse.json()
  expect(manifest.name).toBe('一寸 · 个人赋能系统')
  expect(manifest.display).toBe('standalone')
  expect(manifest.icons).toHaveLength(2)

  await page.goto('/')
  const serviceWorkerActive = await page.evaluate(async () => {
    const registration = await navigator.serviceWorker.ready
    return Boolean(registration.active)
  })
  expect(serviceWorkerActive).toBeTruthy()

  await page.reload()
  await page.waitForFunction(() => Boolean(navigator.serviceWorker.controller))
  await page.context().setOffline(true)
  await page.reload()
  await expect(page.getByRole('heading', { name: '今日关键进展' })).toBeVisible()
  await page.context().setOffline(false)
})


test('注册、登录和地址操作真实连接后端，且不同账号互不可见', async ({ page }) => {
  test.setTimeout(60_000)
  const failures = collectRuntimeFailures(page)
  const suffix = Date.now().toString()
  const firstUsername = `e2e${suffix}a`
  const secondUsername = `e2e${suffix}b`
  const contactName = `联调联系人${suffix.slice(-6)}`
  await page.context().grantPermissions(['clipboard-read', 'clipboard-write'])

  async function openMainAuth() {
    await page.locator('main').getByRole('button', { name: '登录或注册' }).click()
  }

  async function register(username: string, displayName: string) {
    await openMainAuth()
    await page.getByRole('button', { name: '注册', exact: true }).click()
    await page.getByLabel('怎么称呼你（可选）').fill(displayName)
    await page.getByLabel('用户名', { exact: true }).fill(username)
    await page.getByLabel('密码', { exact: true }).fill(TEST_PASSWORD)
    await page.getByRole('button', { name: '注册并连接地址簿' }).click()
    await expect(page.getByRole('button', { name: `账号：${displayName}` })).toBeVisible()
    await expect(page.getByText('先保存一个下次要用的地址')).toBeVisible()
  }

  async function logout() {
    await page.getByRole('button', { name: /账号：浏览器联调/ }).click()
    await page.getByRole('button', { name: '退出登录' }).click()
    await expect(page.getByText('登录后，使用你的云端地址簿')).toBeVisible()
  }

  try {
    await page.goto('/#/addresses')
    await expect(page.getByText('登录后，使用你的云端地址簿')).toBeVisible()
    await register(firstUsername, '浏览器联调一')

    await page.getByRole('button', { name: '新地址' }).click()
    await page.getByRole('button', { name: '保存地址' }).click()
    await expect(page.getByRole('alert')).toHaveText('请把姓名、电话和详细地址填写完整。')
    await page.getByLabel('姓名').fill(contactName)
    await page.getByLabel('电话').fill('138 0013 8000')
    await page.getByLabel('详细地址').fill('上海市黄浦区南京东路 100 号 8 楼 806 室')
    await page.getByLabel('备注（可选）').fill('前台代收，从东门进入')
    await page.getByRole('button', { name: '保存地址' }).click()
    await expect(page.getByRole('heading', { name: contactName })).toBeVisible()

    await page.getByRole('button', { name: `复制地址：${contactName}` }).click()
    const clipboard = await page.evaluate(() => navigator.clipboard.readText())
    expect(clipboard.replace(/\r\n/g, '\n')).toBe(`${contactName} 138 0013 8000\n上海市黄浦区南京东路 100 号 8 楼 806 室\n备注：前台代收，从东门进入`)
    await page.reload()
    await expect(page.getByRole('heading', { name: contactName })).toBeVisible()

    await logout()
    await register(secondUsername, '浏览器联调二')
    await expect(page.getByRole('heading', { name: contactName })).toHaveCount(0)
    const secondSession = await getSession(page, secondUsername)
    const secondList = await page.request.get(`${API_BASE_URL}/api/v1/addresses`, {
      headers: { Authorization: `Bearer ${secondSession.token}` },
    })
    expect((await secondList.json()).data).toEqual([])

    await logout()
    await openMainAuth()
    await page.getByLabel('用户名', { exact: true }).fill(firstUsername)
    await page.getByLabel('密码', { exact: true }).fill(TEST_PASSWORD)
    await page.getByRole('button', { name: '登录并连接地址簿' }).click()
    await expect(page.getByRole('heading', { name: contactName })).toBeVisible()

    await page.getByRole('button', { name: `编辑地址：${contactName}` }).click()
    await page.getByLabel('详细地址').fill('上海市浦东新区世纪大道 200 号前台')
    await page.getByRole('button', { name: '保存修改' }).click()
    await expect(page.getByLabel('地址列表').getByText('上海市浦东新区世纪大道 200 号前台')).toBeVisible()
    await page.getByRole('button', { name: '公司', exact: true }).click()
    await expect(page.getByText('这个分类还没有地址')).toBeVisible()
    await page.getByRole('button', { name: '住宿', exact: true }).click()
    await expect(page.getByRole('heading', { name: contactName })).toBeVisible()

    page.once('dialog', (dialog) => dialog.accept())
    await page.getByRole('button', { name: `删除地址：${contactName}` }).click()
    await expect(page.getByText('先保存一个下次要用的地址')).toBeVisible()
    expect(failures.errors).toEqual([])
    expect(failures.missing).toEqual([])
  } finally {
    await clearTemporaryAccount(page, firstUsername)
    await clearTemporaryAccount(page, secondUsername)
  }
})

test('旧地址经确认后导入当前账号，并保留原有目标', async ({ page }) => {
  const failures = collectRuntimeFailures(page)
  const session = await getSession(page)
  await clearRemoteAddresses(page, session)
  await page.addInitScript((authSession) => {
    localStorage.setItem('yicun.auth-session.v1', JSON.stringify(authSession))
    if (localStorage.getItem('yicun.app-state.v1')) return
    localStorage.setItem('yicun.app-state.v1', JSON.stringify({
      version: 1,
      goals: [{
        id: 'legacy-goal', title: '保留我的旧目标', why: '升级不能丢失数据',
        progress: 35, createdAt: '2026-12-19T08:00:00.000Z',
      }],
      actions: [], reflections: [], energy: null,
      addresses: [{
        id: 'legacy-address', kind: 'company', name: '旧地址联调联系人', phone: '139 0013 9000',
        address: '北京市海淀区中关村大街 1 号前台', note: '旧版本机数据',
        createdAt: '2026-12-19T08:00:00.000Z', updatedAt: '2026-12-19T08:00:00.000Z',
      }],
    }))
  }, session)

  try {
    await page.goto('/#/addresses')
    await expect(page.getByText('发现 1 条旧版本机地址')).toBeVisible()
    await page.getByRole('button', { name: '暂不导入' }).click()
    await expect(page.getByText('发现 1 条旧版本机地址')).toHaveCount(0)
    let stored = await page.evaluate(() => JSON.parse(localStorage.getItem('yicun.app-state.v1')!))
    expect(stored.addresses).toHaveLength(1)

    await page.reload()
    await expect(page.getByText('发现 1 条旧版本机地址')).toBeVisible()
    await page.getByRole('button', { name: '导入当前账号' }).click()
    await expect(page.getByRole('heading', { name: '旧地址联调联系人' })).toBeVisible()
    await expect(page.getByText('发现 1 条旧版本机地址')).toHaveCount(0)
    await expect.poll(async () => page.evaluate(() => JSON.parse(localStorage.getItem('yicun.app-state.v1')!).addresses.length)).toBe(0)
    stored = await page.evaluate(() => JSON.parse(localStorage.getItem('yicun.app-state.v1')!))
    expect(stored.version).toBe(3)
    expect(stored.goals[0].title).toBe('保留我的旧目标')

    await page.getByRole('link', { name: '目标', exact: true }).click()
    await expect(page.getByRole('heading', { name: '保留我的旧目标' })).toBeVisible()
    await expect(page.locator('input[type="range"]').first()).toHaveValue('35')
    await page.getByRole('link', { name: '地址簿', exact: true }).click()
    page.once('dialog', (dialog) => dialog.accept())
    await page.getByRole('button', { name: '删除地址：旧地址联调联系人' }).click()
    await expect(page.getByRole('heading', { name: '旧地址联调联系人' })).toHaveCount(0)
    expect(failures.errors).toEqual([])
    expect(failures.missing).toEqual([])
  } finally {
    await clearRemoteAddresses(page, session)
  }
})

test('断网刷新后保留当前账号地址缓存，恢复网络可重新连接', async ({ page }) => {
  const session = await getSession(page)
  await clearRemoteAddresses(page, session)
  const entry = await createRemoteAddress(page, session, {
    kind: 'other',
    name: '离线缓存联调联系人',
    phone: '137 0013 7000',
    address: '广州市天河区体育西路 10 号',
    note: '仅用于离线缓存验证',
  })

  try {
    await page.goto('/')
    await setAuthSession(page, session)
    await page.evaluate(() => navigator.serviceWorker.ready)
    await page.reload()
    await page.waitForFunction(() => Boolean(navigator.serviceWorker.controller))
    await page.goto('/#/addresses')
    await expect(page.getByRole('heading', { name: entry.name })).toBeVisible()
    await expect.poll(async () => page.evaluate((userId) => {
      const cached = JSON.parse(localStorage.getItem(`yicun.address-cache.${userId}`) || '[]')
      return cached.length
    }, session.user.id)).toBe(1)

    await page.context().setOffline(true)
    await page.reload()
    await expect(page.getByRole('heading', { name: entry.name })).toBeVisible()
    await expect(page.getByRole('alert')).toContainText('当前显示本机缓存。')
    await page.context().setOffline(false)
    await page.getByRole('button', { name: '重新连接' }).click()
    await expect(page.getByRole('alert')).toHaveCount(0)
    await expect(page.getByRole('heading', { name: entry.name })).toBeVisible()
  } finally {
    await page.context().setOffline(false)
    await clearRemoteAddresses(page, session)
  }
})
