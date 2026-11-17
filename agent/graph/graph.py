"""agent.graph.graph — 主图构建与运行封装：标准 ReAct 循环（llm_call ⇄ tool_node）。

对外 API build_graph(...) 返回一个 DiagnosisGraph 对象，封装编译后的 LangGraph 与续跑入口 run。
"""
from __future__ import annotations

from typing import Any

from langchain_core.messages import HumanMessage
from langchain_core.tools import BaseTool
from langgraph.checkpoint.memory import MemorySaver
from langgraph.graph import START, StateGraph
from langgraph.prebuilt import ToolNode

from base.log import get_logger
from agent.harness.context import ContextAssembler
from agent.harness.tools import get_all_tools
from agent.llm.llm import AgentLLM
from agent.state import AgentState
from agent.graph.nodes import make_llm_call, should_continue, should_pause

logger = get_logger(__name__)

_DEFAULT_RECURSION_LIMIT: int = 100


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
        return self._compiled.invoke(
            {
                "messages": [HumanMessage(content=user_input)],
                "pending_question": "",
                "err_msg": None,
            },
            config,
        )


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
    should_pause 条件路由：ask_user 写入 pending_question 后结束本轮等待用户补充。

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
    graph.add_node("tool_node", ToolNode(get_all_tools()))

    graph.add_edge(START, "llm_call")
    graph.add_conditional_edges("llm_call", should_continue)
    graph.add_conditional_edges("tool_node", should_pause)

    compiled = graph.compile(checkpointer=checkpointer or MemorySaver())
    logger.info("诊断主图编译完成（ReAct 循环: llm_call ⇄ tool_node）")
    return DiagnosisGraph(compiled, recursion_limit=recursion_limit)
