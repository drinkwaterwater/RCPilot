"""extensions.tools — 工具集合：导入本包即自动扫描目录下的工具模块并完成注册。"""
from __future__ import annotations

import importlib
import pkgutil
from types import ModuleType
from typing import Any, Callable

from agent.harness.tools import ToolMeta, register_tool


def _register_module(module: ModuleType) -> None:
    """登记模块内声明的全部工具。

    Args:
        module: 已导入的工具模块。

    Raises:
        ValueError: ToolMeta 未声明 handler，或 handler 指向的函数在本模块中不可调用时抛出。
    """
    value: Any
    for value in list(vars(module).values()):
        if not isinstance(value, ToolMeta):
            continue
        if not value.handler:
            raise ValueError(f"{module.__name__}: 工具 {value.name} 未声明 handler")
        func: Callable[..., Any] | None = getattr(module, value.handler, None)
        if not callable(func):
            raise ValueError(
                f"{module.__name__}: 工具 {value.name} 的 handler '{value.handler}' 不是可调用函数"
            )
        register_tool(value)(func)


def _discover() -> None:
    """遍历本包目录下的所有工具模块，导入并完成注册。"""
    for info in pkgutil.iter_modules(__path__):
        if info.name.startswith("_"):
            continue
        _register_module(importlib.import_module(f"{__name__}.{info.name}"))


_discover()
