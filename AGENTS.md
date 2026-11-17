# AGENTS.md

RCPilot —— 基于 LangGraph 的智能故障根因排查 Agent。以「假设 → 验证」闭环推进诊断：一次聚焦一个根因假设，规划并执行验证子任务，依据证据证实或证伪，最终输出结构化诊断报告。

本文档面向参与本项目开发的 AI Agent 与开发者，说明代码目录、系统架构与部署使用方式。

## 代码目录

```
RCPilot/
├── rcpilot.py                  # CLI 入口：运行时单例初始化 + 交互循环（追问续跑）
├── config.yaml                 # 全局配置：日志 / Qdrant / LLM / 本地模型 / 上下文参数
├── docker-compose.yml          # Qdrant 向量库容器编排
├── requirements.txt            # Python 依赖清单
├── base/                       # 基础设施层
│   ├── config.py               #   config.yaml 加载（lru_cache 单例）、路径解析
│   ├── database.py             #   Qdrant 客户端封装
│   └── log.py                  #   日志（滚动文件 + 控制台）
├── agent/                      # Agent 核心
│   ├── state.py                #   公共类型：Phase / ItemStatus / Task / Step / Hypothesis / AgentState
│   ├── graph/
│   │   ├── graph.py            #   主图构建 build_graph + DiagnosisGraph（续跑语义 run）
│   │   └── nodes.py            #   llm_call 节点 + should_continue / should_pause 条件路由
│   ├── harness/                # 运行时脚手架（Manager 单例 + Block 渲染层）
│   │   ├── context.py          #   ContextAssembler：编排各 Block 组装 LLM 上下文
│   │   ├── prompts.py          #   SYSTEM_PROMPT + 6 阶段动态提示（PHASE_PROMPTS）
│   │   ├── task_state.py       #   TaskStateBlock：任务定位与状态判定 + 任务层渲染
│   │   ├── hypothesis.py       #   HypothesisBlock：当前假设渲染
│   │   ├── memory.py           #   MemoryManager（非结构化记忆向量读写）+ MemoryBlock
│   │   ├── skills.py           #   SkillManager（SKILL.md 发现 / 渐进披露）+ SkillBlock
│   │   ├── knowledge.py        #   KnowledgeBlock：RAG 知识层（留白）
│   │   ├── messages.py         #   ConversationManager（消息窗口 / 压缩）+ ConversationBlock
│   │   └── tools.py            #   工具注册表：@register_tool + ToolMeta + route_tools 动态路由
│   ├── llm/llm.py              #   AgentLLM：OpenAI 兼容客户端封装（单例）
│   └── local_model/            #   本地模型：嵌入模型加载，缺失时从魔塔社区下载
├── extensions/                 # 可插拔扩展（导入即自注册）
│   ├── tools/                  #   全部内置工具（阶段 / 假设 / 任务 / 记忆 / 技能 / 追问）
│   └── skills/                 #   Skill 目录：每个子目录一个 SKILL.md
└── data/                       # 运行时数据（日志 / 本地模型 / Qdrant 存储）
```

## 系统架构

### 分层总览

- **Manager 层**（`MemoryManager` / `SkillManager` / `ConversationManager` / `AgentLLM` / `LocalModel`）：全局单例，提供核心能力。初始化显式内联在入口 [rcpilot.py](rcpilot.py) 的 `_build_diagnosis_graph()` 中，按依赖顺序 `set_xxx()` 注册，不放在包 `__init__`。
- **Block 层**（`SystemPromptBlock` / `TaskStateBlock` / `HypothesisBlock` / `MemoryBlock` / `SkillBlock` / `KnowledgeBlock` / `ConversationBlock`）：无状态渲染类，统一以 `AgentState` 为唯一入参，返回文本块。
- **ContextAssembler**（[agent/harness/context.py](agent/harness/context.py)）：仅负责编排 Block 顺序，不含业务逻辑。
- **工具层**（[extensions/tools/](extensions/tools/)）：一切状态变更必须通过工具调用完成（工具返回 `Command` 写回 state），LLM 仅在文本中宣称"已完成"不构成状态变更。

### 主图：ReAct 循环

由 [agent/graph/graph.py](agent/graph/graph.py) 的 `build_graph()` 构建，拓扑为：

```mermaid
graph TB
    START --> llm_call
    llm_call -->|should_continue: 有 tool_calls| tool_node
    llm_call -->|should_continue: 无 tool_calls| END
    tool_node -->|should_pause: 无 pending_question| llm_call
    tool_node -->|should_pause: 有 pending_question| END
```

- `llm_call`（[agent/graph/nodes.py](agent/graph/nodes.py) `make_llm_call`）：组装上下文 → `route_tools(state)` 动态路由工具 → `llm.invoke(messages, tools)`；异常写回 `err_msg` 终止本轮。
- `tool_node`：LangGraph 官方 `ToolNode`，持有**全量**工具集执行，通过工具返回的 `Command` 写回状态。
- 工具**暴露**与**执行**解耦：LLM 每轮可见工具由 `route_tools(state)`（[agent/harness/tools.py](agent/harness/tools.py)）按状态计算，执行侧不受路由限制。
- checkpointer（默认 `MemorySaver`）按 `thread_id` 持久化状态，`DiagnosisGraph.run()` 具有续跑语义：追加用户输入、清空 `pending_question` / `err_msg`，从上次 phase 继续。

### 上下文注入（ContextAssembler）

每次 `llm_call` 前，`ContextAssembler.assemble(state)` 按固定分层顺序组装消息序列（[agent/harness/context.py](agent/harness/context.py)）：

| 顺序 | Block | 内容 | 来源 |
|---|---|---|---|
| 1 | SystemPromptBlock | 基础指令 + 当前阶段动态指引 | `state.phase` 选择 `PHASE_PROMPTS` |
| 2 | TaskStateBlock | 任务列表 / 当前子任务与步骤（锚点，不压缩） | `state.tasks` |
| 3 | HypothesisBlock | 当前假设 | `state.current_hypothesis` |
| 4 | MemoryBlock | 结构化事实全量 + 非结构化记忆检索命中 | `state.memory.structured` + 向量库现场检索 |
| 5 | SkillBlock | Skill 目录（渐进披露，正文经 `fetch_skill` 按需获取） | SkillManager 现场提供 |
| 6 | KnowledgeBlock | 项目背景 / 历史排查知识（RAG 留白） | `state.knowledge` |
| 7 | ConversationBlock | 早期对话摘要 + 近期对话消息 | `state.messages` + `state.conversation` |

前 6 层各渲染为一条 `SystemMessage`（空文本跳过），第 7 层为对话消息。关键机制：

- **对话压缩**（[agent/harness/messages.py](agent/harness/messages.py)）：近期消息窗口字符数超过 `agent.context.messages.max_recent_chars`（绝对阈值，默认 80000）即触发早期消息 LLM 压缩，摘要与 `summarized_count` 写回 `state.conversation`；最后一条 AIMessage 之前的陈旧 ToolMessage 截断为占位说明。
- **记忆分层**：结构化确定性事实（症状 / 指标 / 排除 / 约束 / 环境）随 checkpoint 持久化在 `state.memory.structured`；非结构化经验（experience / pattern / lesson）**不落 state**，保存时向量化写入 Qdrant（相似度去重合并），组装时按当前任务 / 步骤构造 query 现场检索 top-k。
- **新增上下文来源**：新建 Block 类（统一 `format(state: AgentState) -> str`），在 `ContextAssembler` 中登记编排位置，不在 Manager 中做渲染。

### 状态切换逻辑（Phase 单状态机）

诊断阶段定义于 [agent/state.py](agent/state.py) 的 `Phase` 枚举，`state.phase` 是唯一阶段字段。**阶段切换只能由 LLM 调用 `transition_phase` 工具**（[extensions/tools/phase_control.py](extensions/tools/phase_control.py)）驱动，工具校验枚举合法性后通过 `Command` 写回 `state.phase`；下一轮 `llm_call` 组装上下文时自动注入新阶段的指引提示与工具集。

```mermaid
graph TB
    HG[HYPOTHESIS_GENERATION 生成假设] --> TU[TASK_UPDATE 更新任务]
    TU --> TE[TASK_EXECUTION 执行任务]
    TE --> TU
    TU --> RS[ROUND_SUMMARY 本轮总结]
    RS --> RF[REFLECTION 反思]
    RF -->|假设被否定 换新假设| HG
    RF -->|假设确认或无法继续| RP[REPORT 生成报告 终止]
```

- 各阶段职责与出口规则由 [agent/harness/prompts.py](agent/harness/prompts.py) 的 `PHASE_PROMPTS` 定义；阶段中文名 / 说明由 `_PHASE_LABELS` / `_PHASE_GLOSS` 单一来源维护，`_PHASE_OPTIONS` 动态生成 SYSTEM_PROMPT 中的枚举清单，保证提示词与 `Phase` 枚举一致。**新增 / 修改阶段时须同步更新这三处与 `PHASE_PROMPTS`**。
- 条目状态统一使用 `ItemStatus`（`todo` / `in_progress` / `confirmed` / `cancelled`），步骤、子任务、假设共用同一套生命周期语义。
- **人工介入（中断-等待-恢复）**：任意阶段证据不足时，LLM 调用 `ask_user`（[extensions/tools/user_interaction.py](extensions/tools/user_interaction.py)）写入 `state.pending_question` 且**不切换阶段**；`should_pause` 路由到 END 结束本轮；CLI 展示追问并等待输入，用户回复经 `DiagnosisGraph.run()` 清空 `pending_question` 后从当前 phase 续跑。
- 状态层级：假设 → 任务列表 `tasks` → 子任务 `Task` → 步骤 `Step`；`tasks` 按顺序累积即完整排查轨迹，供总结 / 反思 / 报告复用。

### 工具清单（extensions/tools/）

| 工具 | 文件 | 作用 |
|---|---|---|
| `transition_phase` | phase_control.py | 切换诊断阶段 |
| `create_hypothesis` / `adjudicate_hypothesis` | hypothesis_control.py | 创建假设 / 判定（confirmed / cancelled） |
| `add_task` / `complete_task` / `cancel_task` | task_control.py | 子任务追加 / 完成 / 取消 |
| `add_step` / `complete_step` / `update_step` / `cancel_step` | task_control.py | 步骤管理 |
| `save_structured_memory` | memory_structured_save.py | 结构化事实写入 state |
| `save_unstructured_memory` | memory_unstructured_save.py | 非结构化经验写入向量库 |
| `fetch_skill` | skill_fetch.py | 按需获取 Skill 完整正文 |
| `ask_user` | user_interaction.py | 向用户追问并结束本轮 |

新增工具规范：

1. 在 `extensions/tools/` 新建模块，用 `@register_tool(ToolMeta(...))` 装饰（内部自动应用 `@tool`，无需重复书写）；**函数名必须与 `ToolMeta.name` 一致且为合法标识符**。
2. 在 [extensions/tools/__init__.py](extensions/tools/__init__.py) 中导入该模块（导入即自注册）。
3. 需要读写 state 的工具通过 `runtime: ToolRuntime` 参数获取 state / config，返回 `Command(update={...})`，并附带 `ToolMessage`（`tool_call_id=runtime.tool_call_id`）。

## 部署使用

### 环境要求

- Python 3.10+（代码使用 `X | None` 等现代类型语法）
- Qdrant 向量库
- OpenAI 兼容 LLM API Key

### 部署步骤

1. **启动 Qdrant**（映射端口 26333，数据持久化到 `data/qdrant_data`）：

   ```bash
   docker compose up -d
   ```

2. **安装依赖**（必须使用阿里云 PyPI 镜像源）：

   ```bash
   pip install -r requirements.txt -i https://mirrors.aliyun.com/pypi/simple
   ```

3. **配置 API Key**：设置环境变量 `API_KEY`（变量名由 `config.yaml` 中 `agent.llm[].api_key_env` 指定）：

   ```powershell
   $env:API_KEY = "sk-..."
   ```

4. **按需调整 [config.yaml](config.yaml)**：
   - `base.log`：日志级别 / 路径 / 滚动策略
   - `base.database.qdrant.url`：Qdrant 地址（默认 `http://localhost:26333`）
   - `agent.llm`：模型列表（第一个为默认模型）、OpenAI 兼容端点
   - `agent.local_model`：本地嵌入模型（默认 `BAAI/bge-large-zh-v1.5`，优先从 `data/models` 加载，缺失自动从魔塔社区下载）
   - `agent.context`：对话压缩阈值 `max_recent_chars`、记忆 collection 名 / 去重阈值 / 检索条数上限 / 检索最低相似度

### 运行

```bash
python -m rcpilot
```

交互流程：

1. 输入故障描述开始诊断；
2. Agent 按阶段状态机推进，若调用 `ask_user` 则显示 `[追问]` 并等待输入，回复后从当前阶段续跑；
3. 到达 REPORT 阶段输出诊断报告；输入 `exit` / `quit` 退出。

日志输出到控制台与 `data/logs/rcpilot.log`。

## 开发规范（必须遵守）

- **类型注解**：所有函数签名（含返回值 `None`）、类属性、模块级 / 公共变量必须有严格类型注解。
- **docstring**：每个函数 / 方法必须有 docstring（Args / Returns）；私有辅助函数至少一行摘要；`__init__` 参数不直观时须补充。
- **依赖管理**：安装任何第三方库必须用阿里云镜像源 `-i https://mirrors.aliyun.com/pypi/simple`；新增依赖同步写入 `requirements.txt`。
- **Changelog**：仅在执行 git 提交时向 `CHANGELOG.md` 追加一行 `- [yyyy-MM-dd] 简要描述`；日常迭代不主动修改。
- **提示词**：不在提示词中写死工具名（以 function schema 为准）；枚举值（阶段 / 状态 / 判定词）必须与代码定义一致。
