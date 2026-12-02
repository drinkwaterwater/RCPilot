"""task_control 工具：子任务与步骤的增删改查。"""
from __future__ import annotations

from typing import Any

from langchain_core.messages import ToolMessage
from langgraph.prebuilt import ToolRuntime
from langgraph.types import Command

from agent.harness.task_state import TaskStateBlock
from agent.harness.tools import ToolMeta, register_tool
from agent.state import (
    ItemStatus,
    Step,
    new_step,
    new_task,
    next_step_id,
    next_task_id,
)


def _clone_tasks(runtime: ToolRuntime) -> list[dict[str, Any]]:
    """深拷贝当前 state.tasks 列表。"""
    return [dict(t) for t in (runtime.state.get("tasks") or [])]


def _err(runtime: ToolRuntime, msg: str) -> Command:
    """构造错误 ToolMessage 的 Command（不修改其他 state）。"""
    return Command(update={
        "messages": [ToolMessage(content=msg, tool_call_id=runtime.tool_call_id)]
    })


ADD_TASK_META: ToolMeta = ToolMeta(
    name="add_task",
    description="追加一个新的子任务到任务列表；steps 省略时创建零步骤子任务，可后续用 add_step 补充。",
    namespace="diagnostic",
    permission_level=1,
)


@register_tool(ADD_TASK_META)
def add_task(goal: str, steps: list[str] | None = None, runtime: ToolRuntime = None) -> Command:
    """追加新子任务。

    Args:
        goal: 子任务目标描述。
        steps: 初始步骤描述列表（可选），每项为"动作+预期判据"；省略时创建零步骤子任务，可后续用 add_step 补充。

    Returns:
        Command 更新 state.tasks。
    """
    tasks = _clone_tasks(runtime)
    task_id: str = next_task_id(tasks)
    step_objs: list[Step] = [
        new_step(desc, step_id=f"{task_id}s{i}")
        for i, desc in enumerate(steps or [], start=1)
    ]
    tasks.append(dict(new_task(goal, step_objs, task_id=task_id)))
    return Command(update={
        "tasks": tasks,
        "messages": [ToolMessage(
            content=f"已添加子任务 {task_id}: {goal}（含 {len(step_objs)} 个步骤）",
            tool_call_id=runtime.tool_call_id,
        )],
    })


COMPLETE_TASK_META: ToolMeta = ToolMeta(
    name="complete_task",
    description="标记子任务为已完成并回填结论。",
    namespace="diagnostic",
    permission_level=1,
)


@register_tool(COMPLETE_TASK_META)
def complete_task(task_id: str, conclusion: str, runtime: ToolRuntime = None) -> Command:
    """完成子任务。

    Args:
        task_id: 目标子任务 id。
        conclusion: 子任务结论。

    Returns:
        Command 更新 state.tasks。
    """
    tasks = _clone_tasks(runtime)
    idx = TaskStateBlock.find_task_index_by_id(tasks, task_id)
    if idx < 0:
        return _err(runtime, f"complete_task 失败: 未找到 task_id={task_id}")
    tasks[idx]["status"] = ItemStatus.CONFIRMED.value
    tasks[idx]["conclusion"] = conclusion
    return Command(update={
        "tasks": tasks,
        "messages": [ToolMessage(
            content=f"子任务已完成: {tasks[idx].get('goal', '')}",
            tool_call_id=runtime.tool_call_id,
        )],
    })


CANCEL_TASK_META: ToolMeta = ToolMeta(
    name="cancel_task",
    description="取消子任务。",
    namespace="diagnostic",
    permission_level=1,
)


@register_tool(CANCEL_TASK_META)
def cancel_task(task_id: str, runtime: ToolRuntime = None) -> Command:
    """取消子任务。

    Args:
        task_id: 目标子任务 id。

    Returns:
        Command 更新 state.tasks。
    """
    tasks = _clone_tasks(runtime)
    idx = TaskStateBlock.find_task_index_by_id(tasks, task_id)
    if idx < 0:
        return _err(runtime, f"cancel_task 失败: 未找到 task_id={task_id}")
    tasks[idx]["status"] = ItemStatus.CANCELLED.value
    return Command(update={
        "tasks": tasks,
        "messages": [ToolMessage(
            content=f"子任务已取消: {tasks[idx].get('goal', '')}",
            tool_call_id=runtime.tool_call_id,
        )],
    })


ADD_STEP_META: ToolMeta = ToolMeta(
    name="add_step",
    description="向当前进行中的子任务追加一个步骤。",
    namespace="diagnostic",
    permission_level=1,
)


@register_tool(ADD_STEP_META)
def add_step(description: str, runtime: ToolRuntime = None) -> Command:
    """追加步骤到当前进行中的子任务。

    Args:
        description: 步骤描述（含动作+预期判据）。

    Returns:
        Command 更新 state.tasks。
    """
    tasks = _clone_tasks(runtime)
    idx = TaskStateBlock.current_task_index(tasks)
    if idx < 0:
        return _err(runtime, "add_step 失败: 当前无进行中的子任务")
    task_id: str = str(tasks[idx].get("id") or "")
    steps: list[dict[str, Any]] = list(tasks[idx].get("steps") or [])
    step_id: str = next_step_id(task_id, steps)
    steps.append(dict(new_step(description, step_id=step_id)))
    tasks[idx]["steps"] = steps
    return Command(update={
        "tasks": tasks,
        "messages": [ToolMessage(
            content=f"已添加步骤 {step_id}: {description}",
            tool_call_id=runtime.tool_call_id,
        )],
    })


COMPLETE_STEP_META: ToolMeta = ToolMeta(
    name="complete_step",
    description="标记步骤为已完成并回填结论。",
    namespace="diagnostic",
    permission_level=1,
)


@register_tool(COMPLETE_STEP_META)
def complete_step(step_id: str, conclusion: str, runtime: ToolRuntime = None) -> Command:
    """完成步骤。

    Args:
        step_id: 目标步骤 id。
        conclusion: 步骤结论。

    Returns:
        Command 更新 state.tasks。
    """
    tasks = _clone_tasks(runtime)
    for task in tasks:
        steps: list[dict[str, Any]] = list(task.get("steps") or [])
        s_idx = TaskStateBlock.find_step_index_by_id(steps, step_id)
        if s_idx >= 0:
            steps[s_idx]["status"] = ItemStatus.CONFIRMED.value
            steps[s_idx]["conclusion"] = conclusion
            task["steps"] = steps
            return Command(update={
                "tasks": tasks,
                "messages": [ToolMessage(
                    content=f"步骤已完成: {steps[s_idx].get('description', '')}",
                    tool_call_id=runtime.tool_call_id,
                )],
            })
    return _err(runtime, f"complete_step 失败: 未找到 step_id={step_id}")


UPDATE_STEP_META: ToolMeta = ToolMeta(
    name="update_step",
    description="更新步骤描述。",
    namespace="diagnostic",
    permission_level=1,
)


@register_tool(UPDATE_STEP_META)
def update_step(step_id: str, description: str, runtime: ToolRuntime = None) -> Command:
    """更新步骤描述。

    Args:
        step_id: 目标步骤 id。
        description: 新的步骤描述。

    Returns:
        Command 更新 state.tasks。
    """
    tasks = _clone_tasks(runtime)
    for task in tasks:
        steps: list[dict[str, Any]] = list(task.get("steps") or [])
        s_idx = TaskStateBlock.find_step_index_by_id(steps, step_id)
        if s_idx >= 0:
            steps[s_idx]["description"] = description
            task["steps"] = steps
            return Command(update={
                "tasks": tasks,
                "messages": [ToolMessage(
                    content=f"步骤已更新: {description}",
                    tool_call_id=runtime.tool_call_id,
                )],
            })
    return _err(runtime, f"update_step 失败: 未找到 step_id={step_id}")


CANCEL_STEP_META: ToolMeta = ToolMeta(
    name="cancel_step",
    description="取消步骤。",
    namespace="diagnostic",
    permission_level=1,
)


@register_tool(CANCEL_STEP_META)
def cancel_step(step_id: str, runtime: ToolRuntime = None) -> Command:
    """取消步骤。

    Args:
        step_id: 目标步骤 id。

    Returns:
        Command 更新 state.tasks。
    """
    tasks = _clone_tasks(runtime)
    for task in tasks:
        steps: list[dict[str, Any]] = list(task.get("steps") or [])
        s_idx = TaskStateBlock.find_step_index_by_id(steps, step_id)
        if s_idx >= 0:
            steps[s_idx]["status"] = ItemStatus.CANCELLED.value
            task["steps"] = steps
            return Command(update={
                "tasks": tasks,
                "messages": [ToolMessage(
                    content=f"步骤已取消: {steps[s_idx].get('description', '')}",
                    tool_call_id=runtime.tool_call_id,
                )],
            })
    return _err(runtime, f"cancel_step 失败: 未找到 step_id={step_id}")
