# Changelog

- [2026-12-06] RCPilot 全量功能基线：基于 LangGraph 的「假设 → 验证」闭环故障根因排查 Agent，涵盖核心诊断引擎、可插拔扩展体系、流式交互 CLI 与故障演练环境。
  - 诊断主图：ReAct 循环（llm_call ↔ tool_node），同轮 tool call 并行执行，工具按阶段白名单路由暴露、执行侧解耦；异常写回 err_msg 终止本轮；流式接口产出 token / tool_call / update / done 事件。
  - 阶段状态机：生成假设 → 更新任务 → 执行任务 → 本轮总结 → 反思 → 生成报告六阶段，单假设模式，切换仅由 transition_phase 工具驱动；假设/子任务/步骤共用 ItemStatus 生命周期，任务列表按序累积即完整排查轨迹。
  - 人工介入：证据不足时 ask_user 写入追问列表结束本轮，CLI 逐条必答、汇总确认后按序号对应注入续跑。
  - 上下文组装：ContextAssembler 按固定顺序编排 SystemPrompt / TaskState / Hypothesis / Memory / Skill / Conversation 六个 Block；近期消息超阈值触发早期对话 LLM 压缩，陈旧 ToolMessage 截断为占位说明。
  - 记忆分层：结构化事实随 checkpoint 持久化于 state 并全量注入；非结构化经验向量化写入 Qdrant，按相似度去重、跨会话保留，组装时按当前任务现场检索。
  - 状态持久化：按 thread_id 落盘 SQLite checkpoint 并记录会话索引，支持中断续跑与历史会话恢复。
  - 内置工具：阶段切换、假设创建/判定、子任务与步骤管理、结构化/非结构化记忆沉淀、fetch_skill、ask_user、run_powershell（高危审批门禁，缺审批默认拒绝）、read_file / edit_file、query_testbed_metrics。
  - 零侵入扩展体系：extensions/ 下 tools、mcp_services、skills 目录自动扫描统一注册，模块纯声明（ToolMeta / McpServiceMeta / SKILL.md front matter），支持禁用名单、同名查重与 handler 显式声明校验。
  - MCP RAG 服务：对接 simple_rag 提供 rag_search_history（历史故障报告）与 rag_search_background（项目背景知识），固定参数注入并对 LLM 隐藏 schema，服务发现先于构图、连接失败不阻塞启动。
  - Skill 体系：渐进披露（目录常驻上下文、正文经 fetch_skill 按需获取），内置 system_resource_probe 全量系统资源采集技能（本机 PowerShell / 远程 SSH 免密）。
  - LLM 接入：OpenAI 兼容多模型配置与运行时切换，超时与重试控制；本地嵌入模型缺失时自动经 ModelScope 下载。
  - 交互式 CLI：python -m rcpilot 唯一入口，逐字流式渲染与彩色状态行；Mixin 拆分渲染/交互/斜杠命令模块，提供 /status /tree /report /model /sessions /new /del-session /purge-sessions /skills 等命令；诊断报告落盘 data/reports/。
  - 调试统计：debug_mode 经 LangGraph callbacks 挂图，按 thread_id 写 JSONL 至 data/stats，配套 render-stats Web 查看器技能。
  - 故障演练 testbed：内置服务世界模拟（服务/缓存/DB/后台 worker），三个注入场景 s1_cascade（级联故障）、s2_retry_storm（重试风暴）、s3_expired_token（令牌过期），各配 scenario.yaml 与标准答案。
  - 文档双轨制：README 面向用户的部署使用手册，AGENTS.md 面向开发者的架构、状态机、扩展规范与部署指引。
