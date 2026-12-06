"""agent.harness.task_state — TaskStateBlock：将任务状态渲染为【任务状态】上下文文本块。"""
from __future__ import annotations

from typing import Any

from agent.state import AgentState, ItemStatus, Phase, Step, Task


class TaskStateBlock:
    """任务状态层格式化器。"""

    def format(self, state: AgentState) -> str:
        """将任务状态格式化为上下文注入文本块。

        输出包含：当前阶段、任务列表（含各子任务目标与步骤状态）。

        Args:
            state: 当前 Agent 状态。

        Returns:
            格式化后的多行文本块。
        """
        phase: str = state.get("phase", "") or Phase.HYPOTHESIS_GENERATION.value
        tasks: list[dict[str, Any]] = list(state.get("tasks") or [])

        lines: list[str] = [
            "【任务状态】",
            f"当前阶段：{phase}",
        ]

        if not tasks:
            lines.append("任务列表：（空）")
        else:
            lines.append(f"任务列表（共 {len(tasks)} 项）：")
            lines.append("  （注：id=… 为该项唯一标识，回填状态 / 更新 / 取消时均以此 id 定位）")
            for idx, task in enumerate(tasks, start=1):
                lines.append(self._format_task(idx, task))

        return "\n".join(lines)

    def _format_task(self, idx: int, task: dict[str, Any]) -> str:
        """格式化单个子任务及其步骤（含可供工具定位的 task_id / step_id）。"""
        goal: str = task.get("goal", "")
        status: str = task.get("status", "")
        conclusion: str = task.get("conclusion", "")
        tid: str = str(task.get("id") or "")

        header: str = f"  {idx}. (id={tid}) [{status}] {goal}"
        if conclusion:
            header += f" => {conclusion}"

        steps: list[dict[str, Any]] = list(task.get("steps") or [])
        if not steps:
            return header

        step_lines: list[str] = [header]
        for s_idx, step in enumerate(steps, start=1):
            step_lines.append(self._format_step(s_idx, step))
        return "\n".join(step_lines)

    def _format_step(self, idx: int, step: dict[str, Any]) -> str:
        """格式化单个步骤（含可供工具定位的 step_id）。"""
        desc: str = step.get("description", "")
        status: str = step.get("status", ItemStatus.TODO.value)
        conclusion: str = step.get("conclusion", "")
        sid: str = str(step.get("id") or "")

        line: str = f"      - #{idx} (id={sid}) [{status}] {desc}"
        if conclusion:
            line += f" => {conclusion}"
        return line

    @staticmethod
    def find_task_index_by_id(tasks: list[Task], task_id: str) -> int:
        """按 id 定位子任务下标。

        Args:
            tasks: 任务列表。
            task_id: 目标子任务 id。

        Returns:
            子任务下标；未命中时返回 -1。
        """
        for i, t in enumerate(tasks):
            if t.get("id") == task_id:
                return i
        return -1

    @staticmethod
    def find_step_index_by_id(steps: list[Step], step_id: str) -> int:
        """按 id 定位步骤下标。

        Args:
            steps: 步骤列表。
            step_id: 目标步骤 id。

        Returns:
            步骤下标；未命中时返回 -1。
        """
        for i, s in enumerate(steps):
            if s.get("id") == step_id:
                return i
        return -1

    @staticmethod
    def current_task_index(tasks: list[Task]) -> int:
        """定位当前子任务下标（最后一个 in_progress）。

        Args:
            tasks: 任务列表。

        Returns:
            当前子任务下标；无 in_progress 任务时返回 -1。
        """
        for i in range(len(tasks) - 1, -1, -1):
            if tasks[i].get("status") == ItemStatus.IN_PROGRESS.value:
                return i
        return -1

    @staticmethod
    def current_task(state: AgentState) -> Task | None:
        """取当前子任务：最后一个 in_progress 任务，无则退回最后一个任务。

        Args:
            state: 当前 Agent 状态（读取 tasks）。

        Returns:
            当前子任务；任务列表为空时返回 None。
        """
        tasks: list[Task] = list(state.get("tasks") or [])
        if not tasks:
            return None
        idx: int = TaskStateBlock.current_task_index(tasks)
        return tasks[idx] if idx >= 0 else tasks[-1]

    @staticmethod
    def current_step(state: AgentState) -> Step | None:
        """取当前步骤：当前子任务内最后一个 in_progress，无则第一个 todo，仍无则最后一个。

        Args:
            state: 当前 Agent 状态（经 current_task 定位当前子任务后读取其 steps）。

        Returns:
            当前步骤；无子任务或无步骤时返回 None。
        """
        task: Task | None = TaskStateBlock.current_task(state)
        if task is None:
            return None

        steps: list[Step] = list(task.get("steps") or [])
        for step in reversed(steps):
            if step.get("status") == ItemStatus.IN_PROGRESS.value:
                return step
        for step in steps:
            if step.get("status") == ItemStatus.TODO.value:
                return step
        return steps[-1] if steps else None
