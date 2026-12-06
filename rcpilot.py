from __future__ import annotations

import os

os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")

print("RCPilot 核心模块加载中…", flush=True)

import asyncio
import re
import uuid
from pathlib import Path
from typing import Any

from langchain_core.messages import HumanMessage
from prompt_toolkit import PromptSession
from prompt_toolkit.completion import WordCompleter
from prompt_toolkit.history import FileHistory
from rich.console import Console
from rich.live import Live
from rich.panel import Panel
from rich.spinner import Spinner
from rich.text import Text

from base.config import get_section, resolve_path
from base.log import get_logger
from base.session import (
    SessionIndex,
    SessionRecord,
    checkpointer_context,
    history_file_path,
)
from agent.bootstrap import build_diagnosis_graph
from agent.graph.graph import DiagnosisGraph
from agent.state import AgentState, Phase, new_agent_state
from repl.commands import CommandsMixin
from repl.common import BANNER, PHASE_CN, SLASH_COMMANDS, final_reply

logger = get_logger(__name__)


class Repl(CommandsMixin):
    def __init__(
        self,
        graph: DiagnosisGraph,
        index: SessionIndex,
        console: Console,
        saver: Any,
    ) -> None:
        self._graph: DiagnosisGraph = graph
        self._index: SessionIndex = index
        self._console: Console = console
        self._saver: Any = saver

        cli_cfg: dict[str, Any] = get_section("agent").get("cli", {})
        self._streaming: bool = bool(cli_cfg.get("streaming", True))
        self._token_buf: list[str] = []

        hist_path = history_file_path()
        hist_path.parent.mkdir(parents=True, exist_ok=True)
        self._session: PromptSession[str] = PromptSession(
            history=FileHistory(str(hist_path)),
            completer=WordCompleter(SLASH_COMMANDS, sentence=True),
        )

        self._thread_id: str = uuid.uuid4().hex
        self._last_state: AgentState = new_agent_state()
        self._phase: str = self._last_state.get("phase", "")
        self._in_stream: bool = False
        self._live: Live | None = None
        self._title_set: bool = False
        self._pending_title: str | None = None

    async def _stream_once(self, text: str) -> AgentState:
        self._in_stream = False
        self._token_buf = []
        final: AgentState = {}
        self._live = Live(
            Spinner("dots", text="  正在思考…", style="dim"),
            console=self._console,
            transient=True,
        )
        self._live.start()
        try:
            async for event, payload in self._graph.astream_run(text, self._thread_id):
                self._safe_stop(self._live)
                self._live = None
                if event == "done":
                    final = payload
                else:
                    self._render_event(event, payload)
        except KeyboardInterrupt:
            self._safe_stop(self._live)
            self._console.print("[已中断本轮]", style="bold red")
        except Exception as e:
            self._safe_stop(self._live)
            logger.exception("本轮流式执行异常")
            self._console.print(f"[异常] {type(e).__name__}: {e}", style="red")
        finally:
            self._safe_stop(self._live)
            self._live = None
        self._end_stream()
        self._flush_tokens()
        if not final:
            final = await self._load_state(self._thread_id)
        return final

    async def _run_round(self, text: str) -> None:
        if not self._title_set:
            self._pending_title = text[:40]

        current: str = text
        while True:
            final: AgentState = await self._stream_once(current)
            self._last_state = final
            self._phase = final.get("phase", self._phase) or self._phase

            await self._index.touch(
                self._thread_id, title=self._pending_title, phase=self._phase
            )
            if self._pending_title is not None:
                self._title_set = True
                self._pending_title = None

            if final.get("err_msg"):
                self._console.print(
                    Panel(Text(str(final["err_msg"])), title="[错误]", border_style="red")
                )
                return

            pending: list[str] = list(final.get("pending_questions") or [])
            if not pending:
                if self._phase == Phase.REPORT.value:
                    report_path: Path | None = self._save_report(final)
                    done_text: str = "诊断已结束，报告已生成。"
                    if report_path is not None:
                        done_text += f"\n报告已落盘：{report_path}"
                    done_text += (
                        "\n输入 /report 以 Markdown 重看报告 · /new 开启新会话 · /exit 退出"
                    )
                    self._console.print()
                    self._console.print(
                        Panel(
                            Text(done_text),
                            title="[完成]",
                            border_style="green",
                        )
                    )
                return

            answers: list[str] | None = await self._collect_answers(pending)
            if answers is None:
                self._console.print("[已取消追问，本轮停止]", style="dim")
                return
            current = self._format_qa(pending, answers)

    def _save_report(self, state: AgentState) -> Path | None:
        text: str = final_reply(state)
        if not text:
            return None
        title: str = ""
        for msg in state.get("messages") or []:
            if isinstance(msg, HumanMessage):
                title = str(msg.content or "").strip()[:40]
                break
        safe_title: str = re.sub(r'[\\/:*?"<>|\r\n\t]', "", title).strip() or "故障"
        path: Path = (
            resolve_path("data/reports") / f"{self._thread_id}-{safe_title}排查报告.md"
        )
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(text, encoding="utf-8")
        except OSError as e:
            logger.error("诊断报告落盘失败: %s", e)
            self._console.print(f"[报告落盘失败] {e}", style="red", markup=False)
            return None
        return path

    async def run(self) -> None:
        self._install_approval_handler()
        self._console.print(Panel(Text(BANNER), border_style="blue", expand=False))
        latest: SessionRecord | None = await self._index.latest()
        if latest is not None:
            cn: str = PHASE_CN.get(latest.phase, latest.phase)
            self._console.print(
                f"检测到最近会话「{latest.title or '无标题'}」（阶段：{cn}）。"
                f"输入 /sessions 续跑，或直接输入故障描述开始新会话。",
                style="dim",
                markup=False,
            )

        while True:
            try:
                line = await self._prompt(self._main_prompt())
            except EOFError:
                break
            if line is None or not line:
                continue
            if line.startswith("/"):
                if await self._handle_command(line):
                    break
                continue
            await self._run_round(line)

        self._console.print("再见。", style="dim")


async def _amain() -> None:
    console: Console = Console()

    def _progress(text: str) -> None:
        console.print(f"  {text}", style="dim", markup=False)

    index: SessionIndex = SessionIndex()
    await index.open()
    try:
        async with checkpointer_context() as saver:
            graph: DiagnosisGraph = await build_diagnosis_graph(
                saver, on_progress=_progress
            )
            repl: Repl = Repl(graph, index, console, saver)
            await repl.run()
    finally:
        await index.close()


def main() -> None:
    try:
        asyncio.run(_amain())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
