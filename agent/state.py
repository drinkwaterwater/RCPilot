"""agent.state — Agent 公共类型定义：Phase 单状态机、Step、Task、Hypothesis、记忆条目、上下文分组、AgentState。"""
from __future__ import annotations

import uuid
from enum import Enum
from typing import Annotated, Any, TypedDict

from langgraph.graph.message import add_messages


class Phase(str, Enum):
    """诊断任务单状态机的阶段枚举（agent 行为阶段）。"""

    HYPOTHESIS_GENERATION = "HYPOTHESIS_GENERATION"     # 生成假设（单个）
    TASK_UPDATE = "TASK_UPDATE"                         # 更新任务（一次一个子任务）
    TASK_EXECUTION = "TASK_EXECUTION"                   # 执行任务
    ROUND_SUMMARY = "ROUND_SUMMARY"                     # 本轮总结
    REFLECTION = "REFLECTION"                           # 反思
    REPORT = "REPORT"                                   # 生成报告（终止阶段）


class ItemStatus(str, Enum):
    """通用条目状态。

    各取值含义：
        TODO        待办：尚未开始。
        IN_PROGRESS 处理中：正在执行或验证。
        CONFIRMED   已确认：完成并经确认。
        CANCELLED   已取消：作废，或被否定。
    """

    TODO = "todo"
    IN_PROGRESS = "in_progress"
    CONFIRMED = "confirmed"
    CANCELLED = "cancelled"


class HypothesisSource(str, Enum):
    """假设的来源渠道与提出时机。"""

    USER_INITIAL = "user_initial"          # 用户初定：用户首次提出的假设
    USER_SUPPLEMENT = "user_supplement"    # 用户补充：用户后续追加的假设
    LLM_INITIAL = "llm_initial"            # LLM 初定：大模型首次推理生成的假设
    LLM_SUPPLEMENT = "llm_supplement"      # LLM 补充：大模型后续追加生成的假设


class Step(TypedDict, total=False):
    """诊断步骤。"""

    id: str
    description: str
    status: str          # ItemStatus.value
    conclusion: str      # 步骤结论（完成后回填）


class Task(TypedDict, total=False):
    """子任务。"""

    id: str
    goal: str            # 子任务目标
    status: str          # ItemStatus.value
    steps: list[Step]
    conclusion: str      # 子任务结论（完成后回填）


class Hypothesis(TypedDict, total=False):
    """当前根因假设（单假设模型，一次只聚焦一个）。"""

    id: str
    description: str
    status: str                  # ItemStatus.value
    source: str                  # HypothesisSource.value
    reason: str                  # 反思阶段判定依据（confirmed/cancelled 的理由）


class StructuredMemoryEntry(TypedDict, total=False):
    """一条结构化确定性事实记忆。

    category 取值语义：
        symptom     已确认的故障症状事实。
        metric      关键指标数据点。
        rejected    已排除的假设及排除原因。
        constraint  用户声明的操作约束。
        environment 环境事实。
    """

    id: str
    category: str
    key: str
    value: str
    source: str


class UnstructuredMemoryEntry(TypedDict, total=False):
    """一条非结构化经验记忆。

    type 取值语义：
        experience  单次排查的实例经验（现象→证据→根因→处置）。
        pattern     多次实例归纳出的可复用判别模式。
        lesson      负向教训：误判纠偏与后续行为约束。
    """

    id: str
    type: str
    summary: str
    scenarios: list[str]
    content: str


class MemoryState(TypedDict, total=False):
    """记忆上下文分组：仅结构化确定性事实（需随 checkpoint 持久化）。

    非结构化经验记忆不落 state，组装上下文时从向量库现场检索。
    """

    structured: list[StructuredMemoryEntry]


class KnowledgeState(TypedDict, total=False):
    """知识上下文分组：RAG 检索结果。"""

    background: str           # 项目背景知识
    historical: str           # 历史排查知识


class ConversationState(TypedDict, total=False):
    """对话压缩元数据分组。"""

    history_summary: str      # 早期对话压缩摘要
    summarized_count: int     # 已被摘要覆盖的消息条数


class AgentState(TypedDict, total=False):
    """LangGraph 主图的共享状态（单状态机 · 单假设 · 任务列表）。

    层级关系为「假设 → 任务列表 tasks → 子任务 Task → 步骤列表 steps → 步骤 Step」，
    tasks 列表按顺序累积即整轮诊断的排查轨迹。

    messages 使用 add_messages reducer 以追加方式合并；其余字段为覆盖式更新。
    """

    messages: Annotated[list[Any], add_messages]     # 完整对话历史，由 add_messages 追加合并
    phase: str                                       # 单状态机阶段（Phase.value）
    current_hypothesis: Hypothesis                   # 单一当前假设
    tasks: list[Task]                                # 任务列表，累积即排查轨迹
    memory: MemoryState                              # 记忆上下文（结构化事实）
    knowledge: KnowledgeState                        # 知识上下文（RAG）
    conversation: ConversationState                  # 对话压缩元数据
    pending_question: str                            # 待用户回复的追问（ask_user 写入，新一轮用户输入时清空）
    err_msg: str | None                              # 异常错误信息


def new_step(description: str, *, status: str = ItemStatus.TODO.value) -> Step:
    """构造一个带唯一 id 的初始步骤。

    Args:
        description: 步骤描述（含"动作 + 预期判据"）。
        status: 初始状态，默认待办。

    Returns:
        字段齐备的 Step。
    """
    return Step(
        id=uuid.uuid4().hex,
        description=description,
        status=status,
        conclusion="",
    )


def new_task(goal: str, steps: list[Step] | None = None) -> Task:
    """构造一个带唯一 id 的初始子任务。

    Args:
        goal: 子任务目标。
        steps: 初始步骤列表，默认空列表。

    Returns:
        字段齐备、状态为 in_progress 的 Task。
    """
    return Task(
        id=uuid.uuid4().hex,
        goal=goal,
        status=ItemStatus.IN_PROGRESS.value,
        steps=list(steps or []),
        conclusion="",
    )


def new_hypothesis(
    description: str,
    *,
    source: str = HypothesisSource.LLM_INITIAL.value,
    status: str = ItemStatus.IN_PROGRESS.value,
) -> Hypothesis:
    """构造一个带唯一 id 的当前假设。

    Args:
        description: 假设描述。
        source: 假设来源，默认 LLM 初定。
        status: 初始状态，默认 in_progress。

    Returns:
        字段齐备的 Hypothesis。
    """
    return Hypothesis(
        id=uuid.uuid4().hex,
        description=description,
        status=status,
        source=source,
        reason="",
    )


def new_agent_state() -> AgentState:
    """构造一个初始化的空 Agent 状态。

    Returns:
        字段齐备、phase 默认 HYPOTHESIS_GENERATION 的初始 AgentState。
    """
    return AgentState(
        messages=[],
        phase=Phase.HYPOTHESIS_GENERATION.value,
        current_hypothesis=Hypothesis(),
        tasks=[],
        memory=MemoryState(structured=[]),
        knowledge=KnowledgeState(background="", historical=""),
        conversation=ConversationState(history_summary="", summarized_count=0),
        pending_question="",
        err_msg=None,
    )
