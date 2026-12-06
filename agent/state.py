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


class ConversationState(TypedDict, total=False):
    """对话窗口元数据分组。"""

    evicted_count: int        # 已被滑动淘汰的早期消息条数


def merge_structured_memory(
    existing: MemoryState | None, update: MemoryState | None
) -> MemoryState:
    """结构化记忆 reducer：按 entry id 并集合并，保留既有顺序、追加新条目。

    ToolNode 在同一 superstep 并行执行多个 save_structured_memory 时，各工具
    基于旧 state 写回全量条目；本 reducer 以 id 去重合并，保证并行新增不丢失、不重复。

    Args:
        existing: 已累计的结构化记忆状态。
        update: 单个工具写回的结构化记忆状态。

    Returns:
        合并后的 MemoryState。
    """
    merged: list[StructuredMemoryEntry] = list((existing or {}).get("structured") or [])
    seen: set[str] = {str(e.get("id")) for e in merged}
    for entry in (update or {}).get("structured") or []:
        eid: str = str(entry.get("id"))
        if eid not in seen:
            merged.append(entry)
            seen.add(eid)
    return MemoryState(structured=merged)


def merge_hypotheses(
    existing: list[Hypothesis] | None, update: list[Hypothesis] | None
) -> list[Hypothesis]:
    """假设历史 reducer：按 id 合并，新增项追加、既有项字段由 update 覆盖。

    create_hypothesis 追加新假设，adjudicate_hypothesis 按 id 回填判定状态与 reason，
    保证已判定假设（含排除原因）不随 current_hypothesis 覆盖而丢失。

    Args:
        existing: 已累计的假设历史列表。
        update: 单个工具写回的假设条目列表。

    Returns:
        合并后的假设历史列表。
    """
    merged: list[Hypothesis] = [dict(h) for h in (existing or [])]
    index: dict[str, int] = {str(h.get("id")): i for i, h in enumerate(merged)}
    for hyp in update or []:
        hid: str = str(hyp.get("id"))
        if hid in index:
            merged[index[hid]] = {**merged[index[hid]], **hyp}
        else:
            merged.append(dict(hyp))
            index[hid] = len(merged) - 1
    return merged


def merge_tasks(existing: list[Task] | None, update: list[Task] | None) -> list[Task]:
    """任务列表 reducer：按 task id 合并，嵌套按 step id 递归合并步骤。

    ToolNode 在同一 superstep 并行执行多个任务类工具（add_task / add_step 等）时，
    各工具基于旧 state 写回全量任务；本 reducer 以 id 为准——新增项追加、既有项
    任务级字段（status / conclusion / goal）由 update 覆盖、steps 递归按 id 合并，
    从而保证并行新增任务 / 新增步骤不互相覆盖丢失，且 complete_task / cancel_task
    的任务级状态变更能正确持久化。

    Args:
        existing: 已累计的任务列表。
        update: 单个工具写回的任务列表。

    Returns:
        合并后的任务列表。
    """
    merged: list[Task] = [dict(t) for t in (existing or [])]
    task_index: dict[str, int] = {str(t.get("id")): i for i, t in enumerate(merged)}
    for task in update or []:
        tid: str = str(task.get("id"))
        if tid not in task_index:
            merged.append(dict(task))
            task_index[tid] = len(merged) - 1
            continue
        cur: Task = merged[task_index[tid]]
        steps: list[Step] = [dict(s) for s in (cur.get("steps") or [])]
        step_index: dict[str, int] = {str(s.get("id")): i for i, s in enumerate(steps)}
        for step in task.get("steps") or []:
            sid: str = str(step.get("id"))
            if sid not in step_index:
                steps.append(dict(step))
                step_index[sid] = len(steps) - 1
            else:
                steps[step_index[sid]].update(step)
        merged[task_index[tid]] = {**cur, **task, "steps": steps}
    return merged


class AgentState(TypedDict, total=False):
    """LangGraph 主图的共享状态（单状态机 · 单假设 · 任务列表）。

    层级关系为「假设 → 任务列表 tasks → 子任务 Task → 步骤列表 steps → 步骤 Step」，
    tasks 列表按顺序累积即整轮诊断的排查轨迹。

    messages / tasks / hypotheses / memory 各用 reducer 合并同一 superstep 内的并行更新（避免
    InvalidUpdateError）；其余标量字段为覆盖式更新。
    """

    messages: Annotated[list[Any], add_messages]     # 完整对话历史，由 add_messages 追加合并
    phase: str                                       # 单状态机阶段（Phase.value）
    current_hypothesis: Hypothesis                   # 单一当前假设
    hypotheses: Annotated[list[Hypothesis], merge_hypotheses]  # 假设历史（创建即入列，判定回填 status/reason）
    tasks: Annotated[list[Task], merge_tasks]        # 任务列表（reducer 合并并行新增，累积即排查轨迹）
    memory: Annotated[MemoryState, merge_structured_memory]  # 记忆上下文（reducer 合并并行新增）
    conversation: ConversationState                  # 对话窗口元数据（滑动淘汰计数）
    pending_questions: list[str]                     # 待用户回复的追问清单（ask_user 写入，顺序即问答一一对应；新一轮用户输入时清空）
    err_msg: str | None                              # 异常错误信息


def next_task_id(tasks: list[Task]) -> str:
    """生成下一个子任务的短 id（t1、t2…）。

    扫描现有任务 id 取最大序号 +1，避免与已取消 / 已删除项的 id 冲突。

    Args:
        tasks: 当前任务列表。

    Returns:
        形如 "t{n}" 的新任务 id。
    """
    max_n: int = 0
    for t in tasks or []:
        tid: str = str(t.get("id") or "")
        if tid.startswith("t") and tid[1:].isdigit():
            max_n = max(max_n, int(tid[1:]))
    return f"t{max_n + 1}"


def next_step_id(task_id: str, steps: list[Step]) -> str:
    """生成指定子任务下的下一个步骤短 id（如 t1s1、t1s2）。

    扫描现有步骤 id 取最大序号 +1，避免与已取消 / 已删除步骤冲突。

    Args:
        task_id: 所属子任务 id。
        steps: 该子任务当前的步骤列表。

    Returns:
        形如 "{task_id}s{n}" 的新步骤 id。
    """
    prefix: str = f"{task_id}s"
    max_n: int = 0
    for s in steps or []:
        sid: str = str(s.get("id") or "")
        tail: str = sid[len(prefix):] if sid.startswith(prefix) else ""
        if tail.isdigit():
            max_n = max(max_n, int(tail))
    return f"{prefix}{max_n + 1}"


def new_step(
    description: str,
    *,
    status: str = ItemStatus.TODO.value,
    step_id: str | None = None,
) -> Step:
    """构造一个带 id 的初始步骤。

    Args:
        description: 步骤描述（含"动作 + 预期判据"）。
        status: 初始状态，默认待办。
        step_id: 步骤 id；为空时回退到随机短 id。

    Returns:
        字段齐备的 Step。
    """
    return Step(
        id=step_id or f"s{uuid.uuid4().hex[:8]}",
        description=description,
        status=status,
        conclusion="",
    )


def new_task(
    goal: str,
    steps: list[Step] | None = None,
    *,
    task_id: str | None = None,
) -> Task:
    """构造一个带 id 的初始子任务。

    Args:
        goal: 子任务目标。
        steps: 初始步骤列表，默认空列表。
        task_id: 子任务 id；为空时回退到随机短 id。

    Returns:
        字段齐备、状态为 in_progress 的 Task。
    """
    return Task(
        id=task_id or f"t{uuid.uuid4().hex[:8]}",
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
        hypotheses=[],
        tasks=[],
        memory=MemoryState(structured=[]),
        conversation=ConversationState(evicted_count=0),
        pending_questions=[],
        err_msg=None,
    )
