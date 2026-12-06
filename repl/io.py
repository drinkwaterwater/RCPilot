from __future__ import annotations

from typing import Any

from prompt_toolkit import PromptSession
from rich.console import Group, RenderableType
from rich.panel import Panel
from rich.syntax import Syntax
from rich.text import Text

from agent.harness.tools import set_approval_handler
from repl.common import PHASE_CN
from repl.render import RenderMixin


class IOMixin(RenderMixin):
    _session: PromptSession[str]

    async def _prompt(self, text: str) -> str | None:
        try:
            raw: str = await self._session.prompt_async(text)
        except KeyboardInterrupt:
            return None
        return raw.strip()

    async def _prompt_or_cancel(self, text: str) -> str | None:
        try:
            return await self._prompt(text)
        except EOFError:
            return None

    async def _confirm(self, prompt: str) -> bool:
        ans: str | None = await self._prompt_or_cancel(prompt)
        return (ans or "").strip().lower() in ("y", "yes")

    def _main_prompt(self) -> str:
        cn: str = PHASE_CN.get(self._phase, self._phase or "开始")
        return f"RCPilot[{cn}]› "

    def _install_approval_handler(self) -> None:
        set_approval_handler(self._approve_async)

    @staticmethod
    def _approval_body(args: dict[str, Any]) -> RenderableType:
        if not args:
            return Text("（无参数）")
        parts: list[RenderableType] = []
        ordered: list[tuple[str, Any]] = sorted(
            args.items(), key=lambda kv: 0 if kv[0] == "purpose" else 1
        )
        for key, value in ordered:
            text_value: str = str(value)
            if key == "purpose":
                parts.append(Text(f"目的：{text_value}", style="bold"))
            elif len(text_value) <= 80 and "\n" not in text_value:
                parts.append(Text(f"{key}: {text_value}"))
            elif key == "command":
                parts.append(Text("命令："))
                parts.append(
                    Syntax(
                        text_value,
                        "powershell",
                        word_wrap=True,
                        background_color="default",
                    )
                )
            else:
                parts.append(Text(f"{key}:"))
                parts.append(Text(text_value))
        return Group(*parts)

    async def _approve_async(self, tool_name: str, args: dict[str, Any]) -> bool:
        self._end_stream()
        self._safe_stop(self._live)
        self._live = None
        self._console.print(
            Panel(
                self._approval_body(args),
                title=f"[请求许可] 即将执行工具 {tool_name}",
                border_style="red",
            )
        )
        while True:
            choice = await self._prompt_or_cancel("允许执行？[y 允许 · n 拒绝]> ")
            if choice is None:
                return False
            token: str = choice.strip().lower()
            if token in ("y", "yes", "是", "允许"):
                return True
            if token in ("", "n", "no", "否", "拒绝"):
                return False
            self._console.print("  请输入 y 或 n。", style="yellow", markup=False)

    async def _collect_answers(self, questions: list[str]) -> list[str] | None:
        total: int = len(questions)
        body: str = "\n".join(f"{i}. {q}" for i, q in enumerate(questions, start=1))
        self._console.print(
            Panel(
                Text(body),
                title=f"[追问] 需补充以下 {total} 项信息，请逐条回答",
                border_style="yellow",
            )
        )

        answers: list[str] = []
        for idx, question in enumerate(questions, start=1):
            while True:
                ans = await self._prompt_or_cancel(f"回答 {idx}/{total}> ")
                if ans is None:
                    return None
                if not ans:
                    self._console.print(
                        "  该问题需回答；如确无信息可输入「暂无」或「不清楚」。",
                        style="yellow",
                        markup=False,
                    )
                    continue
                answers.append(ans)
                break

        while True:
            summary: str = "\n".join(
                f"{i}. {q}\n   → {a}"
                for i, (q, a) in enumerate(zip(questions, answers), start=1)
            )
            self._console.print(
                Panel(Text(summary), title="请确认回答", border_style="green")
            )
            choice = await self._prompt_or_cancel(
                "确认提交？[Enter/Y 提交 · 序号 重编该项 · C 取消]> "
            )
            if choice is None:
                return None
            token: str = choice.strip().lower()
            if token in ("", "y", "yes", "确认", "提交"):
                return answers
            if token in ("c", "cancel", "取消"):
                return None
            if token.isdigit() and 1 <= int(token) <= total:
                k: int = int(token) - 1
                revised = await self._prompt_or_cancel(f"重编第 {k + 1} 项> ")
                if revised is None:
                    return None
                if revised:
                    answers[k] = revised
                continue
            self._console.print("  无效选择，请重试。", style="yellow", markup=False)

    @staticmethod
    def _format_qa(questions: list[str], answers: list[str]) -> str:
        lines: list[str] = ["针对追问的回答（按序号一一对应）："]
        for i, (q, a) in enumerate(zip(questions, answers), start=1):
            lines.append(f"Q{i}: {q}")
            lines.append(f"A{i}: {a}")
        return "\n".join(lines)
