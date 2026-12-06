"""agent.harness.messages — ConversationManager：对话消息窗口、陈旧工具消息替换与分层滑动淘汰。"""
from __future__ import annotations

from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, ToolMessage

from base.config import get_section
from base.log import get_logger
from agent.state import AgentState, ConversationState

logger = get_logger(__name__)

_TOOL_KEEP_CHARS: int = 100
_TOOL_OMIT_SUFFIX: str = "...（工具结果已截断，如需重新获取请再次调用对应工具）"


class ConversationManager:
    """对话消息管理：用户消息钉住 + AI/Tool 消息滑动淘汰。"""

    def __init__(self, config: dict[str, Any]) -> None:
        """初始化管理器。

        Args:
            config: messages 相关配置，含 max_recent_chars。
        """
        self._max_recent_chars: int = config.get("max_recent_chars", 80000)

    def build_message_block(
        self, state: AgentState
    ) -> tuple[list[BaseMessage], int]:
        """处理对话消息：用户消息钉住 + AI/Tool 消息分层滑动淘汰。

        处理步骤：
        1. 取尚未被淘汰的近期消息（messages[evicted_count:]）。
        2. 将最后一条 AIMessage 之前的 ToolMessage 替换为占位说明。
        3. 字符数超过 max_recent_chars 时淘汰早期消息；若保留窗口以孤儿
           ToolMessage 开头，回退切点连同其 AIMessage 一起保留，避免拆散调用对。
        4. 已淘汰区间的 HumanMessage 全量钉住，置于注入序列头部。

        Args:
            state: 当前 Agent 状态。

        Returns:
            注入的消息列表, 更新后的 evicted_count。
        """
        messages: list[BaseMessage] = list(state.get("messages") or [])
        conversation: ConversationState = state.get("conversation") or {}
        evicted_count: int = conversation.get("evicted_count", 0) or 0
        evicted_count = max(0, min(evicted_count, len(messages)))

        recent: list[BaseMessage] = self._replace_stale_tool_messages(messages[evicted_count:])
        if self._chars(recent) > self._max_recent_chars and len(recent) > 1:
            cut: int = min(
                self._split_index(recent, self._max_recent_chars), len(recent) - 1
            )
            while cut > 0 and isinstance(recent[cut], ToolMessage):
                cut -= 1
            if cut > 0:
                evicted_count += cut
                recent = recent[cut:]
                logger.debug("对话窗口滑动淘汰 %d 条早期消息", cut)

        pinned: list[BaseMessage] = [
            m for m in messages[:evicted_count] if isinstance(m, HumanMessage)
        ]
        return pinned + recent, evicted_count

    def _replace_stale_tool_messages(self, messages: list[BaseMessage]) -> list[BaseMessage]:
        """将最后一条 AIMessage 之前的 ToolMessage 内容截断为前 100 字符 + 提示。

        内容不超过 100 字符的原样保留（短结果无需截断）。

        Args:
            messages: 待处理消息列表。

        Returns:
            处理后的新消息列表。
        """
        last_ai: int = -1
        for i, m in enumerate(messages):
            if isinstance(m, AIMessage):
                last_ai = i

        result: list[BaseMessage] = []
        for i, m in enumerate(messages):
            if isinstance(m, ToolMessage) and i < last_ai:
                text: str = str(m.content)
                if len(text) > _TOOL_KEEP_CHARS:
                    truncated: str = text[:_TOOL_KEEP_CHARS] + _TOOL_OMIT_SUFFIX
                    result.append(m.model_copy(update={"content": truncated}))
                else:
                    result.append(m)
            else:
                result.append(m)
        return result

    def _split_index(self, recent: list[BaseMessage], limit: int) -> int:
        """从尾部反向累加，求出保留窗口起点（该点之前的消息进入压缩）。

        Args:
            recent: 待处理的近期消息列表。
            limit: 保留窗口的字符上限（即 max_recent_chars）。

        Returns:
            保留窗口起始下标；全部消息均在限额内时返回 0。
        """
        acc: int = 0
        for i in range(len(recent) - 1, -1, -1):
            acc += self._chars([recent[i]])
            if acc > limit:
                return i + 1
        return 0

    def _chars(self, messages: list[BaseMessage]) -> int:
        """估算一组消息的字符总量。"""
        return sum(len(str(m.content)) for m in messages)


class ConversationBlock:
    """对话层组装器：钉住的早期用户消息 + 近期消息窗口（含工具消息截断与滑动淘汰）。"""

    @staticmethod
    def build(state: AgentState) -> tuple[list[BaseMessage], int]:
        """组装对话层消息并返回淘汰元数据更新。

        工具消息截断、超出字符预算时淘汰早期消息等具体处理，均由模块级
        ConversationManager 单例完成；本类只承接统一的 AgentState 入参。

        Args:
            state: 当前 Agent 状态。

        Returns:
            注入的消息列表, 更新后的 evicted_count。
        """
        return get_conversation_manager().build_message_block(state)


_instance: ConversationManager | None = None


def get_conversation_manager() -> ConversationManager:
    """返回模块级 ConversationManager 单例。"""
    global _instance
    if _instance is None:
        context_cfg: dict[str, Any] = get_section("agent").get("context", {}) or {}
        _instance = ConversationManager(context_cfg.get("messages", {}) or {})
    return _instance


def set_conversation_manager(mgr: ConversationManager) -> None:
    """写入模块级 ConversationManager 单例。

    Args:
        mgr: 待注册的 ConversationManager 实例。
    """
    global _instance
    _instance = mgr
