"""extensions.tools — 工具集合：导入本包即触发各工具通过 @register_tool 自注册。"""
from __future__ import annotations

from . import (  # noqa: F401  导入即注册，无需在此显式使用
    phase_control,
    hypothesis_control,
    task_control,
    memory_structured_save,
    memory_unstructured_save,
    skill_fetch,
    user_interaction,
    powershell_exec,
)
