# 一寸部署与数据库运维

## 架构与目录

- Nginx：托管 `/var/www/yicun` 中的前端，并将 `/api/` 转发到 `127.0.0.1:8001`。
- FastAPI：源码位于 `/opt/yicun/backend`，Linux 虚拟环境位于 `/opt/yicun/venv`。
- MySQL：只监听 `127.0.0.1:3306`，应用数据库为 `yicun`。
- 生产配置：`/etc/yicun/backend.env`，包含数据库密码和 JWT 密钥，不得提交到仓库。
- 后端服务：`/etc/systemd/system/yicun-backend.service`。
- 通知调度 worker：`/etc/systemd/system/yicun-worker.service`，独立于 Uvicorn 常驻，到点投递站内提醒；不要在每个 Web worker 内重复启动定时器。
- 数据库备份：`/opt/yicun/backups/`。

## 日常发布

在项目根目录执行。首次使用部署脚本时安装依赖：

```bash
python -m pip install -r scripts/requirements-deploy.txt
```

发布前后端：

```bash
python scripts/deploy.py
```

只发布后端或前端：

```bash
python scripts/deploy.py --target backend
python scripts/deploy.py --target frontend
```

脚本默认执行后端测试、生产前端构建、数据库备份、依赖安装、Alembic 迁移、后端/worker 重启和服务健康检查。`--target backend` 会同时更新后端与通知 worker；`--target frontend` 只发布静态前端。SSH 密码通过交互输入；也可在当前终端临时设置 `SERVER_PASSWORD`，不要写入脚本或仓库。

常用服务命令：

```bash
systemctl status yicun-backend
journalctl -u yicun-backend -n 100 --no-pager
systemctl restart yicun-backend
systemctl status yicun-worker
journalctl -u yicun-worker -n 100 --no-pager
systemctl restart yicun-worker
```

## 聊天与通知环境配置

- `LLM_PROVIDER`：留空或设为 `rule` 时使用无密钥的本地规则演示适配器，只覆盖有限的常见中文说法；生产聊天应配置 `LLM_API_KEY`、`LLM_BASE_URL`、`LLM_MODEL`，使用支持工具调用的 OpenAI-compatible 服务。
- 模型密钥只能放在 `/etc/yicun/backend.env` 等服务器秘密配置中，不要写入前端 `VITE_*` 或提交到仓库。
- Web Push 是可选的额外交付渠道；需要 `VAPID_PRIVATE_KEY`、`VAPID_SUBJECT` 和可选的 `pywebpush` 依赖。未配置时仍会写入站内通知，不承诺浏览器关闭时推送。
- worker 可手动执行一次：`cd /opt/yicun/backend && /opt/yicun/venv/bin/python -m app.workers.notifier --once`。

## 数据库结构迭代

1. 在本地配置开发数据库，修改 `app/models/` 中的 SQLAlchemy 模型。
2. 在激活的虚拟环境中生成迁移：

   ```bash
   cd backend
   alembic revision --autogenerate -m "add example field"
   ```

3. 人工检查 `migrations/versions/` 中新生成的文件，确认字段、索引、默认值和 downgrade 操作。
4. 在开发数据库验证：

   ```bash
   alembic upgrade head
   alembic check
   pytest
   ```

5. 将模型和迁移文件一起发布。`scripts/deploy.py --target backend` 会先备份生产数据库，再由 systemd 的 `ExecStartPre` 执行 `alembic upgrade head`，迁移失败时后端不会启动。

禁止用 `Base.metadata.create_all()` 代替迁移，也不要只在 DBeaver 中手动修改生产表。对于改名、改类型、删字段等破坏性变更，应采用“新增兼容结构 → 迁移数据 → 发布代码 → 后续版本删除旧结构”的分阶段方案。

### 已有数据库首次接入 Alembic

仅当数据库已经存在与基线一致的业务表、但没有 `alembic_version` 时，将基线标记为已执行：

```bash
cd /opt/yicun/backend
/opt/yicun/venv/bin/alembic stamp 20261221_0001
/opt/yicun/venv/bin/alembic check
```

全新数据库不要 stamp，应直接执行 `alembic upgrade head` 创建全部表。

## 备份与恢复

手动创建服务器端备份：

```bash
python scripts/backup_database.py
```

创建并下载到本地 `backups/`：

```bash
python scripts/backup_database.py --download
```

每次后端发布也会自动生成 `.sql.gz` 备份。脚本不自动删除旧备份，应另行制定保留策略并定期检查磁盘占用。

恢复会覆盖目标数据库中的现有数据，必须确认备份文件、目标环境和恢复时间点后再操作。参考命令：

```bash
gunzip -c /opt/yicun/backups/yicun-日期时间.sql.gz | mysql --protocol=socket -uroot yicun
```

代码回滚不等于数据库回滚。只有确认 downgrade 不会丢失需要保留的数据时，才执行数据库降级；否则优先使用备份恢复。

## 安全边界

- 不开放公网 MySQL `3306`，本地管理使用 DBeaver SSH 隧道。
- 不将真实 `.env`、数据库密码、JWT 密钥或备份文件提交到仓库。
- 前端 `VITE_API_BASE_URL` 只是公开接口源，不得在前端环境变量中存放秘密。
- 正式对外提供账号服务前，应绑定域名并启用 HTTPS。
