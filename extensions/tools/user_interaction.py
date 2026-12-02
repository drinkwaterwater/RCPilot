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
        "适用于现象不清或证据不足时。可一次提出多个问题：questions 为问题列表，每项一个独立问题，"
        "用户将逐条回答且与问题按序一一对应。"
        "调用后本轮立即结束并等待用户回复，本轮不要再调用阶段切换或其他状态推进工具。"
    ),
    namespace="system",
    permission_level=1,
)


@register_tool(TOOL_META)
def ask_user(questions: list[str], runtime: ToolRuntime = None) -> Command:
    """向用户追问并结束本轮。

    Args:
        questions: 需要用户补充的问题列表；每项一个独立问题，CLI 将逐条收集回答并按序一一对应回填。

    Returns:
        Command 更新 state.pending_questions，主图据此结束本轮等待用户回复。
    """
    items: list[str] = [str(q) for q in questions]
    return Command(update={
        "pending_questions": items,
        "messages": [ToolMessage(
            content=f"已向用户提出 {len(items)} 个问题，本轮结束，等待用户逐条回复: {items}",
            tool_call_id=runtime.tool_call_id,
        )],
    })
