"""hypothesis_control 工具：创建假设、判定假设。"""
from __future__ import annotations

from langchain_core.messages import ToolMessage
from langgraph.prebuilt import ToolRuntime
from langgraph.types import Command

from agent.harness.tools import ToolMeta, register_tool
from agent.state import (
    Hypothesis,
    HypothesisSource,
    ItemStatus,
    new_hypothesis,
)

_VALID_SOURCES: set[str] = {s.value for s in HypothesisSource}
_VALID_VERDICTS: set[str] = {ItemStatus.CONFIRMED.value, ItemStatus.CANCELLED.value}


CREATE_HYPOTHESIS_META: ToolMeta = ToolMeta(
    name="create_hypothesis",
    description="创建当前聚焦的根因假设（单假设模型，一次只聚焦一个）。",
    namespace="diagnostic",
    permission_level=1,
)


@register_tool(CREATE_HYPOTHESIS_META)
def create_hypothesis(description: str, source: str = "llm_initial", runtime: ToolRuntime = None) -> Command:
    """创建当前聚焦的根因假设。

    Args:
        description: 假设描述（根因推测）。
        source: 假设来源，取值 user_initial / user_supplement / llm_initial / llm_supplement。

    Returns:
        Command 更新 state.current_hypothesis。
    """
    if source not in _VALID_SOURCES:
        source = HypothesisSource.LLM_INITIAL.value
    hyp: Hypothesis = new_hypothesis(description, source=source)
    return Command(update={
        "current_hypothesis": hyp,
        "messages": [ToolMessage(
            content=f"已创建假设: {description}（来源: {source}）",
            tool_call_id=runtime.tool_call_id,
        )],
    })


ADJUDICATE_HYPOTHESIS_META: ToolMeta = ToolMeta(
    name="adjudicate_hypothesis",
    description=(
        "对当前假设作出判定（反思阶段使用）：verdict 取 confirmed 表假设成立，"
        "取 cancelled 表假设不成立。"
    ),
    namespace="diagnostic",
    permission_level=1,
)


@register_tool(ADJUDICATE_HYPOTHESIS_META)
def adjudicate_hypothesis(verdict: str, reason: str, runtime: ToolRuntime = None) -> Command:
    """对当前假设作出判定。

    Args:
        verdict: 判定结果，confirmed=假设成立（已确认），cancelled=假设不成立（已否定）。
        reason: 判定依据（证据摘要）。

    Returns:
        Command 更新 state.current_hypothesis 的 status 与 reason。
    """
    if verdict not in _VALID_VERDICTS:
        return Command(update={
            "messages": [ToolMessage(
                content=f"判定失败: verdict 须为 confirmed 或 cancelled，收到 '{verdict}'",
                tool_call_id=runtime.tool_call_id,
            )]
        })

    current: dict = dict(runtime.state.get("current_hypothesis") or {})
    if not current:
        return Command(update={
            "messages": [ToolMessage(
                content="判定失败: 当前无假设可判定，请先调用 create_hypothesis。",
                tool_call_id=runtime.tool_call_id,
            )]
        })

    current["status"] = verdict
    current["reason"] = reason

    return Command(update={
        "current_hypothesis": current,
        "messages": [ToolMessage(
            content=f"假设已判定为 {verdict}: {reason}",
            tool_call_id=runtime.tool_call_id,
        )],
    })
