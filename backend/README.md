# AuraFlow 后端

更新时间：2026-12-03 · 依据：当前工作区实现/本次验证

FastAPI 单进程 + asyncio 后端；SQLite 保存任务、会话、模型注册表、知识库和路由日志等数据。聊天、Agent、embedding 及生成式兜底等调用经统一 `ModelGateway`：每个 Provider 一条 Lane，本地 Provider 并发为 1，支持优先级、老化、熔断、排队控制和调用日志。例外是 decision 意图识别：`RouterService` 解析 decision Provider 后由 `intent_router` 直连 `/v1/systemone`，不可用时回退 `/v1/chat/completions`，不经 Lane 和 `model_call_log`。

## 环境要求

- Python `>=3.12`（本次验证 `3.14.4`）
- SQLite，需支持 FTS5
- 外部 Ollama、llama.cpp 或 OpenAI 兼容服务；联网搜索另需 SearXNG
- `numpy` 必需；`hnswlib` 可选，未安装时向量索引可回落 NumPy

## 安装与配置

```bash
cd backend
python3 -m venv .venv
. .venv/bin/activate
python -m pip install -r requirements.txt
cp .env.example .env
```

至少配置：

- `AURAFLOW_JWT_SECRET`：JWT 签名密钥；
- `AURAFLOW_ADMIN_PASSWORD_HASH`：Argon2 管理员哈希；
- `PROVIDER_SECRET_KEY`：加密数据库中的 Provider API Key，生产环境应显式生成并妥善保存。它优先于 `AURAFLOW_JWT_SECRET`；未设置时依次回退 JWT 密钥和固定开发口令。更换后，旧 Provider Key 需在管理页面重填。

在 `backend/` 下可用隐藏输入生成管理员哈希：

```bash
python3 -c 'from app.api.security import hash_password; import getpass; print(hash_password(getpass.getpass("管理员口令: ")))'
```

默认数据库为 `sqlite:///./data/auraflow.db`，相对路径按进程当前工作目录解析，代码不会把它自动重写到 `backend/`。迁移和启动均应先进入 `backend/`，避免在其他目录误建空库。完整环境变量、外部服务地址和安全说明见[部署](../docs/06-运维/部署.md)与[配置项](../docs/05-配置/配置项.md)。

## 数据库迁移

```bash
python3 -m alembic current
python3 -m alembic upgrade head
python3 -m alembic heads
```

当前唯一 head：

```text
p87a2b3c4d5e6 (head)
```

它的前驱是 `p86a2b3c4d5e6`。`p87` 为 `workflow_steps` 增加 `step_type` 和 `code`，支持 `agent` / `python` 两类顺序编排步骤。升级前请备份数据库；不要把 `p86` 当作最新版本。

## 启动

```bash
python3 -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

保持**单进程**，不要增加 uvicorn worker 数量。启动时会恢复 queued 任务和有 checkpoint 的 running Run，并启动孤儿排队任务看门狗；遗留 running 编排会标记失败。

探针：

- `GET /healthz`：存活，无鉴权；
- `GET /readyz`：依赖、数据库和内存就绪检查，无鉴权，异常时 503；
- `GET /api/system/health`：详细健康信息，需要 Bearer JWT。

模型 Provider 和注册模型主要在运行时数据库中维护。`.env` 的 Ollama/SearXNG 地址主要用于默认连接和健康探测，不会自动覆盖数据库中的 Provider base URL。Provider base URL 填服务 origin，适配器自行拼接 `/api` 或 `/v1`，不要重复追加 `/v1`。

## 测试

```bash
python3 -m pytest --collect-only -q
python3 -m pytest -q
```

不写死用例数，以当前 pytest 收集结果为准；最近一次实际验证见[测试报告](../docs/07-测试/测试报告.md)，验收口径见[验收标准](../docs/07-测试/验收标准.md)。测试通常使用临时 SQLite，但仍不要把生产数据库作为测试目标。

## 目录

```text
app/
  api/routes/          # REST、SSE、模型网关、监控、向量管理、工作流等路由
  api/security.py      # JWT 与 Argon2 校验
  services/            # chat / task / knowledge / monitor / orchestrator / python_step
  domain/
    agents/            # 内建 Agent、批处理 SDK、注册表与 Web 搜索技能
    runtime/           # TaskQueue、多资源槽 Worker、Scheduler
    pipeline/          # 搜索抓取、清洗、分块、决策与检索
  infra/
    gateway/           # Lane、CallContext、CallRecorder
    providers/         # ollama / llamacpp / openai_compat 适配与注册解析
    stores/            # 制品与批处理存储
    model_gateway.py   # 统一模型调用、fallback、排队与调用记录
    slot_arbiter.py    # resident / exclusive 模型槽位与 LRU
    vector_layer.py    # 路由向量层
    vector_store.py    # 向量 JSON 真相源
  db/                  # SQLAlchemy 模型、repo、会话与迁移配置
alembic/versions/      # 数据库迁移链，head=p87a2b3c4d5e6
config/                # 实际加载的 6 个 properties 文件
scripts/               # 向量烟测和特定历史迁移脚本
tests/                 # pytest 测试与临时数据库夹具
```

`config.py` 当前加载的 6 个文件是：

1. `model_anchors.properties`
2. `search.properties`
3. `task.properties`
4. `knowledge.properties`
5. `vector.properties`
6. `gateway.properties`

`models.properties` 不在当前加载列表中；模型清单以数据库注册表为准。

## 文档

完整文档入口：[../docs/README.md](../docs/README.md)。

- [部署](../docs/06-运维/部署.md)
- [监控告警](../docs/06-运维/监控告警.md)
- [故障处理](../docs/06-运维/故障处理.md)
- [API](../docs/04-接口/API.md)
