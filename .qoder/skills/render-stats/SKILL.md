---
name: render-stats
description: 启动本地 Web 服务浏览 data/stats 下的 JSONL 调试统计文件，LangSmith 风格的事件时间线。当用户要求查看/渲染/导出诊断统计、调试日志、stats 文件时使用。
---

# Render Stats

启动本地 Web 服务，以 LangSmith 风格展示 `data/stats/*.jsonl` 调试统计文件。

## 使用方式

```bash
# 启动服务（自动打开浏览器）
python .qoder/skills/render-stats/scripts/serve.py

# 指定端口
python .qoder/skills/render-stats/scripts/serve.py --port 9000

# 不自动打开浏览器
python .qoder/skills/render-stats/scripts/serve.py --no-browser
```

## 参数说明

| 参数 | 说明 |
|------|------|
| `--port` | 服务端口，默认 8765 |
| `--no-browser` | 不自动打开浏览器 |

## 界面说明

- **左侧栏**：会话列表（时间倒序），显示标题、时间、文件大小
- **右侧主区域**：点击会话后展示完整事件时间线
  - 按 Round 分段，显示用户输入
  - 每个事件显示类型标签 + 摘要 + 时间戳
  - JSON 字段可点击展开/收起，完整显示不截断
  - 事件类型：round_start / llm_call / tool_exec / node_update / round_end / error

## 文件命名规则

扫描 `data/stats/` 下文件名 `{YYYYMMDD}_{HHMMSS}_{标题}.jsonl` 格式。

## 注意事项

- 纯 Python 标准库，无第三方依赖
- 服务启动后持续运行，Ctrl+C 停止
- 所有字段完整展示，不截断不删减
- 浏览器访问 http://localhost:8765
