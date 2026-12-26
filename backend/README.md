# 一寸 · 聊天式通用记录后端

FastAPI + SQLAlchemy 2 + MySQL + Alembic。整个产品的业务入口是一个聊天框：模型只通过受控工具读写事实，后端负责校验、归属、统计、规范块、幂等和通知调度。产品需求见 [聊天式通用记录 v1](../docs/一寸-聊天式通用记录-v1-需求.md)。

## 能力

- 通用记录 `records` + 多指标 `record_metrics`：`kind` 是配置编码，不建固定业务表；未知种类也能先保存。
- 种类目录 `record_kinds`：内置种子只有 `exercise`、`expense`、`sleep`，新增用途只插配置数据，不 ALTER TABLE。
- `DECIMAL(20,6)` 与十进制字符串，主值单一真相源；撤销是保留来源的软作废，统计只计 `active`。
- 对话与 Generative UI：`chat_messages`、`assistant_blocks`，七类注册块（记录卡/统计卡/图表/日历/确认/提醒卡/推荐问题）。
- 模型适配层 `app/ai`：配置密钥后用 OpenAI-compatible 工具调用；无密钥时用本地确定性中文规则演示，能力有限，生产请接真实模型。
- 通知表即持久队列：独立 worker 到点投递站内通知，可选 Web Push，支持取消、免打扰、总开关与防重；当前有每用户 50 条 scheduled 上限（不是发送频控），主动通知日/周上限字段尚未执行。
- 站内「周末回顾」：按用户时区在每周一自然切到刚结束的完整自然周（周一至周日），由读取时即时计算支出、锻炼、睡眠、工作日志、其它种类与上一周对比；只持久化已读标记与「一寸点评」LLM 点评缓存，不存统计快照、不依赖 Web Push/系统通知，打开回顾（GET）不调用模型。点评 `POST /api/v1/weekly-reviews/{weekStart}/commentary` 仅依据周报确定性数据（`summary`、支出、锻炼、睡眠、工作日志、其它种类、目标标题/类型/状态/进度；不含原始记录或聊天正文）调用现有 `get_provider()` 生成 2–3 句中文点评，按输入 SHA-256 指纹缓存于 `weekly_review_commentaries`；指纹变化自动失效；`rule`/未配置/调用失败/空文本返回确定性 fallback 且不写缓存。详情见 [周末回顾设计](../docs/superpowers/specs/2026-12-24-weekly-review-design.md) 与 [周末回顾 LLM 点评设计](../docs/superpowers/specs/2026-12-26-weekly-review-llm-commentary-design.md)。
- 通用目标 v1（表 `user_goals`，避开旧业务遗留 `goals` 表）：量化目标（绑定记录 kind + count/sum/average + gte/lte + 周/月/一次周期，进度实时算）、里程碑目标、方向性目标；REST `/api/v1/goals`；AI 工具 14 个（新增 `create_goal`/`list_goals`/`update_goal`）与 `goal_card` 块；周报 `review.goals` 仅 active 目标。详情见 [目标系统设计](../docs/superpowers/specs/2026-12-25-goals-system-design.md)。

## 本地启动

需要 Python 3.11+ 与 MySQL 8（或兼容版本）。在 `backend/`：

```powershell
python -m venv .venv
.\.venv\Scripts\python.exe -m pip install -e ".[dev]"
Copy-Item .env.example .env
# 编辑 .env 的本机 MySQL 配置；不要把真实密码/密钥提交到仓库
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m uvicorn app.main:app --reload --port 8001
```

服务启动时确保内置种类配置存在（幂等）；`SEED_DEMO_DATA=true` 仅用于本地/演示账号种子，不创建旧业务数据或示例账本。

可选通知 worker（另开进程）：

```powershell
.\.venv\Scripts\python.exe -m app.workers.notifier --once
.\.venv\Scripts\python.exe -m app.workers.notifier --loop --interval 15
```

## 环境变量

| 变量 | 说明 |
| --- | --- |
| `MYSQL_HOST` / `MYSQL_PORT` / `MYSQL_USER` / `MYSQL_PASSWORD` / `MYSQL_DATABASE` | 本机或服务器数据库连接；真实值放 `.env` 或 `/etc/yicun/backend.env` |
| `JWT_SECRET` | JWT 签名密钥，生产必须更换 |
| `SEED_DEMO_DATA` | 是否幂等写入演示账号，默认关闭于生产 |
| `LLM_PROVIDER` | 留空自动选择；`rule` 强制离线规则演示（周报点评在规则模式下走确定性 fallback，不调用模型、不写缓存） |
| `LLM_API_KEY` | 服务端模型密钥；为空且未强制 rule 时使用本地规则引擎，不会访问外网；周报点评同样降级为 fallback |
| `LLM_BASE_URL` / `LLM_MODEL` / `LLM_TIMEOUT_SECONDS` | OpenAI-compatible `/chat/completions` 地址、模型与超时；默认 `https://api.deepseek.com/v1`、`deepseek-chat`、30s |
| `CHAT_DEADLINE_SECONDS` | 单次聊天总预算（秒），默认 75；仅在进程环境（systemd env）或 `.env` 的 `chat_deadline_seconds` 配置，重试与超时都受其约束 |
| `WEB_PUSH_ENABLED` / `VAPID_PUBLIC_KEY` / `VAPID_PRIVATE_KEY` / `VAPID_SUBJECT` | Web Push 总开关与 VAPID 三件套；只有全部完整且公私钥匹配、`pywebpush` 可导入时才启用。未启用时 `/push/config` 返回 `enabled=false`，订阅 POST 返回 503，不写死订阅 |
| `WEB_PUSH_TTL_SECONDS` / `WEB_PUSH_TIMEOUT_SECONDS` / `WEB_PUSH_MAX_SUBSCRIPTIONS_PER_USER` / `WEB_PUSH_INCLUDE_CONTENT` | 可选推送参数：TTL（3600）、单订阅超时（10s）、每用户活跃订阅上限（10）、是否在锁屏显示标题正文（false 时只发通用文案） |

`tzdata` 已列入运行依赖，保证 Windows/精简 Linux 上 IANA 时区（默认 `Asia/Shanghai`）可用。

## 主要接口

除健康检查与认证外均要求 `Authorization: Bearer <JWT>`，用户只取自 Token。JSON 使用 camelCase，成功 `{ "data": ... }`，失败 `{ "error": { "code", "message", "fields" } }`，时间为 UTC `Z` 毫秒字符串。

| 方法与路径 | 说明 |
| --- | --- |
| `POST /api/v1/auth/register` / `login` | 保留账号注册/登录，返回会话 Token 与用户 |
| `GET /api/v1/health` / `GET /api/v1/database/health` | 服务与数据库健康；health 含 `providerMode`（`rule`/`openai`，不返回 key） |
| `GET /api/v1/chat/messages?limit=30&before=<messageId>` | 当前用户单一时间线，返回 `messages/hasMore/nextCursor`；历史规范块动态刷新当前状态 |
| `POST /api/v1/chat/messages` | 请求 `{content, clientMessageId}`；幂等。默认同步返回 `userMessage + assistantMessage`；`Accept: text/event-stream` 时返回 SSE |
| `GET /api/v1/record-kinds` | 种类目录与展示/统计配置 |
| `GET /api/v1/records` / `GET /records/{id}` | 当前用户记录列表或可编辑完整记录 + 种类配置 |
| `PATCH /api/v1/records/{id}` | **扁平** body `{expectedVersion, title?, occurredOn?, localTime?, category?, primaryValue?, primaryUnit?, data?, metrics?}`；版本冲突 409 |
| `POST /api/v1/records/{id}/void` | 作废记录（软作废） |
| `POST /api/v1/assistant-actions` | 服务端白名单按钮动作：`void_record`、`cancel_notification`、`confirm_pending_action`、`cancel_pending_action`；`clientActionId` 幂等，归属/版本重校验 |
| `GET /api/v1/notifications?limit=20&status=` | 通知列表、未读数与可复用 `payload.blocks` |
| `POST /api/v1/notifications/{id}/read` / `cancel` | 标记已读或取消待发送提醒 |
| `PATCH /api/v1/notifications/{id}` | `{expectedVersion, changes:{title?, body?, deliverOn?, localTime?}}`；仅 `scheduled` 可改 |
| `GET /api/v1/push/config` | 当前登录用户读取 Web Push 配置：`{enabled, publicKey}`（仅公钥；未启用为 false/null） |
| `POST /api/v1/push/subscriptions` | 登记/更新浏览器订阅 `{endpoint,p256dh,auth,expiresAt?}`；未启用 503 `PUSH_NOT_CONFIGURED`；每用户活跃上限 10（超限 409 `PUSH_SUBSCRIPTION_LIMIT`）；同 endpoint 换账号 409 `PUSH_ENDPOINT_CONFLICT`；不回传端点或密钥 |
| `DELETE /api/v1/push/subscriptions` | 退订；支持仅 `{endpoint}`（兼容旧完整 payload）；幂等，跨用户不生效。`pywebpush==2.5.0` 是运行依赖，不再是纯可选 |
| `GET /api/v1/weekly-reviews/current` | 当前回顾（最近一个已结束的本地自然周，周一至周日）；该周无 active 记录时 `data.review = null`。`review.commentary` 只读已缓存且指纹匹配的点评 `{text,source,model,createdAt}`，否则 `null`；不调用模型 |
| `GET /api/v1/weekly-reviews?limit=12` | 最近 `limit`（1..52）个有 active 记录的周的回顾，新→旧；**包含当前回顾周**（前端展示往期时按 `weekStart` 排除并请求 `limit=13`）；每条同样带只读 `commentary`（无缓存/指纹不匹配为 `null`） |
| `POST /api/v1/weekly-reviews/{weekStart}/seen` | 幂等标记该已完成周已读并返回同一 review（含只读 `commentary`）；非周一/未结束周/无记录周返回 404 `WEEKLY_REVIEW_NOT_FOUND`，日期格式非法或 `limit` 越界走现有 400 `VALIDATION_ERROR` |
| `POST /api/v1/weekly-reviews/{weekStart}/commentary` | 生成或读取缓存「一寸点评」（JWT，无请求体）：返回 `data.commentary = {text,source:"llm",model,createdAt,fingerprint}`；同指纹缓存命中不调用模型，成功文本清洗后 ≤600 字并 upsert 到 `weekly_review_commentaries`；`rule`/未配置/异常/空文本返回 `source:"fallback"`（不写缓存、仍 200）；周不存在/无数据/非周一/未结束/未来周 404 `WEEKLY_REVIEW_NOT_FOUND`，未登录 401，日期格式非法 400 |

### 按钮动作响应要点

- `void_record`：`data.card` 是规范 `record_card.props`，`data.record` 是可编辑 full，`data.block` 是包装块；更新已渲染卡片用 `card`。
- `cancel_notification` / `confirm_pending_action` / `cancel_pending_action`：返回 `data.notification`（含 `payload.blocks`）、`data.cards` 或最新待确认状态，具体以服务实现和测试为准。

### SSE 与真实处理过程

请求头 `Accept: text/event-stream` 时，`POST /api/v1/chat/messages` 返回 `text/event-stream`（`Cache-Control: no-cache, no-transform`、`X-Accel-Buffering: no`），其它请求保持同步 JSON。

- `event: progress` → `{"progress":{"key":"…","label":"…","status":"active"|"done"|"failed"}}`；由真实模型阶段和工具执行驱动，label 只含安全短动作名，不含模型思维链、工具原始参数/结果或用户原文。
- `event: done` → 与同步响应相同的 `{"data":{"userMessage":…,"assistantMessage":…}}`；助手消息带 `trace`（最多约 8 步，旧数据为空数组）。
- `event: error` → 开始流式后发生的应用错误用统一 `{"error":{"code","message","fields"}}` 返回；认证/Pydantic 请求校验仍在流式开始前返回普通错误包。
- 同 `clientMessageId` 重放 SSE 或同步请求不会重复调模型/写事实；新消息的 `trace` 持久化到 `ChatMessage.trace`，历史可恢复。

## AI 工具

`app/services/tools.py` 暴露 11 个严格 Pydantic 入参工具：`list_record_kinds`、`query_records`、`query_stats`、`create_record`、`update_record`、`void_record`、`propose_void_records`、`schedule_notification`、`update_notification`、`cancel_notification`、`list_notifications`。模型不传 `userId`、来源消息、状态初值或任意 SQL；`query_stats` 由受信服务构造参数化聚合。成功写工具与 `ToolExecution` 审计尽量同事务，参数 hash 冲突/重复动作由幂等键处理。

本地规则引擎只用于离线演示/测试，支持常见中文记录、统计、撤销/修改、提醒等；真实语义泛化依赖配置的模型服务，未配置密钥时不会伪装调用外网。

## 测试与迁移

在 `backend/` 执行：

```powershell
.\.venv\Scripts\python.exe -m pytest -q
.\.venv\Scripts\python.exe -m alembic upgrade head
.\.venv\Scripts\python.exe -m alembic current
```

单元/接口测试使用 SQLite 内存或隔离数据库，不需要真实模型或 MySQL；本地 MySQL 已按迁移链升级到 `20261226_0007`。旧业务表（含旧 `goals`）不随新迁移自动删除，历史迁移保留用于已部署环境升级。`20261226_0007_weekly_review_commentaries.py` 只新建 `weekly_review_commentaries`（`user_id + week_start` 复合主键、FK `users.id` ON DELETE CASCADE、`text`/`fingerprint`/`model`/`created_at`/`updated_at`；MySQL `DATETIME(3)`）。

目录结构：`app/ai`（provider 适配）、`app/models`（核心与辅助表）、`app/schemas`（严格入参/块 props）、`app/services`（记录/统计/块/动作/聊天/工具/通知）、`app/api/routes`、`app/workers/notifier.py`、`migrations/versions/`（`20261222_0003_chat_records.py` 建表、`20261223_0004_chat_message_trace.py` 加 trace 列）、`tests/`。
