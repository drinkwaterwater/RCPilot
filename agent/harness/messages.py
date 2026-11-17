"""agent.harness.messages — ConversationManager：对话消息窗口、陈旧工具消息替换与早期压缩摘要。"""
from __future__ import annotations

from typing import Any

from langchain_core.messages import AIMessage, BaseMessage, HumanMessage, SystemMessage, ToolMessage

from base.config import get_section
from base.log import get_logger
from agent.llm.llm import get_llm
from agent.state import AgentState, ConversationState

logger = get_logger(__name__)

_TOOL_KEEP_CHARS: int = 100
_TOOL_OMIT_SUFFIX: str = "...（工具结果已截断，如需重新获取请再次调用对应工具）"

_COMPRESS_INSTRUCTION: str = (
    "你是 RCPilot 故障诊断 Agent 的历史压缩器。请把「较早的对话内容」并入「既有摘要」，"
    "输出一份新的结构化摘要，供后续排查直接复用。\n"
    "\n"
    "按优先级保留：\n"
    "1. 用户的纠错、指导与偏好：尽量保留原话，不得改写或省略；\n"
    "2. 用户提出的问题与补充背景：谁、何时、哪台机器 / 服务、什么现象，保留原始表述；\n"
    "3. 关键证据原文：主机 / 服务 / 实例名、指标名与具体数值、时间点、日志关键行，"
    "原样保留，禁止概括为「指标异常」「日志有报错」这类模糊描述；\n"
    "4. 已尝试但无结论的方向：做了什么、为何中止，避免后续重复排查。\n"
    "\n"
    "不必保留：寒暄、过程性说明、冗长的工具原始输出，以及系统状态已记录的条目。\n"
    "\n"
    "输出要求：\n"
    "- 若存在既有摘要，与新内容合并去重，按时间顺序组织，不要丢弃仍然有效的历史信息；\n"
    "- 使用简洁的分点列表，控制在 1000 字以内；\n"
    "- 仅输出摘要正文，不要添加前言、解释或代码块标记。"
)


class ConversationManager:
    """对话消息管理 + 早期消息压缩。"""

    def __init__(self, config: dict[str, Any]) -> None:
        """初始化管理器。

        Args:
            config: messages 相关配置，含 max_recent_chars。
        """
        self._max_recent_chars: int = config.get("max_recent_chars", 80000)

    def build_message_block(
        self, state: AgentState
    ) -> tuple[list[BaseMessage], str, int]:
        """处理对话消息。

        处理步骤：
        1. 取尚未被摘要覆盖的近期消息（messages[summarized_count:]）。
        2. 将最后一条 AIMessage 之前的 ToolMessage 替换为占位说明。
        3. 字符数超过 max_recent_chars 时，把早期消息压缩进结构化摘要，仅保留近期窗口。

        Args:
            state: 当前 Agent 状态。

        Returns:
            注入的消息列表, 更新后的摘要, 更新后的 summarized_count。
        """
        messages: list[BaseMessage] = list(state.get("messages") or [])
        conversation: ConversationState = state.get("conversation") or {}
        history_summary: str = conversation.get("history_summary", "") or ""
        summarized_count: int = conversation.get("summarized_count", 0) or 0

        summarized_count = max(0, min(summarized_count, len(messages)))
        recent: list[BaseMessage] = self._replace_stale_tool_messages(messages[summarized_count:])

        summary: str = history_summary
        new_count: int = summarized_count

        total_chars: int = self._chars(recent)
        if total_chars > self._max_recent_chars and len(recent) > 1:
            cut: int = self._split_index(recent, self._max_recent_chars)
            if cut > 0:
                early: list[BaseMessage] = recent[:cut]
                summary = self._compress(summary, early)
                new_count = summarized_count + cut
                recent = recent[cut:]

        injected: list[BaseMessage] = []
        if summary:
            injected.append(SystemMessage(content=summary))
        injected.extend(recent)
        return injected, summary, new_count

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

    def _compress(self, previous_summary: str, messages: list[BaseMessage]) -> str:
        """调用大模型把早期消息与既有摘要合并压缩为新的结构化摘要。

        Args:
            previous_summary: 既有摘要文本。
            messages: 本轮需并入摘要的早期消息。

        Returns:
            新的摘要文本；模型不可用时降级为保留既有摘要。
        """
        transcript: str = "\n".join(f"[{type(m).__name__}] {m.content}" for m in messages)
        prompt_messages: list[BaseMessage] = [
            SystemMessage(content=_COMPRESS_INSTRUCTION),
        ]
        if previous_summary:
            prompt_messages.append(
                HumanMessage(content=f"既有摘要：\n{previous_summary}")
            )
        prompt_messages.append(
            HumanMessage(content=f"较早的对话内容：\n{transcript}")
        )

        try:
            reply = get_llm().invoke(prompt_messages)
            return str(reply.content)
        except Exception as e:  # noqa: BLE001 - 压缩失败降级，保留既有摘要
            logger.warning("对话压缩调用失败，降级保留既有摘要: %s", e)
            return previous_summary


class ConversationBlock:
    """对话层组装器：早期摘要 + 近期消息窗口（含工具消息截断与超长压缩）。"""

    @staticmethod
    def build(state: AgentState) -> tuple[list[BaseMessage], str, int]:
        """组装对话层消息并返回压缩元数据更新。

        工具消息截断、超出字符预算时压缩早期消息等具体处理，均由模块级
        ConversationManager 单例完成；本类只承接统一的 AgentState 入参。

        Args:
            state: 当前 Agent 状态。

        Returns:
            注入的消息列表, 更新后的摘要, 更新后的 summarized_count。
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
