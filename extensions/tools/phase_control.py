"""phase_control 工具：切换诊断阶段。"""
from __future__ import annotations

from langchain_core.messages import ToolMessage
from langgraph.prebuilt import ToolRuntime
from langgraph.types import Command

from agent.harness.tools import ToolMeta, register_tool
from agent.state import Phase

_VALID_PHASES: set[str] = {p.value for p in Phase}

TOOL_META: ToolMeta = ToolMeta(
    name="transition_phase",
    description="切换到目标诊断阶段，驱动状态机流转。",
    namespace="system",
    permission_level=1,
)


@register_tool(TOOL_META)
def transition_phase(phase: str, runtime: ToolRuntime) -> Command:
    """切换到目标诊断阶段。

    Args:
        phase: 目标阶段名，须为 Phase 枚举值之一（区分大小写）。

    Returns:
        Command 更新 state.phase。
    """
    if phase not in _VALID_PHASES:
        return Command(update={
            "messages": [ToolMessage(
                content=f"阶段切换失败: '{phase}' 不合法，可用值: {sorted(_VALID_PHASES)}",
                tool_call_id=runtime.tool_call_id,
            )]
        })
    return Command(update={
        "phase": phase,
        "messages": [ToolMessage(
            content=f"已切换到阶段: {phase}",
            tool_call_id=runtime.tool_call_id,
        )],
    })
