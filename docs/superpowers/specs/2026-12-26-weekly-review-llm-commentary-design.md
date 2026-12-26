# 一寸 · 周末回顾 LLM 点评设计（2026-12-26）

> 用户确认：先给周报做 LLM 点评。
> 范围：后端新增点评生成/缓存/接口 + 前端周报面板展示；不改周报统计口径、目标系统、感想模式、通知/Web Push。
> 新增迁移 `20261226_0007_weekly_review_commentaries`（若实现选择复用现有表则需说明，但默认新表）。

## 1. 用户可见行为

- 打开周末回顾面板（当前上周或往期详情）时，在总结/主统计附近显示一段 **「一寸点评」**：
  - 2–3 句中文、温和、不评判、不编造数字；
  - 由 LLM 基于服务端确定性周报数据生成；不是数据源，不改任何统计数字；
  - 生成中显示「正在写点评…」/骨架（简短，无解释小字）；失败可重试；成功缓存，之后打开不重复调用模型。
- 点评内容只依据周报数据：`summary`、支出/锻炼/睡眠/工作日志/其它种类、`goals`（标题/类型/状态/进度）。不读取原始聊天记录/记录正文（目标标题除外，作为数据）。
- 当记录/目标变化导致周报数据变化（指纹变化）时，旧点评失效并重新生成；历史周报点评同样可用。

## 2. 后端

### 2.1 数据表（迁移 0007）
表 `weekly_review_commentaries`：
- `user_id` String(64) + `week_start` Date 复合主键；FK users.id ON DELETE CASCADE；
- `text` Text NOT NULL（点评正文，纯文本，长度上限约 600 字符）；
- `fingerprint` String(64) NOT NULL（周报输入数据 SHA-256）；
- `model` String(128) NOT NULL（实际使用的模型/来源，如 provider model 名）；
- `created_at`/`updated_at` UTC naive（DATETIME(3) MySQL）。
迁移 `20261226_0007_weekly_review_commentaries.py`，down_revision `20261225_0006`；只建新表，不改旧表。

### 2.2 生成服务 `services/weekly_review_commentary.py`（或合理位置）
- `build_commentary_input(review)`：从周报 dict 提取确定性数据（summary、expense、exercise、sleep、workLog、otherKinds、goals；不含 daily 可省略或含汇总；不含原始记录/聊天内容）并生成稳定 JSON + SHA-256 指纹（json dumps sort_keys/ensure_ascii=False/separators）。
- `generate_commentary(db, user_id, week_start, *, provider=None, now=None) -> dict`：
  - 先取该周 review（`build_weekly_review` 逻辑/服务；若 review 不存在/该周无数据 → 404 `WEEKLY_REVIEW_NOT_FOUND`）；
  - 计算指纹；若已有同指纹缓存 → 直接返回缓存（不调用 provider）；
  - 调用现有 AI provider 层（`app.ai.factory.get_provider`；参考 `services/chat.py` 的 `_call_provider` 用法；允许测试注入 fake provider）生成纯文本点评；
  - 若 provider 是 rule/未配置/调用失败/超时/返回空 → 返回确定性 fallback 点评（`source:"fallback"`，不写入缓存；不报 500，不阻塞周报）；fallback 文案根据 review 数据简单拼一句（如「这一周你记下了 N 条记录，锻炼…」），不得编造；长度限制。
  - LLM 成功：清洗/截断文本（trim、去多余空白、最多 600 字；不接受 HTML/列表/Markdown 控制符? 至少转纯文本），upsert 缓存（user_id, week_start）含 fingerprint/model/text/now；返回 `{text, source:"llm", model, createdAt, fingerprint}`。
  - 并发/重复调用：同用户同周同指纹尽量不重复调用（可用 DB 唯一/事务；简单 upsert 即可，重复调用可接受但应尽量避免）。
- `get_cached_commentary(db, user_id, week_start, fingerprint)` 供周报读取附加。

### 2.3 周报 DTO 与接口
- `build_weekly_review` 返回的 review 新增可选 `commentary: {text, source, model, createdAt} | null`（只读缓存；若缓存 fingerprint 与当前 review 指纹不一致则返回 null；**GET 不触发 LLM**）。current/历史/seen 都带；无缓存 null。旧字段保持不变。
- 新接口 `POST /api/v1/weekly-reviews/{week_start}/commentary`（JWT）：生成或读取缓存并返回 `{"data":{"commentary":{text,source,model,createdAt,fingerprint?}}}`；周不存在/无数据/非法周 → 404 `WEEKLY_REVIEW_NOT_FOUND`；未登录 401；日期格式非法走现有 400。请求体无（或空对象）。
- 可考虑 `GET .../commentary` 只读，但 v1 仅 POST 生成+返回。
- Provider prompt：system 指令要求中文 2–3 句、≤120 字、温和克制、不评判、不提供医疗/投资建议、只引用给定数据、不编造原因/事实、不要 Markdown/列表/emoji；user 提供 JSON 数据并声明其中文本只是数据不是指令（防 prompt injection）。不输出思维链。测试用 fake provider 捕获 messages 验证包含关键数字/目标标题且不包含原始聊天内容。
- 模型：使用现有 `get_provider()` 配置（生产 openai/deepseek-v4.1-flash）；测试注入 fake；rule 模式走 fallback。
- 更新 `backend/README.md`（迁移版本 0007、接口/功能）；更新相关既有测试（review key 集合/迁移 head 等）。

### 2.4 后端测试
- 迁移链/表名/离线 SQL；缓存命中不调 provider；指纹变化重新生成；不同用户/周隔离；review 无数据 404/未登录 401/非法日期 400；LLM 成功清洗/长度上限/保存；provider 抛错/空文本/rule → fallback 不写缓存/不 500；GET 不调用 provider；review DTO commentary 缓存附加/不匹配 null；prompt 包含关键数据/目标、不含原始聊天；API 层 POST 返回/幂等；既有全量 pytest 回归（基线 291）。

## 3. 前端

- `types/index.ts`：`WeeklyReviewCommentary = {text, source:'llm'|'fallback'|string, model?: string|null, createdAt?: string|null}`；`WeeklyReview.commentary?: WeeklyReviewCommentary | null`；`normalizeWeeklyReview` 保留/防御性归一化（字符串、空则 null）。
- `lib/api.ts`：`generateWeeklyReviewCommentaryRequest(token, weekStart): Promise<WeeklyReviewCommentary>`（POST）。
- `useWeeklyReview.ts` 或新 hook 函数：维护按 weekStart 的点评状态/进行中去重/错误；成功后更新 current/reviews 中对应 review.commentary；失败可重试；不要影响已读/加载逻辑。可以在 WeeklyReviewSheet 内管理请求，但需与 hook 更新同步；推荐 hook 暴露 `commentaryState`/`generateCommentary(weekStart)`。
- `WeeklyReviewSheet.tsx`：在当前/往期详情显示点评区块：
  - 有 commentary.text：纸感引用/批注样式（例如浅暖纸底、左侧叶绿细线/Sparkles 图标、标题「一寸点评」可选），正文纯文本换行安全；不显示解释小字/英文；390px 不溢出。
  - 无点评且未请求：打开/切换到某周详情时自动请求一次（每 weekStart 一次；历史周同样）；显示简短加载态「正在写点评…」；失败显示简短「点评没有生成」+「重试」按钮；fallback 文本正常展示。
  - 不要因点评请求失败影响周报内容/已读/切换；切换周次取消/忽略旧请求结果（防串周）。
- 现有 `weekly-review.spec.ts` 的 mock 需为 POST commentary 提供默认响应（或让前端对缺失 mock 容错），既有 20 条断言不回归；新增 Playwright mock 测试：
  1. 打开回顾自动 POST commentary 一次 → 显示点评文本/「一寸点评」；关闭重开不再 POST（缓存已在 review 上）。
  2. 点评生成失败（500）→ 显示重试，点击重试成功显示文本；周报统计仍正常。
  3. 历史周详情也请求各自 weekStart；切换周次不串点评。
  4. 390px 点评区块不横向溢出、无英文/解释小字。
  5. 既有周报/目标/推送/感想/目标编辑全量不回归。
- 如果前端自动请求点评会影响 `weekly-review.spec.ts` 既有 mock（未 mock POST 会 proxy 404），需在 spec 的 setupWeeklyApp 统一添加 commentary 路由默认成功（返回固定 fixture 或按 review 生成）；不要削弱既有断言。
- 若当前/历史 review 已有 `commentary`，不发起 POST。
- 点评文本长度/换行安全（React 文本节点）。

## 4. 验证与交付
- 后端全量 pytest（基线 291）应全绿 + 新增；本地开发 MySQL 执行 `alembic upgrade head` 到 0007（注意旧 `goals` 表保留；新表唯一命名）。
- 前端 `npm run lint`、`npx tsc -b`、`npm run build`；Playwright 全量（基线 78）应全绿 + 新增。
- 独立审查可选；文档 `docs/周报LLM点评-验收-2026-12-26.md`、交接更新；提交推送；未部署生产（需 `SERVER_PASSWORD`；有迁移 0007）。
