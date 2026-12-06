from __future__ import annotations

from typing import Any

from langchain_core.messages import ToolMessage
from rich.console import Console
from rich.live import Live
from rich.markdown import Markdown

from agent.harness.task_state import TaskStateBlock
from repl.common import PHASE_CN


class RenderMixin:
    _console: Console
    _streaming: bool
    _token_buf: list[str]
    _in_stream: bool
    _live: Live | None
    _phase: str

    def _end_stream(self) -> None:
        if self._in_stream:
            self._console.print()
            self._in_stream = False

    @staticmethod
    def _safe_stop(live: Live | None) -> None:
        if live is not None:
            live.stop()

    def _print_token(self, text: str) -> None:
        self._console.print(text, end="", markup=False, highlight=False, soft_wrap=True)
        self._in_stream = True

    def _flush_tokens(self) -> None:
        if self._streaming or not self._token_buf:
            return
        text: str = "".join(self._token_buf).strip()
        self._token_buf = []
        if not text:
            return
        self._console.print(Markdown(text))

    def _status(self, text: str, style: str) -> None:
        self._end_stream()
        self._console.print(text, style=style, markup=False)

    def _render_event(self, event: str, payload: Any) -> None:
        if event == "token":
            if self._streaming:
                self._print_token(str(payload))
            else:
                self._token_buf.append(str(payload))
        elif event == "tool_call":
            name: str = str(payload.get("name", ""))
            call_args: dict[str, Any] = payload.get("args") or {}
            purpose: str = str(call_args.get("purpose", "")).strip()
            suffix: str = f"（{purpose}）" if purpose else ""
            self._status(f"⚙ 调用工具 {name}{suffix}", "cyan")
        elif event == "update":
            self._render_update(payload)

    @staticmethod
    def _merge_tool_delta(delta: Any) -> dict[str, Any]:
        writes: list[Any] = delta if isinstance(delta, list) else [delta]
        merged: dict[str, Any] = {}
        for write in writes:
            if not isinstance(write, dict):
                continue
            for key, value in write.items():
                if key == "messages":
                    merged.setdefault("messages", []).extend(value or [])
                else:
                    merged[key] = value
        return merged

    def _render_update(self, payload: dict[str, Any]) -> None:
        node: str = str(payload.get("node", ""))
        if node != "tool_node":
            return
        delta: Any = self._merge_tool_delta(payload.get("delta"))
        if not delta:
            return

        self._render_tool_results(delta)

        if "phase" in delta:
            new_phase: str = str(delta["phase"])
            old_cn: str = PHASE_CN.get(self._phase, self._phase)
            new_cn: str = PHASE_CN.get(new_phase, new_phase)
            self._status(f"➤ 阶段切换：{old_cn} → {new_cn}", "bold blue")
            self._phase = new_phase

        if "current_hypothesis" in delta:
            hyp: Any = delta["current_hypothesis"]
            if isinstance(hyp, dict) and hyp.get("description"):
                self._status(
                    f"◆ 假设[{hyp.get('status', '')}] {hyp.get('description', '')}",
                    "yellow",
                )

        if "tasks" in delta:
            tasks: list[Any] = list(delta["tasks"] or [])
            cur = TaskStateBlock.current_task({"tasks": tasks})
            line: str = f"▸ 任务更新（共 {len(tasks)} 项）"
            if cur:
                line += f"｜当前：{cur.get('goal', '')}（{cur.get('status', '')}）"
            self._status(line, "green")

        if "memory" in delta:
            self._status("✎ 已更新结构化事实", "magenta")

    def _render_tool_results(self, delta: dict[str, Any]) -> None:
        for msg in delta.get("messages") or []:
            if not isinstance(msg, ToolMessage):
                continue
            content: str = str(msg.content or "").strip()
            if not content:
                continue
            first: str = content.splitlines()[0].strip()
            if len(first) > 100:
                first = first[:100] + "…"
            self._status(first, "dim")
