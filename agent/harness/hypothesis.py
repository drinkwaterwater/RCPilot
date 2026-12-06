"""agent.harness.hypothesis — HypothesisBlock：渲染【当前假设】与【已判定假设】上下文块。"""
from __future__ import annotations

from agent.state import AgentState, Hypothesis, HypothesisSource, ItemStatus

_SOURCE_LABELS: dict[str, str] = {
    HypothesisSource.USER_INITIAL.value: "用户初定",
    HypothesisSource.USER_SUPPLEMENT.value: "用户补充",
    HypothesisSource.LLM_INITIAL.value: "LLM初定",
    HypothesisSource.LLM_SUPPLEMENT.value: "LLM补充",
}

_ADJUDICATED: set[str] = {ItemStatus.CONFIRMED.value, ItemStatus.CANCELLED.value}


class HypothesisBlock:
    """当前假设与已判定假设上下文格式化器。"""

    def format(self, state: AgentState) -> str:
        """渲染【当前假设】与【已判定假设】块。

        Args:
            state: 当前 Agent 状态；已判定清单取自 hypotheses 历史（含判定原因），
                排除当前假设自身；两者均空时返回空字符串。

        Returns:
            当前假设与已判定假设文本块。
        """
        hypothesis: Hypothesis | None = state.get("current_hypothesis")
        current_id: str = str((hypothesis or {}).get("id") or "")
        adjudicated: list[Hypothesis] = [
            h for h in (state.get("hypotheses") or [])
            if str(h.get("id")) != current_id
            and h.get("status") in _ADJUDICATED
            and h.get("description")
        ]

        parts: list[str] = []
        if hypothesis and hypothesis.get("description"):
            parts.append(f"【当前假设】\n{self._describe(hypothesis)}")
        if adjudicated:
            lines: str = "\n".join(self._describe(h) for h in adjudicated)
            parts.append(f"【已判定假设】（cancelled 项勿再提出，已验证断言可复用）\n{lines}")
        return "\n\n".join(parts)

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
