"""user_interaction 工具：向用户追问，结束本轮等待用户补充。"""
from __future__ import annotations

from langchain_core.messages import ToolMessage
from langgraph.prebuilt import ToolRuntime
from langgraph.types import Command

from agent.harness.tools import ToolMeta, register_tool

TOOL_META: ToolMeta = ToolMeta(
    name="ask_user",
    description=(
        "向用户追问以获取排查所需信息（故障现象、指标数据、日志、配置、操作约束等），"
        "适用于现象不清或证据不足时。"
        "调用后本轮立即结束并等待用户回复，本轮不要再调用阶段切换或其他状态推进工具。"
    ),
    namespace="system",
    permission_level=1,
)


@register_tool(TOOL_META)
def ask_user(question: str, runtime: ToolRuntime = None) -> Command:
    """向用户追问并结束本轮。

    Args:
        question: 向用户提出的问题（说明缺少什么信息、为何需要，便于用户快速提供）。

    Returns:
        Command 更新 state.pending_question，主图据此结束本轮等待用户回复。
    """
    return Command(update={
        "pending_question": question,
        "messages": [ToolMessage(
            content=f"已向用户提问，本轮结束，等待用户回复: {question}",
            tool_call_id=runtime.tool_call_id,
        )],
    })
