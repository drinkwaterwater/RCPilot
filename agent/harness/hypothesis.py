"""agent.harness.hypothesis — HypothesisBlock：渲染【当前假设】上下文块。"""
from __future__ import annotations

from agent.state import AgentState, Hypothesis, HypothesisSource

_SOURCE_LABELS: dict[str, str] = {
    HypothesisSource.USER_INITIAL.value: "用户初定",
    HypothesisSource.USER_SUPPLEMENT.value: "用户补充",
    HypothesisSource.LLM_INITIAL.value: "LLM初定",
    HypothesisSource.LLM_SUPPLEMENT.value: "LLM补充",
}


class HypothesisBlock:
    """当前假设上下文格式化器。"""

    def format(self, state: AgentState) -> str:
        """渲染【当前假设】块。

        Args:
            state: 当前 Agent 状态；无假设或无 description 时返回空字符串。

        Returns:
            【当前假设】文本块；无假设时返回空字符串。
        """
        hypothesis: Hypothesis | None = state.get("current_hypothesis")
        if not hypothesis or not hypothesis.get("description"):
            return ""
        return f"【当前假设】\n{self._describe(hypothesis)}"

    @staticmethod
    def _describe(h: Hypothesis) -> str:
        """渲染单个假设为一行文本。

        Args:
            h: 假设条目。

        Returns:
            形如 `- [status] description（来源 x）` 的单行文本。
        """
        desc: str = h.get("description", "")
        status: str = h.get("status", "")
        source: str = _SOURCE_LABELS.get(h.get("source", ""), "未知")
        reason: str = h.get("reason", "")

        line: str = f"- [{status}] {desc}（来源: {source}）"
        if reason:
            line += f"\n  判定依据: {reason}"
        return line
