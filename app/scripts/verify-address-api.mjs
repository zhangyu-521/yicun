const baseUrl = (process.env.API_BASE_URL || 'http://127.0.0.1:8001').replace(/\/$/, '')
const tokenOne = process.env.API_TOKEN_USER_1
const tokenTwo = process.env.API_TOKEN_USER_2
const frontendOrigin = process.env.FRONTEND_ORIGIN || 'http://127.0.0.1:8000'

if (!tokenOne || !tokenTwo) {
  throw new Error('API_TOKEN_USER_1 and API_TOKEN_USER_2 are required')
}

const results = []
let createdId
let deleted = false

function record(name, passed, actual) {
  results.push({ name, passed: Boolean(passed), actual })
}

async function request({ method = 'GET', path, token, body, headers = {} }) {
  const response = await fetch(`${baseUrl}${path}`, {
    method,
    headers: {
      Accept: 'application/json',
      ...(body ? { 'Content-Type': 'application/json; charset=utf-8' } : {}),
      ...(token ? { Authorization: `Bearer ${token}` } : {}),
      ...headers,
    },
    body: body ? JSON.stringify(body) : undefined,
  })
  const text = await response.text()
  let data = null
  if (text) {
    try { data = JSON.parse(text) } catch { data = text }
  }
  return { status: response.status, headers: response.headers, data }
}

const marker = `联调测试-${Date.now()}`
const original = {
  kind: 'hotel',
  name: marker,
  phone: '138 0013 8000',
  address: '上海市测试路 100 号（仅联调）',
  note: '本记录将在验证结束后删除',
}
const updated = {
  kind: 'company',
  name: marker,
  phone: '138 0013 8000',
  address: '上海市测试路 200 号（已修改）',
  note: '更新接口验证',
}

try {
  const database = await request({ path: '/api/v1/database/health' })
  record('数据库健康检查', database.status === 200, { status: database.status, body: database.data })

  const created = await request({ method: 'POST', path: '/api/v1/addresses', token: tokenOne, body: original })
  createdId = created.data?.data?.id
  record('user-001 新增地址', created.status === 201 && createdId, {
    status: created.status,
    id: createdId,
    fields: created.data?.data ? Object.keys(created.data.data) : [],
    body: createdId ? undefined : created.data,
  })

  if (!createdId) throw new Error('创建失败，停止依赖测试记录的后续步骤')

  const listedOne = await request({ path: '/api/v1/addresses', token: tokenOne })
  record('user-001 列表可读回新地址', listedOne.status === 200 && listedOne.data?.data?.some((item) => item.id === createdId), {
    status: listedOne.status,
    count: listedOne.data?.data?.length,
  })

  const filteredHotel = await request({ path: '/api/v1/addresses?kind=hotel', token: tokenOne })
  record('住宿分类筛选', filteredHotel.status === 200 && filteredHotel.data?.data?.some((item) => item.id === createdId), {
    status: filteredHotel.status,
  })

  const changed = await request({ method: 'PUT', path: `/api/v1/addresses/${createdId}`, token: tokenOne, body: updated })
  record('user-001 修改地址', changed.status === 200 && changed.data?.data?.address === updated.address && changed.data?.data?.kind === 'company' && changed.data?.data?.createdAt === created.data.data.createdAt, {
    status: changed.status,
    body: changed.status === 200 ? {
      kind: changed.data?.data?.kind,
      address: changed.data?.data?.address,
      createdAtPreserved: changed.data?.data?.createdAt === created.data.data.createdAt,
      updatedAt: changed.data?.data?.updatedAt,
    } : changed.data,
  })

  const filteredCompany = await request({ path: '/api/v1/addresses?kind=company', token: tokenOne })
  record('修改后公司分类筛选', filteredCompany.status === 200 && filteredCompany.data?.data?.some((item) => item.id === createdId), {
    status: filteredCompany.status,
  })

  const listedTwo = await request({ path: '/api/v1/addresses', token: tokenTwo })
  record('user-002 列表隔离', listedTwo.status === 200 && !listedTwo.data?.data?.some((item) => item.id === createdId), {
    status: listedTwo.status,
    count: listedTwo.data?.data?.length,
  })

  const crossUpdate = await request({ method: 'PUT', path: `/api/v1/addresses/${createdId}`, token: tokenTwo, body: updated })
  record('user-002 不能修改 user-001 地址（约定 404）', crossUpdate.status === 404, {
    status: crossUpdate.status,
    body: crossUpdate.data,
  })

  const crossDelete = await request({ method: 'DELETE', path: `/api/v1/addresses/${createdId}`, token: tokenTwo })
  record('user-002 不能删除 user-001 地址（约定 404）', crossDelete.status === 404, {
    status: crossDelete.status,
    body: crossDelete.data,
  })

  const stillPresent = await request({ path: '/api/v1/addresses', token: tokenOne })
  record('跨用户操作后原地址仍存在', stillPresent.status === 200 && stillPresent.data?.data?.some((item) => item.id === createdId), {
    status: stillPresent.status,
  })

  const anonymous = await request({ path: '/api/v1/addresses' })
  record('未登录访问被拒绝（约定 401）', anonymous.status === 401, {
    status: anonymous.status,
    body: anonymous.data,
  })

  const invalid = await request({
    method: 'POST', path: '/api/v1/addresses', token: tokenOne,
    body: { kind: 'hotel', name: '', phone: '12', address: '' },
  })
  record('无效参数被拒绝（约定 400）', invalid.status === 400, {
    status: invalid.status,
    body: invalid.data,
  })
  record('无效参数错误结构符合约定 error 对象', Boolean(invalid.data?.error?.code && invalid.data?.error?.message), {
    body: invalid.data,
  })

  for (const method of ['GET', 'POST', 'PUT', 'DELETE']) {
    const path = method === 'GET' || method === 'POST' ? '/api/v1/addresses' : `/api/v1/addresses/${createdId}`
    const preflight = await request({
      method: 'OPTIONS', path,
      headers: {
        Origin: frontendOrigin,
        'Access-Control-Request-Method': method,
        'Access-Control-Request-Headers': 'content-type,authorization',
      },
    })
    const allowOrigin = preflight.headers.get('access-control-allow-origin')
    const allowMethods = preflight.headers.get('access-control-allow-methods') || ''
    const allowHeaders = (preflight.headers.get('access-control-allow-headers') || '').toLowerCase()
    record(`${method} 浏览器跨域预检`, [200, 204].includes(preflight.status) && (allowOrigin === frontendOrigin || allowOrigin === '*') && (allowMethods.includes(method) || allowMethods.includes('*')) && allowHeaders.includes('content-type') && allowHeaders.includes('authorization'), {
      status: preflight.status,
      allowOrigin,
      allowMethods,
      allowHeaders,
      body: preflight.data,
    })
  }

  const corsBusiness = await request({ path: '/api/v1/addresses', token: tokenOne, headers: { Origin: frontendOrigin } })
  const businessOrigin = corsBusiness.headers.get('access-control-allow-origin')
  record('业务响应包含跨域允许头', corsBusiness.status === 200 && (businessOrigin === frontendOrigin || businessOrigin === '*'), {
    status: corsBusiness.status,
    allowOrigin: businessOrigin,
  })

  const removed = await request({ method: 'DELETE', path: `/api/v1/addresses/${createdId}`, token: tokenOne })
  deleted = removed.status === 204
  record('user-001 删除测试地址', deleted, { status: removed.status, body: removed.data })

  const afterDelete = await request({ path: '/api/v1/addresses', token: tokenOne })
  record('列表确认测试地址已删除', afterDelete.status === 200 && !afterDelete.data?.data?.some((item) => item.id === createdId), {
    status: afterDelete.status,
  })
} finally {
  if (createdId && !deleted) {
    try {
      const cleanup = await request({ method: 'DELETE', path: `/api/v1/addresses/${createdId}`, token: tokenOne })
      record('异常路径清理测试地址', cleanup.status === 204, { status: cleanup.status })
    } catch (error) {
      record('异常路径清理测试地址', false, { error: String(error), createdId })
    }
  }
}

const passed = results.filter((item) => item.passed).length
console.log(JSON.stringify({
  baseUrl,
  frontendOrigin,
  testMarker: marker,
  createdId,
  passed,
  failed: results.length - passed,
  results,
}, null, 2))

if (passed !== results.length) process.exitCode = 1
