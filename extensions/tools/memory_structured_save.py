"""memory.structured.save 工具：保存一条结构化确定性事实到会话记忆。"""
from __future__ import annotations

import uuid
from typing import Any

from langchain_core.messages import ToolMessage
from langgraph.prebuilt import ToolRuntime
from langgraph.types import Command

from agent.harness.tools import ToolMeta, register_tool
from agent.state import StructuredMemoryEntry

TOOL_META: ToolMeta = ToolMeta(
    name="memory.structured.save",
    description="保存一条结构化确定性事实（症状/指标/排除/约束/环境）到会话记忆，随上下文全量注入。",
    namespace="knowledge",
    permission_level=1,
)


@register_tool(TOOL_META)
def save_structured_memory(
    category: str,
    key: str,
    value: str,
    source: str = "",
    runtime: ToolRuntime = None,
) -> Command:
    """保存一条结构化确定性事实到会话记忆。

    Args:
        category: 事实类别（symptom/metric/rejected/constraint/environment）。
        key: 事实键名。
        value: 事实值。
        source: 来源（工具名 / 用户声明）。

    Returns:
        Command 更新 state.memory.structured。
    """
    memory: dict[str, Any] = dict(runtime.state.get("memory") or {})
    entries: list[dict[str, Any]] = list(memory.get("structured") or [])

    entry: StructuredMemoryEntry = StructuredMemoryEntry(
        id=uuid.uuid4().hex,
        category=str(category),
        key=str(key),
        value=str(value),
        source=str(source),
    )
    entries.append(dict(entry))
    memory["structured"] = entries

    return Command(update={
        "memory": memory,
        "messages": [ToolMessage(
            content=f"已保存结构化记忆: [{category}] {key}={value}",
            tool_call_id=runtime.tool_call_id,
        )],
    })
