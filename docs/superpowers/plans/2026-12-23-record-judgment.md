# 记录判断与未知种类实现计划

> **For agentic workers:** 本计划由 Lead 与子 agent 分工执行；每一步完成后勾选并跑对应测试。

**Goal:** 修复真实模型对未知种类/work_log 的误拒、问候重复补记、计划/模糊信息误记、睡眠归属与工作日志明细展示。

**Architecture:** 在现有 FastAPI + SQLAlchemy + React 聊天架构上增量修复：提示词/工具契约与服务器可信上下文决定记录行为，窄服务端防护防止社交与完全重复写入，规范 `record_card` 增加只读 `tasks` 明细。

**Tech Stack:** FastAPI、SQLAlchemy、Pydantic、pytest、React、TypeScript、Playwright。

---

### Task 1: 真实模型诊断

**Files:** 只读 `backend/app/services/chat.py`、`tools.py`、`records.py`、`backend/app/ai/*`、`backend/tests/*`。

- [ ] 用真实模型复现未知种类/work_log、问候重复、睡眠归属、计划/闲聊、模糊事实、撤销和统计。
- [ ] 记录实际工具调用、成功/失败与新增记录数，不采集密钥/思维链。
- [ ] 输出根因、反证和必须覆盖的回归场景。

### Task 2: 后端提示、上下文与工具契约

**Files:**
- Modify: `backend/app/services/chat.py`
- Modify: `backend/app/services/tools.py`
- Test: `backend/tests/test_chat.py`、`backend/tests/test_tools.py`

- [ ] 先写失败测试：未知种类/work_log 非白名单、选择性记录、防重复、睡眠默认、歧义追问、服务器目录与最近记录摘要仅当前用户且不带原始 data。
- [ ] 扩展系统提示、工具描述和字段说明。
- [ ] 注入精简目录与最近记录只读摘要，保持历史纯文字。
- [ ] 服务端窄防护：仅整句纯问候/感谢/告别跳过，不拦截「好/保存」等确认；仅非事实承载回合对完全一致 AI 重提议兜底，明确重复请求和同日合法重复可新增。
- [ ] 测试成对覆盖：问候后零新增、带事实问候可记、确认后恰好一条、同日明确重复两条、纯社交重提议不重复、规则 provider 合法重复不受影响。
- [ ] 跑后端全量 pytest。

### Task 3: 工作日志只读 tasks 卡片

**Files:**
- Modify: `backend/app/services/blocks.py`、`backend/app/schemas/blocks.py`
- Modify: `app/src/lib/blocks.ts`、`app/src/lib/normalize.ts`、`app/src/components/blocks/RecordCard.tsx`、`app/src/hooks/useChat.ts`、`app/src/types/index.ts`
- Test: `backend/tests/test_blocks.py`、`app/tests/app.spec.ts`

- [ ] 后端 canonical `record_card` 派生 `tasks`：仅字符串、trim、去空、最多 20 条、每条最多 200 字符，不泄露其他 data。
- [ ] 前端容错解析并只读显示事项列表；撤销/编辑/刷新后保留；390px 无溢出。本轮不新增手动编辑 tasks 的 UI。
- [ ] 后端/前端测试覆盖空、非法、超长、超量、未知种类；更新只改标题保留 tasks、替换 data.tasks 后卡片更新、任意其他 data 不泄露。

### Task 4: 独立验收与回归

**Files:**
- Create: `scripts/` 下真实验收脚本、`docs/` 下验收记录

- [ ] 独立跑后端全量、前端 lint/build、Playwright。
- [ ] 用真实模型按预注册矩阵运行：每核心场景至少 3 种措辞 × 3 次（扩展场景如实记录次数）；负向新增=0/无新卡、正向正确且恰一条；覆盖明确记一下/原句、同日明确重复可记、问候不补记、带事实问候可记、计划不记、模糊先问、睡眠醒来日/明确指定优先/跨午夜先问不写、确认后保存一条、明确撤销、工作日志统计不数 tasks。
- [ ] 逐次记录实际工具调用、结果与新增数；任一误写/硬拒即未通过，区分模型随机、脚本环境与真实缺陷，不拿规则 provider 冒充。
- [ ] 复核最终 diff 与文档。

### Task 5: 提交、部署与生产验收

**Files:** Git、生产部署、`docs/续作交接.md`

- [ ] 审查 diff，运行全量测试后提交并推送。
- [ ] 运行部署脚本（含自动备份），检查服务健康与日志。
- [ ] 隔离账号生产真实模型验收，仅清理测试账号，更新交接文档。
