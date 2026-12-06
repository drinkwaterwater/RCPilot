# RCPilot

RCPilot 是一个智能故障根因排查助手。输入故障描述后，它以「假设 → 验证」的方式推进排查：提出根因假设，执行验证任务，依据证据确认或排除，最终生成诊断报告。排查过程中信息不足时会向你追问，补充回答后继续诊断。

## 环境要求

- Python 3.10+
- Qdrant 向量库
- OpenAI 兼容的 LLM API Key
- Docker，仅容器方式启动 Qdrant 时需要

## 部署

1. 启动 Qdrant。

   容器方式：

   ```bash
   docker compose up -d
   ```

   也可在主机直接安装运行 Qdrant，并将 `config.yaml` 中 `base.database.qdrant.url` 改为实际服务地址。

2. 安装依赖：

   ```bash
   pip install -r requirements.txt -i https://mirrors.aliyun.com/pypi/simple
   ```

3. 设置 API Key 环境变量，变量名由 `config.yaml` 中 `api_key_env` 指定：

   ```powershell
   $env:API_KEY = "sk-..."
   ```

4. 按需调整 `config.yaml`：模型列表与端点、Qdrant 地址等。

## 使用

```bash
python -m rcpilot
```

进入交互界面后，直接输入故障描述即开始诊断，模型输出与排查进展实时显示。

- Agent 追问时按提示逐条回答，确认后自动继续排查。
- 诊断结束后报告自动保存到 `data/reports/`。
- 会话自动保存，重启后用 `/sessions` 继续之前的排查。
- 运行中 `Ctrl+C` 中断本轮，`Ctrl+D` 或 `/exit` 退出。

常用命令：

| 命令 | 作用 |
|---|---|
| /status | 查看当前阶段、假设与任务概览 |
| /tree | 查看完整排查轨迹 |
| /report | 重看最新诊断报告 |
| /model | 列出模型；/model 名称 切换模型 |
| /sessions | 列出历史会话并续跑 |
| /new | 开启新会话 |
| /skills | 查看技能目录 |
| /help | 命令帮助 |
| /exit | 退出 |

## 自定义扩展

RCPilot 支持适配自定义工具、MCP 服务与技能，放入 `extensions/` 对应目录即可在启动时自动识别。适配方法与其他细节见 [AGENTS.md](AGENTS.md)。
