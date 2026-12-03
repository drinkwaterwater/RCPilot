# Changelog

- [2026-11-13] 提交项目基础骨架（base 配置/日志/数据库单例、docker-compose、requirements、README 及 .qoder 规则）。
- [2026-11-17] 实现 CLI 交互主入口 rcpilot.py（运行时单例初始化、诊断图构建、追问续跑循环）；base/database.py 移除 SQLite 仅保留 Qdrant 向量库单例；新增 AGENTS.md 架构文档（目录结构、分层设计、ReAct 主图拓扑、上下文注入、Phase 状态机、工具扩展规范、部署说明）；docker-compose.yml 精简注释。
- [2026-11-17] 提交 Agent 核心模块：agent/state.py（Phase/ItemStatus/Task/Step/Hypothesis/AgentState 类型定义）、agent/graph/（ReAct 主图构建 + llm_call/tool_node 节点 + 条件路由）、agent/harness/（ContextAssembler 上下文编排、PHASE_PROMPTS 动态提示、TaskStateBlock/HypothesisBlock/MemoryBlock/SkillBlock/KnowledgeBlock/ConversationBlock 渲染层、MemoryManager 非结构化记忆向量读写、SkillManager SKILL.md 发现/渐进披露、ConversationManager 对话压缩、工具注册表 @register_tool + route_tools 动态路由）、agent/llm/（AgentLLM OpenAI 兼容客户端封装）、agent/local_model/（嵌入模型加载 + 魔塔社区下载）；extensions/tools/（全部内置工具：phase_control/hypothesis_control/task_control/memory_structured_save/memory_unstructured_save/skill_fetch/user_interaction）；config.yaml（全局配置：日志/Qdrant/LLM/本地模型/上下文参数）。
- [2026-11-29] 修复 ModelScope 快照模型目录加载路径，根目录无配置时使用 snapshots/master。
- [2026-11-29] 更新本地嵌入模型目录配置。
- [2026-12-02] 新增会话持久化与流式 CLI（AsyncSqliteSaver 落盘 + 会话索引续跑）、通用审批门禁与 run_powershell 取证工具、全局 debug_mode 排查统计（LangGraph callbacks 挂图，JSONL 事件流写入 data/stats）；修复 phase 初始化断层、步骤 id 定位与子进程控制台污染；重写提示词为收敛版（证据够用即止、限定范围 confirmed、重测/步骤上限、批量探测），杜绝验证完美主义死循环。
- [2026-12-03] stats 文件改为按 thread_id 命名支持断点续跑追加；新增 render-stats 技能（本地 Web 服务浏览诊断统计，LangSmith 风格前端）。