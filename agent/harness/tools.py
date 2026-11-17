"""agent.harness.tools — 工具注册表：@register_tool 装饰器 + ToolMeta 元数据，供 ToolNode 消费。"""
from __future__ import annotations

from dataclasses import dataclass
from typing import Any, Callable

from langchain_core.tools import BaseTool, tool

from base.log import get_logger
from agent.state import AgentState

logger = get_logger(__name__)

_TOOL_REGISTRY: dict[str, tuple["ToolMeta", BaseTool]] = {}


@dataclass
class ToolMeta:
    """工具元数据定义。

    Attributes:
        name: 工具唯一标识（供 LLM function calling 选择）。
        description: 功能描述。
        namespace: 命名空间（diagnostic / knowledge / system / action）。
        permission_level: 权限等级（1/2/3）。
    """

    name: str
    description: str
    namespace: str = ""
    permission_level: int = 1


def register_tool(meta: ToolMeta) -> Callable[[Callable[..., Any]], BaseTool]:
    """装饰器：把普通函数转为 BaseTool 并连同 ToolMeta 登记到全局注册表。

    内部自动应用 langchain_core 的 @tool 转换（从函数签名与类型注解推导
    args_schema，并排除 / 注入 ToolRuntime），使用方无需再显式书写 @tool::

        @register_tool(TOOL_META)
        def my_tool(..., runtime: ToolRuntime) -> ...:
            ...

    工具通过 ToolRuntime 参数由 LangGraph 自动注入 state 与 config。

    Args:
        meta: 工具元数据。

    Returns:
        装饰器函数，返回转换并登记后的 BaseTool。
    """
    def _wrap(func: Callable[..., Any]) -> BaseTool:
        tool_obj: BaseTool = tool(func)
        _TOOL_REGISTRY[meta.name] = (meta, tool_obj)
        logger.info("已注册工具: %s", meta.name)
        return tool_obj
    return _wrap


def get_all_tools() -> list[BaseTool]:
    """返回全部已注册 BaseTool（供 bind_tools 和 ToolNode 使用）。"""
    return [t for _, t in _TOOL_REGISTRY.values()]


def get_tool_registry() -> dict[str, tuple[ToolMeta, BaseTool]]:
    """返回完整注册表（含元数据，供路由 / 权限校验使用）。"""
    return _TOOL_REGISTRY


def route_tools(state: AgentState) -> list[BaseTool]:
    """工具路由：根据当前 Agent 状态动态计算本轮暴露给 LLM 的工具列表。

    与 ContextAssembler.assemble(state) 平级，由 llm_call 节点在每次调用
    llm.invoke 前执行，实现「按状态切换可见工具集」的能力。

    预留的路由维度（后续在此扩展，当前整体透传）：
        - phase：不同阶段（如 REPORT 阶段）屏蔽副作用类工具；
        - 权限等级：按 ToolMeta.permission_level 过滤高风险工具；
        - 命名空间：按 ToolMeta.namespace（diagnostic / knowledge / system / action）
          结合当前假设与任务聚焦筛选。

    Args:
        state: 当前 Agent 状态。

    Returns:
        本轮可绑定给 LLM 的 BaseTool 列表。
    """
    _ = state  # 占位
    return get_all_tools()
