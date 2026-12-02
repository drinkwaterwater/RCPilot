"""agent.harness.tools — 工具注册表：@register_tool 装饰器 + ToolMeta 元数据，供 ToolNode 消费。"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from langchain_core.messages import ToolMessage
from langchain_core.tools import BaseTool, tool

from base.log import get_logger
from agent.state import AgentState

logger = get_logger(__name__)

_TOOL_REGISTRY: dict[str, tuple["ToolMeta", BaseTool]] = {}

_APPROVAL_REQUIRED: set[str] = set()

ApprovalHandler = Callable[[str, dict[str, Any]], Awaitable[bool]]

_approval_handler: ApprovalHandler | None = None

_approval_lock: asyncio.Lock | None = None


def _get_approval_lock() -> asyncio.Lock:
    """惰性创建审批串行锁（避免模块导入期绑定事件循环）。"""
    global _approval_lock
    if _approval_lock is None:
        _approval_lock = asyncio.Lock()
    return _approval_lock


@dataclass
class ToolMeta:
    """工具元数据定义。

    Attributes:
        name: 工具唯一标识（供 LLM function calling 选择）。
        description: 功能描述。
        namespace: 命名空间（diagnostic / knowledge / system / action）。
        permission_level: 权限等级（1/2/3）。
        require_approval: 是否需要执行前用户人工许可。
    """

    name: str
    description: str
    namespace: str = ""
    permission_level: int = 1
    require_approval: bool = False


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
        if meta.require_approval:
            _APPROVAL_REQUIRED.add(tool_obj.name)
        logger.info("已注册工具: %s（审批=%s）", meta.name, meta.require_approval)
        return tool_obj
    return _wrap


def get_all_tools() -> list[BaseTool]:
    """返回全部已注册 BaseTool（供 bind_tools 和 ToolNode 使用）。"""
    return [t for _, t in _TOOL_REGISTRY.values()]


def get_tool_registry() -> dict[str, tuple[ToolMeta, BaseTool]]:
    """返回完整注册表（含元数据，供路由 / 权限校验使用）。"""
    return _TOOL_REGISTRY


def set_approval_handler(handler: ApprovalHandler | None) -> None:
    """设置工具执行前的用户审批回调。

    Args:
        handler: 审批回调，入参为 (工具名, 工具参数字典)、返回是否许可；传入 None 清除（此后一律拒绝）。
    """
    global _approval_handler
    _approval_handler = handler


def requires_approval(tool_name: str) -> bool:
    """判断指定工具是否需要执行前审批。"""
    return tool_name in _APPROVAL_REQUIRED


async def _request_approval(tool_name: str, args: dict[str, Any]) -> bool:
    """请求用户审批；未注入审批器或审批环节异常时一律安全拒绝。"""
    if _approval_handler is None:
        return False
    try:
        return bool(await _approval_handler(tool_name, args))
    except Exception:  # noqa: BLE001 - 审批异常一律视为拒绝，绝不放行执行
        logger.exception("审批回调异常，按拒绝处理: %s", tool_name)
        return False


async def approval_gate(request: Any, execute: Callable[[Any], Awaitable[Any]]) -> Any:
    """ToolNode 的 awrap_tool_call 拦截器：对需审批的工具在执行前请求用户许可。

    ToolNode 会并行执行同一轮的多个 tool call，审批询问通过全局异步锁串行化，
    保证同一时刻只弹出一个许可面板，用户逐个确认。

    Args:
        request: langgraph ToolCallRequest，含 tool_call / tool / state / runtime。
        execute: 异步执行回调，await execute(request) 才真正运行工具。

    Returns:
        许可时返回工具执行结果；拒绝时返回一条说明性 ToolMessage（不执行工具）。
    """
    call: dict[str, Any] = request.tool_call
    name: str = str(call.get("name", ""))
    if not requires_approval(name):
        return await execute(request)

    args: dict[str, Any] = dict(call.get("args") or {})
    async with _get_approval_lock():
        approved: bool = await _request_approval(name, args)
    if approved:
        return await execute(request)

    return ToolMessage(
        content=f"[用户拒绝执行] 工具 {name} 未运行。",
        name=name,
        tool_call_id=str(call.get("id", "")),
    )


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
