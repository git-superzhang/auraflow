# AuraFlow 后端

更新时间：2026-12-04

FastAPI + asyncio 单进程后端，使用 SQLAlchemy asyncio、aiosqlite 与 Alembic。负责对话、Agent/Task/Workflow、调度、知识库、路由向量层、模型网关、公共 `/v1` API、API Key 用量和 Webhook。模型 Provider/注册模型以数据库为日常配置源。

## 环境要求

- Python `>=3.12`；
- SQLite 需支持 FTS5；
- `numpy` 必需，`hnswlib` 可选，不可用时向量索引可回落 NumPy；
- 按功能准备 Ollama、llama.cpp 或 OpenAI 兼容服务；联网搜索另需 SearXNG。

## 安装与密钥

```bash
cd backend
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
chmod 600 .env
```

至少核对：

- `AURAFLOW_JWT_SECRET`：JWT HS256 签名密钥；更换后旧登录 token 失效。
- `AURAFLOW_API_KEY_PEPPER`：公共 API Key 的独立 HMAC pepper，至少 16 字符；丢失或更换后已有 Key 无法校验，需要重建。
- `AURAFLOW_ADMIN_PASSWORD_HASH`：管理员 Argon2 哈希，不是明文。
- `PROVIDER_SECRET_KEY`：加密数据库中的 Provider API Key。生产应显式生成并备份；未设置时依次回退 `AURAFLOW_JWT_SECRET` 和固定开发口令，更换后旧 Provider Key 需重填。

在 `backend/` 下可隐藏输入生成管理员哈希：

```bash
python3 -c 'from app.api.security import hash_password; import getpass; print(hash_password(getpass.getpass("管理员口令: ")))'
```

默认数据库为 `sqlite:///./data/auraflow.db`。相对 URL 按进程当前工作目录解析，代码不会把它自动重写到 `backend/`；迁移和启动均应先进入 `backend/`，或使用绝对 `DATABASE_URL`。完整环境变量见[配置项](../docs/05-配置/配置项.md)。

## 数据库迁移

```bash
cd backend
python3 -m alembic current
python3 -m alembic upgrade head
python3 -m alembic heads
```

当前共有 25 个迁移，唯一 head：

```text
p94a2b3c4d5e6 (head)
```

`p88`–`p94` 覆盖 Prompt 版本、调度时区/重叠、Task/Run/Workflow 租约和 `workflow_step_runs`、API Key/用量/成本/Webhook、路由评测/版本/灰度、fallback 标记及 Schedule 对 Workflow 的支持。升级前备份数据库和 `data/`；应用启动不会自动执行 Alembic。

## 启动

```bash
python3 -m uvicorn app.main:app --host 127.0.0.1 --port 8000 --workers 1
```

保持**单进程、同一数据目录单实例**。默认 `flock` 锁位于数据库同目录的 `auraflow.lock`，第二个实例会启动失败；锁文件可保留，不要删除正在使用的锁。

启动时会加载运行时设置和周期调度，恢复有 checkpoint/批处理台账的任务及到期 queued 任务、恢复单次定时任务，并从第一个未完成步续接租约已过期的 WorkflowRun；无法安全恢复的运行会标记失败。随后启动 Worker、WebhookDispatcher 和 30 秒孤儿任务看门狗。

探针：

- `GET /healthz`：存活，无鉴权；
- `GET /readyz`：外部服务、SQLite 和内存检查，无鉴权，异常时 503；
- `GET /api/system/health`：版本、运行时长和依赖状态，需要 Bearer JWT。

`.env` 的 Ollama/SearXNG 地址主要用于默认连接和健康探测，不会覆盖数据库中的 Provider base URL。Provider base URL 填服务 origin，适配器自行拼接 `/api` 或 `/v1`，不要重复追加 `/v1`。

## 测试

```bash
python3 -m pytest --collect-only -q
python3 -m pytest -q
```

不写死用例数，以当前收集和执行结果为准。测试通常使用临时 SQLite，但不要把生产数据库作为测试目标。近期实际结果见[测试报告](../docs/07-测试/测试报告.md)。

## 目录

```text
app/
  api/routes/          # REST、SSE、公共 /v1、网关、监控、评测、Webhook 等路由
  api/security.py      # JWT 与 Argon2 校验
  services/            # chat / task / knowledge / orchestrator / schedule / quota / monitor
  domain/
    agents/            # 内建 Agent、批处理 SDK、配置 schema 与 Web 搜索
    runtime/           # TaskQueue、多资源槽 Worker、Scheduler
    pipeline/          # 搜索抓取、清洗、分块、决策与检索
  infra/
    gateway/           # Lane、熔断、上下文、排队与 CallRecorder
    providers/         # ollama / llamacpp / openai_compat 适配与解析
    stores/            # Artifact 与批处理存储
    model_gateway.py   # 统一模型调用、fallback、排队与调用记录
    process_lock.py    # 单实例 flock
    vector_layer.py    # 路由向量层
    vector_store.py    # 向量 JSON 真相源
  db/                  # 36 个 ORM 模型、仓储、会话；另有 FTS5 虚拟表
alembic/versions/      # 25 个迁移，head=p94a2b3c4d5e6
config/                # 实际加载的 6 个 properties
scripts/               # 备份恢复校验、向量烟测与特定历史迁移脚本
tests/                 # pytest 测试与临时数据库夹具
```

`config.py` 当前加载：

1. `model_anchors.properties`
2. `search.properties`
3. `task.properties`
4. `knowledge.properties`
5. `vector.properties`
6. `gateway.properties`

`models.properties` 不在加载列表中；模型清单以数据库注册表为准。

## 文档

完整入口：[../docs/README.md](../docs/README.md)。

- [部署、备份与恢复](../docs/06-运维/部署.md)
- [配置项](../docs/05-配置/配置项.md)
- [存储设计](../docs/02-架构/存储设计.md)
- [监控告警](../docs/06-运维/监控告警.md)
- [故障处理](../docs/06-运维/故障处理.md)
- [API 手册](../docs/04-接口/API.md)
