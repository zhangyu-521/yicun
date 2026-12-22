# 前端对接后端 workspace：Lead 实施规格（task-3）

用户已明确要求「让前端对接」。后端 `/api/v1/workspace` 已交付并测试通过，本任务只改 `app/`。前端仍是 local-first：先写本机、离线可用；登录用户在线时与云端同步。

## 1. 不可破坏

- 不改 `AddressContext.tsx`、`AuthContext.tsx`、地址业务、登录注册 UI、`lib/api.ts` 中地址/认证请求、AppShell 导出文件逻辑、vite/playwright 配置、`backend/`。
- 保留 `yicun.app-state.v1` 为当前活动工作区键（既有测试/地址导入/导出依赖它）；`AppState` 仍为 v3，不把同步元数据塞进 AppState 或导出 JSON。
- 保留 AppContext 全部现有公开操作、返回值与本地行为；现有 18 项 Playwright 必须继续通过（测试由 Lead 更新 backend workspace 清理和新增 sync 用例）。
- 本机存储失败提示继续有效；同步是增量的 best-effort，不得让网络失败/401/校验失败清空本机数据或阻塞 UI 操作。

## 2. API 客户端（app/src/lib/api.ts）

在现有 `request<T>` 增加/复用 workspace 类型与函数：

```ts
export interface WorkspaceSnapshotResponse {
  data: {
    version: 3
    revision: number
    updatedAt: string | null
    goals: Array<{ id; title; why; targetDate?; progress; createdAt; nextAction }>
    actions: Array<{ id; title; date; goalId?; completed; createdAt; completedAt?; isDailyFocus; fromGoalNextAction }>
    reflections: Array<{ date; win; lesson; nextStep; updatedAt }>
  }
}
export async function getWorkspaceRequest(token: string) { GET '/api/v1/workspace' -> response.data }
export async function putWorkspaceRequest(token: string, payload: {
  baseRevision: number
  goals: Goal-payload[]      // 只包含 id,title,why,targetDate?,progress,nextAction,createdAt
  actions: Action-payload[]  // 只包含 id,title,date,goalId?,completed,createdAt,completedAt?,isDailyFocus,fromGoalNextAction
  reflections: Array<{ date, win, lesson, nextStep }> // 绝不发 updatedAt
}) -> response.data
```

- 请求体严格 camelCase，后端 `extra="forbid"`：不要发送本地对象的额外字段；`undefined` 字段用 JSON.stringify 自动省略或按后端允许的 null/省略；布尔必须为 JSON 布尔。
- `createdAt`、`completedAt` 发本地 ISO 字符串；未完成时省略/不传 `completedAt`；目标 `why` 字符串；reflection 不发 `updatedAt`。
- 可把同步逻辑独立为 `app/src/lib/workspaceSync.ts`（纯函数：payload 构造、server→local workspace 合并、meta/cache 读写 helper），便于单测/审阅。

## 3. 本机存储键与状态

保留：

- `yicun.app-state.v1`：当前活动工作区（完整 AppState，addresses/energy 仍在本机）。
- `yicun.auth-session.v1`：AuthContext，绝对不动。

新增：

- `yicun.app-state-owner.v1`：当前活动 `.v1` 归属的 userId；不存在/空 = 本机游客。
- `yicun.app-state-guest.v1`：进入账号前保存的本机游客工作区（完整 AppState）。
- `yicun.app-state-guest-modified.v1`：游客工作区是否有用户改动（`'1'`/`'0'`）。
- `yicun.app-state-modified.v1`：当前活动工作区自本机初始状态后是否有用户改动（`'1'`/`'0'`）。
- `yicun.app-state-cache.v1.<userId>`：该账号在本机的上次可见/待同步工作区（完整 AppState，含本机旧地址/能量，按账号隔离）。
- `yicun.workspace-sync.v1.<userId>`：`{ revision: number, dirty: boolean }`，此浏览器与云端最后一次成功同步后的 revision 与本机是否有未推送的工作区改动。没有记录 = 此浏览器从未与该账号同步过。
- `yicun.workspace-conflict-backup.v1`：选择「使用云端内容」覆盖本机前，保存 `{ savedAt, workspace: {goals,actions,reflections} }` 本机备份（可选但推荐，避免静默丢失本机改动）。

所有 localStorage 新读写均 try/catch；失败不能崩溃或打断本地操作。新键不进入导出 JSON，不触碰地址缓存/账号会话键。

## 4. AppContext 集成（唯一业务修改点）

AppProvider 已在 AuthProvider 内，可 `useAuth()` 取 `session`、`logout`。

### 4.1 本地初始化与改动标记

- `loadState()` 返回/记录 raw 是否存在：无 raw → `createInitialState()`，`localModified=false`；有 raw（v1/v2/v3）→ normalize 为 v3 并写回，`localModified=true`（保守：旧本机数据都算需保护的本机内容）。
- `localModifiedRef` 在初始化时取：优先 `yicun.app-state-modified.v1` 的值；没有该键时用「raw 是否存在」。首次无条件写 `'0'` 到 modified 键？可写；关键是首次新访客为 false，已有本机数据为 true。
- 所有现有业务 `commit`（目标、行动、复盘、关键进展、完成/撤销、手动进度、删除目标等）默认标记工作区改动：`localModifiedRef.current=true`，best-effort 写 `yicun.app-state-modified.v1='1'`。`setEnergy`、`saveAddress`、`deleteAddress` 只改本机非同步字段：不标记 dirty、不触发推送。`localStorage` 持久化 effect 保持先写本机并处理失败 toast。
- 增加远程应用函数 `applyRemoteState(next)`：同步更新 `stateRef.current` 和 React `state`（用 normalize 保证 v3），**不标记 dirty**，也不改变 addresses/energy（服务端不存这两项，合并时保留本机当前值）。任何 commit/应用都递增 `localVersionRef`，以便判断请求期间本机是否又改了。

### 4.2 会话/账号切换（在同步请求之前）

用 `ownerRef` 表示 `.v1` 当前归属（userId 或 null=游客）。处理 session 用户变化（含首次挂载）：

- 用户 U 登录/已登录，而当前 owner 不是 U：
  1. 若 owner 是另一个 userId V：把当前活动 `.v1` 保存到 cache[V]（完整 state），避免 V 的数据泄露/丢失。
  2. 若 owner 为 null（游客/本机旧数据）：把当前 `.v1` 保存到 guest 键，游客 modified 标志保存。**保留当前 state 作为候选**，不要立即丢弃。
  3. 若 cache[U] 已存在：载入 cache[U] 为活动 state（并设 owner=U；这是该账号上次在本机的缓存/离线改动）。若 cache[U] 不存在：
     - 刚从另一个账号 V 切来：活动 state 设为干净的 `createInitialState()`，localModified=false。
     - 刚才是游客：活动 state 继续保持当前游客/新客初始 state（localModified 仍表示它是否有改动）。
  4. 写 owner=`U`。若是同一 U 只是 token 刷新，不切状态。
- 用户登出（session 为 null）：
  - 若 owner 是 userId U：保存当前 state 到 cache[U]；从 guest 键恢复游客 state（无则 `createInitialState()`），从 guest-modified 恢复 `localModifiedRef`；owner 键删除（null=游客）；应用 state；清 debounce timer/冲突状态；sync status='guest'。
  - 若 owner 已是 null：保持游客 `.v1`，status='guest'。
- 不同账号不得看到彼此的 goals/actions/reflections；退出登录后游客也不显示账号工作区。地址/能量保留在各自本地状态，不受同步覆盖。

### 4.3 同步状态机（登录用户）

公开给 UI 的类型（放 types 或 workspaceSync 导出）：

```ts
type WorkspaceSyncStatus = 'guest' | 'syncing' | 'synced' | 'local-only' | 'conflict' | 'error'
interface SyncConflict {
  kind: 'first-link' | 'stale-revision'
  remoteRevision: number
  remote: { goals: Goal[]; actions: ActionItem[]; reflections: Reflection[] } // 已转本地形状；仅用于计数/解决
}
```

AppContext 增加：`syncStatus`、`syncConflict`、`resolveSyncConflict(choice: 'use-cloud' | 'use-local') => Promise<void>`。可选 `syncNow()`/重试。请求串行化（同步锁/队列），所有 await 后写状态前校验当前 session user/token/owner 仍一致，避免退出/切换账号后旧响应污染新账号。

**触发**：登录/session token 出现、浏览器 `online`、成功本地工作区改动后 debounce（约 500–700ms）、冲突解决。离线时不要把未同步状态误标 synced。监听 `online` 自动重试；`offline` 时若登录用户有脏改动显示 local-only。组件卸载清 timer/listener。

**一次同步（有 token/user U 且 online）**：

1. 取 meta = readMeta(U)（可能不存在）；设 status='syncing'。
2. `GET /api/v1/workspace` → `remote`。失败：
   - `ApiError.status===401` → `logout()`（AuthContext 会切游客；该账号 cache/meta 已保留待再登录）。
   - 网络/其他错误 → 保留本机与 meta，status='local-only'（若有 dirty）或 'error'；不弹强阻断、不清数据。可 console.warn 一次。
3. **remote.revision === 0（云端没有快照）**：
   - 用当前本机工作区 `putWorkspaceRequest(token, {baseRevision:0, ...本机payload})` 上传。成功 → meta `{revision: res.revision, dirty:false}`；若请求期间 localVersion 又变则 dirty=true 并再 schedule；status synced/local-only。此路径是新建账号/空账号首次备份本机工作区，不需要冲突确认。
4. **remote.revision > 0**：
   - meta 不存在（此浏览器从未同步过该账号）：
     - `localModifiedRef.current === false`（全新干净初始状态，新设备登录已有账号）→ 载入云端：`applyRemoteState(remote)`，meta `{revision: remote.revision, dirty:false}`，status='synced'。无需弹窗。
     - 否则（本机有用户改动/旧本机数据，或游客有内容）→ **冲突 `first-link`**：`syncConflict={kind:'first-link', remoteRevision, remote转换}`，status='conflict'，不改本机、不改云端、不写 meta（刷新后仍会重新判定冲突）。
   - meta 存在且 `dirty === true`（本机有未推送改动）：
     - `PUT` 本机 payload，`baseRevision: meta.revision`。
     - 成功：meta `{revision: res.revision, dirty: false}`（请求期间本机又变则保持 dirty=true 并再 schedule）；**不强制用响应覆盖本机排序**，本机已先保存；status synced。
     - `409 SYNC_CONFLICT`：重新 GET 最新 remote；设 `syncConflict={kind:'stale-revision', remoteRevision:最新的revision, remote:...}`，status='conflict'；保持本机、meta（dirty true）不变，等待用户选择。
     - 其他失败：保持 meta dirty=true、本机不变，status='local-only'（或 error）；联网/下次改动再试。
   - meta 存在且 `dirty === false`：`GET` 已拿到最新 remote → 载入云端 `applyRemoteState(remote)`，保留本机 addresses/energy，meta `{revision: remote.revision, dirty:false}`，status='synced'。若 remote 与上次 revision 相同也应用无妨（同一快照）。

**本地改动时**：如果当前活动 owner===session.user.id，写 meta(U).dirty=true（保留 revision；如果 meta 暂不存在可待首次 sync 判定；不要因此创建假 revision），schedule push。若游客/无 session 只写本机不建 meta。energy/address 改动不触发 dirty。

**冲突解决 `resolveSyncConflict(choice)`**：

- 需拿当前 token 并在线；GET 最新 remote（保证基于最新 revision）。
- `'use-cloud'`：先备份本机工作区到 conflict-backup 键（best-effort）；`applyRemoteState(latestRemote)`（保留本机当前 addresses/energy）；写 meta `{revision: latestRemote.revision, dirty:false}`；清 syncConflict；status synced；取消待推送。
- `'use-local'`：写 meta `{revision: latestRemote.revision, dirty:true}`（用户已明确选择用本机覆盖云端，授权后续重试）；清 syncConflict；PUT 本机 payload，baseRevision=latestRemote.revision。成功 → meta `{revision: res.revision, dirty:false}`（若期间又改则 dirty true 再 schedule），status synced。网络失败 → status='local-only'，保留 meta dirty=true 自动重试；409（极少，期间云端又变）→ 再取最新 remote，重新设 stale 冲突。不要新建行动、不要改 progress 或复盘内容——只传本机现有快照。
- 关闭冲突对话框不选择：不改任何本机/云端/meta；保留 status='conflict'，可再次从状态栏打开。`resolveSyncConflict` 进行中防重复点击/显示 busy。失败在对话框内显示非责备错误文本，不丢本机。

### 4.4 AppShell UI

- AppContext 暴露的 `syncStatus`、`syncConflict`、`resolveSyncConflict`。AppShell 用 `useApp()` 在侧边栏底部现有「已在此设备本地保存」位置动态显示（保留绿色小圆点/同等低调风格，`role="status"`）：
  - guest/无 session：「已在此设备本地保存」
  - syncing：「正在同步到云端…」
  - synced：「本机与云端已同步」
  - local-only：「已保存在本机，联网后自动同步」
  - error：「本机已保存，云端同步暂不可用」
  - conflict：「本机与云端都有内容，等待你选择」+ 小按钮「处理同步冲突」（min-h-11，可打开对话框；若 dialog 被关闭后 reopen）。
- 移动端至少在可见处有同步反馈（可在移动 header 放小型 status 图标/圆点 + sr-only 文本，或底部导航上方细条；不要挤出/横向溢出；不改导出按钮 aria-label）。
- 新增 `SyncConflictDialog`（Radix Dialog，沿用现有圆角/纸墨/森林风格，`max-h` 可滚动，有 DialogTitle/DialogDescription/关闭 X，Esc/遮罩可关）：
  - `first-link` 标题「这台设备与云端都有内容」；`stale-revision` 标题「云端有比这台设备更新的内容」。
  - 说明关闭不会修改任何一边；显示两边计数（例如本机目标/行动/复盘条数 vs 云端条数）。
  - 两个明确按钮：「使用云端内容」（说明会先备份本机未同步的工作区，本机旧地址和能量不变）与「用本机内容更新云端」（说明会替换云端该账号的旧闭环记录，需谨慎）。触控 ≥44px；解决中 busy/禁用；失败 role=alert 显示具体错误。可选「取消」/X/Esc 关闭不修改。
  - 所有按钮真实行为；不得占位。

## 5. 交付与验证

- 允许修改：`app/src/lib/api.ts`（仅追加 workspace 请求）、`app/src/types/index.ts`、`app/src/store/AppContext.tsx`、`app/src/components/AppShell.tsx`、新增 `app/src/lib/workspaceSync.ts`、新增 `app/src/components/SyncConflictDialog.tsx`、必要时 `app/src/index.css` 仅追加同步样式。
- 测试文件（`app/tests/*`）由 Lead 接手编写与真实 Chrome 验证；子 Agent 不要长时间生成测试，优先完成源码；可自行 `npx tsc -b` / `npm run lint`，build/e2e 由 Lead 执行。
- 完成后向 Lead 汇报：新增键/公开 AppContext 字段方法、状态机关键分支、源码改动文件、tsc/lint 结果、已知风险。
