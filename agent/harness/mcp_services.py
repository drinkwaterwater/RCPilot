"""agent.harness.mcp_services — MCP 服务注册表与运行时管理。"""
from __future__ import annotations

import json
from dataclasses import dataclass, field
from typing import Any, Callable

from langchain_core.tools import BaseTool, StructuredTool
from langchain_mcp_adapters.client import MultiServerMCPClient
from pydantic import BaseModel, Field, create_model

from base.config import get_extension_disabled
from base.log import get_logger
from agent.harness.tools import (
    ToolMeta,
    get_tool_registry,
    register_external_tool,
)

logger = get_logger(__name__)


@dataclass
class McpToolConfig:
    """单个 MCP 工具的暴露配置。

    Attributes:
        tool: MCP 服务端原始工具名。
        name: 暴露给 LLM 的工具名（须为合法 Python 标识符，建议 {service}_{tool}）。
        description: 描述覆写；为空时沿用服务端描述。
        namespace: 命名空间（TODO）。
        permission_level: 权限等级（TODO）。
        fixed_args: 固定注入参数（从 LLM schema 中隐藏，执行时自动填入）。
        drop_args: 直接剔除不传的参数。
        phases: 可见阶段白名单（Phase.value）；空元组表示全阶段可见。
        require_approval: 是否需要执行前用户审批。
        formatter: 可选的结果格式化回调。
    """

    tool: str
    name: str
    description: str = ""
    namespace: str = ""
    permission_level: int = 1
    fixed_args: dict[str, Any] = field(default_factory=dict)
    drop_args: tuple[str, ...] = ()
    phases: tuple[str, ...] = ()
    require_approval: bool = False
    formatter: Callable[[Any], str] | None = None


@dataclass
class McpServiceMeta:
    """MCP 服务元数据定义。

    Attributes:
        mcp_name: 服务唯一标识，也用于 MultiServerMCPClient 连接键。
        url: streamable-http 连接地址。
        tools: 逐工具暴露配置；未配置的服务端工具不暴露。
    """

    mcp_name: str
    url: str
    tools: tuple[McpToolConfig, ...] = ()


_MCP_SERVICE_REGISTRY: dict[str, McpServiceMeta] = {}


def register_mcp_service(meta: McpServiceMeta) -> None:
    """登记一个 MCP 服务定义（extensions/mcp_services/ 模块导入期调用）。

    命中 extensions.mcp.disable 名单的服务不登记（不连接、工具不包装）；
    同名服务重复登记报错。

    Args:
        meta: 服务元数据。

    Raises:
        ValueError: 同名服务已登记时抛出。
    """
    if meta.mcp_name in get_extension_disabled("mcp"):
        logger.info("MCP 服务已在禁用名单，跳过登记: %s", meta.mcp_name)
        return
    if meta.mcp_name in _MCP_SERVICE_REGISTRY:
        raise ValueError(f"MCP 服务重复注册: {meta.mcp_name}")
    _MCP_SERVICE_REGISTRY[meta.mcp_name] = meta
    logger.info("已注册 MCP 服务: %s (%s)", meta.mcp_name, meta.url)


def get_mcp_services() -> list[McpServiceMeta]:
    """返回全部已注册的 MCP 服务定义。"""
    return list(_MCP_SERVICE_REGISTRY.values())


_JSON_TYPE_MAP: dict[str, type] = {
    "string": str,
    "integer": int,
    "number": float,
    "boolean": bool,
    "array": list,
    "object": dict,
}


def _input_schema(original: BaseTool) -> dict[str, Any]:
    """取 MCP 工具的输入 JSON schema。"""
    schema: Any = original.args_schema
    if isinstance(schema, dict):
        return schema
    if isinstance(schema, type) and issubclass(schema, BaseModel):
        return schema.model_json_schema()
    return {}


def _build_reduced_schema(
    tool_name: str,
    original: BaseTool,
    *,
    fixed_args: dict[str, Any],
    drop_args: tuple[str, ...],
) -> type[BaseModel]:
    """从服务端 schema 裁剪出仅含暴露参数的 pydantic 模型。

    剔除 fixed_args（执行时代码注入）与 drop_args（不传、用服务端默认）中的
    参数，其余参数保留原类型 / 必填性 / 描述，LLM 侧完全看不到被剔除参数。

    Args:
        tool_name: 暴露工具名（用于生成模型类名）。
        original: MCP 转换来的原始工具。
        fixed_args: 固定注入参数名集合来源。
        drop_args: 直接剔除的参数名。

    Returns:
        裁剪后的 args_schema 模型类。
    """
    schema: dict[str, Any] = _input_schema(original)
    properties: dict[str, Any] = schema.get("properties", {}) or {}
    required: set[str] = set(schema.get("required", []) or [])
    hidden: set[str] = set(fixed_args) | set(drop_args)

    fields: dict[str, Any] = {}
    for pname, pschema in properties.items():
        if pname in hidden:
            continue
        ptype: type = _JSON_TYPE_MAP.get(str(pschema.get("type", "string")), str)
        desc: str = str(pschema.get("description", "") or "")
        if pname in required:
            fields[pname] = (ptype, Field(description=desc))
        else:
            fields[pname] = (
                ptype | None,
                Field(default=pschema.get("default"), description=desc),
            )
    return create_model(f"{tool_name}_Args", **fields)


def _extract_text(content: Any) -> str:
    """从工具返回内容中提取纯文本。"""
    if isinstance(content, str):
        return content
    if isinstance(content, list):
        parts: list[str] = []
        for block in content:
            if isinstance(block, str):
                parts.append(block)
            elif isinstance(block, dict) and block.get("type") == "text":
                parts.append(str(block.get("text", "")))
        return "\n".join(p for p in parts if p)
    return str(content)


def _normalize_result(raw: Any) -> Any:
    """归一化 MCP 工具返回：优先结构化内容，退化为纯文本。

    适配器工具为 content_and_artifact 格式，ainvoke 返回 (content, artifact)
    二元组；structuredContent 存在时取 artifact.structured_content，否则提取 content 文本。
    """
    content: Any = raw
    artifact: Any = None
    if isinstance(raw, tuple) and len(raw) == 2:
        content, artifact = raw
    structured: Any = getattr(artifact, "structured_content", None)
    if structured is not None:
        return structured
    return _extract_text(content)


def _default_format(value: Any) -> str:
    """默认结果格式化：文本原样返回，结构化内容转 JSON。"""
    if isinstance(value, str):
        return value
    try:
        return json.dumps(value, ensure_ascii=False, indent=2)
    except (TypeError, ValueError):
        return str(value)


class McpManager:
    """MCP 运行时管理器：连接服务、发现工具、包装并并入统一工具注册表。"""

    def __init__(self, services: list[McpServiceMeta]) -> None:
        """初始化管理器。

        Args:
            services: 已注册的 MCP 服务定义列表。
        """
        self._services: list[McpServiceMeta] = list(services)
        self._tools: list[BaseTool] = []

    @property
    def tools(self) -> list[BaseTool]:
        """已成功包装注册的 MCP 工具列表。"""
        return list(self._tools)

    async def discover(self) -> None:
        """连接各服务发现工具并包装注册。

        单个服务连接 / 发现失败记 error 日志并跳过，不阻塞诊断启动；
        每次工具调用由适配器开短 session，天然容忍服务重启。
        """
        for meta in self._services:
            try:
                client: MultiServerMCPClient = MultiServerMCPClient(
                    {meta.mcp_name: {"transport": "streamable_http", "url": meta.url}}
                )
                remote: list[BaseTool] = await client.get_tools(server_name=meta.mcp_name)
            except Exception as e:  # noqa: BLE001 - 服务不可用时降级跳过
                logger.error("MCP 服务 %s 连接/发现失败，跳过该服务: %s", meta.mcp_name, e)
                continue

            by_name: dict[str, BaseTool] = {t.name: t for t in remote}
            for cfg in meta.tools:
                self._register_tool(meta, cfg, by_name)

    def _register_tool(
        self,
        meta: McpServiceMeta,
        cfg: McpToolConfig,
        by_name: dict[str, BaseTool],
    ) -> None:
        """按配置包装单个 MCP 工具并登记到统一工具注册表。"""
        original: BaseTool | None = by_name.get(cfg.tool)
        if original is None:
            logger.error(
                "MCP 服务 %s 未提供工具 %s，跳过暴露名 %s", meta.mcp_name, cfg.tool, cfg.name
            )
            return
        if not cfg.name.isidentifier():
            logger.error("MCP 工具暴露名非法标识符，跳过: %s", cfg.name)
            return
        if cfg.name in get_tool_registry():
            logger.error("MCP 工具暴露名与已有工具冲突，跳过: %s", cfg.name)
            return

        try:
            wrapped: BaseTool = self._wrap(cfg, original)
        except Exception as e:  # noqa: BLE001 - 单工具包装失败不影响其余工具
            logger.error("MCP 工具 %s 包装失败，跳过: %s", cfg.name, e)
            return

        register_external_tool(
            ToolMeta(
                name=cfg.name,
                description=cfg.description or original.description or "",
                namespace=cfg.namespace,
                permission_level=cfg.permission_level,
                require_approval=cfg.require_approval,
                phases=cfg.phases,
                formatter=cfg.formatter,
            ),
            wrapped,
        )
        self._tools.append(wrapped)
        logger.info("已注册 MCP 工具: %s（%s.%s）", cfg.name, meta.mcp_name, cfg.tool)

    @staticmethod
    def _wrap(cfg: McpToolConfig, original: BaseTool) -> BaseTool:
        """包装 MCP 工具：裁剪 schema + 固定参数注入 + 结果标准化。

        Args:
            cfg: 工具暴露配置。
            original: 适配器转换来的原始 MCP 工具。

        Returns:
            仅暴露裁剪后参数、执行时合并固定参数的新 BaseTool。
        """
        args_model: type[BaseModel] = _build_reduced_schema(
            cfg.name, original, fixed_args=cfg.fixed_args, drop_args=cfg.drop_args
        )
        fixed: dict[str, Any] = dict(cfg.fixed_args)

        async def _call(**kwargs: Any) -> str:
            """执行包装工具：合并固定参数后调用原始 MCP 工具，返回标准化文本。"""
            merged: dict[str, Any] = {**kwargs, **fixed}
            raw: Any = await original.ainvoke(merged)
            return _default_format(_normalize_result(raw))

        return StructuredTool.from_function(
            coroutine=_call,
            name=cfg.name,
            description=cfg.description or original.description or "",
            args_schema=args_model,
        )


_instance: McpManager | None = None


def get_mcp_manager() -> McpManager | None:
    """返回模块级 McpManager 单例，未初始化时为 None。"""
    return _instance


def set_mcp_manager(mgr: McpManager) -> None:
    """写入模块级 McpManager 单例。

    Args:
        mgr: 待注册的 McpManager 实例。
    """
    global _instance
    _instance = mgr
