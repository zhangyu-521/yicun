# FastAPI Backend

基于 FastAPI、SQLAlchemy 和 MySQL 的后端服务，提供地址簿 CRUD、目标—行动—复盘闭环工作区快照同步、JWT Bearer 鉴权、用户数据隔离、统一错误格式和接口文档。

## 环境要求

- Python 3.11 或更高版本
- MySQL 8.0 或兼容版本

## 安装与配置

在本目录执行：

```bash
python -m venv .venv
python -m pip install -e ".[dev]"
```

Windows PowerShell 激活虚拟环境：

```powershell
.venv\Scripts\Activate.ps1
```

复制本地配置模板：

```powershell
Copy-Item .env.example .env
```

根据本机 MySQL 修改 `.env`：

```dotenv
MYSQL_HOST=localhost
MYSQL_PORT=3306
MYSQL_USER=root
MYSQL_PASSWORD=你的当前密码
MYSQL_DATABASE=fastapi_db
JWT_SECRET=dev-only-change-me-1234567890abcd
SEED_DEMO_DATA=true
```

`.env` 已被 Git 忽略，不要提交真实密码或正式环境密钥。正式环境必须更换 `JWT_SECRET`。

服务会确保 `fastapi_db` 数据库存在，使用 `utf8mb4` 编码；表结构统一由 Alembic 迁移管理，不再通过应用启动自动建表或改表。`SEED_DEMO_DATA=true` 时会在迁移完成后幂等写入演示用户和地址，重复启动不会产生重复数据。数据库账号需要具备建库、建表、修改表结构和数据读写权限。

## 数据库迁移与启动

首次启动或更新代码后，先执行迁移：

```bash
alembic upgrade head
uvicorn app.main:app --reload --port 8001
```

新增或修改模型后，在开发数据库上生成并检查迁移：

```bash
alembic revision --autogenerate -m "描述本次结构变更"
alembic upgrade head
alembic check
```

迁移文件位于 `migrations/versions/`，必须与对应代码一起提交和部署。生产环境更新前必须先备份数据库。

- 基础 URL：`http://127.0.0.1:8001`
- Swagger 文档：http://127.0.0.1:8001/docs
- ReDoc 文档：http://127.0.0.1:8001/redoc
- 服务健康检查：http://127.0.0.1:8001/api/v1/health
- 数据库健康检查：http://127.0.0.1:8001/api/v1/database/health

## 用户注册与登录

| 功能 | 方法与路径 | 成功响应 |
| --- | --- | --- |
| 注册 | `POST /api/v1/auth/register` | 201 |
| 登录 | `POST /api/v1/auth/login` | 200 |

注册请求：

```json
{
  "username": "new_user",
  "password": "Pass123456",
  "displayName": "新用户"
}
```

`username` 为 3～32 位字母、数字或下划线，不区分大小写并统一小写存储；密码长度 8～128，使用 PBKDF2-SHA256 哈希保存。`displayName` 可选，未填写时使用用户名。用户名重复返回 409。

登录请求：

```json
{
  "username": "user001",
  "password": "Test123456"
}
```

注册和登录均返回 `data.token`、`data.tokenType`、`data.expiresAt` 和 `data.user`。用户名或密码错误返回 401，禁用账号返回 403。

内置演示账号：

| 用户 ID | 用户名 | 密码 | 预置地址 |
| --- | --- | --- | --- |
| `user-001` | `user001` | `Test123456` | 3 条 |
| `user-002` | `user002` | `Test123456` | 2 条 |

## 鉴权方式

四个地址接口均要求请求头：

```http
Authorization: Bearer <JWT>
```

采用 HS256 JWT，后端从 Token 的 `sub` 字段获取用户 ID，并查询 `users` 表确认用户存在且已启用；请求体不传 `userId`。Token 必须包含有效的 `sub` 和 `exp` 字段。

本地开发也可直接为已有用户生成 Token：

```bash
python -m app.core.token --user-id user-001 --expires-in 86400
```

生成和验证 Token 使用同一个 `JWT_SECRET`。

## 地址簿接口

| 功能 | 方法与路径 | 成功响应 |
| --- | --- | --- |
| 地址列表 | `GET /api/v1/addresses` | 200 |
| 新增地址 | `POST /api/v1/addresses` | 201 |
| 修改地址 | `PUT /api/v1/addresses/{id}` | 200 |
| 删除地址 | `DELETE /api/v1/addresses/{id}` | 204，无响应体 |

列表支持可选查询参数 `?kind=hotel|company|other`，按 `createdAt` 倒序排列。所有写操作均限定当前 Token 用户，其他用户的地址统一返回 404。

### 数据结构

```ts
type AddressKind = 'hotel' | 'company' | 'other'

interface Address {
  id: string
  kind: AddressKind
  name: string
  phone: string
  address: string
  note: string
  createdAt: string
  updatedAt: string
}

interface AddressInput {
  kind: AddressKind
  name: string
  phone: string
  address: string
  note?: string
}
```

- `name` 自动去除首尾空格，长度 1～50。
- `phone` 长度 5～24，只允许数字、空格、`+`、`-`、`()`。
- `address` 自动去除首尾空格，长度 1～500。
- `note` 可选，最长 200；未填写时保存为空字符串。
- `id` 使用后端生成的 UUID。
- `createdAt`、`updatedAt` 为 UTC ISO 8601 字符串，格式如 `2026-12-19T08:00:00.000Z`。

### 新增地址

```http
POST /api/v1/addresses
Authorization: Bearer <token>
Content-Type: application/json
```

```json
{
  "kind": "hotel",
  "name": "陈晨",
  "phone": "138 0013 8001",
  "address": "上海市黄浦区南京东路 100 号 8 楼 806 室",
  "note": "前台代收，从东门进入"
}
```

返回 201：

```json
{
  "data": {
    "id": "uuid",
    "kind": "hotel",
    "name": "陈晨",
    "phone": "138 0013 8001",
    "address": "上海市黄浦区南京东路 100 号 8 楼 806 室",
    "note": "前台代收，从东门进入",
    "createdAt": "2026-12-19T08:00:00.000Z",
    "updatedAt": "2026-12-19T08:00:00.000Z"
  }
}
```

### 地址列表

```http
GET /api/v1/addresses?kind=hotel
Authorization: Bearer <token>
```

返回 200，`data` 为当前用户的地址数组；不传 `kind` 时返回全部类型。

### 修改地址

```http
PUT /api/v1/addresses/{id}
Authorization: Bearer <token>
Content-Type: application/json
```

请求体使用完整 `AddressInput`。返回 200 和修改后的完整地址，`createdAt` 保持不变，仅更新 `updatedAt`。

### 删除地址

```http
DELETE /api/v1/addresses/{id}
Authorization: Bearer <token>
```

成功返回 204 且无响应体；记录不存在或不属于当前用户时返回 404。

## 统一错误格式

```json
{
  "error": {
    "code": "VALIDATION_ERROR",
    "message": "姓名、电话和详细地址不能为空",
    "fields": {
      "phone": "电话号码格式不正确"
    }
  }
}
```

| 状态码 | 场景 |
| --- | --- |
| 400 | 缺少必填字段、字段格式错误、无效 JSON 或查询参数错误 |
| 401 | 缺少 Token、Token 无效或过期 |
| 404 | 地址不存在，或地址不属于当前用户 |
| 500 | 服务器内部错误 |

JSON 请求和响应使用 `application/json; charset=utf-8`。CORS 当前允许 `http://127.0.0.1:8000`、`http://localhost:5173` 和 `http://127.0.0.1:5173`，支持 `GET`、`POST`、`PUT`、`DELETE`、`OPTIONS`，以及 `Content-Type`、`Authorization` 请求头；使用 Bearer Token，不开放 Cookie 跨域凭据。OpenAPI 已声明 400、401、404 错误响应，不再显示实际不会返回的 422。

## 闭环工作区同步接口（v3 快照）

登录用户的目标（goals）、行动（actions）、复盘（reflections）以**整份工作区快照**同步到云端，接口为 `/api/v1/workspace`。地址、登录会话、地址缓存、能量记录不进入快照；后端不自动创建目标或行动、不自动补任务、不推进进度、不修改用户与地址数据。游客/离线闭环仍由前端本机存储负责。

### 数据表与迁移

新迁移 [20261221_0002_workspace_sync.py](migrations/versions/20261221_0002_workspace_sync.py)：`revision = "20261221_0002"`，`down_revision = "20261221_0001"`。`upgrade` 依次创建 `goals`、`actions`、`reflections`、`app_state_revisions` 及索引/约束；`downgrade` 逆序删除，只移除这四张表，不影响 `users`、`addresses` 和 `alembic_version` 之外的任何既有数据。

| 表 | 主键 | 外键/索引/唯一约束 |
| --- | --- | --- |
| `goals` | `(user_id, id)` | `user_id` FK→`users.id` ON DELETE CASCADE；索引 `ix_goals_user_id (user_id)` |
| `actions` | `(user_id, id)` | `user_id` FK→`users.id` ON DELETE CASCADE；索引 `ix_actions_user_date (user_id, date)`、`ix_actions_user_goal_id (user_id, goal_id)`；唯一约束 `uq_actions_user_daily_focus_date (user_id, daily_focus_date)` |
| `reflections` | `(user_id, date)` | `user_id` FK→`users.id` ON DELETE CASCADE |
| `app_state_revisions` | `(user_id)` | `user_id` FK→`users.id` ON DELETE CASCADE；没有记录等价于 revision 0 |

字段约定：

- `goals`：`user_id`/`id` 为 `String(64)`；`title` `String(500)` 非空；`why` `Text` 非空默认 `""`；`target_date` `Date` 可空；`progress` `Integer` 非空默认 `0`；`next_action` `String(100)` 非空默认 `""`；`created_at`、`updated_at` 为 UTC naive 时间。
- `actions`：`user_id`/`id` 为 `String(64)`；`title` `String(500)` 非空；`date` `Date` 非空；`goal_id` `String(64)` 可空（普通待办或目标已被删除时为 `NULL`，不设外键）；`completed`、`is_daily_focus`、`from_goal_next_action` 为 `Boolean` 非空默认 `false`；`completed_at` 可空；`daily_focus_date` `Date` 可空，仅作为「每用户每天最多一件关键进展」的唯一性守卫，由服务层在同一处与 `is_daily_focus` 同步维护：关键进展时等于 `date`，否则为 `NULL`（MySQL 与 SQLite 的唯一索引都允许多个 `NULL`）；`created_at`、`updated_at` 为 UTC naive 时间。
- `reflections`：`user_id` `String(64)`、`date` `Date`；`win`、`lesson`、`next_step` 为 `Text` 非空默认 `""`；`updated_at` 为服务端保存时间，UTC naive。
- `app_state_revisions`：`revision` `Integer` 非空默认 `0`，`updated_at` 为最近一次成功保存时间，UTC naive。
- 时间列在 SQLite 使用 `DateTime`；MySQL 使用 `DATETIME(3)` 变体保留毫秒，写入前统一换算为 UTC naive。接口始终输出 `YYYY-MM-DDTHH:mm:ss.sssZ` 形式（毫秒精度），日期输出 `YYYY-MM-DD`。
- 以上「默认」为模型/服务层默认值，写接口会显式写入规范化后的值；数据库列按表定义均为 `NOT NULL`（可空列除外）。所有列均带中文注释。

既有未纳入 Alembic 版本管理、但结构与 `20261221_0001` 完全一致的本地库，应先备份并核对结构，再 `alembic stamp 20261221_0001` 接管基线，随后执行 `alembic upgrade head` 应用 `20261221_0002`；不要删除旧表重建。全新环境直接 `alembic upgrade head` 即可。服务启动只负责确保数据库存在，不自动建表或改表。

### 鉴权与通用规则

- 两个接口都要求 `Authorization: Bearer <JWT>`，复用 `get_current_user_id`：只从 Token 的 `sub` 获取用户 ID，并确认用户存在且启用。请求体不接受 `userId`。
- 请求和响应仍是 `{ "data": ... }` / `{ "error": { "code", "message", "fields" } }`，JSON 字段一律 camelCase，请求模型 `extra="forbid"`（未知字段、`version`、`userId`、`daily_focus_date`、复盘 `updatedAt` 等返回 400）。
- 不修改 `users`、`addresses`、认证行为或地址接口。

### `GET /api/v1/workspace` → 200

无记录时返回固定版本 3、revision 0、`updatedAt: null` 和空数组：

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

有记录时返回该用户最新快照（即使快照为空数组也返回 revision 与 `updatedAt`）。数组顺序固定：目标按 `createdAt asc, id asc`；行动按 `date asc, createdAt asc, id asc`；复盘按 `date asc`。

### `PUT /api/v1/workspace` → 200

请求体即完整快照，服务端用其**全量替换**当前用户的目标、行动、复盘：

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

成功返回 200，`data` 为从数据库重新读出的规范化完整快照（与随后 GET 的结果一致）。首次保存 revision 为 1；之后每次成功保存 revision 加 1，`updatedAt` 为本次服务端保存时间。`goals`、`actions`、`reflections` 都必填，可为空数组 `[]`；全空快照同样允许并递增 revision（用于清空云端闭环数据）。

请求字段规则：

| 字段 | 规则 |
| --- | --- |
| `baseRevision` | 必填，严格 JSON 整数且 ≥ 0；布尔、字符串、小数、负数、null 均返回 400 `VALIDATION_ERROR` |
| `goals[].id` / `actions[].id` | 必填字符串，去首尾空格后 1～64 字符；分别在各自数组内去空格后不可重复；目标与行动的 ID 空间相互独立 |
| `goals[].title` / `actions[].title` | 必填字符串，去首尾空格后 1～500 字符 |
| `goals[].why` | 可省略，默认 `""`；去首尾空格，≤5000 字符 |
| `goals[].targetDate` | 可省略 / `null` / `""`（均视为无值）；否则严格 `YYYY-MM-DD` |
| `goals[].progress` | 可省略，默认 `0`；严格整数（拒绝布尔/字符串/小数）0～100，仅手动进度 |
| `goals[].nextAction` | 可省略，默认 `""`；去首尾空格后 ≤100 字符，纯空白保存为 `""` 不报错 |
| `actions[].date` | 必填严格 `YYYY-MM-DD` |
| `actions[].goalId` | 可省略 / `null` / `""` / 纯空白（均视为无关联）；字符串会去首尾空格并与本次 `goals[].id` 匹配 |
| `actions[].completed` | 可省略，默认 `false`；严格布尔 |
| `actions[].completedAt` | 可省略 / `null`；否则 ISO 8601 带 `Z`/偏移或本地时间，统一转 UTC 存储；未完成时强制清空为 NULL，已完成时按提供值保留（可为空） |
| `actions[].isDailyFocus` | 可省略，默认 `false`；严格布尔 |
| `actions[].fromGoalNextAction` | 可省略，默认 `false`；严格布尔，原样保留 |
| `actions[].createdAt`、`goals[].createdAt` | 必填 ISO 8601 带 `Z`/偏移或本地时间（无偏移按 UTC），转 UTC naive 存储；日期纯字符串、非法日期、数字等返回 400 |
| `reflections[].date` | 必填严格 `YYYY-MM-DD`；同一请求内不可重复 |
| `reflections[].win` / `lesson` / `nextStep` | 可省略，默认 `""`；严格字符串，≤5000 字符，**保留用户原文**（不 trim、不强制非空，纯空白原样保存） |
| `reflections[].updatedAt` | 不接受（`extra="forbid"`），由服务端写为本次保存时间 |

规范化与业务规则：

- **悬空关联**：`goalId` 指向本次 `goals` 中不存在的目标（或指向因长度/空格规范化后不等同任何目标）时，视为目标已删除：该行动保留，`goalId` 置空；若 `isDailyFocus=true` 则强制改为 `false`；`fromGoalNextAction` 原样保留。
- **关键进展唯一性**：只有关联到本次存在的目标的行动才可能成为关键进展。同一 `date` 最多一条有效 `isDailyFocus=true`；完成状态不释放名额（已完成的关键进展仍占当天唯一名额），两天各一条允许，普通待办可任意多条。违反返回 400 `VALIDATION_ERROR`，`fields` 为 `{"actions": "同一天最多只能有一件今日关键进展"}`。没有关联目标的 `isDailyFocus=true` 不报错，而是被规范化成 `false`。
- 响应可选键省略：`targetDate`、`goalId`、`completedAt` 无值时不输出该键；`why`、`nextAction`、`win`、`lesson`、`nextStep`、`completed`、`isDailyFocus`、`fromGoalNextAction` 始终输出；顶层 `updatedAt` 在无记录时显式输出 `null`。复盘 `updatedAt` 与顶层 `updatedAt` 同为本次成功保存时间。

### 事务与并发（乐观并发 + 行锁 + 唯一约束兜底）

1. 服务端在会话事务内以 `SELECT ... FOR UPDATE` 读取当前用户 `app_state_revisions` 行，得到当前 revision（无记录为 0）。SQLite 单元测试会忽略 `FOR UPDATE`，MySQL 使用行锁。
2. 若 `baseRevision != 当前 revision`，立即返回 409 `SYNC_CONFLICT`，消息固定为 `云端数据已有更新，请先重新加载。`，`fields` 为 `{}`，不产生任何写入。
3. 校验通过后，在**同一数据库事务**中：创建/更新 revision 为 `当前 + 1` 并写入 `updated_at=now`；删除该用户旧的全部 `actions`、`goals`、`reflections`；插入本次规范化后的全部新行。任意写入失败整体回滚，不会留下半份快照或旧数据被删一半的状态。
4. 两个首次 PUT 并发（两边都看到无记录 / revision 0）时，先提交者成功；失败方插入 revision 主键触发 `IntegrityError`，服务端回滚后返回 409 `SYNC_CONFLICT`（或由客户端重新 GET 后重试），不会产生半份数据。
5. MySQL 的 `uq_actions_user_daily_focus_date` 与 `(user_id, daily_focus_date)` 唯一约束作为最后防线；服务层已先行保证同日仅一条非空 `daily_focus_date`。

### 工作区错误码

| 状态码 | `error.code` | 场景 |
| --- | --- | --- |
| 400 | `VALIDATION_ERROR` | 非法 JSON、缺少必填字段、未知字段、`baseRevision` 非法、字段类型/长度/日期时间非法、重复 ID、重复复盘日期、同日多件关键进展等 |
| 401 | `UNAUTHORIZED` | 缺少 / 无效 / 过期 Token，用户不存在或禁用 |
| 409 | `SYNC_CONFLICT` | `baseRevision` 过旧或超前、并发首次保存主键竞争；`message` 为「云端数据已有更新，请先重新加载。」 |
| 500 | `INTERNAL_ERROR` | 未预期的服务端错误 |

400 校验错误的 `fields` 使用字段路径作键（如 `"baseRevision"`、`"goals.nextAction"`、`"actions.goalId"`、`"reflections.win"`）；业务级错误使用 `"goals"`、`"actions"`、`"reflections"`。`test_workspace.py` 覆盖上述规则与错误分支。

## 运行测试

```bash
pytest
```

单元测试（含 `tests/test_workspace.py` 的工作区闭环用例）使用 SQLite 内存数据库隔离数据，不需要连接真实 MySQL；真实 MySQL 连接可通过 `/api/v1/database/health` 验证。迁移与漂移检查在 `backend` 目录执行：

```bash
alembic upgrade head
alembic check
```

## 目录结构

```text
backend/
├── app/
│   ├── api/routes/
│   │   ├── addresses.py
│   │   ├── database.py
│   │   ├── health.py
│   │   └── workspace.py
│   ├── core/
│   │   ├── auth.py
│   │   ├── config.py
│   │   ├── errors.py
│   │   └── token.py
│   ├── db/
│   │   ├── init_db.py
│   │   └── session.py
│   ├── models/
│   │   ├── address.py
│   │   └── workspace.py
│   ├── schemas/
│   │   ├── address.py
│   │   └── workspace.py
│   ├── services/
│   │   └── workspace.py
│   └── main.py
├── migrations/versions/
│   ├── 20261221_0001_initial_schema.py
│   └── 20261221_0002_workspace_sync.py
├── tests/
│   ├── test_addresses.py
│   ├── test_main.py
│   └── test_workspace.py
├── .env.example
├── .gitignore
├── pyproject.toml
└── README.md
```
