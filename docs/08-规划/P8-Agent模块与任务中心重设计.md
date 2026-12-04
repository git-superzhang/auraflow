# P8 Agent 模块与任务中心重设计

> 适用阶段：P8（Agent 能力与配置合一 + 配置 Schema 驱动前端 + 任务中心编排/插队）
> 最后更新：2026-12-03
> 对应代码版本：`2026-12-03 工作区`
> 状态：**设计提案（未实现）**
> 现行实现：见 [../03-模块/Agent编排.md](../03-模块/Agent编排.md)、[../03-模块/任务运行时.md](../03-模块/任务运行时.md)

---

## 0. 结论速览

| # | 诉求 | 结论 |
| --- | --- | --- |
| 1 | Agent 能力与 Agent 配置是否合并 | **合并**，统一为一个「Agent」模块（一个菜单、一个聚合页），内部仍分「定义层」与「配置实例层」 |
| 2 | Agent 是否前端新建 | **不新建**，Agent 只能在代码中扩展，一个 Python 包对应一个 Agent |
| 3 | 前端配置通用性 | Agent 声明 **配置 JSON Schema**，前端通用渲染，扩展 Agent 零前端改动 |
| 4 | 标准输入输出 | Agent 暴露统一契约（输入/输出 JSON Schema + 事件流），不处理业务细节 |
| 5 | 最小可调用单元 | Agent 不可直接运行，必须经任务中心（TaskService/Worker）调度 |
| 6 | 任务中心职责 | 执行 Agent + 编排（多 Agent 组合）+ 监控日志 + 队列插队 |
| 7 | 编排与可视化 | 新增轻量「编排」实体（顺序步骤 + 数据映射），任务队列可视化 + 插队 |

---

## 1. 背景与现状问题

当前系统把「Agent 能力」（`GET /api/agents` 只读注册表）与「Agent 配置」（`agent_configs` 表 + `AgentConfigView`）拆成两个独立模块、两个前端菜单，存在以下问题：

1. **概念割裂**：一个 Agent 的「能力（是什么）」与「配置（怎么跑）」本质是同一实体的两面，拆开导致用户要在两个页面之间切换。
2. **配置不通用**：`agent_configs` 用散落的自由 JSON（`defaults_json` / `model_overrides_json` / `dataset_default`），前端 `AgentConfigView` 是固定字段 + 两个 JSON textarea；`AgentLauncher.vue` 更是硬编码了 5 个批处理 Agent 的字段 schema——**每新增一个 Agent 都必须改前端**。
3. **无编排**：任务只能绑定单个 Agent，无法组合多个 Agent 完成一条业务链（如「抓取 → 清洗 → 标注 → 汇总」）。
4. **队列不可视/不可插队**：任务队列只有内存 PriorityQueue，无快照接口；任务层无插队能力（Lane 层已有插队，任务层缺失）。

本方案在不违反既有硬约束（不引入消息队列 / Redis / LangChain / 流程引擎，单进程 asyncio）的前提下，解决上述四点。

---

## 2. 功能需求

1. **模块合并**：将「Agent 能力」与「Agent 配置」合并为单一「Agent」模块，提供统一入口。
2. **代码即定义**：Agent 不可在前端新建，只能通过新增 Python 包扩展；一个包承载该 Agent 的全部代码、Prompt、配置 Schema 与默认值。
3. **配置 Schema 驱动**：每个 Agent 声明自己的配置 Schema（JSON Schema），前端据此通用渲染表单；新增 Agent 无需改动前端。
4. **标准输入输出**：每个 Agent 暴露统一的输入/输出 JSON Schema 与运行事件协议，不处理调度、排队、重试、日志、产物等业务细节。
5. **最小可调用单元**：Agent 是运行时可调度的最小单元，不具备独立 HTTP 入口，只能被任务中心调用。
6. **任务中心**：负责执行 Agent、编排多 Agent 业务链、展示监控日志。
7. **任务编排**：任务中心支持新建任务并编排具体业务（多 Agent 顺序组合 + 数据映射 + 条件跳过）。
8. **可视化与插队**：可视化监控任务队列，支持优先级调整 / 插队。

---

## 3. 总体设计决策

### 3.1 合并「Agent 能力」与「Agent 配置」为单一模块

**结论：合并。**

一个 Agent 统一建模为两层：

```
Agent（模块）
 ├─ 定义层（代码包，只读）   : AgentManifest（能力元数据 + 输入/输出 Schema + 配置 Schema）
 └─ 参数化层（数据库，可增删改）: 0..N 个 AgentConfig（运行时参数实例）
```

前端由两个菜单收敛为一个「Agent」菜单：左侧 Agent 列表（来自注册表），右侧 Tab 展示「概览 / 输入输出 Schema / 配置实例 / 运行记录」。合并的是**导航与数据归属**，代码层仍保持「注册表（定义）— 配置实例存储（参数）」分层，不破坏现有依赖规则。

### 3.2 Agent = 代码包，前端不提供「新建」

- Agent 只能在代码中新增：`app/domain/agents/<agent_name>/` 一个目录一个 Agent。
- 启动时注册表扫描子包，读取模块级 `MANIFEST`（即 `AgentSpec` 的扩展）与 `create_agent` 工厂，一次性 discover，非热加载。
- 前端**移除任何「新建 Agent」入口**；保留「新建配置实例」，因为配置实例是「参数化」，不是「定义」。
- 外部 HTTP Agent（原 `http_agent`）与 entry point 包仍受支持，但都归入「内置适配 Agent」：`http_agent` 作为唯一内置 Agent，通过**配置实例**的 `params.endpoint` 指向不同远端服务，不再表现为「运行时新建 Agent」。

### 3.3 配置 Schema 驱动前端通用表单（核心）

每个 Agent 的 `AgentManifest` 新增 `config_schema`（JSON Schema，描述 `params` 对象）与 `config_defaults`。前端从 `GET /api/agents/{id}` 取到 `config_schema` 后，用**通用 JSON Schema 表单渲染器**动态生成表单；提交时整体作为 `params` 落库并由后端做 Schema 校验。

- AgentA 只需一个智能体 → `config_schema` 只含一个模型角色字段。
- AgentB 需要多个智能体 → `config_schema` 含模型角色数组 / 对象映射字段。

两者前端零差异，差异完全由 `config_schema` 表达。

### 3.4 标准输入输出契约（开放接口）

Agent 的统一契约（Agent Card 形态，对齐 A2A / MCP 的「声明式能力」思路）：

```
输入  : input JSON（由 input_schema 描述）
输出  : output JSON（由 output_schema 描述）+ 运行事件流
执行  : validate_input(dict) -> InputModel
        plan(InputModel) -> Plan
        run(InputModel, RunContext) -> OutputModel   # 或 run_stream
```

Agent 不负责调度 / 排队 / 重试 / 日志 / 产物存储——这些由运行时统一托管，是「不处理业务细节」的具体落地。

### 3.5 最小可调用单元 + 运行时托管

- Agent 暴露 `BaseAgent` 接口，但**不提供独立 HTTP 端点**，统一由 Worker 实例化调用。
- 后台类 Agent 经 `TaskQueue` 调度；交互类 Agent（`general_chat`）走实时通道（Lane interactive 优先级），但共享同一套事件/日志体系，且在任务中心统一可观测。

### 3.6 任务中心：执行 + 编排 + 监控 + 插队

任务中心承载四类职责，见 §7。

---

## 4. 模块划分

```
app/domain/agents/
├── _sdk/                      # SDK：基类 / 契约 / 注册表 / BatchRunner / Skill（保持 Agent 不 import FastAPI/SQLAlchemy）
│   ├── base.py                # BaseAgent / AgentSpec(→AgentManifest) / AgentDeps / RunContext
│   ├── registry.py            # 子包扫描 + 注册 + 实例化
│   └── ...
├── general_chat/              # 一个 Agent 一个包
│   ├── __init__.py            # MANIFEST / create_agent 导出
│   ├── agent.py               # 输入/输出 Pydantic + run/plan/validate_input
│   ├── config.py              # config_schema + config_defaults
│   └── prompts.py             # 该 Agent 专属 Prompt（可选）
├── web_search/
├── batch_label/
├── http_agent/                # 外部 HTTP 适配（唯一通用适配 Agent）
└── ...

app/domain/runtime/            # 任务运行时（任务中心）
├── task_queue.py              # 优先级队列 + snapshot() 快照
├── worker.py                  # 多槽 Worker + Orchestrator（编排执行）
├── scheduler.py               # 定时调度
└── orchestrator.py            # 编排执行器（新增）

app/services/task.py           # TaskService（创建/查询/取消/插队）
app/api/routes/agents.py       # Agent 列表/详情（含 config_schema）
app/api/routes/tasks.py        # 任务 / 队列 / 插队
app/api/routes/workflows.py    # 编排 CRUD（新增）
```

依赖规则保持不变：`_sdk` 与各 Agent 包不 import FastAPI / SQLAlchemy；`domain/runtime` 与 `services` 才触达 DB。

---

## 5. Agent 包结构与契约

### 5.1 目录约定

一个 Agent = `app/domain/agents/<agent_name>/` 目录，目录内：

| 文件 | 职责 | 必选 |
| --- | --- | --- |
| `__init__.py` | 导出 `MANIFEST` 与 `create_agent` | 是 |
| `agent.py` | `BaseAgent` 子类 + 输入/输出 Pydantic 模型 | 是 |
| `config.py` | `config_schema`（JSON Schema）+ `config_defaults` | 是 |
| `prompts.py` | 该 Agent 专属 Prompt 常量 | 否 |
| 其他 | 该 Agent 私有的辅助模块 | 否 |

### 5.2 AgentManifest（扩展 AgentSpec）

在现有 `AgentSpec` 基础上新增两个字段：

```python
class AgentManifest(AgentSpec):
    config_schema: dict = Field(default_factory=dict)   # 描述 params 的 JSON Schema
    config_defaults: dict = Field(default_factory=dict) # params 默认值
    category: str = "batch"                             # chat / batch / system / adapter
```

保留现有字段：`name/version/description/input_schema/output_schema/execution_mode/default_model_profile/resource_class/supports_batch/roles_used/provider/min_interval_s`。

### 5.3 注册与发现

`registry.discover()` 改为扫描 `app/domain/agents/*/`（含 `__init__.py` 的包），读取模块级 `MANIFEST` / `create_agent`。启动时一次，非热加载；重复 `name` 直接报错。

```python
# app/domain/agents/web_search/__init__.py
from app.domain.agents.web_search.agent import WebSearchAgent
from app.domain.agents.web_search.config import CONFIG_SCHEMA, CONFIG_DEFAULTS

MANIFEST = AgentManifest(
    name="web_search", version="0.1.0", category="batch",
    input_schema=WebSearchInput, output_schema=WebSearchOutput,
    execution_mode=ExecutionMode.ASYNC, resource_class=ResourceClass.IO,
    supports_batch=True, provider="builtin",
    config_schema=CONFIG_SCHEMA, config_defaults=CONFIG_DEFAULTS,
)
create_agent = WebSearchAgent
```

---

## 6. 配置 Schema 与前端通用表单

### 6.1 统一配置实例模型

`agent_configs` 表收敛为：**通用执行参数** + **业务参数 `params`**（由 `config_schema` 描述）。

| 字段 | 类型 | 说明 |
| --- | --- | --- |
| `id` / `key` / `name` | — | 标识 |
| `agent_id` | — | 关联 Agent |
| `enabled` | bool | 启停 |
| `tier` / `priority` / `timeout_s` | — | 通用执行参数（所有 Agent 一致，前端固定渲染） |
| `model_overrides_json` | JSON | 模型角色 → registry key 覆盖（系统级通用字段，保留） |
| `params_json` | JSON | **业务参数**，由 `config_schema` 校验，前端 Schema 驱动渲染 |
| `schedule_json` | JSON | 定时（可选） |

移除 `defaults_json` / `dataset_default` 等散落字段，业务参数统一收敛到 `params_json`。

### 6.2 配置 Schema 示例

```json
{
  "$schema": "https://json-schema.org/draft/2020-12/schema",
  "type": "object",
  "properties": {
    "max_rounds": { "type": "integer", "minimum": 1, "maximum": 3, "default": 1 },
    "synthesize": { "type": "boolean", "default": true },
    "roles": {
      "type": "array", "items": { "type": "string", "enum": ["general", "reasoning"] },
      "title": "合成使用的模型角色", "description": "可多选，用于联网合成"
    }
  },
  "required": ["roles"]
}
```

多智能体 Agent（AgentB）示例：`roles` 为一个对象映射 `{"judge": "...", "writer": "..."}`，同样只是 Schema 差异。

### 6.3 前端通用渲染

前端引入轻量 JSON Schema 表单（基于 naive-ui 封装，或 `@lljj/vue-json-schema-form`），仅支持本项目需要的有限 widget 集合：

| Schema 类型 | 渲染组件 | UI 提示（`x-` 扩展） |
| --- | --- | --- |
| string + enum | NSelect / NRadioGroup | `x-widget: "select"` |
| string | NInput / textarea | `x-widget: "textarea"` |
| integer / number | NInputNumber | `x-min` / `x-max` |
| boolean | NSwitch | — |
| array（string） | 标签输入 | `x-widget: "tags"` |
| array / object | 嵌套表单 | — |

**扩展 Agent 的代价 = 只改代码包里的 `config.py`，前端零改动。** 现有 `AgentLauncher.vue` 的硬编码 schema 表删除，改为统一读取 `config_schema`。

---

## 7. 任务中心与编排

### 7.1 任务中心职责边界

```
任务中心
 ├─ 执行   : TaskService.create → TaskQueue → MultiSlotWorker → Agent
 ├─ 编排   : Orchestrator 按 Workflow 定义串联多个 Agent
 ├─ 监控   : run/steps/model_call_log 统一展示（复用现有 SSE 事件流）
 └─ 插队   : 队列快照 + 优先级调整 / 移到队首
```

### 7.2 编排（轻量，不引入流程引擎）

引入「编排」实体 `workflows` / `workflow_steps`，**仅支持顺序步骤 + 条件跳过 + 数据映射**，不做并行 / 复杂 DAG / 循环（符合「不引入流程引擎」约束），但保留接口扩展位。

**数据模型：**

```
workflows(id, name, description, enabled, created_at, updated_at)
workflow_steps(id, workflow_id, seq, agent_id, config_id?, 
               condition?,           # JSON：满足才执行（如 {"$.prev.output.ok": true}）
               input_map,            # JSON：本步输入字段 ← 上游数据取值
               created_at)
```

`input_map` 使用 JSONPath 引用上游数据源：

```json
{ "queries": "$.input.queries", "role": "$.steps.0.output.role" }
```

数据上下文：`$.input`（编排入参）+ `$.steps.<seq>.output`（上游输出）。

**执行语义：** `Orchestrator.run(workflow_id, input)` 顺序遍历 steps，每步调用 `TaskService.create`（复用现有 tasks/runs/steps 记账），等待该步完成 → 取 `output` → 注入下一步 `input_map` → 继续；任一步失败则整链标记失败（可配置「失败即停 / 继续」）。

### 7.3 任务队列可视化与插队

| 能力 | 现状 | 本方案 |
| --- | --- | --- |
| 队列快照 | 无（只有 `qsize()`） | `TaskQueue.snapshot()` 返回有序条目：task_id / agent_id / config / tier / priority / 入队时间 / 预估等待 |
| 插队 | 无（Lane 层已有） | `POST /api/tasks/{id}/jump` 将任务临时提升到当前 tier 最高优先级；可选「取消队首低优先级在途任务」 |
| 优先级调整 | 无 | `PATCH /api/tasks/{id}` 修改 priority 并重排队列 |

实现要点（沿用 Lane 插队经验，见项目 lessons）：插队需同步处理「队首快路径取消监听」「waiting 条目在真正获得并发槽后再出队」「semaphore 阻塞期间监听取消信号」三个问题，避免取消无响应 / 队列状态不一致。

---

## 8. 数据模型变更

| 表 | 变更 | 说明 |
| --- | --- | --- |
| `agent_configs` | 增 `params_json`，删 `defaults_json` / `dataset_default` | 业务参数收敛，保留 `model_overrides_json` 作为系统级模型覆盖 |
| `workflows` | **新增** | 编排定义 |
| `workflow_steps` | **新增** | 编排步骤（agent_id / config_id / condition / input_map / seq） |
| `tasks` | 增 `workflow_id`、`step_seq`（可空） | 关联编排，单 Agent 任务仍为 NULL |
| 其他 | 不变 | `tasks/runs/steps/checkpoints/artifacts/batch_items` 仅增列不删列 |

全部通过 Alembic 迁移脚本创建，SQLite 保持唯一真相源。

---

## 9. 接口定义

### 9.1 Agent（合并后）

| 方法 | 端点 | 说明 |
| --- | --- | --- |
| GET | `/api/agents` | Agent 列表（含 category / config_schema 摘要） |
| GET | `/api/agents/{id}` | 详情（含 config_schema / config_defaults / input / output Schema） |
| GET | `/api/agents/{id}/configs` | 该 Agent 的配置实例列表 |
| POST | `/api/agents/{id}/configs` | 新建配置实例（body.params 过 config_schema 校验） |
| PUT | `/api/agents/{id}/configs/{config_id}` | 更新配置实例 |
| DELETE | `/api/agents/{id}/configs/{config_id}` | 删除（有非终态任务则 409） |
| POST | `/api/agents/{id}/configs/{config_id}/launch` | 按配置实例启动单 Agent 任务 |

> 原 `POST /api/agent-configs` / `DELETE /api/agent-configs/{id}` 迁移到 `configs` 子资源，保留别名以兼容旧调用。

### 9.2 任务中心

| 方法 | 端点 | 说明 |
| --- | --- | --- |
| POST | `/api/tasks` | 创建任务（单 Agent：`agent_id + input`；编排：`workflow_id + input`） |
| GET | `/api/tasks` | 分页列表（status/agent_id/tier 过滤） |
| GET | `/api/tasks/queue` | 队列快照（可视化） |
| GET | `/api/tasks/{id}` | 详情（runs / steps） |
| GET | `/api/tasks/{id}/events` | SSE 事件流（Last-Event-ID 重放） |
| POST | `/api/tasks/{id}/cancel` | 取消 |
| POST | `/api/tasks/{id}/jump` | 插队（移到当前 tier 队首） |
| PATCH | `/api/tasks/{id}` | 调整 priority 并重排 |

### 9.3 编排

| 方法 | 端点 | 说明 |
| --- | --- | --- |
| GET/POST | `/api/workflows` | 编排列表 / 新建 |
| GET/PUT/DELETE | `/api/workflows/{id}` | 详情 / 更新 / 删除 |
| POST | `/api/workflows/{id}/run` | 运行编排（返回 task_id） |

---

## 10. 业务流程

### 10.1 单 Agent 任务（现状，微调）

```
前端配置页 → POST /api/agents/{id}/configs  (params 过 Schema 校验)
          → POST .../launch → TaskService.create → TaskQueue.enqueue
          → MultiSlotWorker 按 resource_class 取任务 → Agent.run
          → 事件流 run_started / step_progress / run_completed → 前端监控
```

### 10.2 编排任务（新增）

```
前端编排页 → 定义 workflow(step1=web_search, step2=batch_label, step3=doc_digest)
          → POST /api/workflows/{id}/run
          → Orchestrator 顺序执行各 step（每步 = 创建 task → 等待 → 取 output → 映射到下一步）
          → 整链结束 → 前端监控展示每个 step 的 run 时间线
```

### 10.3 插队（新增）

```
前端队列快照 → POST /api/tasks/{id}/jump
          → TaskQueue 将任务提升为当前 tier 最高优先级
          → 可选取消队首低优先级在途任务（复用 Lane 语义）
          → 快照实时刷新
```

---

## 11. 实现细节与迁移路径

1. **SDK 化改造**：把 `base.py` 的 `AgentSpec` 扩展为 `AgentManifest`（增 `config_schema/config_defaults/category`），保持向后兼容（`config_schema` 默认空 dict）。
2. **包目录迁移**：将现有 11 个 `*_agent.py` 逐一迁入 `<name>/` 子包（`__init__.py` 导出 `MANIFEST/create_agent`，`config.py` 声明 Schema）。registry 扫描逻辑从 `*_agent.py` 改为子包。
3. **配置表迁移**：`agent_configs` 增 `params_json`；将现有 `defaults_json` 数据迁移为 `params_json`（Alembic 数据迁移脚本）；`model_overrides_json` 保留。
4. **前端通用表单**：删除 `AgentLauncher.vue` 硬编码 schema；新增 `JsonSchemaForm` 组件（naive-ui 封装）；`AgentsView` 与 `AgentConfigView` 合并为单一 `AgentsView`（Tab：概览 / Schema / 配置 / 运行记录）。
5. **编排**：新增 `workflows` / `workflow_steps` 表（Alembic）；`orchestrator.py` 复用 `TaskService.create` 与现有 runs/steps 记账。
6. **队列插队**：`TaskQueue` 增 `snapshot()` 与 `jump()`；`tasks` 路由增 `jump` / `PATCH` 端点；前端队列页实时轮询快照。
7. **测试**：新增 `config_schema` 校验、编排执行、插队三个方向的用例，维持既有 200+ 用例不回归。

---

## 12. 社区实践对照

| 社区实践 | 借鉴点 | 本项目落点 |
| --- | --- | --- |
| A2A Agent Card | Agent 自描述清单（能力、输入/输出 Schema、技能） | `AgentManifest`（§5.2） |
| MCP Tool | 标准输入输出、Schema 驱动 | `BaseAgent` + 输入/输出 JSON Schema（§5） |
| react-jsonschema-form / formily | JSON Schema → 表单动态渲染 | 配置 Schema 驱动前端通用表单（§6） |
| Temporal / Dramatiq | 持久队列 + 优先级 + 插队 | 任务队列 `snapshot()` + `jump()`（§7.3，自行轻量实现） |
| n8n / LangGraph（Node 编排） | 多节点组合、数据映射 | 轻量 `workflows/steps` 顺序编排（§7.2，不引入引擎） |

---

## 13. 非目标与风险

**非目标**（延续 P7 约束）：
- 不引入消息队列 / Redis / Kafka / Celery / LangChain / Temporal。
- 不做并行 / 复杂 DAG / 循环编排（仅顺序 + 条件 + 数据映射）。
- 不做多租户 / 审批流 / 配额计费。
- 不做 Agent 热加载（代码扩展后需重启进程生效）。

**风险与对策**：

| 风险 | 对策 |
| --- | --- |
| 现有 11 个 Agent 迁入子包的工作量与回归 | 分步迁移，保留旧扁平发现逻辑一段过渡期，用例全量回归 |
| JSON Schema 表单渲染的 widget 覆盖不足 | 只支持本项目最小 widget 集合，超出时降级为 JSON 编辑器 |
| 编排失败难以定位 | 每步复用 runs/steps 记账，失败步骤单独标记 error_type |
| 插队导致队列状态不一致 | 复用 Lane 插队三原则（取消监听 / 出队时机 / semaphore 阻塞期监听取消） |
