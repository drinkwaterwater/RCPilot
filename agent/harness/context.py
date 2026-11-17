"""agent.harness.context — ContextAssembler：编排各 Block 类，按分层顺序组装 LLM 输入上下文。"""
from __future__ import annotations

from typing import Any

from langchain_core.messages import BaseMessage, SystemMessage

from base.log import get_logger
from agent.state import AgentState, ConversationState
from agent.harness.prompts import SystemPromptBlock
from agent.harness.task_state import TaskStateBlock
from agent.harness.hypothesis import HypothesisBlock
from agent.harness.knowledge import KnowledgeBlock
from agent.harness.messages import ConversationBlock
from agent.harness.memory import MemoryBlock
from agent.harness.skills import SkillBlock

logger = get_logger(__name__)


class ContextAssembler:
    """上下文组装器：将系统指令、任务状态、假设、记忆、技能目录、知识、对话历史
    分层拼装为发送给大模型的完整消息序列。"""

    def __init__(self) -> None:
        """初始化组装器：持有各层 Block，运行时数据一律取自模块级单例。"""
        self._prompt_block: SystemPromptBlock = SystemPromptBlock()
        self._task_state_block: TaskStateBlock = TaskStateBlock()
        self._hypothesis_block: HypothesisBlock = HypothesisBlock()
        self._memory_block: MemoryBlock = MemoryBlock()
        self._skill_block: SkillBlock = SkillBlock()
        self._knowledge_block: KnowledgeBlock = KnowledgeBlock()
        self._conversation_block: ConversationBlock = ConversationBlock()

    def assemble(self, state: AgentState) -> dict[str, Any]:
        """组装完整的 LLM 输入上下文。

        组装顺序（作为 SystemMessage 序列 + 对话消息）：
        1. System prompt（基础指令 + 阶段动态提示）
        2. 任务状态层（全量注入）
        3. 当前假设
        4. 记忆层（已确认事实全量 + 按当前任务/步骤检索的非结构化经验）
        5. Skill 目录（渐进式披露）
        6. 知识层（仅假设生成阶段注入）
        7. 早期对话摘要 + 近期对话消息

        所有块渲染入口统一以 AgentState 为唯一入参，各自负责读取所需字段。

        Args:
            state: 当前 Agent 状态。

        Returns:
            字典含 messages（组装后的消息列表）与 conversation（压缩元数据更新）。
        """
        texts: list[str] = [
            self._prompt_block.format(state),
            self._task_state_block.format(state),
            self._hypothesis_block.format(state),
            self._memory_block.format(state),
            self._skill_block.format(state),
            self._knowledge_block.format(state),
        ]
        blocks: list[BaseMessage] = [
            SystemMessage(content=text) for text in texts if text
        ]

        convo_msgs, summary, new_count = self._conversation_block.build(state)
        blocks.extend(convo_msgs)

        return {
            "messages": blocks,
            "conversation": ConversationState(
                history_summary=summary, summarized_count=new_count
            ),
        }
