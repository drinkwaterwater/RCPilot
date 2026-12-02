"""agent.graph.nodes — 主图节点：llm_call 与条件路由。"""
from __future__ import annotations

from typing import Any, Callable

from langchain_core.messages import AIMessage
from langchain_core.tools import BaseTool
from langgraph.graph import END

from base.log import get_logger
from agent.harness.context import ContextAssembler
from agent.harness.tools import route_tools
from agent.llm.llm import AgentLLM
from agent.state import AgentState

logger = get_logger(__name__)


def make_llm_call(
    assembler: ContextAssembler, llm: AgentLLM
) -> Callable[[AgentState], dict[str, Any]]:
    """构造 llm_call 节点闭包。

    节点职责：
    1. 调 ContextAssembler.assemble(state) 组装上下文消息；
    2. 调 route_tools(state) 按当前状态动态获取本轮可用工具列表；
    3. llm.invoke(messages, tools) 产出 AIMessage；
    4. 返回 state 更新字典。

    异常处理：节点内任意步骤抛错时捕获，写回 err_msg 终止本轮。

    Args:
        assembler: 上下文组装器。
        llm: 大模型客户端。

    Returns:
        llm_call 节点函数。
    """
    def llm_call(state: AgentState) -> dict[str, Any]:
        try:
            assembled: dict[str, Any] = assembler.assemble(state)
            messages: list[Any] = assembled["messages"]

            tools: list[BaseTool] = route_tools(state)
            response: AIMessage = llm.invoke(messages, tools=tools)

            update: dict[str, Any] = {"messages": [response]}
            if "conversation" in assembled:
                update["conversation"] = assembled["conversation"]
            return update
        except Exception as e:  # noqa: BLE001
            logger.exception("llm_call 节点异常，写回 err_msg")
            return {"err_msg": f"{type(e).__name__}: {e}"}

    return llm_call


def should_continue(state: AgentState) -> str:
    """条件路由：最近一条 AIMessage 有 tool_calls 则去 tool_node，否则 END。

    Args:
        state: 当前 Agent 状态。

    Returns:
        目标节点名 "tool_node" 或 END。
    """
    messages: list[Any] = state.get("messages") or []
    if messages:
        last = messages[-1]
        if isinstance(last, AIMessage) and last.tool_calls:
            return "tool_node"
    return END


def should_pause(state: AgentState) -> str:
    """条件路由：工具执行后若存在待回复追问清单（ask_user 写入）则结束本轮，否则回到 llm_call。

    Args:
        state: 当前 Agent 状态。

    Returns:
        目标节点名 "llm_call" 或 END。
    """
    if state.get("pending_questions"):
        return END
    return "llm_call"
