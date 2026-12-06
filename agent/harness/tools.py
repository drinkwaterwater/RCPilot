"""agent.harness.tools — 工具注册表，供 ToolNode 消费。"""
from __future__ import annotations

import asyncio
from dataclasses import dataclass
from typing import Any, Awaitable, Callable

from langchain_core.messages import ToolMessage
from langchain_core.tools import BaseTool, tool

from base.config import get_extension_disabled
from base.log import get_logger
from agent.state import AgentState

logger = get_logger(__name__)

_TOOL_REGISTRY: dict[str, tuple["ToolMeta", BaseTool]] = {}

_APPROVAL_REQUIRED: set[str] = set()

ApprovalHandler = Callable[[str, dict[str, Any]], Awaitable[bool]]

_approval_handler: ApprovalHandler | None = None

_approval_lock: asyncio.Lock | None = None


def _get_approval_lock() -> asyncio.Lock:
    """创建审批串行锁。"""
    global _approval_lock
    if _approval_lock is None:
        _approval_lock = asyncio.Lock()
    return _approval_lock


@dataclass
class ToolMeta:
    """工具元数据定义。

    Attributes:
        name: 工具唯一标识。
        description: 功能描述。
        handler: 处理函数名（模块级函数的 __name__）。
        namespace: 命名空间（TODO）。
        permission_level: 权限等级（TODO）。
        require_approval: 是否需要执行前用户人工许可。
        phases: 可见阶段白名单（Phase.value）；空元组表示全阶段可见。
        formatter: 结果格式化回调；仅对返回 ToolMessage 的只读工具生效，
                   Command 类修改 state 的工具不触发；为空时直接使用原始内容。
    """

    name: str
    description: str
    handler: str = ""
    namespace: str = ""
    permission_level: int = 1
    require_approval: bool = False
    phases: tuple[str, ...] = ()
    formatter: Callable[[Any], str] | None = None


def register_tool(meta: ToolMeta) -> Callable[[Callable[..., Any]], BaseTool]:
    """装饰器：把普通函数转为 BaseTool 并连同 ToolMeta 登记到全局注册表。

    内部自动应用 langchain_core 的 @tool 转换（从函数签名与类型注解推导
    args_schema，并排除 / 注入 ToolRuntime），并以 `meta.name` 作为工具对外
    名称，使用方无需再显式书写 @tool::

        register_tool(TOOL_META)(handler_func)

    实际调用集中在 extensions/tools/__init__.py 的扫描器（按 ToolMeta.handler 定位函数）。
    工具通过 ToolRuntime 参数由 LangGraph 自动注入 state 与 config。

    Args:
        meta: 工具元数据。

    Returns:
        装饰器函数，返回转换并登记后的 BaseTool。
    """
    def _wrap(func: Callable[..., Any]) -> BaseTool:
        tool_obj: BaseTool = tool(meta.name)(func)
        register_external_tool(meta, tool_obj)
        return tool_obj
    return _wrap


def register_external_tool(meta: ToolMeta, tool_obj: BaseTool) -> None:
    """登记一个已构造好的外部 BaseTool到全局注册表。

    与 register_tool 共用同一注册表 / 审批集合，使外部工具同样参与
    route_tools 路由、ToolNode 执行与审批门禁。命中
    extensions.tools.disable 名单的工具不注册；同名工具重复注册报错。

    Args:
        meta: 工具元数据。
        tool_obj: 已构造的 BaseTool 实例。

    Raises:
        ValueError: 同名工具已注册时抛出。
    """
    if meta.name in get_extension_disabled("tools"):
        logger.info("工具已在禁用名单，跳过注册: %s", meta.name)
        return
    if meta.name in _TOOL_REGISTRY:
        raise ValueError(f"工具重复注册: {meta.name}")
    _TOOL_REGISTRY[meta.name] = (meta, tool_obj)
    if meta.require_approval:
        _APPROVAL_REQUIRED.add(tool_obj.name)
    logger.info("已注册工具: %s（审批=%s）", meta.name, meta.require_approval)


def get_all_tools() -> list[BaseTool]:
    """返回全部已注册 BaseTool。"""
    return [t for _, t in _TOOL_REGISTRY.values()]


def get_tool_meta(name: str) -> ToolMeta | None:
    """按工具名查找 ToolMeta，未注册时返回 None。"""
    entry: tuple[ToolMeta, BaseTool] | None = _TOOL_REGISTRY.get(name)
    return entry[0] if entry is not None else None


def get_tool_registry() -> dict[str, tuple[ToolMeta, BaseTool]]:
    """返回完整注册表。"""
    return _TOOL_REGISTRY


def set_approval_handler(handler: ApprovalHandler | None) -> None:
    """设置工具执行前的用户审批回调。

    Args:
        handler: 审批回调，入参为 (工具名, 工具参数字典)、返回是否许可；传入 None 表示一律拒绝。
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


async def tool_gate(request: Any, execute: Callable[[Any], Awaitable[Any]]) -> Any:
    """ToolNode 的 awrap_tool_call 统一拦截器：审批门禁 + 结果格式化。

    ToolNode 会并行执行同一轮的多个 tool call，审批询问通过全局异步锁串行化，
    保证同一时刻只弹出一个许可面板，用户逐个确认。

    执行后，若工具的 ToolMeta.formatter 不为空且返回为 ToolMessage，
    则对 content 应用格式化；Command 类状态变更工具不受影响。

    Args:
        request: langgraph ToolCallRequest，含 tool_call / tool / state / runtime。
        execute: 异步执行回调，await execute(request) 才真正运行工具。

    Returns:
        许可时返回工具执行结果（可选经过 formatter 处理）；拒绝时返回说明性 ToolMessage。
    """
    call: dict[str, Any] = request.tool_call
    name: str = str(call.get("name", ""))

    if requires_approval(name):
        args: dict[str, Any] = dict(call.get("args") or {})
        async with _get_approval_lock():
            approved: bool = await _request_approval(name, args)
        if not approved:
            return ToolMessage(
                content=f"[用户拒绝执行] 工具 {name} 未运行。",
                name=name,
                tool_call_id=str(call.get("id", "")),
            )

    result: Any = await execute(request)

    meta: ToolMeta | None = get_tool_meta(name)
    if meta is not None and meta.formatter is not None and isinstance(result, ToolMessage):
        result = ToolMessage(
            content=meta.formatter(result.content),
            name=result.name,
            tool_call_id=result.tool_call_id,
        )

    return result


def route_tools(state: AgentState) -> list[BaseTool]:
    """工具路由：根据当前 Agent 状态动态计算本轮暴露给 LLM 的工具列表。

    与 ContextAssembler.assemble(state) 平级，由 llm_call 节点在每次调用
    llm.invoke 前执行，实现「按状态切换可见工具集」的能力。

    当前路由维度：
        - phase：按 ToolMeta.phases 白名单过滤（空元组 = 全阶段可见），
          本地工具与 MCP 包装工具统一适用；
    预留的路由维度（后续在此扩展）：
        - 权限等级：按 ToolMeta.permission_level 过滤高风险工具；
        - 命名空间：按 ToolMeta.namespace 结合当前假设与任务聚焦筛选。

    Args:
        state: 当前 Agent 状态。

    Returns:
        本轮可绑定给 LLM 的 BaseTool 列表。
    """
    phase: str = state.get("phase", "") or ""
    return [
        tool_obj
        for meta, tool_obj in _TOOL_REGISTRY.values()
        if not meta.phases or phase in meta.phases
    ]
