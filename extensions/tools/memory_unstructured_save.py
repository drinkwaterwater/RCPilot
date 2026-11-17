"""memory.unstructured.save 工具：沉淀一条非结构化经验记忆到长期经验库。"""
from __future__ import annotations

from agent.harness.tools import ToolMeta, register_tool
from agent.harness.memory import get_memory_manager

_VALID_TYPES: tuple[str, ...] = ("experience", "pattern", "lesson")

TOOL_META: ToolMeta = ToolMeta(
    name="memory.unstructured.save",
    description=(
        "沉淀一条非结构化经验记忆到长期经验库，供后续语义检索复用。"
        "type 取值：experience 单次排查的实例经验（现象→证据→根因→处置）；"
        "pattern 多次实例归纳出的可复用判别模式；lesson 负向教训（误判纠偏与行为约束）。"
    ),
    namespace="knowledge",
    permission_level=1,
)


@register_tool(TOOL_META)
def save_unstructured_memory(
    type: str,
    summary: str,
    content: str,
    scenarios: list[str] | None = None,
) -> str:
    """校验入参后调用 MemoryManager 保存非结构化经验记忆。

    Args:
        type: 记忆类型（experience/pattern/lesson）。
        summary: 概括文本，作为语义检索的向量化输入与召回展示内容。
        content: 完整经验内容（排查过程、证据、根因、处置或教训）。
        scenarios: 适用场景标签列表，可选。

    Returns:
        保存结果文本（已保存 / 合并更新 / 失败原因）。
    """
    manager = get_memory_manager()
    if manager is None:
        return "记忆系统尚未就绪。"

    memory_type: str = str(type)
    if memory_type not in _VALID_TYPES:
        return f"memory.unstructured.save 失败: type 须为 {'/'.join(_VALID_TYPES)} 之一。"

    summary_text: str = str(summary)
    content_text: str = str(content)
    if not summary_text and not content_text:
        return "memory.unstructured.save 失败: summary 与 content 均为空。"

    scenarios_list: list[str] = (
        [str(s) for s in scenarios] if isinstance(scenarios, list) else []
    )

    return manager.save_unstructured(
        memory_type, summary_text, scenarios_list, content_text
    )
