"""agent.harness.knowledge — KnowledgeBlock：渲染【项目背景】/【历史排查参考】上下文块。"""
from __future__ import annotations

from agent.state import AgentState, KnowledgeState, Phase


class KnowledgeBlock:
    """知识层上下文格式化器：把知识文本渲染为带标题的上下文块。"""

    def format(self, state: AgentState) -> str:
        """渲染知识层上下文块（仅假设生成阶段）。

        Args:
            state: 当前 Agent 状态。

        Returns:
            拼接后的知识文本块；非假设生成阶段或无可注入知识时返回空字符串。
        """
        phase: str = state.get("phase", "") or ""
        if phase != Phase.HYPOTHESIS_GENERATION.value:
            return ""

        knowledge: KnowledgeState = state.get("knowledge") or {}
        parts: list[str] = []

        background: str = knowledge.get("background", "") or ""
        if background:
            parts.append(f"【项目背景】\n{background}")

        historical: str = knowledge.get("historical", "") or ""
        if historical:
            parts.append(f"【历史排查参考】\n{historical}")

        return "\n\n".join(parts)
