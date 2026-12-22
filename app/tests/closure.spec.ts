import { expect, test, type Page } from '@playwright/test'

const pad = (value: number) => String(value).padStart(2, '0')
const dateKey = (date: Date) => `${date.getFullYear()}-${pad(date.getMonth() + 1)}-${pad(date.getDate())}`

function testDates() {
  const now = new Date()
  return {
    today: dateKey(now),
    yesterday: dateKey(new Date(now.getFullYear(), now.getMonth(), now.getDate() - 1)),
    iso: (offsetMinutes = 0) => new Date(now.getTime() - offsetMinutes * 60_000).toISOString(),
  }
}

function baseState(overrides: Record<string, unknown> = {}) {
  return { version: 3, addresses: [], goals: [], actions: [], reflections: [], energy: null, ...overrides }
}

function goalFixture(iso: (minutes?: number) => string) {
  return {
    id: 'g1',
    title: '完成 App 第一阶段',
    why: '让目标、行动和复盘真正连成一条路。',
    targetDate: '2027-01-31',
    progress: 35,
    createdAt: iso(5000),
    nextAction: '完成地址簿联调',
  }
}

function actionFixture(
  id: string,
  title: string,
  today: string,
  iso: (minutes?: number) => string,
  extra: Record<string, unknown> = {},
) {
  return {
    id,
    title,
    date: today,
    completed: false,
    createdAt: iso(300),
    isDailyFocus: false,
    fromGoalNextAction: false,
    ...extra,
  }
}

async function seedState(page: Page, state: unknown) {
  await page.addInitScript((value) => {
    if (!localStorage.getItem('yicun.app-state.v1')) {
      localStorage.setItem('yicun.app-state.v1', JSON.stringify(value))
    }
  }, state)
}

async function storedState(page: Page) {
  return page.evaluate(() => JSON.parse(localStorage.getItem('yicun.app-state.v1')!))
}

test('验收1：目标下一步加入今天、防重，修改不回写已加入行动', async ({ page }) => {
  await page.goto('/#/goals')
  const card = page.locator('article', { hasText: '建立属于自己的成长节奏' })
  await expect(card.getByText('下一步是什么？把它拆成一个现在就能执行的小动作。')).toBeVisible()

  await card.getByRole('button', { name: '设定下一步' }).click()
  const input = page.getByRole('textbox', { name: '下一步', exact: true })
  await input.fill('  完成注册接口的浏览器联调  ')
  await page.getByRole('button', { name: '保存下一步' }).click()
  await expect(card.getByText('完成注册接口的浏览器联调', { exact: true })).toBeVisible()

  let stored = await storedState(page)
  expect(stored.version).toBe(3)
  expect(stored.goals[0].nextAction).toBe('完成注册接口的浏览器联调')

  await card.getByRole('button', { name: '加入今天' }).click()
  await expect(page.getByText('已加入今天', { exact: true })).toBeVisible()
  stored = await storedState(page)
  const created = stored.actions.find((item: { title: string }) => item.title === '完成注册接口的浏览器联调')
  expect(created).toBeTruthy()
  expect(created.goalId).toBe(stored.goals[0].id)
  expect(created.fromGoalNextAction).toBe(true)
  expect(created.isDailyFocus).toBe(false)
  expect(created.completed).toBe(false)
  const initialCount = stored.actions.length

  await page.getByRole('button', { name: '前往今日' }).click()
  await expect(page.getByRole('heading', { name: '其他要做的事' })).toBeVisible()
  await expect(page.getByRole('button', { name: '完成行动：完成注册接口的浏览器联调' })).toBeVisible()

  await page.getByRole('link', { name: '目标', exact: true }).last().click()
  await card.getByRole('button', { name: '修改' }).click()
  await input.fill('读第一章并写下三条笔记')
  await page.getByRole('button', { name: '保存下一步' }).click()
  await expect(card.getByText('读第一章并写下三条笔记', { exact: true })).toBeVisible()
  stored = await storedState(page)
  expect(stored.actions.find((item: { id: string }) => item.id === created.id).title).toBe('完成注册接口的浏览器联调')

  await card.getByRole('button', { name: '加入今天' }).click()
  await expect(page.getByText('已加入今天', { exact: true })).toBeVisible()
  stored = await storedState(page)
  expect(stored.actions.length).toBe(initialCount + 1)
  expect(stored.actions.some((item: { title: string }) => item.title === '读第一章并写下三条笔记')).toBe(true)

  await card.getByRole('button', { name: '加入今天' }).click()
  await expect(page.getByText('这一步已经在今天了', { exact: true })).toBeVisible()
  stored = await storedState(page)
  expect(stored.actions.length).toBe(initialCount + 1)

  await card.getByRole('button', { name: '修改' }).click()
  await input.fill('字'.repeat(101))
  await page.getByRole('button', { name: '保存下一步' }).click()
  await expect(page.getByRole('alert').filter({ hasText: '100' })).toBeVisible()
  await page.getByRole('button', { name: '取消' }).click()

  await card.getByRole('button', { name: '修改' }).click()
  await input.fill('    ')
  await page.getByRole('button', { name: '保存下一步' }).click()
  await expect(card.getByRole('button', { name: '设定下一步' })).toBeVisible()
  stored = await storedState(page)
  expect(stored.goals[0].nextAction).toBe('')
})

test('验收2/3：每天唯一关键进展、更换保留旧行动、普通待办不触发目标提示', async ({ page }) => {
  const { today, iso } = testDates()
  await seedState(page, baseState({
    goals: [goalFixture(iso)],
    actions: [
      actionFixture('a1', '地址簿联调', today, iso, { goalId: 'g1' }),
      actionFixture('a2', '整理接口测试用例', today, iso, { goalId: 'g1' }),
      actionFixture('a3', '普通待办未完成', today, iso),
      actionFixture('a4', '普通待办已完成', today, iso, { completed: true, completedAt: iso(20) }),
    ],
  }))
  await page.goto('/#/')
  const focusHeading = page.getByRole('heading', { name: '今日关键进展' })
  await expect(focusHeading).toBeVisible()

  await page.getByRole('button', { name: '选择今日关键进展' }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByRole('button', { name: /普通待办未完成/ })).toHaveCount(0)
  await dialog.getByRole('button', { name: /整理接口测试用例/ }).click()
  await expect(page.getByRole('button', { name: '更换' })).toBeVisible()
  let stored = await storedState(page)
  expect(stored.actions.filter((item: { isDailyFocus: boolean }) => item.isDailyFocus).map((item: { id: string }) => item.id)).toEqual(['a2'])

  await page.getByRole('button', { name: '更换' }).click()
  await expect(dialog.getByRole('button', { name: /普通待办未完成/ })).toHaveCount(0)
  await dialog.getByRole('button', { name: /^地址簿联调 通向/ }).click()
  stored = await storedState(page)
  expect(stored.actions.filter((item: { isDailyFocus: boolean }) => item.isDailyFocus).map((item: { id: string }) => item.id)).toEqual(['a1'])
  expect(stored.actions).toHaveLength(4)
  expect(stored.goals[0].progress).toBe(35)

  await page.getByRole('button', { name: '删除行动：地址簿联调' }).click()
  await expect(page.getByRole('button', { name: '选择今日关键进展' })).toBeVisible()
  stored = await storedState(page)
  expect(stored.actions.some((item: { id: string }) => item.id === 'a1')).toBe(false)
  expect(stored.actions).toHaveLength(3)

  await page.getByRole('button', { name: '完成行动：普通待办未完成' }).click()
  stored = await storedState(page)
  expect(stored.actions.find((item: { id: string }) => item.id === 'a3').completed).toBe(true)
  expect(stored.actions.find((item: { id: string }) => item.id === 'a3').completedAt).toBeTruthy()
  await expect(page.getByRole('region', { name: '下一步提示' })).toHaveCount(0)
  await page.reload()
  await expect(page.getByRole('button', { name: '标记为未完成：普通待办未完成' })).toBeVisible()
})

test('验收4：关键进展完成后保存新下一步、稍后设置、Esc/X 关闭与撤销', async ({ page }) => {
  const { today, iso } = testDates()
  const seedFocus = baseState({
    goals: [goalFixture(iso)],
    actions: [actionFixture('a1', '完成地址簿联调', today, iso, { goalId: 'g1', isDailyFocus: true, fromGoalNextAction: true })],
  })
  await seedState(page, seedFocus)
  await page.goto('/#/')
  const dialog = page.getByRole('dialog')

  await page.getByRole('button', { name: '完成行动：完成地址簿联调' }).click()
  await expect(dialog.getByRole('heading', { name: '这一步完成了，接下来呢？' })).toBeVisible()
  await expect(dialog.getByText('完成地址簿联调', { exact: true })).toBeVisible()
  await expect(dialog.getByText('完成 App 第一阶段', { exact: true })).toBeVisible()
  let stored = await storedState(page)
  expect(stored.actions).toHaveLength(1)
  expect(stored.actions[0].completed).toBe(true)
  expect(stored.actions[0].completedAt).toBeTruthy()
  expect(stored.goals[0].nextAction).toBe('')

  await dialog.getByRole('button', { name: '保存下一步' }).click()
  await expect(dialog.getByRole('alert')).toBeVisible()
  expect((await storedState(page)).actions[0].completed).toBe(true)

  await dialog.getByLabel('给这个目标的新下一步').fill('  写好联调记录  ')
  await dialog.getByRole('button', { name: '保存下一步' }).click()
  await expect(dialog).toBeHidden()
  stored = await storedState(page)
  expect(stored.goals[0].nextAction).toBe('写好联调记录')
  expect(stored.actions).toHaveLength(1)
  expect(stored.actions[0].completed).toBe(true)

  await page.reload()
  await expect(page.getByRole('button', { name: '标记为未完成：完成地址簿联调' })).toBeVisible()
  stored = await storedState(page)
  expect(stored.goals[0].nextAction).toBe('写好联调记录')

  await page.getByRole('button', { name: '标记为未完成：完成地址簿联调' }).click()
  stored = await storedState(page)
  expect(stored.actions).toHaveLength(1)
  expect(stored.actions[0].completed).toBe(false)
  expect(stored.actions[0].completedAt).toBeUndefined()
  expect(stored.goals[0].nextAction).toBe('写好联调记录')

  await page.evaluate((value) => localStorage.setItem('yicun.app-state.v1', JSON.stringify(value)), seedFocus)
  await page.reload()
  await page.getByRole('button', { name: '完成行动：完成地址簿联调' }).click()
  await dialog.getByRole('button', { name: '稍后设置' }).click()
  await expect(dialog).toBeHidden()
  stored = await storedState(page)
  expect(stored.actions[0].completed).toBe(true)
  expect(stored.goals[0].nextAction).toBe('')
  await page.getByRole('button', { name: '标记为未完成：完成地址簿联调' }).click()
  stored = await storedState(page)
  expect(stored.goals[0].nextAction).toBe('完成地址簿联调')
  expect(stored.actions).toHaveLength(1)

  await page.getByRole('button', { name: '完成行动：完成地址簿联调' }).click()
  await expect(dialog).toBeVisible()
  await page.keyboard.press('Escape')
  await expect(dialog).toBeHidden()
  stored = await storedState(page)
  expect(stored.actions[0].completed).toBe(true)
  expect(stored.goals[0].nextAction).toBe('')

  await page.getByRole('button', { name: '标记为未完成：完成地址簿联调' }).click()
  await page.getByRole('button', { name: '完成行动：完成地址簿联调' }).click()
  await expect(dialog).toBeVisible()
  await dialog.getByRole('button', { name: '关闭' }).click()
  await expect(dialog).toBeHidden()
  stored = await storedState(page)
  expect(stored.actions[0].completed).toBe(true)
  expect(stored.goals[0].nextAction).toBe('')
})

test('验收4：非关键的来源行动完成后清旧下一步，并通过非阻断提示接续', async ({ page }) => {
  const { today, iso } = testDates()
  await seedState(page, baseState({
    goals: [{ ...goalFixture(iso), nextAction: '非关键来源行动' }],
    actions: [
      actionFixture('a1', '地址簿联调', today, iso, { goalId: 'g1', isDailyFocus: true, fromGoalNextAction: true }),
      actionFixture('a2', '非关键来源行动', today, iso, { goalId: 'g1', fromGoalNextAction: true }),
    ],
  }))
  await page.goto('/#/')
  await expect(page.getByRole('dialog')).toHaveCount(0)
  await page.getByRole('button', { name: '完成行动：非关键来源行动' }).click()
  await expect(page.getByRole('dialog')).toHaveCount(0)
  let stored = await storedState(page)
  expect(stored.goals[0].nextAction).toBe('')
  expect(stored.actions.find((item: { id: string }) => item.id === 'a2').completed).toBe(true)

  const prompt = page.getByRole('region', { name: '下一步提示' })
  await expect(prompt).toBeVisible()
  await prompt.getByRole('button', { name: '设置下一步' }).click()
  const dialog = page.getByRole('dialog')
  await dialog.getByLabel('给这个目标的新下一步').fill('约同事一起复查')
  await dialog.getByRole('button', { name: '保存下一步' }).click()
  await expect(dialog).toBeHidden()
  stored = await storedState(page)
  expect(stored.goals[0].nextAction).toBe('约同事一起复查')
  expect(stored.actions).toHaveLength(2)
  await expect(page.getByRole('region', { name: '下一步提示' })).toHaveCount(0)
})

test('验收6/7：事实摘要只统计今天，草稿可编辑且保存后的用户内容优先', async ({ page }) => {
  const { today, yesterday, iso } = testDates()
  await seedState(page, baseState({
    goals: [{ ...goalFixture(iso), nextAction: '' }, { id: 'g2', title: '保持稳定的身体节奏', why: '走得远', progress: 50, createdAt: iso(4900), nextAction: '' }],
    actions: [
      actionFixture('a1', '地址簿联调', today, iso, { goalId: 'g1', isDailyFocus: true, fromGoalNextAction: true, completed: true, completedAt: iso(30) }),
      actionFixture('a3', '回复物业的消息', today, iso, { completed: true, completedAt: iso(20) }),
      actionFixture('a5', '整理书桌', today, iso),
      actionFixture('a6', '昨天的关键行动', yesterday, iso, { goalId: 'g1', isDailyFocus: true, completed: true, completedAt: iso(1400) }),
      actionFixture('a7', '昨天的普通待办', yesterday, iso, { completed: true, completedAt: iso(1390) }),
    ],
    reflections: [{ date: yesterday, win: '昨天走通注册流程。', lesson: '小步验证。', nextStep: '补错误提示。', updatedAt: iso(1300) }],
  }))
  await page.goto('/#/review')
  await expect(page.getByTestId('review-facts')).toBeVisible()
  await expect(page.getByTestId('fact-focus')).toContainText('地址簿联调')
  await expect(page.getByTestId('fact-focus')).toContainText('已完成')
  await expect(page.getByTestId('fact-focus')).toContainText('完成 App 第一阶段')
  await expect(page.getByTestId('fact-goal-actions')).toContainText('地址簿联调')
  await expect(page.getByTestId('fact-goal-actions')).toContainText('对应目标：完成 App 第一阶段')
  await expect(page.getByTestId('fact-goal-actions')).not.toContainText('昨天')
  await expect(page.getByTestId('fact-ordinary-done')).toHaveText('已完成 1 条')
  await expect(page.getByTestId('fact-ordinary-pending')).toHaveText('未完成 1 条')

  const win = page.getByLabel('今天，什么值得肯定？')
  const lesson = page.getByLabel('有什么新的发现？')
  const nextStep = page.getByLabel('明天，最小的一步是什么？')
  await expect(win).toHaveValue('完成了地址簿联调，推进了完成 App 第一阶段。')
  await expect(lesson).toHaveValue('')
  await expect(nextStep).toHaveValue('')

  await win.fill('我喜欢自己今天的节奏。')
  await lesson.fill('先完成最小的那一步。')
  await page.getByRole('link', { name: '今日', exact: true }).last().click()
  await page.getByRole('button', { name: '添加行动' }).click()
  await page.getByLabel('行动内容').fill('新增一件普通事')
  await page.getByRole('dialog').getByRole('button', { name: '加入今天' }).click()
  await page.getByRole('button', { name: '完成行动：新增一件普通事' }).click()
  await page.getByRole('link', { name: '复盘', exact: true }).last().click()
  await expect(win).toHaveValue('我喜欢自己今天的节奏。')
  await expect(lesson).toHaveValue('先完成最小的那一步。')
  await expect(nextStep).toHaveValue('')
  await expect(page.getByTestId('fact-ordinary-pending')).toHaveText('未完成 1 条')

  await page.getByRole('button', { name: '保存今日复盘' }).click()
  await expect(page.getByText('今天的复盘已保存')).toBeVisible()
  const stored = await storedState(page)
  expect(stored.reflections.find((item: { date: string }) => item.date === today).win).toBe('我喜欢自己今天的节奏。')
  await page.reload()
  await expect(win).toHaveValue('我喜欢自己今天的节奏。')
  await expect(lesson).toHaveValue('先完成最小的那一步。')
  await expect(nextStep).toHaveValue('')
  await expect(page.getByRole('complementary', { name: '来时的路' })).toContainText('昨天走通注册流程')
})

test('验收7：没有完成记录不编造肯定，保存为空的肯定不被草稿覆盖', async ({ page }) => {
  const { today, iso } = testDates()
  await seedState(page, baseState({
    goals: [goalFixture(iso)],
    actions: [actionFixture('a1', '地址簿联调', today, iso, { goalId: 'g1', isDailyFocus: true, fromGoalNextAction: true })],
  }))
  await page.goto('/#/review')
  const win = page.getByLabel('今天，什么值得肯定？')
  const lesson = page.getByLabel('有什么新的发现？')
  await expect(win).toHaveValue('')
  await expect(page.getByTestId('fact-focus')).toContainText('未完成')
  await expect(page.getByLabel('明天，最小的一步是什么？')).toHaveValue('')

  await page.getByRole('link', { name: '今日', exact: true }).last().click()
  await page.getByRole('button', { name: '完成行动：地址簿联调' }).click()
  await page.getByRole('dialog').getByRole('button', { name: '稍后设置' }).click()
  await page.getByRole('link', { name: '复盘', exact: true }).last().click()
  await expect(win).toHaveValue('完成了地址簿联调，推进了完成 App 第一阶段。')
  await expect(lesson).toHaveValue('')

  await win.fill('')
  await lesson.fill('今天先完成再完美。')
  await page.getByRole('button', { name: '保存今日复盘' }).click()
  await expect(page.getByText('今天的复盘已保存')).toBeVisible()
  await page.reload()
  await expect(win).toHaveValue('')
  await expect(lesson).toHaveValue('今天先完成再完美。')
  await expect(page.getByLabel('明天，最小的一步是什么？')).toHaveValue('')
})

test('验收8：v1/v2 数据升级到 v3，旧目标/行动/复盘/能量/旧地址完整保留', async ({ page }) => {
  const { today, yesterday, iso } = testDates()
  const legacy = {
    version: 1,
    goals: [{ id: 'old-g', title: '旧目标', why: '旧动机', targetDate: '2027-02-01', progress: 45, createdAt: iso(9000) }],
    actions: [
      { id: 'old-a1', title: '旧已完成行动', date: yesterday, goalId: 'old-g', completed: true, createdAt: iso(8000), completedAt: iso(7000) },
      { id: 'old-a2', title: '旧普通行动', date: today, completed: false, createdAt: iso(8100) },
    ],
    reflections: [{ date: yesterday, win: '旧复盘肯定', lesson: '旧发现', nextStep: '旧明日一步', updatedAt: iso(6900) }],
    energy: { date: yesterday, value: 'steady' },
    addresses: [{ id: 'old-addr', kind: 'hotel', name: '旧地址联系人', phone: '13800138000', address: '旧地址内容', note: '旧备注', createdAt: iso(8000), updatedAt: iso(8000) }],
  }
  await seedState(page, legacy)
  await page.goto('/#/')
  await expect(page.getByRole('heading', { name: '今日关键进展' })).toBeVisible()
  let stored = await storedState(page)
  expect(stored.version).toBe(3)
  expect(stored.goals).toHaveLength(1)
  expect(stored.goals[0]).toMatchObject({ title: '旧目标', why: '旧动机', targetDate: '2027-02-01', progress: 45, nextAction: '' })
  expect(stored.actions[0]).toMatchObject({ completed: true, completedAt: iso(7000), isDailyFocus: false, fromGoalNextAction: false })
  expect(stored.reflections[0]).toMatchObject({ win: '旧复盘肯定', lesson: '旧发现', nextStep: '旧明日一步' })
  expect(stored.energy).toEqual({ date: yesterday, value: 'steady' })
  expect(stored.addresses[0].name).toBe('旧地址联系人')

  await page.evaluate((value) => localStorage.setItem('yicun.app-state.v1', JSON.stringify(value)), { ...legacy, version: 2 })
  await page.reload()
  await expect(page.getByRole('heading', { name: '今日关键进展' })).toBeVisible()
  stored = await storedState(page)
  expect(stored.version).toBe(3)
  expect(stored.goals[0].progress).toBe(45)
  expect(stored.goals[0].nextAction).toBe('')
  expect(stored.actions.every((item: { isDailyFocus: boolean; fromGoalNextAction: boolean }) => item.isDailyFocus === false && item.fromGoalNextAction === false)).toBe(true)
  expect(stored.reflections).toHaveLength(1)
  expect(stored.energy.value).toBe('steady')
  expect(stored.addresses).toHaveLength(1)
})

test('验收9：新的一天不继承昨天的关键进展，昨天行动与复盘仍可读取', async ({ page }) => {
  const { yesterday, iso } = testDates()
  await seedState(page, baseState({
    goals: [goalFixture(iso)],
    actions: [
      actionFixture('y1', '昨天的关键一步', yesterday, iso, { goalId: 'g1', isDailyFocus: true, completed: true, completedAt: iso(1400), fromGoalNextAction: true }),
      actionFixture('y2', '昨天的普通事', yesterday, iso),
    ],
    reflections: [{ date: yesterday, win: '昨天的复盘肯定', lesson: '昨天发现', nextStep: '昨天明天一步', updatedAt: iso(1300) }],
  }))
  await page.goto('/#/')
  await expect(page.getByText('今天最值得推进的一小步是什么？')).toBeVisible()
  await expect(page.getByRole('button', { name: '完成行动：昨天的关键一步' })).toHaveCount(0)
  let stored = await storedState(page)
  expect(stored.actions).toHaveLength(2)
  expect(stored.actions.find((item: { id: string }) => item.id === 'y1').isDailyFocus).toBe(true)

  await page.getByRole('link', { name: '复盘', exact: true }).last().click()
  await expect(page.getByRole('complementary', { name: '来时的路' })).toContainText('昨天的复盘肯定')
  await expect(page.getByLabel('今天，什么值得肯定？')).toHaveValue('')
  await expect(page.getByLabel('今天，什么值得肯定？')).not.toHaveValue(/昨天/)
  stored = await storedState(page)
  expect(stored.reflections).toHaveLength(1)
  expect(stored.actions).toHaveLength(2)
})

test('跨过本地午夜后，今日与复盘切换到新日期，旧数据不被清空', async ({ page }) => {
  const { iso } = testDates()
  await page.clock.install({ time: new Date(2026, 11, 21, 23, 59, 20) })
  await page.addInitScript((value) => {
    if (!localStorage.getItem('yicun.app-state.v1')) localStorage.setItem('yicun.app-state.v1', JSON.stringify(value))
  }, baseState({ goals: [goalFixture(iso)] }))
  await page.goto('/#/goals')
  const card = page.locator('article', { hasText: '完成 App 第一阶段' })
  await card.getByRole('button', { name: '加入今天' }).click()
  await expect(page.getByText('已加入今天', { exact: true })).toBeVisible()
  await page.getByRole('button', { name: '前往今日' }).click()
  await page.getByRole('button', { name: '选择今日关键进展' }).click()
  await page.getByRole('dialog').getByRole('button', { name: /完成地址簿联调 通向/ }).click()
  await expect(page.getByRole('button', { name: '完成行动：完成地址簿联调' })).toBeVisible()

  await page.getByRole('link', { name: '复盘', exact: true }).last().click()
  await page.getByLabel('今天，什么值得肯定？').fill('第一天的复盘')
  await page.getByRole('button', { name: '保存今日复盘' }).click()
  await expect(page.getByText('今天的复盘已保存')).toBeVisible()

  await page.clock.fastForward(60_000)
  await expect(page.getByLabel('今天，什么值得肯定？')).toHaveValue('')
  await expect(page.getByRole('complementary', { name: '来时的路' })).toContainText('第一天的复盘')
  await expect(page.getByTestId('fact-focus')).toContainText('今天还没有选定关键进展')

  await page.getByRole('link', { name: '今日', exact: true }).last().click()
  await expect(page.getByText('今天最值得推进的一小步是什么？')).toBeVisible()
  await expect(page.getByRole('button', { name: '完成行动：完成地址簿联调' })).toHaveCount(0)
  const stored = await storedState(page)
  expect(stored.actions).toHaveLength(1)
  expect(stored.actions[0].date).toBe('2026-12-21')
  expect(stored.actions[0].isDailyFocus).toBe(true)
  expect(stored.reflections).toHaveLength(1)
  expect(stored.reflections[0].date).toBe('2026-12-21')
})

test('本机存储不可用时不回滚页面状态、不清空旧数据，并提示无法持久化', async ({ page }) => {
  await page.goto('/#/')
  await expect(page.getByRole('heading', { name: '今日关键进展' })).toBeVisible()
  const before = await page.evaluate(() => localStorage.getItem('yicun.app-state.v1'))
  await page.evaluate(() => {
    const original = Storage.prototype.setItem
    Storage.prototype.setItem = function setItem(key: string, value: string) {
      if (key === 'yicun.app-state.v1') throw new DOMException('QuotaExceededError')
      return original.call(this, key, value)
    }
  })
  await page.getByRole('button', { name: '添加行动' }).click()
  await page.getByLabel('行动内容').fill('断电也要记住的一步')
  await page.getByRole('dialog').getByRole('button', { name: '加入今天' }).click()
  await expect(page.getByRole('button', { name: '完成行动：断电也要记住的一步' })).toBeVisible()
  await expect(page.getByText(/本机存储暂时不可用/).first()).toBeVisible()
  const after = await page.evaluate(() => localStorage.getItem('yicun.app-state.v1'))
  expect(after).toBe(before)
})

test('375/768/1024/1440 四个页面无横向溢出，移动端主要新建触控目标不小于 44px', async ({ page }) => {
  const { today, iso } = testDates()
  await seedState(page, baseState({
    goals: [goalFixture(iso), { id: 'g2', title: '保持身体节奏', why: '走得远', progress: 50, createdAt: iso(4900), nextAction: '' }],
    actions: [
      actionFixture('a1', '地址簿联调', today, iso, { goalId: 'g1', isDailyFocus: true, fromGoalNextAction: true }),
      actionFixture('a2', '整理测试用例', today, iso, { goalId: 'g1' }),
      actionFixture('a3', '普通待办', today, iso),
    ],
  }))
  for (const width of [375, 768, 1024, 1440]) {
    await page.setViewportSize({ width, height: width === 375 ? 812 : 1000 })
    for (const route of ['/', '/goals', '/review', '/addresses']) {
      await page.goto(`/#${route}`)
      await page.locator('main').waitFor()
      const dimensions = await page.evaluate(() => ({ page: document.documentElement.scrollWidth, viewport: window.innerWidth }))
      expect(dimensions.page, `${route} at ${width}`).toBeLessThanOrEqual(dimensions.viewport)
    }
  }

  await page.setViewportSize({ width: 375, height: 812 })
  await page.goto('/#/')
  const focusButton = await page.getByRole('button', { name: '更换' }).boundingBox()
  expect(focusButton!.height).toBeGreaterThanOrEqual(44)
  const focusToggle = await page.getByRole('button', { name: '完成行动：地址簿联调' }).boundingBox()
  expect(focusToggle!.height).toBeGreaterThanOrEqual(44)

  await page.getByRole('button', { name: '更换' }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog).toBeVisible()
  // 等打开缩放动画结束，boundingBox 才是实际可点击尺寸（44px）。
  await page.waitForTimeout(350)
  const closeButton = await dialog.getByRole('button', { name: '关闭' }).boundingBox()
  expect(closeButton!.width).toBeGreaterThanOrEqual(44)
  expect(closeButton!.height).toBeGreaterThanOrEqual(44)
  const candidate = await dialog.getByRole('button', { name: /整理测试用例/ }).boundingBox()
  expect(candidate!.height).toBeGreaterThanOrEqual(44)
  await page.keyboard.press('Escape')

  await page.goto('/#/goals')
  const card = page.locator('article', { hasText: '完成 App 第一阶段' })
  for (const name of ['加入今天', '修改']) {
    const box = await card.getByRole('button', { name, exact: true }).boundingBox()
    expect(box!.height, name).toBeGreaterThanOrEqual(44)
  }
  const emptyCard = page.locator('article', { hasText: '保持身体节奏' })
  const setNext = await emptyCard.getByRole('button', { name: '设定下一步' }).boundingBox()
  expect(setNext!.height).toBeGreaterThanOrEqual(44)
})

test('减少动态效果设置下闭环与接续对话框仍可完成', async ({ page }) => {
  const { today, iso } = testDates()
  await page.emulateMedia({ reducedMotion: 'reduce' })
  await seedState(page, baseState({
    goals: [goalFixture(iso)],
    actions: [actionFixture('a1', '完成地址簿联调', today, iso, { goalId: 'g1', isDailyFocus: true, fromGoalNextAction: true })],
  }))
  await page.goto('/#/')
  await page.getByRole('button', { name: '完成行动：完成地址簿联调' }).click()
  const dialog = page.getByRole('dialog')
  await expect(dialog.getByRole('heading', { name: '这一步完成了，接下来呢？' })).toBeVisible()
  await dialog.getByLabel('给这个目标的新下一步').fill('写下联调记录')
  await dialog.getByRole('button', { name: '保存下一步' }).click()
  await expect(dialog).toBeHidden()
  const stored = await storedState(page)
  expect(stored.goals[0].nextAction).toBe('写下联调记录')
  expect(stored.actions[0].completed).toBe(true)
})
