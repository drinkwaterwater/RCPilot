"""extensions.mcp_services — MCP 服务集合：导入本包即自动扫描并导入目录下全部服务模块，触发 register_mcp_service 自注册。"""
from __future__ import annotations

import importlib
import pkgutil
from types import ModuleType
from typing import Any

from agent.harness.mcp_services import McpServiceMeta, register_mcp_service


def _register_module(module: ModuleType) -> None:
    """登记模块内声明的全部 MCP 服务定义。

    Args:
        module: 已导入的 MCP 服务模块。
    """
    value: Any
    for value in list(vars(module).values()):
        if isinstance(value, McpServiceMeta):
            register_mcp_service(value)


def _discover() -> None:
    """遍历本包目录下的所有 MCP 服务模块，导入并完成登记。"""
    for info in pkgutil.iter_modules(__path__):
        if info.name.startswith("_"):
            continue
        _register_module(importlib.import_module(f"{__name__}.{info.name}"))


_discover()
