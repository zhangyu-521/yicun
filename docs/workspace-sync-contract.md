# 一寸 v1 闭环：前后端分工与工作区同步契约

> 本文件由 Lead 维护，是两个并行开发 Agent 的接口边界。原需求文件 `一寸-目标行动复盘闭环-v1-需求.md` 描述产品行为；本轮用户追加要求「后端开发（含表设计）」，因此新增下文的云端工作区快照接口。地址簿、登录注册、云端地址同步不改。

## 1. 分工

| 角色 | 写入范围 | 职责 |
| --- | --- | --- |
| 后端 Agent | `backend/` | 表设计、Alembic 迁移、`/api/v1/workspace` 快照 API、校验与测试、`backend/README.md` |
| 前端 Agent | `app/` | 原需求 v1 全部本机闭环（v3 数据、目标下一步、今日关键进展、完成接续、事实复盘、测试）；本阶段仍以本机存储为运行数据源 |
| Lead | `docs/`、最终联调 | 监督、验收、在前端交付后把工作区快照同步接入 `AppContext`，统一回归 |

前端 Agent 不要修改 `backend/`，后端 Agent 不要修改 `app/`。联调由 Lead 在两边交付后完成。

## 2. 设计原则

- 前端仍是 local-first：游客、离线、存储不可用时闭环可完整使用；本机键 `yicun.app-state.v1` 保持为当前设备的活动工作区（兼容既有地址导入测试）。
- 登录用户的闭环数据（目标、行动、复盘）以「整份工作区快照」同步到后端；地址、登录会话、地址缓存、能量不进入本接口。
- 后端负责规范化、权限隔离、原子替换、乐观并发（revision）；不自动创建、不自动补任务、不修改地址与账号。
- 所有接口沿用现有 JWT Bearer、统一错误包 `{ "error": { "code", "message", "fields" } }` 和 `{ "data": ... }` 成功包，JSON 使用 camelCase 与 UTC `Z` 毫秒时间。

## 3. 数据表（MySQL，Alembic 管理；单元测试用 SQLite 内存）

### 3.1 `goals`

| 列 | 类型 | 约束/默认 | 说明 |
| --- | --- | --- | --- |
| id | String(64) | 复合主键之一 | 客户端生成 ID |
| user_id | String(64) | 复合主键之一，FK→users.id ON DELETE CASCADE | 所属用户 |
| title | String(500) | not null | 去除首尾空格后 1～500 字符 |
| why | Text | not null default '' | 动机说明，去除首尾空格 |
| target_date | Date | nullable | 期望完成日期 |
| progress | Integer | not null default 0 | 仅手动进度 0～100 |
| next_action | String(100) | not null default '' | 当前下一步；空白存为 ''；长度 ≤100 |
| created_at | DateTime | not null | 客户端给出的创建时间，UTC naive |
| updated_at | DateTime | not null | 服务端写入时间，UTC naive |

索引：`(user_id)`；主键 `(user_id, id)`（不同用户可使用相同客户端 ID）。

### 3.2 `actions`

| 列 | 类型 | 约束/默认 | 说明 |
| --- | --- | --- | --- |
| id | String(64) | 复合主键之一 | 客户端生成 ID |
| user_id | String(64) | 复合主键之一，FK→users.id ON DELETE CASCADE | 所属用户 |
| title | String(500) | not null | 去除首尾空格后 1～500 字符 |
| date | Date | not null | 行动所属本地日历日 |
| goal_id | String(64) | nullable | 关联目标；无关联为 NULL |
| completed | Boolean | not null default false | 是否完成 |
| completed_at | DateTime | nullable | 完成时间；未完成时应为 NULL |
| is_daily_focus | Boolean | not null default false | 是否为该行动日期当日关键进展 |
| daily_focus_date | Date | nullable | 仅当 `is_daily_focus=true` 时等于 `date`，否则 NULL |
| from_goal_next_action | Boolean | not null default false | 是否来源于目标下一步 |
| created_at | DateTime | not null | 客户端给出的创建时间，UTC naive |
| updated_at | DateTime | not null | 服务端写入时间，UTC naive |

索引与约束：

- 主键 `(user_id, id)`。
- 普通索引 `(user_id, date)`、`(user_id, goal_id)`。
- 唯一约束 `uq_actions_user_daily_focus_date (user_id, daily_focus_date)`：利用 MySQL/SQLite 唯一索引允许多个 NULL 的特性，实现「每个用户每天最多一件关键进展」。`daily_focus_date` 与 `is_daily_focus` 由服务层在同一处同时维护，避免漂移。

### 3.3 `reflections`

| 列 | 类型 | 约束/默认 | 说明 |
| --- | --- | --- | --- |
| user_id | String(64) | 复合主键之一，FK→users.id ON DELETE CASCADE | 所属用户 |
| date | Date | 复合主键之一 | 一天一份 |
| win | Text | not null default '' | 用户保存的肯定内容，可为空 |
| lesson | Text | not null default '' | 新发现 |
| next_step | Text | not null default '' | 明日最小一步 |
| updated_at | DateTime | not null | 保存时间（服务端） |

### 3.4 `app_state_revisions`

| 列 | 类型 | 约束/默认 | 说明 |
| --- | --- | --- | --- |
| user_id | String(64) | 主键，FK→users.id ON DELETE CASCADE | 所属用户 |
| revision | Integer | not null default 0 | 已保存快照版本；没有记录等价于 0 |
| updated_at | DateTime | not null | 最近一次成功写入 UTC naive |

迁移编号：新迁移 `revision = "20261221_0002"`，`down_revision = "20261221_0001"`，`upgrade` 创建以上四表及索引，`downgrade` 逆序删除。`migrations/env.py` 需导入新模型。不得改动基线迁移 `20261221_0001`。

## 4. 接口：`/api/v1/workspace`

两个接口均需 `Authorization: Bearer <JWT>`，用户只来自 Token；请求体不接受 userId。

### 4.1 `GET /api/v1/workspace` → 200

无记录时：

```json
{
  "data": {
    "version": 3,
    "revision": 0,
    "updatedAt": null,
    "goals": [],
    "actions": [],
    "reflections": []
  }
}
```

有记录时返回最新快照。`version` 固定为 `3`。

### 4.2 `PUT /api/v1/workspace` → 200

请求体（`extra="forbid"`）：

```json
{
  "baseRevision": 0,
  "goals": [
    {
      "id": "goal-id",
      "title": "完成 App 第一阶段",
      "why": "让闭环真正可用",
      "targetDate": "2027-01-31",
      "progress": 35,
      "nextAction": "完成地址簿注册联调",
      "createdAt": "2026-12-21T08:00:00.000Z"
    }
  ],
  "actions": [
    {
      "id": "action-id",
      "title": "完成地址簿注册联调",
      "date": "2026-12-21",
      "goalId": "goal-id",
      "completed": false,
      "createdAt": "2026-12-21T08:05:00.000Z",
      "isDailyFocus": true,
      "fromGoalNextAction": true
    }
  ],
  "reflections": [
    {
      "date": "2026-12-20",
      "win": "把注册流程走通了。",
      "lesson": "小步验证更可靠。",
      "nextStep": "明天补充错误提示。"
    }
  ]
}
```

字段细节：

- `goals[]`：`id` 去空格非空 ≤64，同一请求内不可重复；`title` 去空格 1～500；`why` 可省略默认 `""`，去空格，≤5000；`targetDate` 可省略/null/`""`，否则 `YYYY-MM-DD`；`progress` 整数 0～100，默认 0（拒绝布尔值）；`nextAction` 可省略默认 `""`，去空格后 ≤100（纯空白保存为 `""`，不报错）；`createdAt` 必填、ISO 8601 带 Z/偏移或本地时间，统一转 UTC naive 存储。
- `actions[]`：`id` 规则同上且同一请求内不可重复（与 goals 的 ID 空间互不影响）；`title` 去空格 1～500；`date` 必填 `YYYY-MM-DD`；`goalId` 可省略/null/`""`；`completed` 布尔默认 false；`completedAt` 可省略/null，未完成时规范化为 NULL；`createdAt` 必填；`isDailyFocus` 布尔默认 false；`fromGoalNextAction` 布尔默认 false。
- `reflections[]`：`date` 必填 `YYYY-MM-DD`，同一请求内日期不可重复；`win`/`lesson`/`nextStep` 可省略默认 `""`，字符串（保留用户原文，不强制非空，≤5000）；`updatedAt` 由服务端写为本次成功保存时间，忽略客户端同名字段（`extra="forbid"`，所以客户端不应发送）。
- 规范化：`goalId` 指向本次 goals 中不存在的目标时，视为关联目标已删除：`goalId` 置空，`isDailyFocus` 强制 false（行动保留）。`fromGoalNextAction` 原样保留。
- 关键进展约束：请求中 `isDailyFocus=true` 必须关联本次 goals 中存在的目标；同一 `date` 最多一条 `isDailyFocus=true`，违反返回 400 `VALIDATION_ERROR`，`fields` 如 `{"actions": "同一天最多只能有一件今日关键进展"}`。完成的关键进展可保持 `isDailyFocus=true`。不同日期各自最多一条。
- 响应中的 Goal：`id,title,why,targetDate?,progress,createdAt,nextAction`；Action：`id,title,date,goalId?,completed,createdAt,completedAt?,isDailyFocus,fromGoalNextAction`；Reflection：`date,win,lesson,nextStep,updatedAt`。可选字段无值时不输出该键（`response_model_exclude_none=True`）；`updatedAt` 均为 UTC `Z` 毫秒字符串，如 `2026-12-21T08:00:00.000Z`。日期输出 `YYYY-MM-DD`。

### 4.3 并发与保存语义

- 当前 revision 取 `app_state_revisions` 中该用户记录；无记录为 0。
- `baseRevision != 当前 revision` → 409，错误码 `SYNC_CONFLICT`，消息 `云端数据已有更新，请先重新加载。`，不产生任何变更。
- `baseRevision` 必须为 ≥0 整数，否则 400 `VALIDATION_ERROR`。
- 成功时在**同一数据库事务**内：更新/创建 revision 记录为 `当前+1`、`updated_at=now`，删除该用户旧的 goals/actions/reflections，写入本次快照，返回新 revision、`updatedAt` 和规范化后的完整快照。任何校验或写入失败整体回滚。
- 允许全空快照（清空用户闭环数据），成功后 revision 仍递增且 GET 返回空数组。
- 首次 PUT（当前无记录）并发竞争由主键/唯一约束兜底，失败方回滚后返回 409 或可重试错误，不得产生半份数据。
- 读取使用行锁（`with_for_update()`，SQLite 忽略即可）保护「比较 revision → 写入」。
- 不修改 users、addresses、任何认证/地址缓存数据；不提供自动创建行动、自动推进 progress、自动生成复盘的服务端副作用。

## 5. 最终交付边界（已更新：前端已对接，2026-12-22）

并行开发首先交付了后端契约与前端本机闭环；随后用户明确要求「让前端对接」，已由 `frontend-dev` 在 `task-3` 完成对接，Lead 用真实 Chrome + 真实本机后端验收。

最终交付：

- **前端**：local-first 不变，但登录用户现在真实调用 `/api/v1/workspace`：
  - 本机先保存，工作区业务改动（目标/行动/复盘）标 dirty，在线时约 600ms debounce 后 PUT；能量与地址仅本机，不触发同步。
  - 云端 revision 0 时把本机工作区作为该账号首份快照上传（老本机数据/游客内容不丢）。
  - 新设备登录已有账号，本机是干净初始状态时自动载入云端快照，不弹无意义冲突。
  - 首次关联时本机有改动且云端非空 → 自动打开「这台设备与云端都有内容」冲突对话框；直接关闭不改任一边，可从同步状态再次打开。
  - 已同步浏览器本机有 dirty 改动且云端已被其他设备更新 → 进入「云端有比这台设备更新的内容」stale 冲突，不静默覆盖。
  - 冲突可选「使用云端内容」（本机未同步工作区先备份到 `yicun.workspace-conflict-backup.v1`，保留本机旧地址与能量）或「用本机内容更新云端」（用户明确授权后以最新云端 revision 为 base PUT 本机快照，替换云端旧闭环记录）。
  - 离线继续读写本机账号缓存，联网自动续传；网络失败保留本机与 dirty，不清数据；401 交回 AuthContext 登出并保留账号缓存。
  - 登录/退出按账号隔离活动工作区/缓存/游客工作区，不把一个账号的闭环泄露给另一个账号或游客。
- **后端**：按本契约 §3/§4 交付四表、迁移、`GET/PUT /api/v1/workspace`、校验/并发/权限与 205 项模块测试；真实 MySQL 已迁移到 `20261221_0002 (head)`，服务健康。本轮后端无需改动。
- **验收结果**：后端 pytest 223 passed；前端真实 Chrome Playwright 共 23 passed（原有地址/PWA/本机闭环回归 18 项 + 新增同步/离线/冲突 5 项）；原 PRD 的 v1 闭环、PWA 离线打开、旧地址导入、账号隔离均通过。
- **新增本机键**（不进入 `AppState`/导出 JSON）：`yicun.app-state-owner.v1`、`yicun.app-state-guest.v1`、`yicun.app-state-guest-modified.v1`、`yicun.app-state-modified.v1`、`yicun.app-state-cache.v1.<userId>`、`yicun.workspace-sync.v1.<userId>`、`yicun.workspace-conflict-backup.v1`。活动工作区仍为 `yicun.app-state.v1`。
- **说明**：这扩展了原 PRD「本轮不新增后端接口/云端同步暂不交付」的边界，是用户后续明确追加的要求；本地离线能力与既有地址/认证行为保留。
