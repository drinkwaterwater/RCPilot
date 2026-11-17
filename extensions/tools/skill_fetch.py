"""skill.fetch 工具：按需获取指定 Skill 的完整定义正文（渐进式披露 Level 1）。"""
from __future__ import annotations

from agent.harness.tools import ToolMeta, register_tool
from agent.harness.skills import get_skill_manager

TOOL_META: ToolMeta = ToolMeta(
    name="skill.fetch",
    description="按需获取指定技能（Skill）的完整定义正文，用于查看其详细使用说明。",
    namespace="system",
    permission_level=1,
)


@register_tool(TOOL_META)
def fetch_skill(name: str) -> str:
    """调用 SkillManager 返回指定技能的完整正文。

    Args:
        name: 技能名称（取自技能目录）。

    Returns:
        技能正文文本；系统未就绪或技能不存在时返回提示。
    """
    manager = get_skill_manager()
    if manager is None:
        return "技能系统尚未就绪。"
    return manager.fetch(str(name))
