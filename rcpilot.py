"""RCPilot 入口文件 — python -m rcpilot 启动交互式流式 REPL。"""
from __future__ import annotations

import os

os.environ.setdefault("HF_HUB_DISABLE_PROGRESS_BARS", "1")

import asyncio
import uuid
from datetime import datetime
from typing import Any

from langchain_core.messages import AIMessage, ToolMessage
from prompt_toolkit import PromptSession
from prompt_toolkit.completion import WordCompleter
from prompt_toolkit.history import FileHistory
from rich.console import Console, Group, RenderableType
from rich.live import Live
from rich.markdown import Markdown
from rich.panel import Panel
from rich.spinner import Spinner
from rich.syntax import Syntax
from rich.text import Text

import extensions.tools  # noqa: F401  导入即触发全部工具自注册
from base.config import get_section, resolve_path
from base.log import get_logger
from base.session import (
    SessionIndex,
    SessionRecord,
    checkpointer_context,
    history_file_path,
)
from agent.local_model import LocalModel, set_local_model
from agent.llm.llm import AgentLLM, get_llm, set_llm
from agent.harness.context import ContextAssembler
from agent.harness.memory import MemoryManager, set_memory_manager
from agent.harness.skills import SkillManager, get_skill_manager, set_skill_manager
from agent.harness.prompts import _PHASE_LABELS
from agent.harness.tools import set_approval_handler
from agent.harness.task_state import TaskStateBlock
from agent.harness.hypothesis import HypothesisBlock
from agent.graph.graph import DiagnosisGraph, build_graph
from agent.state import AgentState, Phase, new_agent_state

logger = get_logger(__name__)

_PHASE_CN: dict[str, str] = {p.value: _PHASE_LABELS.get(p, p.value) for p in Phase}

_TOOL_CN: dict[str, str] = {
    "transition_phase": "切换阶段",
    "create_hypothesis": "创建假设",
    "adjudicate_hypothesis": "判定假设",
    "add_task": "添加子任务",
    "complete_task": "完成子任务",
    "cancel_task": "取消子任务",
    "add_step": "添加步骤",
    "complete_step": "完成步骤",
    "update_step": "更新步骤",
    "cancel_step": "取消步骤",
    "save_structured_memory": "保存结构化事实",
    "save_unstructured_memory": "保存经验记忆",
    "fetch_skill": "读取技能",
    "ask_user": "向用户追问",
    "run_powershell": "执行PowerShell命令",
}

_SLASH_COMMANDS: list[str] = [
    "/help", "/status", "/tree", "/report", "/model",
    "/sessions", "/new", "/del-session", "/purge-sessions",
    "/skills", "/clear", "/exit",
]

BANNER: str = (
    "RCPilot · 智能故障根因排查\n"
    "输入故障描述开始诊断；输入 /help 查看命令。\n"
    "Enter 提交，Ctrl+D 退出，运行中 Ctrl+C 中断本轮。"
)


def _build_diagnosis_graph(checkpointer: Any) -> DiagnosisGraph:
    """按依赖顺序初始化运行时单例并构建诊断主图。

    Args:
        checkpointer: 状态持久化 checkpointer（AsyncSqliteSaver）。

    Returns:
        可续跑的诊断主图对象。
    """
    agent_cfg: dict[str, Any] = get_section("agent")

    set_local_model(LocalModel(agent_cfg["local_model"]))
    llm: AgentLLM = AgentLLM(agent_cfg["llm"])
    set_llm(llm)

    skills: SkillManager = SkillManager(resolve_path("extensions/skills"))
    skills.discover()
    set_skill_manager(skills)

    memory_cfg: dict[str, Any] = agent_cfg.get("context", {}).get("memory", {})
    set_memory_manager(MemoryManager(memory_cfg))

    return build_graph(
        assembler=ContextAssembler(), llm=llm, checkpointer=checkpointer
    )


def _final_reply(state: AgentState) -> str:
    """提取最近一条有正文的 AIMessage 作为最终回复/报告文本。

    Args:
        state: 完整状态。

    Returns:
        回复文本；无可用正文时返回空字符串。
    """
    for msg in reversed(state.get("messages") or []):
        if isinstance(msg, AIMessage):
            content: str = str(msg.content or "").strip()
            if content:
                return content
    return ""


class Repl:
    """交互式流式 REPL：编排输入、事件渲染、斜杠命令与追问续跑。"""

    def __init__(
        self,
        graph: DiagnosisGraph,
        index: SessionIndex,
        console: Console,
        saver: Any,
    ) -> None:
        """初始化 REPL。

        Args:
            graph: 诊断主图对象。
            index: 会话索引（历史列表 / 续跑 / 删除）。
            console: rich 控制台。
            saver: checkpointer（AsyncSqliteSaver），用于按 thread 删除会话状态。
        """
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
            completer=WordCompleter(_SLASH_COMMANDS, sentence=True),
        )

        self._thread_id: str = uuid.uuid4().hex
        self._last_state: AgentState = new_agent_state()
        self._phase: str = self._last_state.get("phase", "")
        self._in_stream: bool = False
        self._live: Live | None = None
        self._title_set: bool = False
        self._pending_title: str | None = None

    async def _prompt(self, text: str) -> str | None:
        """读取一行用户输入。

        Args:
            text: 提示符文本。

        Returns:
            去除首尾空白的输入；Ctrl+C 返回 None（取消当前输入）。

        Raises:
            EOFError: 用户按下 Ctrl+D。
        """
        try:
            raw: str = await self._session.prompt_async(text)
        except KeyboardInterrupt:
            return None
        return raw.strip()

    async def _prompt_or_cancel(self, text: str) -> str | None:
        """读取一行输入，Ctrl+C / Ctrl+D 均视为取消（返回 None）。"""
        try:
            return await self._prompt(text)
        except EOFError:
            return None

    def _main_prompt(self) -> str:
        """构造主提示符，内嵌当前阶段中文名。"""
        cn: str = _PHASE_CN.get(self._phase, self._phase or "开始")
        return f"RCPilot[{cn}]› "

    def _end_stream(self) -> None:
        """结束当前流式行（若在流中则补一个换行）。"""
        if self._in_stream:
            self._console.print()
            self._in_stream = False

    @staticmethod
    def _safe_stop(live: "Live | None") -> None:
        """安全停止等待动画（传入 None 时静默返回）。"""
        if live is not None:
            live.stop()

    def _install_approval_handler(self) -> None:
        """向工具注册层注入通用异步审批回调。

        approval_gate 作为 ToolNode 的 awrap_tool_call 拦截器运行在主事件循环上，
        因此审批回调是普通 async 函数，被门禁直接 await，无需跨线程桥接。
        """
        set_approval_handler(self._approve_async)

    @staticmethod
    def _approval_body(args: dict[str, Any]) -> RenderableType:
        """将工具参数渲染为审批面板正文：目的置顶加粗，长命令语法高亮。

        Args:
            args: 工具调用参数字典。

        Returns:
            可直接交给 Panel 的 rich 渲染对象。
        """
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
        """请求用户许可执行一次工具调用（通用审批 UI）。

        暂停流式 spinner 后弹出许可面板，展示工具名与参数，读取 y/n 决策；
        取消（Ctrl+C / Ctrl+D）一律视为拒绝，确保「未明确许可即不执行」。

        Args:
            tool_name: 待执行的工具名。
            args: 工具调用参数字典。

        Returns:
            用户是否许可执行。
        """
        self._end_stream()
        self._safe_stop(self._live)
        self._live = None
        label: str = _TOOL_CN.get(tool_name, "")
        suffix: str = f"（{label}）" if label else ""
        self._console.print(
            Panel(
                self._approval_body(args),
                title=f"[请求许可] 即将执行工具 {tool_name}{suffix}",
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

    def _print_token(self, text: str) -> None:
        """逐字打印模型输出增量（不解析 markup，保留终端原生换行）。"""
        self._console.print(text, end="", markup=False, highlight=False, soft_wrap=True)
        self._in_stream = True

    def _flush_tokens(self) -> None:
        """非流式模式下将缓冲的模型输出整段以 Markdown 渲染打印。"""
        if self._streaming or not self._token_buf:
            return
        text: str = "".join(self._token_buf).strip()
        self._token_buf = []
        if not text:
            return
        self._console.print(Markdown(text))

    def _status(self, text: str, style: str) -> None:
        """打印一行状态提示（纯文本 + 样式，避免 markup 注入）。"""
        self._end_stream()
        self._console.print(text, style=style, markup=False)

    def _render_event(self, event: str, payload: Any) -> None:
        """渲染单个流式事件（token / tool_call / update）。

        Args:
            event: 事件类型。
            payload: 事件负载。
        """
        if event == "token":
            if self._streaming:
                self._print_token(str(payload))
            else:
                self._token_buf.append(str(payload))
        elif event == "tool_call":
            name: str = str(payload.get("name", ""))
            label: str = _TOOL_CN.get(name, "")
            suffix: str = f"（{label}）" if label else ""
            self._status(f"⚙ 调用工具 {name}{suffix}", "cyan")
        elif event == "update":
            self._render_update(payload)

    def _render_update(self, payload: dict[str, Any]) -> None:
        """渲染节点状态增量：仅关注 tool_node 写回的语义变化。

        Args:
            payload: 含 node 与 delta 的字典。
        """
        node: str = str(payload.get("node", ""))
        if node != "tool_node":
            return
        delta: Any = payload.get("delta")
        if not isinstance(delta, dict):
            return

        self._render_tool_results(delta)

        if "phase" in delta:
            new_phase: str = str(delta["phase"])
            old_cn: str = _PHASE_CN.get(self._phase, self._phase)
            new_cn: str = _PHASE_CN.get(new_phase, new_phase)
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
        """渲染 tool_node 写回的每条 ToolMessage：直接输出工具消息首行，过长截取。

        Args:
            delta: tool_node 的状态增量字典（含 messages）。
        """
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

    async def _load_state(self, thread_id: str) -> AgentState:
        """从 checkpointer 读取指定会话的最新状态快照。

        Args:
            thread_id: 会话线程 id。

        Returns:
            状态字典；无快照时返回初始空状态。
        """
        snapshot: Any = await self._graph.compiled.aget_state(
            {"configurable": {"thread_id": thread_id}}
        )
        if snapshot and snapshot.values:
            return dict(snapshot.values)
        return new_agent_state()

    async def _stream_once(self, text: str) -> AgentState:
        """消费一轮流式事件并渲染，返回本轮最终状态。

        在收到首个事件前显示“正在思考”spinner，避免等待大模型响应时干等；
        首个事件（token / 工具调用 / 状态更新）到达即停止动画。

        Args:
            text: 本轮用户输入文本。

        Returns:
            本轮结束（或中断）后的状态快照。
        """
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
        except Exception as e:  # noqa: BLE001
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
        """执行一轮诊断；若模型追问则逐条收集回答并一一对应续跑，直至无追问。

        Args:
            text: 用户输入的故障描述或续跑文本。
        """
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
                    self._console.print()
                    self._console.print(
                        Panel(
                            Text(
                                "诊断已结束，报告已生成。\n"
                                "输入 /report 以 Markdown 重看报告 · /new 开启新会话 · /exit 退出"
                            ),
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

    async def _collect_answers(self, questions: list[str]) -> list[str] | None:
        """逐条收集追问回答并汇总确认，保证每问必答且与问题一一对应。

        Args:
            questions: 模型提出的问题列表（顺序即对应关系）。

        Returns:
            与 questions 等长、按序对应的回答列表；用户取消时返回 None。
        """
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
        """将问题与回答按序组装为一一对应的续跑文本。

        Args:
            questions: 问题列表。
            answers: 与问题等长的回答列表。

        Returns:
            形如 Q1/A1、Q2/A2 … 的多行文本。
        """
        lines: list[str] = ["针对追问的回答（按序号一一对应）："]
        for i, (q, a) in enumerate(zip(questions, answers), start=1):
            lines.append(f"Q{i}: {q}")
            lines.append(f"A{i}: {a}")
        return "\n".join(lines)

    async def _handle_command(self, line: str) -> bool:
        """分发斜杠命令。

        Args:
            line: 以 '/' 开头的完整输入行。

        Returns:
            是否应退出 REPL。
        """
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
        """打印命令帮助。"""
        help_text: str = (
            "/status    查看当前阶段、假设与任务概览\n"
            "/tree      查看完整排查轨迹（任务 → 步骤）\n"
            "/report    以 Markdown 重显最新诊断报告\n"
            "/model     列出模型；/model <名称> 切换默认模型\n"
            "/sessions  列出历史会话并选择续跑\n"
            "/new       开启一个全新会话\n"
            "/del-session [编号]  删除指定历史会话（需确认）\n"
            "/purge-sessions      清空全部历史会话（保留当前，需确认）\n"
            "/skills    查看已发现的技能目录\n"
            "/clear     清屏\n"
            "/exit      退出（等价 Ctrl+D）"
        )
        self._console.print(Panel(Text(help_text), title="可用命令", border_style="blue"))

    def _cmd_status(self) -> None:
        """打印当前会话状态概览。"""
        state: AgentState = self._last_state
        phase: str = state.get("phase", "") or ""
        header: str = (
            f"会话 {self._thread_id[:8]}｜阶段 {_PHASE_CN.get(phase, phase)}"
            f"｜模型 {get_llm().current_model}"
        )
        self._console.print(header, style="bold", markup=False)
        hyp_text: str = HypothesisBlock().format(state)
        if hyp_text:
            self._console.print(hyp_text, markup=False)
        tasks: list[Any] = list(state.get("tasks") or [])
        self._console.print(f"任务：共 {len(tasks)} 项", markup=False)

    def _cmd_tree(self) -> None:
        """打印当前假设与完整任务轨迹。"""
        hyp_text: str = HypothesisBlock().format(self._last_state)
        if hyp_text:
            self._console.print(hyp_text, markup=False)
        self._console.print(TaskStateBlock().format(self._last_state), markup=False)

    def _cmd_report(self) -> None:
        """重显最新诊断报告（Markdown 渲染）。"""
        text: str = _final_reply(self._last_state)
        if not text:
            self._console.print("（暂无报告）", style="dim")
            return
        self._console.print(Markdown(text))

    def _cmd_skills(self) -> None:
        """打印已发现的技能目录。"""
        manager: SkillManager | None = get_skill_manager()
        catalog: str = manager.get_catalog() if manager is not None else ""
        self._console.print(catalog or "（无技能）", markup=False)

    def _cmd_model(self, arg: str) -> None:
        """列出或切换默认模型。

        Args:
            arg: 目标模型名；为空时仅列出全部模型。
        """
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
        """开启全新会话（重置 thread 与本地状态）。"""
        self._thread_id = uuid.uuid4().hex
        self._last_state = new_agent_state()
        self._phase = self._last_state.get("phase", "")
        self._title_set = False
        self._pending_title = None
        self._console.print(
            f"已开启新会话：{self._thread_id[:8]}", style="green", markup=False
        )

    async def _cmd_sessions(self) -> None:
        """列出历史会话，按编号选择续跑。"""
        records: list[SessionRecord] = await self._index.list_sessions()
        if not records:
            self._console.print("（暂无历史会话）", style="dim")
            return
        for i, rec in enumerate(records, start=1):
            ts: str = datetime.fromtimestamp(rec.updated_at).strftime("%Y-%m-%d %H:%M")
            cn: str = _PHASE_CN.get(rec.phase, rec.phase)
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

    async def _confirm(self, prompt: str) -> bool:
        """读取用户确认，仅输入 y/yes 视为同意，其余（含取消）一律视为拒绝。"""
        ans: str | None = await self._prompt_or_cancel(prompt)
        return (ans or "").strip().lower() in ("y", "yes")

    async def _delete_session_thread(self, thread_id: str) -> None:
        """删除指定会话的 checkpoint 状态与索引记录（同库不同表，分别清理）。"""
        await self._saver.adelete_thread(thread_id)
        await self._index.delete(thread_id)

    async def _cmd_del_session(self, arg: str) -> None:
        """按编号删除一个历史会话，需二次确认；删除当前会话时自动开启新会话。

        Args:
            arg: 可选的会话编号（对应 /sessions 列表序号）；为空时交互选择。
        """
        records: list[SessionRecord] = await self._index.list_sessions()
        if not records:
            self._console.print("（暂无历史会话）", style="dim")
            return
        for i, rec in enumerate(records, start=1):
            ts: str = datetime.fromtimestamp(rec.updated_at).strftime("%Y-%m-%d %H:%M")
            cn: str = _PHASE_CN.get(rec.phase, rec.phase)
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
        """清空全部历史会话（保留当前会话），需二次确认。"""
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

    async def run(self) -> None:
        """运行 REPL 主循环，直至用户退出。"""
        self._install_approval_handler()
        self._console.print(Panel(Text(BANNER), border_style="blue", expand=False))
        latest: SessionRecord | None = await self._index.latest()
        if latest is not None:
            cn: str = _PHASE_CN.get(latest.phase, latest.phase)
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
    """异步主流程：打开会话持久化、构建主图、运行 REPL。"""
    console: Console = Console()
    index: SessionIndex = SessionIndex()
    await index.open()
    try:
        async with checkpointer_context() as saver:
            graph: DiagnosisGraph = _build_diagnosis_graph(saver)
            repl: Repl = Repl(graph, index, console, saver)
            await repl.run()
    finally:
        await index.close()


def main() -> None:
    """CLI 入口：启动异步交互式 REPL。"""
    try:
        asyncio.run(_amain())
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
