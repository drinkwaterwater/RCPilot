# AGENTS.md

RCPilot 是基于 LangGraph 的智能故障根因排查 Agent。以「假设 → 验证」闭环推进诊断：一次聚焦一个根因假设，规划并执行验证子任务，依据证据证实或证伪，最终输出结构化诊断报告。

本文档面向开发者，说明代码结构、系统逻辑、扩展方式与部署运行。

## 代码目录

```
RCPilot/
├── rcpilot.py                  # CLI 入口：Repl 主类、轮次循环、报告落盘、启动流程
├── repl/                       # REPL 拆分模块，Mixin 链：渲染 → 交互 → 斜杠命令
│   ├── common.py               #   常量与 final_reply
│   ├── render.py               #   流式事件渲染
│   ├── io.py                   #   输入、审批、追问收集
│   └── commands.py             #   斜杠命令与会话管理
├── config.yaml                 # 全局配置
├── docker-compose.yml          # Qdrant 容器编排
├── requirements.txt            # 依赖清单
├── base/                       # 基础设施层
│   ├── config.py               #   配置加载与路径解析
│   ├── database.py             #   Qdrant 客户端
│   ├── log.py                  #   日志
│   ├── session.py              #   会话持久化与索引
│   └── stats.py                #   调试统计事件记录
├── agent/                      # Agent 核心
│   ├── state.py                #   公共状态类型：Phase、Task、Step、Hypothesis、AgentState
│   ├── bootstrap.py            #   运行时初始化：按依赖顺序注册单例并构图
│   ├── graph/                  #   主图：ReAct 循环、条件路由、流式续跑
│   ├── harness/                #   脚手架：Manager、Block、上下文组装、提示词、工具路由
│   ├── llm/                    #   OpenAI 兼容客户端封装
│   └── local_model/            #   本地嵌入模型，缺失时自动下载
├── extensions/                 # 可插拔扩展，目录自动扫描注册
│   ├── tools/                  #   内置工具
│   ├── mcp_services/           #   MCP 服务定义
│   └── skills/                 #   Skill 集合
├── testbed/                    # 故障注入演练场景
└── data/                       # 运行时数据：日志、模型、会话库、报告
```

## 系统架构

### 分层

- Manager 层：全局单例提供核心能力，含记忆、技能、对话、MCP、LLM、本地模型。初始化集中在 bootstrap，按依赖顺序注册。
- Block 层：无状态渲染类，统一以 AgentState 为入参返回文本块。
- ContextAssembler：只编排 Block 顺序，不含业务逻辑。
- 工具层：一切状态变更必须通过工具调用写回 state，LLM 在文本中宣称完成不构成状态变更。

### 主图

```mermaid
graph TB
    START --> llm_call
    llm_call -->|有 tool_calls| tool_node
    llm_call -->|无 tool_calls| END
    tool_node -->|无 pending_questions| llm_call
    tool_node -->|有 pending_questions| END
```

- llm_call：组装上下文，按当前阶段路由可见工具，调用 LLM；异常写回 err_msg 终止本轮。
- tool_node：并行执行同一轮全部 tool call，工具返回 Command 写回状态。可被并行写的 state 字段必须配置 reducer。
- 工具暴露与执行解耦：每轮可见工具按阶段白名单过滤，执行侧不受路由限制。
- 状态按 thread_id 持久化，支持续跑：追加用户输入、清空追问与错误后从上次阶段继续。流式接口产出 token、tool_call、update、done 事件供 CLI 渲染。

### 上下文注入

每次 llm_call 前按固定顺序组装消息：

| 顺序 | Block | 内容 |
|---|---|---|
| 1 | SystemPromptBlock | 基础指令与当前阶段指引 |
| 2 | TaskStateBlock | 任务列表、当前子任务与步骤 |
| 3 | HypothesisBlock | 当前假设 |
| 4 | MemoryBlock | 结构化事实全量与非结构化记忆检索命中 |
| 5 | SkillBlock | Skill 目录 |
| 6 | ConversationBlock | 早期对话摘要与近期消息 |

- 对话压缩：近期消息超过配置阈值即触发早期消息 LLM 压缩，陈旧 ToolMessage 截断为占位说明。
- 记忆分层：结构化事实随 checkpoint 持久化在 state；非结构化经验不落 state，向量化写入 Qdrant 并按相似度去重，组装时按当前任务现场检索。
- RAG 检索：由 LLM 经 MCP 工具自主调用，结果只进 ToolMessage 不落 state，须当轮消化进假设、步骤或经记忆工具沉淀。
- 新增上下文来源：新建 Block 类并在 ContextAssembler 登记位置，不在 Manager 中做渲染。

### 阶段状态机

state.phase 是唯一阶段字段，切换只能由 LLM 调用 transition_phase 工具驱动，下一轮自动注入新阶段提示与工具集。

```mermaid
graph TB
    HG[生成假设] --> TU[更新任务]
    TU --> TE[执行任务]
    TE --> TU
    TU --> RS[本轮总结]
    RS --> RF[反思]
    RF -->|假设被否定| HG
    RF -->|假设确认或无法继续| RP[生成报告 终止]
```

- 阶段职责与出口规则由 prompts.py 的 PHASE_PROMPTS 定义，阶段中文名与说明单一来源维护。新增或修改阶段须同步更新枚举、标签、说明与 PHASE_PROMPTS。
- 步骤、子任务、假设共用 ItemStatus 生命周期：todo、in_progress、confirmed、cancelled。
- 人工介入：证据不足时 LLM 调用 ask_user 写入追问列表并结束本轮，不切换阶段；CLI 逐条必答收集、汇总确认后按序号一一对应组装回复续跑。
- 状态层级：假设 → 任务列表 → 子任务 → 步骤。任务按顺序累积即完整排查轨迹，供总结、反思、报告复用。

## 工具与扩展

### 内置工具

| 工具 | 作用 |
|---|---|
| transition_phase | 切换诊断阶段 |
| create_hypothesis / adjudicate_hypothesis | 创建假设、判定假设 |
| add_task / complete_task / cancel_task | 子任务管理 |
| add_step / complete_step / update_step / cancel_step | 步骤管理 |
| save_structured_memory | 结构化事实写入 state |
| save_unstructured_memory | 非结构化经验写入向量库 |
| fetch_skill | 按需获取 Skill 完整正文 |
| ask_user | 向用户追问并结束本轮 |
| run_powershell | 本机执行 PowerShell 命令采集诊断证据 |
| read_file / edit_file | 读取与编辑本机文本文件 |
| query_testbed_metrics | 查询故障演练环境的服务监控指标 |

### 内置 MCP 服务

| 工具 | 作用 | 可见阶段 |
|---|---|---|
| rag_search_history | 检索历史故障排查报告，获取相似故障的根因与排查路径 | 生成假设、更新任务 |
| rag_search_background | 检索项目背景知识，了解架构、依赖与部署环境 | 生成假设 |

RAG 服务由 simple_rag 项目提供，服务部署与知识库细节参考 https://github.com/drinkwaterwater/simple_rag.git 。

### 内置 Skill

| Skill | 作用 | 适用场景 |
|---|---|---|
| system_resource_probe | 采集目标设备全量系统资源：CPU、内存、磁盘、网络；本机用 PowerShell，远程设备经 SSH 免密登录 | 资源瓶颈排查、性能劣化、容量与健康巡检 |

### 新增工具

1. 在 extensions/tools/ 新建模块，声明 ToolMeta 并定义 handler 字段指向的处理函数，模块内不写任何注册调用。
2. 包扫描器自动定位函数并统一注册；禁用名单内的不注册，同名重复或 handler 缺失报错。
3. 需要读写 state 的工具通过 ToolRuntime 获取状态，返回 Command 并附带 ToolMessage。

### 新增 MCP 服务

1. 在 extensions/mcp_services/ 新建模块，声明 McpServiceMeta 与逐工具 McpToolConfig，模块内不调用注册函数。
2. 包扫描器自动登记；禁用名单内的不连接不包装，同名重复报错。
3. 包装层裁剪参数 schema：固定参数执行时注入并对 LLM 隐藏，剔除参数用服务端默认值。
4. 服务发现在构图之前完成，连接失败记日志跳过，不阻塞启动。

### 新增 Skill

1. 在 extensions/skills/ 新建子目录放置 SKILL.md，front matter 须含 name 与 description，可选 scenarios；正文为面向 LLM 的操作指引。
2. 导入时自动扫描注册，缺元数据告警跳过。
3. 渐进披露：目录常驻上下文，完整正文经 fetch_skill 按需获取。

## 部署运行

### 环境要求

- Python 3.10+
- Qdrant 向量库
- OpenAI 兼容 LLM API Key

### 部署步骤

1. 启动 Qdrant，默认容器方式：

   ```bash
   docker compose up -d
   ```

   可选主机部署：在主机直接安装运行 Qdrant，并将 config.yaml 中 base.database.qdrant.url 改为实际服务地址。

2. 安装依赖：

   ```bash
   pip install -r requirements.txt -i https://mirrors.aliyun.com/pypi/simple
   ```

3. 配置 API Key 环境变量，变量名由 config.yaml 中 api_key_env 指定：

   ```powershell
   $env:API_KEY = "sk-..."
   ```

4. 按需调整 config.yaml：日志、Qdrant 地址、模型列表与端点、本地嵌入模型、上下文压缩与记忆检索、会话持久化路径、CLI 流式开关。

### 运行

```bash
python -m rcpilot
```

唯一入口，零命令行参数，直接进入交互式流式 REPL。会话续跑、模型切换等能力通过斜杠命令完成。

- 输入故障描述即开始诊断，模型输出逐字流式渲染，工具调用与状态推进以彩色状态行实时刷新。
- Agent 追问时逐条必答，汇总确认后按序号对应注入续跑。
- 到达报告阶段输出诊断报告并落盘到 data/reports/，不自动上传知识库。
- 状态落盘 SQLite 并记录会话索引，重启后经 /sessions 续跑。
- 运行中 Ctrl+C 中断本轮保留状态，Ctrl+D 或 /exit 退出。

| 命令 | 作用 |
|---|---|
| /status | 当前阶段、假设与任务概览 |
| /tree | 完整排查轨迹 |
| /report | 重显最新诊断报告 |
| /model | 列出模型；/model 名称 切换默认模型 |
| /sessions | 列出历史会话并选择续跑 |
| /new | 开启新会话 |
| /del-session | 删除指定历史会话 |
| /purge-sessions | 清空历史会话，保留当前 |
| /skills | 查看技能目录 |
| /clear | 清屏 |
| /help | 命令帮助 |
| /exit | 退出 |

## 开发规范

- 类型注解：所有函数签名、类属性、模块级与公共变量必须有严格类型注解。
- 注释：新代码不添加注释与 docstring。
- 依赖管理：安装第三方库必须用阿里云镜像源，新增依赖同步写入 requirements.txt。
- Changelog：仅在执行 git 提交时向 CHANGELOG.md 追加一行日期与简述，日常迭代不修改。
- 提示词：不写死工具名，枚举值必须与代码定义一致。
