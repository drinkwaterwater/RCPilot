"""配置管理：读取项目根目录 config.yaml，提供全局配置访问接口。"""
from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Any

import yaml

ROOT_DIR: Path = Path(__file__).resolve().parent.parent
CONFIG_PATH: Path = Path(str(ROOT_DIR / "config.yaml"))


def _load_yaml() -> dict[str, Any]:
    """加载 YAML 配置文件，文件不存在时抛出异常。

    Returns:
        解析后的配置字典（文件内容为空时返回空字典）。

    Raises:
        FileNotFoundError: 当 config.yaml 文件不存在时抛出。
    """
    if not CONFIG_PATH.exists():
        raise FileNotFoundError(f"配置文件不存在: {CONFIG_PATH}")
    return yaml.safe_load(CONFIG_PATH.read_text(encoding="utf-8")) or {}


@lru_cache(maxsize=1)
def get_config() -> dict[str, Any]:
    """返回完整的配置字典（单例缓存）。

    Returns:
        解析后的 config.yaml 全量字典。
    """
    return _load_yaml()


def get_section(section: str) -> dict[str, Any]:
    """获取指定顶层键的配置子字典。

    Args:
        section: 顶层键名，如 'base'、'rag'、'agent'。

    Returns:
        该节的配置字典；不存在时返回空字典。
    """
    return get_config().get(section) or {}


def get_extension_disabled(kind: str) -> set[str]:
    """读取 extensions.<kind>.disable 禁用名单。

    Args:
        kind: 扩展类别（tools / mcp / skills），对应 config.yaml extensions 下的子段。

    Returns:
        被禁用的扩展名集合；未配置时返回空集合。
    """
    section: dict[str, Any] = get_section("extensions").get(kind) or {}
    return {str(name) for name in (section.get("disable") or [])}


def resolve_path(path_str: str) -> Path:
    """将配置中的路径字符串解析为绝对路径（相对路径基于项目根目录）。

    Args:
        path_str: 配置中声明的路径，可以是相对路径或绝对路径。

    Returns:
        解析后的绝对 Path 对象。
    """
    p: Path = Path(path_str)
    return p if p.is_absolute() else (ROOT_DIR / p)
