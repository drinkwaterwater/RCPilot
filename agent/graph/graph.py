"""agent.graph.graph — 主图构建与运行封装。

对外 API build_graph(...) 返回一个 DiagnosisGraph 对象，封装编译后的 LangGraph 与续跑入口 run。
"""
from __future__ import annotations

from typing import Any, AsyncIterator

from langchain_core.messages import HumanMessage
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import START, StateGraph
from langgraph.prebuilt import ToolNode

from base.log import get_logger
from base.stats import StatsCallbackHandler, get_stats
from agent.harness.context import ContextAssembler
from agent.harness.tools import get_all_tools, tool_gate
from agent.llm.llm import AgentLLM
from agent.state import AgentState, Phase
from agent.graph.nodes import make_llm_call, should_continue, should_pause

logger = get_logger(__name__)

_DEFAULT_RECURSION_LIMIT: int = 1000


def _chunk_text(chunk: Any) -> str:
    """从流式消息块中提取纯文本增量。"""
    content: Any = getattr(chunk, "content", "")
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for item in content:
            if isinstance(item, str):
                parts.append(item)
            elif isinstance(item, dict) and item.get("type") == "text":
                parts.append(str(item.get("text", "")))
        return "".join(parts)
    return ""


def _tool_calls_from_delta(delta: Any) -> list[dict[str, Any]]:
    """从节点状态增量里提取本轮模型发起的工具调用。"""
    messages: Any = delta.get("messages") if isinstance(delta, dict) else None
    if not messages:
        return []
    last: Any = messages[-1]
    tool_calls: Any = getattr(last, "tool_calls", None) or []
    return [
        {"name": tc.get("name", ""), "args": tc.get("args", {})}
        for tc in tool_calls
    ]


class DiagnosisGraph:
    """诊断主图对象：持有编译后的 LangGraph，提供续跑语义的 run 入口。"""

    def __init__(
        self,
        compiled: Any,
        *,
        recursion_limit: int = _DEFAULT_RECURSION_LIMIT,
    ) -> None:
        """初始化图对象。

        Args:
            compiled: graph.compile() 得到的可 invoke 图。
            recursion_limit: 单次 run 的默认最大步数，防死循环。
        """
        self._compiled: Any = compiled
        self._recursion_limit: int = recursion_limit

    @property
    def compiled(self) -> Any:
        """底层编译后的 LangGraph 对象。"""
        return self._compiled

    def run(
        self,
        user_input: str,
        thread_id: str,
        *,
        recursion_limit: int | None = None,
    ) -> dict[str, Any]:
        """以续跑语义执行一轮：追加用户输入并清空待回复追问 / 陈旧错误，从 checkpointer 恢复的 phase 继续。

        新线程（无快照）首次运行时在输入中初始化 phase 为生成假设阶段；
        已有快照的线程不注入 phase，避免续跑重置阶段。

        debug_mode 开启时在调用配置上挂载统计回调处理器，由 LangGraph 自动
        派发节点 / 模型 / 工具事件写入 data/stats；关闭时不挂载。

        Args:
            user_input: 本轮用户输入文本。
            thread_id: 会话线程 id，用于 checkpointer 定位/恢复状态。
            recursion_limit: 覆盖本次调用的最大步数；为空时用对象默认值。

        Returns:
            图执行结束时的完整 state 字典。
        """
        config: dict[str, Any] = {
            "configurable": {"thread_id": thread_id},
            "recursion_limit": recursion_limit or self._recursion_limit,
        }
        if get_stats().enabled:
            config["callbacks"] = [StatsCallbackHandler(get_stats())]
        inputs: dict[str, Any] = {
            "messages": [HumanMessage(content=user_input)],
            "pending_questions": [],
            "err_msg": None,
        }
        snapshot: Any = self._compiled.get_state(config)
        if not (snapshot and snapshot.values):
            inputs["phase"] = Phase.HYPOTHESIS_GENERATION.value
        return self._compiled.invoke(inputs, config)

    async def astream_run(
        self,
        user_input: str,
        thread_id: str,
        *,
        recursion_limit: int | None = None,
    ) -> AsyncIterator[tuple[str, Any]]:
        """以续跑语义异步流式执行一轮，逐个产出归一化事件。

        与 run() 相同的续跑语义（追加用户输入、清空 pending_questions / err_msg，
        新线程首次运行初始化 phase、已有快照不重置），
        但以流式方式产出中间事件，供 CLI 实时渲染模型输出与状态推进。
        debug_mode 开启时同样在调用配置上挂载统计回调处理器。

        事件类型（(event, payload) 元组）：
            ("token", str)      模型输出的增量文本（仅 llm_call 节点）。
            ("tool_call", dict) 模型发起的工具调用，含 name / args。
            ("update", dict)    节点写回的状态增量，含 node / delta。
            ("done", dict)      本轮结束，payload 为最终 state 快照。

        Args:
            user_input: 本轮用户输入文本。
            thread_id: 会话线程 id，用于 checkpointer 定位/恢复状态。
            recursion_limit: 覆盖本次调用的最大步数；为空时用对象默认值。

        Yields:
            归一化事件元组序列。
        """
        config: dict[str, Any] = {
            "configurable": {"thread_id": thread_id},
            "recursion_limit": recursion_limit or self._recursion_limit,
        }
        if get_stats().enabled:
            config["callbacks"] = [StatsCallbackHandler(get_stats())]
        inputs: dict[str, Any] = {
            "messages": [HumanMessage(content=user_input)],
            "pending_questions": [],
            "err_msg": None,
        }
        initial: Any = await self._compiled.aget_state(config)
        if not (initial and initial.values):
            inputs["phase"] = Phase.HYPOTHESIS_GENERATION.value
        async for mode, payload in self._compiled.astream(
            inputs, config, stream_mode=["messages", "updates"]
        ):
            if mode == "messages":
                chunk, metadata = payload
                if (metadata or {}).get("langgraph_node") == "llm_call":
                    text: str = _chunk_text(chunk)
                    if text:
                        yield ("token", text)
            elif mode == "updates":
                for node, delta in (payload or {}).items():
                    if node == "llm_call":
                        for tool_call in _tool_calls_from_delta(delta):
                            yield ("tool_call", tool_call)
                    yield ("update", {"node": node, "delta": delta})

        snapshot: Any = await self._compiled.aget_state(config)
        final_state: dict[str, Any] = (
            dict(snapshot.values) if snapshot and snapshot.values else {}
        )
        yield ("done", final_state)


def build_graph(
    *,
    assembler: ContextAssembler,
    llm: AgentLLM,
    checkpointer: Any | None = None,
    recursion_limit: int = _DEFAULT_RECURSION_LIMIT,
) -> DiagnosisGraph:
    """构建并编译 LangGraph 主图，返回 DiagnosisGraph 对象。

    图拓扑为标准 ReAct 循环：START → llm_call ⇄ tool_node → END。
    llm_call 实现组装上下文 + 动态路由工具 + 调用 LLM；should_continue 条件路由；
    tool_node 由 LangGraph 官方 ToolNode 承担工具执行与 Command 状态写回；
    should_pause 条件路由：ask_user 写入 pending_questions 后结束本轮等待用户补充。

    Args:
        assembler: 上下文组装器。
        llm: 大模型客户端。
        checkpointer: 状态持久化 checkpointer；为空时使用内存 MemorySaver。
        recursion_limit: 返回图对象的默认单次运行最大步数。

    Returns:
        封装编译图与 run 入口的 DiagnosisGraph 对象。
    """
    graph: StateGraph = StateGraph(AgentState)
    graph.add_node("llm_call", make_llm_call(assembler, llm))
    graph.add_node("tool_node", ToolNode(get_all_tools(), awrap_tool_call=tool_gate))

    graph.add_edge(START, "llm_call")
    graph.add_conditional_edges("llm_call", should_continue)
    graph.add_conditional_edges("tool_node", should_pause)

    compiled = graph.compile(checkpointer=checkpointer or MemorySaver())
    logger.info("诊断主图编译完成（ReAct 循环: llm_call ⇄ tool_node）")
    return DiagnosisGraph(compiled, recursion_limit=recursion_limit)
