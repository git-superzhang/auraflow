# Agent 编排

> 更新时间：2026-12-03 · 依据：当前工作区实现。

## 1. 两层概念

AuraFlow 当前有两个容易混淆的层次：

1. **Agent**：代码包声明的可执行单元，负责输入校验、计划、单次运行或批量逐项处理；
2. **Workflow**：数据库中的顺序步骤定义，每步调用一个 Agent 或执行内联 Python，由 `Orchestrator` 串联。

Agent 不是从前端动态上传的插件，Workflow 也不是 DAG 或通用流程引擎。当前没有并行分支、环形依赖、人工审批节点、暂停后从任意 WorkflowStep 恢复等能力。

相关架构见 [总体架构](../02-架构/总体架构.md)，任务台账见任务运行时文档。

## 2. 内建注册表与 SDK

`create_registry()` 在 FastAPI 启动时扫描一次 `app/domain/agents/`：

- 跳过 `_sdk` 等下划线开头的内部包；
- 导入每个子包，读取模块级 `MANIFEST` 和 `create_agent`；
- 以 `MANIFEST.name` 注册，重复名称报错；
- 不热加载，新增或修改代码后需重启进程。

`AgentManifest` 继承 `AgentSpec`，主要声明：

- `name`、`version`、`description`、`category`；
- `input_schema`、`output_schema`；
- `execution_mode`、`resource_class`、`resource_level`；
- `default_model_profile`、`roles_used`、`supports_batch`；
- `config_schema`、`config_defaults`，供配置实例表单和校验使用。

`BaseAgent` 约定：

```text
validate_input(payload) -> Pydantic 输入模型
plan(payload)           -> Plan(steps=[StepPlan(...)])
run(payload, ctx)       -> Pydantic 输出模型
run_stream(...)         -> 默认把 run 结果包装成单个完成事件
```

`RunContext` 提供取消标志、事件发射和 checkpoint；聊天消息使用 `scope=message`，后台 Run 默认使用 `scope=run`。Agent 只依赖 SDK 中的 Protocol 和 Pydantic，不直接 import FastAPI；但部分具体 Agent 会在函数内部访问 SQLAlchemy/repo，因此“完全不依赖数据库”只适用于 SDK 抽象边界，不是所有内建实现的实际限制。

当前可发现的 Agent 包括：

| Agent | 作用 |
| --- | --- |
| `general_chat` | 对话直答、路由判定、按需联网、证据合成与可选 Prompt 版本绑定 |
| `tool_chat` | 显式授权的 HTTP 工具多轮循环；默认无工具，受服务端权限、预算和审计约束 |
| `document` | 知识库文件提取、摘要/标签、分块、Embedding 和落库 |
| `web_search` | 对查询列表执行联网搜索并可逐条合成回答 |
| `batch_label` | 批量标签 |
| `batch_translate` | 批量翻译 |
| `doc_digest` | 文档摘要 |
| `prompt_lab` | 多 Prompt 变体实验 |
| `model_benchmark` | 对注册模型执行固定 Prompt 基准测试 |
| `reindex_vectors` | 重嵌知识库 chunks |
| `web_archive` | 网页归档类任务 |
| `http_agent` | 调用外部 HTTP 服务的适配器 |

以 `/api/agents` 实际发现结果为准。旧字段 `default_model_profile`、`allow_cloud` 仍出现在清单和 API 中，但不应据此认为存在统一的模型选择或云开关；各 Agent 在运行时读取的配置并不完全一致。

## 3. AgentDeps 与配置实例

启动时构造一次 `AgentDeps`，注入：

- `model_gateway`、`router_service`；
- `search_service`、`embedding_service`；
- `event_emitter`、`checkpoint_store`、`document_store`；
- 可选的 `artifact_store`、`tool_runner`、fetch/clean/chunk/retrieval 服务。

当前主装配没有给 `artifact_store` 和 `tool_runner` 赋值。批处理辅助基类会自行创建 `BatchStore` 和 `FileArtifactStore`；`document` 使用已注入的 `DbDocumentStore` 和 `EmbeddingService`。

Agent 配置实例存于 `agent_configs` 表：

- `params_json` 是当前业务参数真相源；
- `config_schema` 支持 object、string、integer、number、boolean、array、required、enum、范围、minItems、additionalProperties 等最小校验集合；
- 创建时合并 Agent 的 `config_defaults`、请求中的旧 `defaults_json` 和 `params`；
- 更新 `params` 时按当前清单重新校验；
- `model_overrides_json`、`schedule_json`、tier、priority、timeout 等字段仍保留并可通过 API 更新。

配置实例是可复用的参数集合，不是独立 Agent 代码。旧 `schedule_json` 不是当前 Cron 调度的真相源；周期计划请使用独立 `/api/schedules` 资源，启动时由 `ScheduleService.load_active()` 恢复。WorkflowStep 可通过 `config_id` 引用同 Agent 的配置，执行时读取其 `params_json`；若为空，当前代码回退读取旧 `defaults_json`。

`GET /api/agents/{id}` 返回输入/输出 Schema 和配置 Schema；`GET /api/agents/{id}/configs`、`/api/agent-configs` 提供配置查询，创建、更新、删除分别使用 POST、PUT、DELETE。删除时若存在非终态关联任务会返回 409。

## 4. 模型覆盖的真实边界

模型选择有三条不同路径：

1. 对话页由 `GeneralChatAgent` 读取 `payload.model` 或 `settings.model.chat.primary`；
2. 文档摘要/标签和部分批处理 Agent 直接读取 `fast`、`general`、`embedding` 等运行时锚点，或使用输入中的 `model`；
3. `CallContext.model_overrides` 可让 `ModelGateway._anchor_keys()` 把指定 target 替换为单个 registry key。

WorkflowStep 的 `model_overrides` 由 Orchestrator 传给 TaskService，经 Task/Run 进入 Worker 的 `CallContext`；恢复 Run 时复制原覆盖。它能约束经过 Gateway 的同名角色调用，但不能覆盖 Agent 显式读取的 `payload.model` 或绕过 Gateway 的 HTTP 请求。AgentConfig 上的覆盖字段是否在所有创建入口自动合并，应以具体 TaskService 调用为准，不能仅凭配置表字段认定已生效。

Prompt 版本已在 `general_chat` 与显式 `tool_chat` 接通：请求可传可选 `prompt_id/prompt_version`，执行时读取 `prompt_versions` 快照，并把实际 ID/版本绑定到 Task；未指定版本时取该 Prompt 最新版本，指定不存在的版本返回 404。请求不能注入模板正文。其他 Agent 尚未统一接入，`prompt_lab` 仍使用自己的候选模板，因此不能宣称所有 Agent 都支持 Prompt 版本执行绑定。

## 5. WebSearchSkill

`WebSearchSkill` 是 `general_chat` 与 `web_search` 共用的联网能力封装，串联：

```text
SearXNG → 并发抓取 → 正文清洗 → 文本分块
        → 字符 bigram BM25 → Top-K → 证据校验
```

它从运行时 `search` 配置读取参数，也允许注入搜索 Provider、抓取/清洗/分块/召回实现。`general_chat` 未显式提供 SearXNG 地址时使用主装配的全局搜索服务；`web_search` Agent 则要求输入或配置实例提供 `searxng_base_url`，并自行创建 Provider。

返回 `WebSearchResult`，包含 Evidence、引用、调试步骤、降级标志和轮次。网页 chunk 只在当轮使用，不写入知识库或向量样本库。详细参数和失败行为见搜索管线文档。

## 6. 内置 HTTP 外部供给

`http_agent` 是真实存在的内置适配器，但边界很窄：

- 输入/配置为 `endpoint`、可选 `auth_token`、`payload`、`timeout_s`；
- 必须提供 `endpoint`，否则报 `ConfigMissingError`；
- 向该 URL 发送一次 POST，JSON body 为 `payload`；
- 有 token 时发送 `Authorization: Bearer <token>`；
- 响应是 JSON 时放入 `result`，否则放入 `{"text": ...}`；
- HTTP 非 2xx 不会抛出，而是返回 `status=error` 和响应内容；网络异常才进入任务失败路径。

它不是“从远端动态发现并安装 Agent”的供给系统，也没有统一的远端 Agent 协议、签名验证、重试或流式转发。`provider=http` 只是该适配器的清单字段。

## 7. Workflow 数据模型与执行

`workflows` 保存 key、名称、enabled、`on_failure=stop|continue` 和总 `timeout_s`，默认总超时 1800 秒。`workflow_steps` 按 `seq` 唯一排序，主要字段：

| 字段 | 含义 |
| --- | --- |
| `step_type` | `agent` 或 `python` |
| `agent_id` / `code` | Agent 标识或 Python 源码 |
| `config_id` | 同 Agent 的配置实例 |
| `condition_json` | 路径到期望值的对象，全部相等才执行 |
| `input_map_json` | 本步输入字段到路径或字面量的映射 |
| `params_json` | 步骤业务参数，覆盖配置实例同名参数 |
| `model_overrides_json` | 步骤模型覆盖，经 Task/Run/CallContext 作用于 Gateway；边界见上文 |

`WorkflowRun` 保存编排输入、状态、`steps_json`、错误和起止时间；删除 Workflow 不会通过外键级联删除历史 Run。

执行过程：

1. `POST /api/workflows/{id}/run` 或带 `workflow_id` 的 `/api/tasks` 创建 running 的 WorkflowRun，并通过 `asyncio.create_task` 启动链；接口立即返回。
2. Orchestrator 初始化上下文：`input`、`steps`、`prev_output`。
3. 按 seq 顺序处理步骤。condition 不满足时记录 `skipped`，不创建 Task。
4. Agent 步骤合并“配置实例 params → 步骤 params → input_map 非 None 映射值”，创建普通 background Task。
5. 每 0.5 秒轮询 Task；成功后读取最新 Run 的 output，写入独立 `workflow_step_runs` 和 `steps_json`，并更新 `prev_output`，供后续映射。
6. 失败、取消或超时根据 `on_failure` 决定停止或继续；取消始终传播并停止，`continue` 仅适用于普通失败/超时。
7. 每次状态变化都更新 WorkflowRun；最终状态为 `completed`、`failed` 或 `cancelled`。公共 `/v1` 将内部 `completed` 映射为 `succeeded`。
8. WorkflowRun 也有 `current_step_seq`、lease owner/过期时间、心跳和 `cancel_requested`；步骤记录含 attempt、task_id、input/output、错误和起止时间。可通过 `GET /api/workflow-runs/{id}/diagnose` 检查链与子 Task/Run 的状态不一致。

数据路径支持：

- `$.input.foo`
- `$.steps.0.output.foo`，其中 `0` 是步骤 seq 的字符串键；
- `$.prev.output.foo`，并兼容简写 `$.prev.foo`。

未配置 `input_map` 时，首步透传整个编排输入，后续步骤透传上一步输出；非 dict 输出不会自动展开。路径缺失返回 `None`，映射时会丢弃值为 `None` 的字段。

## 8. Python 步骤的安全边界

Python 步骤由 `app/services/python_step.py` 在独立子进程中执行，子进程内仍使用 `exec(compile(...))`：

- 可用变量为 `input`、`steps`、`prev`、`result`；其中 `steps` 是“步骤 seq → 该步 output”的字典，`prev` 是上一步成功输出；
- 用户代码通过给 `result` 赋值产出字典；非 dict 会包装为 `{"result": value}`；
- 默认超时 30 秒，可由工作流步骤超时配置与整链超时共同收窄；超时会终止子进程并记录 timeout/failed；
- 结果 JSON 和输出大小限制为 1 MB；
- 子进程仍继承后端用户权限，没有独立 CPU、内存、文件系统、网络或 import 沙箱；
- **它不是不可信代码沙箱，明确允许标准库和项目模块。**

因此只能允许可信管理员创建、修改或运行包含 Python 步骤的 Workflow，绝不能把不可信用户输入当作代码执行，也不能将该能力开放给未授权租户。部署时应把后端进程权限、可访问密钥和挂载目录视为这段代码的实际权限边界。

Workflow 管理路由已在 `APIRouter` 上统一挂载 `require_user`；公共 `/v1` 创建/查询/取消使用 API Key、Agent/Workflow 白名单和 Run 归属校验，不接受管理员 JWT 作为机器调用凭据。

## 9. 启动恢复、失败重试与运维

- 服务启动时把遗留 `running` WorkflowRun 原子标记为 failed/interrupted 语义的可诊断失败，保留已完成步骤输出和仍在运行的子 Task 列表，不会假装父链已自动续跑；
- 遗留子 Task 仍由任务运行时按 checkpoint/批处理台账和租约恢复，因此可能出现“父链已失败、子任务稍后完成”，可用 diagnose 接口定位；
- Orchestrator 心跳丢失后会取消当前本地链，避免旧实例继续创建步骤；终态写入带 lease owner 条件；
- 失败后可调用 retry：创建新的 WorkflowRun，从首个 failed/timeout/cancelled 步骤开始，复用此前 succeeded/skipped 步骤输出，不重复创建已完成 Agent 子 Task；
- 取消会写 `cancel_requested`、传播到当前子 Task 并停止后续步骤；无主链时根据活动子 Task 决定直接终态或保持可诊断的 cancelling；
- 修改或删除 Workflow 不影响已经创建的 WorkflowRun 行，但正在执行的链持有启动时的 steps 对象，不能假定编辑会热更新当前运行；
- 管理端通过 `/api/workflows/{id}/runs`、单 Run 查询和步骤记录查看状态；公共 Runs 支持 SSE 游标。子任务内部事件使用 `/api/tasks/{task_id}/events`。

接口索引见 API 文档，故障排查见故障处理文档。
