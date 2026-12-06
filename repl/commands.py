from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from rich.markdown import Markdown
from rich.panel import Panel
from rich.text import Text

from agent.graph.graph import DiagnosisGraph
from agent.harness.hypothesis import HypothesisBlock
from agent.harness.skills import SkillManager, get_skill_manager
from agent.harness.task_state import TaskStateBlock
from agent.llm.llm import AgentLLM, get_llm
from agent.state import AgentState, Phase, new_agent_state
from base.session import SessionIndex, SessionRecord
from repl.common import PHASE_CN, final_reply
from repl.io import IOMixin


class CommandsMixin(IOMixin):
    _graph: DiagnosisGraph
    _index: SessionIndex
    _saver: Any
    _thread_id: str
    _last_state: AgentState
    _title_set: bool
    _pending_title: str | None

    async def _load_state(self, thread_id: str) -> AgentState:
        snapshot: Any = await self._graph.compiled.aget_state(
            {"configurable": {"thread_id": thread_id}}
        )
        if snapshot and snapshot.values:
            return dict(snapshot.values)
        return new_agent_state()

    async def _handle_command(self, line: str) -> bool:
        parts: list[str] = line[1:].split(maxsplit=1)
        cmd: str = parts[0].lower() if parts else ""
        arg: str = parts[1].strip() if len(parts) > 1 else ""

        if cmd in ("exit", "quit"):
            return True
        if cmd == "help":
            self._cmd_help()
        elif cmd == "clear":
            self._console.clear()
        elif cmd == "status":
            self._cmd_status()
        elif cmd == "tree":
            self._cmd_tree()
        elif cmd == "report":
            self._cmd_report()
        elif cmd == "skills":
            self._cmd_skills()
        elif cmd == "model":
            self._cmd_model(arg)
        elif cmd == "new":
            self._cmd_new()
        elif cmd == "sessions":
            await self._cmd_sessions()
        elif cmd == "del-session":
            await self._cmd_del_session(arg)
        elif cmd == "purge-sessions":
            await self._cmd_purge_sessions()
        else:
            self._console.print(
                f"未知命令：/{cmd}（输入 /help 查看）", style="red", markup=False
            )
        return False

    def _cmd_help(self) -> None:
        help_text: str = (
            "/status    查看当前阶段、假设与任务概览\n"
            "/tree      查看完整排查轨迹\n"
            "/report    以 Markdown 重显最新诊断报告\n"
            "/model     列出模型；/model <名称> 切换默认模型\n"
            "/sessions  列出历史会话并选择续跑\n"
            "/new       开启一个全新会话\n"
            "/del-session [编号]  删除指定历史会话\n"
            "/purge-sessions      清空全部历史会话\n"
            "/skills    查看已发现的技能目录\n"
            "/clear     清屏\n"
            "/exit      退出"
        )
        self._console.print(Panel(Text(help_text), title="可用命令", border_style="blue"))

    def _cmd_status(self) -> None:
        state: AgentState = self._last_state
        phase: str = state.get("phase", "") or ""
        header: str = (
            f"会话 {self._thread_id[:8]}｜阶段 {PHASE_CN.get(phase, phase)}"
            f"｜模型 {get_llm().current_model}"
        )
        self._console.print(header, style="bold", markup=False)
        hyp_text: str = HypothesisBlock().format(state)
        if hyp_text:
            self._console.print(hyp_text, markup=False)
        tasks: list[Any] = list(state.get("tasks") or [])
        self._console.print(f"任务：共 {len(tasks)} 项", markup=False)

    def _cmd_tree(self) -> None:
        hyp_text: str = HypothesisBlock().format(self._last_state)
        if hyp_text:
            self._console.print(hyp_text, markup=False)
        self._console.print(TaskStateBlock().format(self._last_state), markup=False)

    def _cmd_report(self) -> None:
        text: str = final_reply(self._last_state)
        if not text:
            self._console.print("（暂无报告）", style="dim")
            return
        self._console.print(Markdown(text))

    def _cmd_skills(self) -> None:
        manager: SkillManager | None = get_skill_manager()
        catalog: str = manager.get_catalog() if manager is not None else ""
        self._console.print(catalog or "（无技能）", markup=False)

    def _cmd_model(self, arg: str) -> None:
        llm: AgentLLM = get_llm()
        if not arg:
            for name in llm.models:
                mark: str = "*" if name == llm.current_model else " "
                self._console.print(f"{mark} {name}", markup=False)
            self._console.print("用法：/model <名称> 切换", style="dim", markup=False)
            return
        try:
            llm.set_default(arg)
            self._console.print(f"已切换默认模型：{arg}", style="green", markup=False)
        except KeyError as e:
            self._console.print(str(e), style="red", markup=False)

    def _cmd_new(self) -> None:
        self._thread_id = uuid.uuid4().hex
        self._last_state = new_agent_state()
        self._phase = self._last_state.get("phase", "")
        self._title_set = False
        self._pending_title = None
        self._console.print(
            f"已开启新会话：{self._thread_id[:8]}", style="green", markup=False
        )

    async def _cmd_sessions(self) -> None:
        records: list[SessionRecord] = await self._index.list_sessions()
        if not records:
            self._console.print("（暂无历史会话）", style="dim")
            return
        for i, rec in enumerate(records, start=1):
            ts: str = datetime.fromtimestamp(rec.updated_at).strftime("%Y-%m-%d %H:%M")
            cn: str = PHASE_CN.get(rec.phase, rec.phase)
            self._console.print(
                f"{i}. [{ts}] {rec.title or '(无标题)'}｜阶段 {cn}｜{rec.thread_id[:8]}",
                markup=False,
            )
        choice = await self._prompt_or_cancel("选择要续跑的会话编号（回车取消）> ")
        if not choice or not choice.isdigit() or not (1 <= int(choice) <= len(records)):
            if choice:
                self._console.print("无效编号", style="red", markup=False)
            return
        rec: SessionRecord = records[int(choice) - 1]
        self._thread_id = rec.thread_id
        self._last_state = await self._load_state(rec.thread_id)
        self._phase = (
            self._last_state.get("phase", "") or Phase.HYPOTHESIS_GENERATION.value
        )
        self._title_set = True
        self._pending_title = None
        self._console.print(
            f"已切换到会话：{rec.title or rec.thread_id[:8]}", style="green", markup=False
        )

    async def _delete_session_thread(self, thread_id: str) -> None:
        await self._saver.adelete_thread(thread_id)
        await self._index.delete(thread_id)

    async def _cmd_del_session(self, arg: str) -> None:
        records: list[SessionRecord] = await self._index.list_sessions()
        if not records:
            self._console.print("（暂无历史会话）", style="dim")
            return
        for i, rec in enumerate(records, start=1):
            ts: str = datetime.fromtimestamp(rec.updated_at).strftime("%Y-%m-%d %H:%M")
            cn: str = PHASE_CN.get(rec.phase, rec.phase)
            mark: str = "（当前）" if rec.thread_id == self._thread_id else ""
            self._console.print(
                f"{i}. [{ts}] {rec.title or '(无标题)'}｜阶段 {cn}｜{rec.thread_id[:8]}{mark}",
                markup=False,
            )
        choice: str = arg
        if not choice:
            choice = await self._prompt_or_cancel("选择要删除的会话编号（回车取消）> ") or ""
        if not choice.isdigit() or not (1 <= int(choice) <= len(records)):
            if choice:
                self._console.print("无效编号", style="red", markup=False)
            return
        target: SessionRecord = records[int(choice) - 1]
        name: str = target.title or target.thread_id[:8]
        if not await self._confirm(f"确认删除会话「{name}」？不可恢复 [y/N] > "):
            self._console.print("已取消", style="dim")
            return
        await self._delete_session_thread(target.thread_id)
        self._console.print(f"已删除会话：{name}", style="green", markup=False)
        if target.thread_id == self._thread_id:
            self._cmd_new()

    async def _cmd_purge_sessions(self) -> None:
        records: list[SessionRecord] = await self._index.list_sessions()
        targets: list[SessionRecord] = [
            r for r in records if r.thread_id != self._thread_id
        ]
        if not targets:
            self._console.print("（暂无可清理的历史会话）", style="dim")
            return
        if not await self._confirm(
            f"将删除 {len(targets)} 个历史会话（保留当前会话），不可恢复 [y/N] > "
        ):
            self._console.print("已取消", style="dim")
            return
        for rec in targets:
            await self._saver.adelete_thread(rec.thread_id)
        deleted: int = await self._index.purge(keep_thread_id=self._thread_id)
        self._console.print(f"已清理 {deleted} 个历史会话", style="green", markup=False)
