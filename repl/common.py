from __future__ import annotations

from langchain_core.messages import AIMessage

from agent.harness.prompts import _PHASE_LABELS
from agent.state import AgentState, Phase

PHASE_CN: dict[str, str] = {p.value: _PHASE_LABELS.get(p, p.value) for p in Phase}

SLASH_COMMANDS: list[str] = [
    "/help", "/status", "/tree", "/report", "/model",
    "/sessions", "/new", "/del-session", "/purge-sessions",
    "/skills", "/clear", "/exit",
]

BANNER: str = (
    "RCPilot · 智能故障根因排查\n"
    "输入故障描述开始诊断；输入 /help 查看命令。\n"
    "Enter 提交，Ctrl+D 退出，运行中 Ctrl+C 中断本轮。"
)


def final_reply(state: AgentState) -> str:
    for msg in reversed(state.get("messages") or []):
        if isinstance(msg, AIMessage):
            content: str = str(msg.content or "").strip()
            if content:
                return content
    return ""
