"""base.stats — 调试统计记录器：debug_mode 开启时以 JSONL 事件流记录排查过程。

采用 LangGraph 原生 callbacks 机制：StatsCallbackHandler 挂载在图调用配置上，
由框架自动派发根图 / 节点 / 大模型 / 工具事件。

记录内容：
- 每轮的用户输入与起止耗时；
- llm_call 的完整上下文消息、模型回复与调用耗时；
- 各节点写回的状态增量与节点耗时；
- 每次工具执行的参数、返回内容与耗时；
- 模型 / 工具 / 节点异常。

文件位于 data/stats/，命名「thread_id_问题现象概括.jsonl」；同一会话
断点续跑时追加写入同一文件。debug_mode 关闭时所有方法均为无操作，零额外开销。
"""
from __future__ import annotations

import json
import re
import threading
import time
from datetime import datetime
from enum import Enum
from pathlib import Path
from typing import Any
from uuid import UUID

from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.messages import BaseMessage
from langchain_core.outputs import LLMResult

from base.config import get_config, resolve_path
from base.log import get_logger

logger = get_logger(__name__)

_INSTANCE: StatsRecorder | None = None

_SUMMARY_MAX_LEN: int = 30


def _sanitize_summary(text: str) -> str:
    """把用户输入概括为合法文件名片段（去非法字符 / 空白，截断长度）。"""
    cleaned: str = re.sub(r'[\\/:*?"<>|\s]+', "_", text or "").strip("_")
    return cleaned[:_SUMMARY_MAX_LEN] or "session"


def _jsonable(obj: Any) -> Any:
    """把任意状态对象递归转换为可 JSON 序列化结构。"""
    if isinstance(obj, BaseMessage):
        return obj.model_dump(exclude_none=True)
    if isinstance(obj, dict):
        return {str(k): _jsonable(v) for k, v in obj.items()}
    if isinstance(obj, (list, tuple)):
        return [_jsonable(v) for v in obj]
    if isinstance(obj, Enum):
        return obj.value
    if obj is None or isinstance(obj, (str, int, float, bool)):
        return obj
    if isinstance(obj, Path):
        return str(obj)
    return str(obj)


def _result_payload(result: Any) -> Any:
    """序列化工具执行结果：Command 取其 update，消息取 model_dump，其余兜底转换。"""
    if result is None:
        return None
    update: Any = getattr(result, "update", None)
    if isinstance(update, dict):
        return {"command_update": _jsonable(update)}
    return _jsonable(result)


def _last_human_text(inputs: Any) -> str:
    """从根图输入中提取本轮用户输入文本。"""
    if isinstance(inputs, dict):
        messages: Any = inputs.get("messages") or []
        if messages:
            content: Any = getattr(messages[-1], "content", "")
            if isinstance(content, str) and content:
                return content
    return str(inputs)[:100]


def _extract_token_usage(message: Any, llm_output: Any) -> dict[str, Any]:
    """从模型返回中提取 token 用量（优先 LangChain usage_metadata，回退 llm_output.token_usage）。

    Args:
        message: 模型回复消息（AIMessage），可能带 usage_metadata。
        llm_output: LLMResult.llm_output，OpenAI 兼容端点常在此带 token_usage。

    Returns:
        含 input / output / total 的字典；模型未返回用量时为空字典。
    """
    usage: Any = getattr(message, "usage_metadata", None)
    if isinstance(usage, dict) and usage:
        return {
            "input": usage.get("input_tokens"),
            "output": usage.get("output_tokens"),
            "total": usage.get("total_tokens"),
        }
    if isinstance(llm_output, dict):
        tu: Any = llm_output.get("token_usage")
        if isinstance(tu, dict) and tu:
            return {
                "input": tu.get("prompt_tokens"),
                "output": tu.get("completion_tokens"),
                "total": tu.get("total_tokens"),
            }
    return {}


class StatsRecorder:
    """调试统计记录器：线程安全地向会话级 JSONL 文件追加事件。"""

    def __init__(self, *, enabled: bool, stats_dir: Path) -> None:
        self._enabled: bool = enabled
        self._stats_dir: Path = stats_dir
        self._lock: threading.Lock = threading.Lock()
        self._files: dict[str, Path] = {}          # thread_id → 统计文件路径
        self._rounds: dict[str, int] = {}          # thread_id → 已累计轮次
        self._active_thread: str | None = None     # 当前进行中的轮次所属会话
        self._round_started: float = 0.0           # 当前轮次起始 perf_counter

    @property
    def enabled(self) -> bool:
        """调试统计是否开启。"""
        return self._enabled

    def start_round(self, thread_id: str, user_input: str) -> None:
        """开启一轮记录：首轮为该会话创建统计文件，写入 round_start 事件。

        文件命名: {thread_id}_{问题概括}.jsonl
        同一 thread_id 复用同一文件（断点续跑追加写入）。

        Args:
            thread_id: 会话线程 id。
            user_input: 本轮用户输入。
        """
        if not self._enabled:
            return
        with self._lock:
            path: Path | None = self._files.get(thread_id)
            if path is None:
                self._stats_dir.mkdir(parents=True, exist_ok=True)
                summary: str = _sanitize_summary(user_input)
                existing: list[Path] = list(
                    self._stats_dir.glob(f"{thread_id}_*.jsonl")
                )
                if existing:
                    path = existing[0]
                else:
                    path = self._stats_dir / f"{thread_id}_{summary}.jsonl"
                self._files[thread_id] = path
            self._rounds[thread_id] = self._rounds.get(thread_id, 0) + 1
            self._active_thread = thread_id
            self._round_started = time.perf_counter()
            self._append_locked(path, "round_start", {
                "thread_id": thread_id,
                "round": self._rounds[thread_id],
                "user_input": user_input,
                "file": str(path),
            })

    def record(self, event: str, payload: dict[str, Any]) -> None:
        """向当前活动轮次追加一条自定义事件。

        Args:
            event: 事件类型名（llm_call / node_update / tool_exec / error 等）。
            payload: 事件负载（须可 JSON 序列化）。
        """
        if not self._enabled:
            return
        with self._lock:
            tid: str | None = self._active_thread
            if tid is None:
                return
            elapsed_ms: float = round((time.perf_counter() - self._round_started) * 1000, 1)
            self._append_locked(self._files[tid], event, {
                "round": self._rounds.get(tid, 0),
                "elapsed_ms": elapsed_ms,
                **payload,
            })

    def end_round(self, *, final_state: dict[str, Any] | None) -> None:
        """结束当前轮次：写入总耗时与终态概要，清空活动轮次。

        Args:
            final_state: 本轮结束时的完整状态（仅提取概要字段，不全量落盘）。
        """
        if not self._enabled:
            return
        with self._lock:
            tid: str | None = self._active_thread
            if tid is None:
                return
            state: dict[str, Any] = final_state or {}
            duration_ms: float = round((time.perf_counter() - self._round_started) * 1000, 1)
            self._append_locked(self._files[tid], "round_end", {
                "round": self._rounds.get(tid, 0),
                "duration_ms": duration_ms,
                "phase": state.get("phase"),
                "err_msg": state.get("err_msg"),
                "tasks_count": len(state.get("tasks") or []),
                "pending_questions": _jsonable(state.get("pending_questions") or []),
            })
            self._active_thread = None

    def _append_locked(self, path: Path, event: str, payload: dict[str, Any]) -> None:
        """追加一行 JSON 事件（调用方须已持有锁）；写入失败仅告警，不影响主流程。"""
        line: dict[str, Any] = {
            "ts": datetime.now().isoformat(timespec="milliseconds"),
            "event": event,
            **payload,
        }
        try:
            with path.open("a", encoding="utf-8") as f:
                f.write(json.dumps(line, ensure_ascii=False, default=str) + "\n")
        except OSError:
            logger.exception("调试统计写入失败: %s", path)


class StatsCallbackHandler(BaseCallbackHandler):
    """LangGraph 回调处理器：把框架派发的图 / 节点 / 模型 / 工具事件转为统计事件。

    仅挂载在 DiagnosisGraph 的调用配置上（config["callbacks"]），事件对应关系：
    - 根图 chain start/end → round_start / round_end；
    - 节点 chain start/end（根图的直接子 chain）→ node_update（状态增量 + 耗时）；
    - chat model start/end → llm_call（完整上下文 + 回复 + 耗时）；
    - tool start/end → tool_exec（参数 + 返回 + 耗时）；
    - 各类 error → error 事件。
    """

    def __init__(self, recorder: StatsRecorder) -> None:
        self._rec: StatsRecorder = recorder
        self._lock: threading.Lock = threading.Lock()
        self._starts: dict[UUID, float] = {}        # run_id → 起始 perf_counter
        self._root_run_id: UUID | None = None       # 根图 run_id
        self._node_runs: dict[UUID, str] = {}       # 节点 chain run_id → 节点名
        self._llm_ctx: dict[UUID, dict[str, Any]] = {}   # LLM run_id → 上下文
        self._tool_ctx: dict[UUID, dict[str, Any]] = {}  # 工具 run_id → 参数

    def on_chain_start(
        self,
        serialized: dict[str, Any] | None,
        inputs: Any,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        """根图开始 → 开启轮次；节点 chain 开始 → 登记节点计时。"""
        if not self._rec.enabled:
            return
        meta: dict[str, Any] = metadata or {}
        if parent_run_id is None:
            self._root_run_id = run_id
            with self._lock:
                self._starts[run_id] = time.perf_counter()
            self._rec.start_round(
                str(meta.get("thread_id") or "adhoc"), _last_human_text(inputs)
            )
        elif parent_run_id == self._root_run_id and meta.get("langgraph_node"):
            with self._lock:
                self._node_runs[run_id] = str(meta["langgraph_node"])
                self._starts[run_id] = time.perf_counter()

    def on_chain_end(
        self,
        outputs: Any,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> None:
        """根图结束 → 结束轮次；节点 chain 结束 → 记录状态增量与耗时。"""
        if not self._rec.enabled:
            return
        if run_id == self._root_run_id:
            self._root_run_id = None
            self._rec.end_round(
                final_state=outputs if isinstance(outputs, dict) else {}
            )
            return
        with self._lock:
            node: str | None = self._node_runs.pop(run_id, None)
            t0: float | None = self._starts.pop(run_id, None)
        if node is not None:
            self._rec.record("node_update", {
                "node": node,
                "delta": _jsonable(outputs),
                "duration_ms": round((time.perf_counter() - t0) * 1000, 1) if t0 else None,
            })

    def on_chat_model_start(
        self,
        serialized: dict[str, Any] | None,
        messages: list[list[BaseMessage]],
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        metadata: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        """模型调用开始：暂存完整上下文消息与模型名，开始计时。"""
        if not self._rec.enabled:
            return
        ser: dict[str, Any] = serialized or {}
        ser_kwargs: dict[str, Any] = ser.get("kwargs") or {}
        model: str = str(
            (metadata or {}).get("ls_model_name") or ser_kwargs.get("model") or ""
        )
        tool_names: list[str] = []
        for t in ser_kwargs.get("tools") or []:
            fn: dict[str, Any] = (t or {}).get("function") or {}
            if fn.get("name"):
                tool_names.append(str(fn["name"]))
        with self._lock:
            self._starts[run_id] = time.perf_counter()
            self._llm_ctx[run_id] = {
                "model": model,
                "messages": messages[0] if messages else [],
                "tool_names": tool_names,
            }

    def on_llm_end(
        self,
        response: LLMResult,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> None:
        """模型调用结束：记录上下文、回复（含 tool_calls / token 用量）与耗时。"""
        if not self._rec.enabled:
            return
        with self._lock:
            ctx: dict[str, Any] | None = self._llm_ctx.pop(run_id, None)
            t0: float | None = self._starts.pop(run_id, None)
        if ctx is None:
            return
        message: Any = None
        if response.generations and response.generations[0]:
            message = getattr(response.generations[0][0], "message", None)
        token_usage: dict[str, Any] = _extract_token_usage(message, response.llm_output)
        self._rec.record("llm_call", {
            "model": ctx["model"],
            "prompt_tokens": token_usage.get("input"),
            "context_messages": _jsonable(ctx["messages"]),
            "tool_names": ctx["tool_names"],
            "response": _jsonable(message) if message is not None else _jsonable(response.generations),
            "llm_output": _jsonable(response.llm_output),
            "invoke_ms": round((time.perf_counter() - t0) * 1000, 1) if t0 else None,
        })

    def on_tool_start(
        self,
        serialized: dict[str, Any] | None,
        input_str: str,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        inputs: dict[str, Any] | None = None,
        **kwargs: Any,
    ) -> None:
        """工具执行开始：暂存工具名与参数，开始计时。"""
        if not self._rec.enabled:
            return
        with self._lock:
            self._starts[run_id] = time.perf_counter()
            self._tool_ctx[run_id] = {
                "name": str((serialized or {}).get("name") or ""),
                "args": inputs if isinstance(inputs, dict) else {"input": input_str},
            }

    def on_tool_end(
        self,
        output: Any,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> None:
        """工具执行结束：记录参数、返回内容（Command.update / ToolMessage）与耗时。"""
        if not self._rec.enabled:
            return
        with self._lock:
            ctx: dict[str, Any] | None = self._tool_ctx.pop(run_id, None)
            t0: float | None = self._starts.pop(run_id, None)
        if ctx is None:
            return
        self._rec.record("tool_exec", {
            "name": ctx["name"],
            "args": _jsonable(ctx["args"]),
            "duration_ms": round((time.perf_counter() - t0) * 1000, 1) if t0 else None,
            "result": _result_payload(output),
        })

    def on_chain_error(
        self,
        error: BaseException,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> None:
        """图 / 节点异常：记录 error 事件；根图异常时结束轮次。"""
        self._record_error(run_id, error, where="chain")
        if run_id == self._root_run_id:
            self._root_run_id = None
            self._rec.end_round(final_state={})

    def on_llm_error(
        self,
        error: BaseException,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> None:
        """模型调用异常：记录 error 事件。"""
        self._record_error(run_id, error, where="llm")

    def on_tool_error(
        self,
        error: BaseException,
        *,
        run_id: UUID,
        parent_run_id: UUID | None = None,
        **kwargs: Any,
    ) -> None:
        """工具执行异常：记录 error 事件。"""
        self._record_error(run_id, error, where="tool")

    def _record_error(self, run_id: UUID, error: BaseException, *, where: str) -> None:
        """记录异常并清理对应 run 的计时 / 上下文暂存。"""
        if not self._rec.enabled:
            return
        with self._lock:
            self._starts.pop(run_id, None)
            node: str | None = self._node_runs.pop(run_id, None)
            tool: dict[str, Any] | None = self._tool_ctx.pop(run_id, None)
            self._llm_ctx.pop(run_id, None)
        self._rec.record("error", {
            "where": where,
            "node": node,
            "tool": (tool or {}).get("name"),
            "error": f"{type(error).__name__}: {error}",
        })


def init_stats() -> None:
    """幂等初始化全局 StatsRecorder。"""
    global _INSTANCE
    if _INSTANCE is not None:
        return
    enabled: bool = bool(get_config().get("debug_mode", False))
    _INSTANCE = StatsRecorder(enabled=enabled, stats_dir=resolve_path("data/stats"))
    if enabled:
        logger.info("debug_mode 已开启，排查统计将写入 data/stats/")


def get_stats() -> StatsRecorder:
    """获取全局 StatsRecorder 单例（未初始化时自动初始化）。

    Returns:
        已初始化的统计记录器实例。
    """
    if _INSTANCE is None:
        init_stats()
    assert _INSTANCE is not None
    return _INSTANCE
