# Agent 编排

> 更新时间：2026-12-04
>
> 依据：`backend/app/domain/agents/`、`backend/app/services/orchestrator.py`、`python_step.py`、`schedule.py` 及 Workflow/Run 路由。

## 1. 三个不同概念

1. **Agent**：代码包声明的可执行单元，负责输入校验、计划、单次运行或批量逐项处理。
2. **AgentConfig**：某个 Agent 的可复用参数、模型覆盖、优先级/超时等配置实例，不是新的 Agent 代码。
3. **Workflow**：数据库中的顺序步骤定义；每步调用一个 Agent 或执行内联 Python，由 `Orchestrator` 串联。

Agent 不能从前端动态上传，Workflow 也不是 DAG 或通用流程引擎。当前没有并行分支、环形依赖、人工审批节点、任意位置暂停恢复或跨工作流事务。

相关文档：[总体架构](../02-架构/总体架构.md)、[任务运行时](任务运行时.md)、[搜索管线](搜索管线.md)。

## 2. 内建注册与 SDK 边界

`create_registry()` 在应用启动时扫描一次 `app/domain/agents/`：

- 跳过 `_sdk` 等下划线开头的内部包；
- 导入子包并读取模块级 `MANIFEST` 和 `create_agent`；
- 以 `MANIFEST.name` 注册，重名报错；
- 不热加载，新增或修改代码后需重启。

`AgentManifest` 主要声明 name/version/description/category、输入输出 Schema、execution_mode、resource_class/resource_level、default_model_profile、roles_used、supports_batch，以及 config_schema/config_defaults。

`BaseAgent` 的主要约定为：

```text
validate_input(payload) -> Pydantic 输入模型
plan(payload)           -> Plan(steps=[StepPlan(...)])
run(payload, ctx)       -> Pydantic 输出模型
run_stream(...)         -> 默认把 run 结果包装成单个完成事件
```

`RunContext` 提供取消标志、事件发射和 checkpoint。后台 Run 默认使用 scope=run，Chat 消息使用 scope=message。SDK 抽象不导入 FastAPI 路由；但部分具体 Agent 会在函数内部访问 SQLAlchemy/repo，因此“完全不依赖数据库”只适用于协议边界，不是所有内建实现的实际限制。

当前代码目录中的 Agent：

| Agent | 作用 |
| --- | --- |
| `general_chat` | 对话直答、路由判定、按需联网、证据合成与可选 Prompt 版本绑定 |
| `tool_chat` | 显式授权的 HTTP 工具多轮循环；默认无工具，受服务端权限、预算和审计约束 |
| `document` | 知识库文件提取、摘要/标签、分块、Embedding 和落库 |
| `web_search` | 对查询列表执行联网搜索并可逐条合成回答 |
| `batch_label` / `batch_translate` | 批量标签与翻译 |
| `doc_digest` | 文档摘要 |
| `prompt_lab` | 多 Prompt 变体实验 |
| `model_benchmark` | 对注册模型执行固定 Prompt 基准测试 |
| `reindex_vectors` | 全量重嵌知识库 chunks |
| `web_archive` | 网页归档类任务 |
| `http_agent` | 调用外部 HTTP 服务的窄边界适配器 |

实际可见名称、版本、Schema 和能力以 `GET /api/agents`、`GET /api/agents/{id}` 为准。旧字段 `default_model_profile`、`allow_cloud` 仍可能出现在清单/API 中，但不代表存在统一模型选择或云开关；各 Agent 读取配置的方式并不完全一致。

## 3. AgentDeps 与配置实例

### 3.1 依赖装配

启动时构造一次 `AgentDeps`，注入：

- `model_gateway`、`router_service`；
- `search_service`、`embedding_service`；
- `event_emitter`、`checkpoint_store`、`document_store`；
- 按需的 artifact_store、tool_runner、fetch/clean/chunk/retrieval 等能力。

当前主装配没有给 `artifact_store` 和 `tool_runner` 赋值。批处理辅助基类会自行创建 BatchStore 和 FileArtifactStore；`document` 使用已注入的 DbDocumentStore 与 EmbeddingService。不能仅凭 AgentDeps 类型声明认定所有可选依赖均已在生产装配中启用。

### 3.2 AgentConfig

`agent_configs` 表保存可复用实例：

- `params_json` 是当前业务参数真相源；为空时 TaskService/Orchestrator 回退旧 `defaults_json`。
- `config_schema` 支持 object、string、integer、number、boolean、array、required、enum、范围、minItems、additionalProperties 等最小校验集合。
- 创建时合并 Agent `config_defaults`、请求中的旧 `defaults_json` 和 `params`；更新 params 时按当前清单重新校验。
- `model_overrides_json`、tier、priority、timeout、schedule_json 等字段保留并可通过 API 更新。

从 Task 创建入口传 `config_id` 时，TaskService 会校验归属并合并参数、tier、timeout、priority 和模型覆盖。Workflow Agent 步骤则读取 `step.config_id`，再合并步骤 params 与 input_map；它不经过 TaskService 的 config_id 分支，因此配置的 tier/priority/timeout 不会自动成为 Workflow 子任务设置。

旧 `schedule_json` 不是当前周期调度的真相源。周期计划应使用独立 `/api/schedules`；启动时由 `ScheduleService.load_active()` 恢复，且现在可绑定 Agent 或 Workflow。

管理端可通过 `/api/agents/{id}/configs`、`/api/agent-configs` 查询，通过 POST/PUT/DELETE 创建、更新、删除。删除时若存在非终态关联任务会返回 409。`/agent-configs` 前端路由只保留到 `/agents?tab=configs` 的兼容重定向。

## 4. Prompt 与模型覆盖边界

模型选择至少有三条路径：

1. 对话页和 GeneralChatAgent 读取请求 `payload.model` 或运行时 chat 锚点；
2. 文档、批处理等 Agent 直接读取 fast/general/embedding 等锚点或输入 model；
3. `CallContext.model_overrides` 让 Gateway 将匹配的逻辑角色/target 替换为指定 registry key。

WorkflowStep 的 `model_overrides` 由 Orchestrator 经 TaskService 写入 Task/Run，Worker 在 `agent.run()` 期间设置 CallContext；手动 resume 复制原 Run 覆盖。它不能约束 Agent 显式读取的 payload.model，也不能覆盖绕过 Gateway 的 HTTP 请求。公开 Run 会检查输入中的显式 model 和 model_overrides 是否在 Key 白名单内，后续每个实际 fallback 候选也会校验。

Prompt 版本已在 `general_chat` 与显式 `tool_chat` 接通：请求可传可选 `prompt_id/prompt_version`，执行时读取 `prompt_versions` 快照，并把实际 ID/版本绑定到 Task/Run；未指定版本取该 Prompt 最新版本，指定不存在版本返回 404。请求不能注入模板正文。其他 Agent 尚未统一接入，`prompt_lab` 仍使用自己的候选模板，不能宣称所有 Agent 都支持 Prompt 版本执行绑定。

## 5. 内建 Web 能力

`WebSearchSkill` 被 `general_chat` 与 `web_search` 共用，串联：

```text
SearXNG → 并发抓取 → 正文清洗 → 文本分块
        → 字符 bigram BM25 → Top-K → 证据校验
```

GeneralChatAgent 未显式提供 SearXNG 地址时使用主装配的全局搜索服务；`web_search` Agent 可要求输入或配置提供 `searxng_base_url` 并自行创建 Provider。返回内容包含 Evidence、引用、调试步骤、降级标志和轮次。网页 chunk 只在当轮使用，不写入知识库或路由向量样本库。参数与降级条件见 [搜索管线](搜索管线.md)。

`http_agent` 的边界同样很窄：必须提供 endpoint；向该 URL 发送一次 POST JSON，可带 Bearer token；JSON 响应放入 result，文本放入 `{"text": ...}`；非 2xx 不抛异常，而返回 `status=error` 和响应内容，网络异常才进入任务失败路径。它不是远端 Agent 自动发现/安装协议，也没有统一签名、重试或流式转发。

## 6. Workflow 定义与校验

`workflows` 保存 key、名称、描述、enabled、`on_failure=stop|continue` 和总 `timeout_s`，默认总超时 1800 秒。`workflow_steps` 按 `seq` 排序，主要字段为：

| 字段 | 含义 |
| --- | --- |
| `step_type` | `agent` 或 `python` |
| `agent_id` / `code` | Agent 标识或 Python 源码 |
| `config_id` | 同 Agent 的配置实例；Python 步骤不使用 |
| `condition_json` | 路径到期望值的对象，全部相等才执行 |
| `input_map_json` | 本步输入字段到路径或字面量的映射；Python 步骤保存但不用于构造上下文 |
| `params_json` | 步骤业务参数，覆盖配置实例同名参数 |
| `model_overrides_json` | 步骤 Gateway 模型覆盖 |

创建/更新时会校验步骤非空、类型合法、Agent 已注册、config 属于该 Agent、condition/input_map/params/model_overrides 为对象，以及 Python code 非空。`seq` 由请求提供，缺省使用数组下标；执行按仓储返回的 seq 顺序。

`WorkflowRun` 保存编排输入、状态、`steps_json`、错误、current_step_seq、attempt、lease/heartbeat、cancel_requested 和起止时间；`workflow_step_runs` 另保存每步状态、输入输出、task_id、attempt、错误和耗时。删除 Workflow 不会通过外键级联删除历史 Run；正在执行的链持有启动时读取的 steps 对象，编辑定义不会热更新当前链。

## 7. 执行与数据映射

### 7.1 Agent 步骤

1. `POST /api/workflows/{id}/run` 或带 workflow_id 的 `POST /api/tasks` 创建 running WorkflowRun，并通过 `asyncio.create_task` 启动链；接口立即返回 run_id。
2. Orchestrator claim WorkflowRun 租约并启动心跳，上下文初始为 `input`、空 `steps` 和 `prev_output=None`。
3. 按 seq 处理；condition 不满足时记录 skipped，不创建 Task。
4. Agent 步骤合并“配置实例 params → 步骤 params → 非 None 的 input_map 映射值”，创建 background 普通 Task。子 Task timeout 取 `min(max(workflow.timeout_s, 1), 1800)`，不是单独的步骤 timeout 字段。
5. 每 0.5 秒查询子 Task；成功后读取最新 Run 的 output，写入 workflow_step_runs 和 steps_json，并更新 prev_output。
6. failed/cancelled/timeout 根据 on_failure 处理：普通失败/超时可在 continue 策略下继续；取消始终传播并停止。
7. 每次关键状态变化持久化；最终状态为 completed、failed 或 cancelled。公开 `/v1` 将 completed 映射为 succeeded。
8. 父链总 deadline 由 Workflow timeout 控制；等待超时后会尝试取消当前子 Task 并返回 timeout。

数据路径支持：

- `$.input.foo`
- `$.steps.0.output.foo`，其中 `0` 是步骤 seq 的字符串键；
- `$.prev.output.foo`，并兼容 `$.prev.foo`。

路径可访问 dict key 和 list 下标；缺失返回 None。input_map 中的字符串只要以 `$` 开头就按路径解析，其他字符串和非字符串值作为字面量。配置中的普通 `$` 字符串若需原样传递，应注意该规则。

未配置 input_map 时，首步透传整个编排输入，后续步骤透传上一步输出；非 dict 输出不会自动展开。映射结果中值为 None 的字段会被丢弃。

### 7.2 Python 步骤

Python 步骤不创建 Task，也没有子 Task/Run 事件。其输入上下文由执行器转换：

- `input`：编排输入；
- `steps`：`seq → 该步 output` 的字典；
- `prev`：上一步输出；
- 通过给 `result` 赋值产出字典，非 dict 包装为 `{"result": value}`；
- 若 stdout 非空，结果增加最多最后 2000 字符的 `stdout`。

默认超时 30 秒。若 Workflow 定义了 `step_timeout_s`，代码取 `max(step_timeout_s, 0.1)` 后再与 Workflow 总 timeout 取最小值；未定义时取 30 秒与总 timeout 的较小值。输出 JSON 限制 1 MB，子进程标准输出另有约 2 MB 的外层检查。

执行方式是 `python -m app.services.python_step --child`，父进程通过 stdin/stdout 传 JSON，超时时由 `subprocess.run` 终止子进程。子进程内仍使用 `exec(compile(...))`，继承后端用户权限、环境变量和项目模块访问能力；**没有 CPU、内存、文件系统、网络或 import 沙箱**。

因此只能允许可信管理员创建、修改和运行含 Python 步骤的 Workflow，不能把不可信输入当作代码执行。管理端 Workflow 路由统一要求 JWT；公开 `/v1` 使用 API Key、Workflow 白名单和归属校验，不接受管理员 JWT 作为机器凭据。

## 8. Run 查询、诊断、取消与 retry

### 8.1 管理端与公开端

管理端：

- `GET /api/workflows/{id}/runs`：分页/状态筛选，附当前页 Run 涉及的子 Task 和输出；
- `GET /api/workflow-runs/{run_id}`：Run 详情、steps_json、step_runs 和子 Task 最新状态；
- `GET /api/workflow-runs/{run_id}/diagnose`：检查父子状态不一致及 Workflow 租约过期；
- `POST /api/workflow-runs/{run_id}/cancel`；
- `POST /api/workflow-runs/{run_id}/retry`。

公开端提供创建、单 Run 查询和取消，默认按 API Key 归属隔离，admin scope 可跨 Key 访问；没有公开 WorkflowRun SSE 事件端点。子 Task 内部事件仍走 `/api/tasks/{task_id}/events`（管理端）或 `/v1/runs/{task_id}/events`（公开端）。

### 8.2 诊断

diagnose 当前检查：

- step 仍 running，但子 Task 已 completed/failed/cancelled；
- step 已终态，但子 Task 仍活动；
- Task running，而最新 Run 已不是 running/created/retrying；
- WorkflowRun running 且 lease_expires_at 已过。

返回 issues 和 healthy；它是状态一致性检查，不会自动修复数据。

### 8.3 取消

取消只适用于 running Run；已 cancelled 的幂等返回，其他终态报错。Orchestrator 先写 cancel_requested，再取消当前子 Task 和本地链协程。

若当前实例没有链协程，会从 step_runs 找最近活动子 Task 并尝试取消；若没有活动子 Task，可直接把父链置 cancelled；若仍有 queued/running 子 Task，父链可保持 running/cancelling 类可诊断状态，不能假装所有远端工作已停止。最终终态更新带 owner 条件，cancel_requested 会使 finish 状态归为 cancelled。

### 8.4 retry

retry 可用于非 running 的旧 Run，但要求：

- Workflow 定义仍存在；
- 有 step_runs 或旧 steps_json；
- 能找到首个 failed/timeout/cancelled 等未成功步骤；
- 此前 succeeded/skipped 步骤的上下文可重建。

它创建**新的 WorkflowRun**，不是在原 run_id 上重试。此前 succeeded/skipped 步骤不会重复创建 Agent Task；其输出用于恢复 input/steps/prev 上下文。Agent 旧输出通过 task_id 的最新 Run 获取；Python 旧步骤若没有保存 output，则从该步重新执行。新 Run 继承原 input 和 api_key_id，但不继承公开创建时的幂等键。

## 9. 启动续链与恢复限制

`recover_stale_runs()` 在应用启动时执行，只查询 `status=running` 且 `lease_expires_at` 非空、已早于当前时间的 WorkflowRun：

- Workflow 或步骤定义缺失、没有步骤：标记 failed；
- 能重建首个未完成步骤及此前上下文：在**原 run_id** 上重新 `_start` 并续链；
- 全部步骤已成功但父链仍 running：条件终结为 completed；
- 单条恢复异常：该链标记 failed，其他链继续；
- 没有租约时间的遗留 running 行不在该查询内，不能假定全部都会自动处理。

Task 侧可能同时接管仍活动的子 Task，因此恢复时仍需注意父链轮询到的是同一个子 Task 的最终状态。若父链已失败而子 Task 之后完成，diagnose 可发现不一致；必要时使用 retry，但 retry 只复用父 Run 已记录为 succeeded/skipped 的步骤，不会自动把“父失败后才完成”的子步骤当成已成功上下文。

Orchestrator 心跳丢失会取消当前本地链，终态写入要求 lease owner 匹配，避免旧实例继续创建步骤。不过当前没有独立的周期扫描器在运行时持续接管所有过期 WorkflowRun；自动续链入口是启动恢复。这与 Task 的持续租约扫描不同。

## 10. Schedule 与运维边界

Schedule 可绑定 Agent 或 Workflow：

- Cron 使用计划自身 timezone；错过窗口不补跑。
- `skip` 只看该 Schedule 最近一次运行是否非终态；`queue` 不排队、不串行化，只表示允许重叠触发。
- `run-now` 绕过 active、时间窗和 skip 检查。
- Workflow 计划触发 Orchestrator，last_run_type=workflow；旧 `last_task_id` 字段可能复用保存 WorkflowRun id，前端和排障应结合 `last_run_id/last_run_type` 判断。
- Agent 计划的 tier/priority/timeout/config 不适用于 Workflow 父链；Agent 计划自身的 scheduled tier 在触发时归一为 background。

Workflow/子 Task 重试和取消可能产生重复外部副作用，尤其是 HTTP 请求和非幂等工具。备份、文件产物和数据库清理边界见 [任务运行时](任务运行时.md)；完整请求/响应以 [API](../04-接口/API.md) 为准。
