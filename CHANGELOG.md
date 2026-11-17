# Changelog

- [2026-11-13] 提交项目基础骨架（base 配置/日志/数据库单例、docker-compose、requirements、README 及 .qoder 规则）。
- [2026-11-17] 实现 CLI 交互主入口 rcpilot.py（运行时单例初始化、诊断图构建、追问续跑循环）；base/database.py 移除 SQLite 仅保留 Qdrant 向量库单例；新增 AGENTS.md 架构文档（目录结构、分层设计、ReAct 主图拓扑、上下文注入、Phase 状态机、工具扩展规范、部署说明）；docker-compose.yml 精简注释。