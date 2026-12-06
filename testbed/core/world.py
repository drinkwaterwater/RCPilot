"""testbed.core.world — 环境热状态：runtime/world.json。

各服务每请求读取该文件，故障注入（延迟 / 错误率 / CPU 假象 / 缓存内存 / DB 配额）
写入后即时生效，无需重启进程。同时提供全环境统一的路径常量。
"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

TESTBED_DIR: Path = Path(__file__).resolve().parent.parent
RUNTIME_DIR: Path = TESTBED_DIR / "runtime"
REPO_ROOT: Path = TESTBED_DIR.parent
WORLD_PATH: Path = RUNTIME_DIR / "world.json"
LOGS_DIR: Path = RUNTIME_DIR / "logs"
PIDS_DIR: Path = RUNTIME_DIR / "pids"

DEFAULT_WORLD: dict[str, Any] = {
    "latency_ms": {},                                  # 服务名 → 每请求附加延迟（毫秒）
    "error_rate": {},                                  # 服务名 → 按比例返回 500 的概率（0-1）
    "cpu_spin": {},                                    # 服务名 → 是否开启受限占空比 CPU 空转
    "hang": {},                                        # 服务名 → 是否挂起响应（模拟进程假死）
    "cache": {"maxmemory_bytes": 50 * 1024 * 1024},    # 缓存 LRU 驱逐内存上限
    "db": {"quota_bytes": 100 * 1024 * 1024},          # DB 逻辑存储配额（超出拒绝写入）
}


def load_world() -> dict[str, Any]:
    """读取环境热状态，缺失字段以默认值补齐；文件不存在时返回默认副本。

    Returns:
        合并默认值后的热状态字典。
    """
    world: dict[str, Any] = json.loads(json.dumps(DEFAULT_WORLD))
    try:
        with WORLD_PATH.open("r", encoding="utf-8") as f:
            data: dict[str, Any] = json.load(f)
    except (OSError, ValueError):
        return world
    for key, value in data.items():
        if isinstance(value, dict) and isinstance(world.get(key), dict):
            world[key].update(value)
        else:
            world[key] = value
    return world


def save_world(world: dict[str, Any]) -> None:
    """全量写入环境热状态文件（供注入脚本使用）。

    Args:
        world: 待写入的完整热状态字典。
    """
    RUNTIME_DIR.mkdir(parents=True, exist_ok=True)
    with WORLD_PATH.open("w", encoding="utf-8") as f:
        json.dump(world, f, ensure_ascii=False, indent=2)


def patch_world(section: str, key: str, value: Any) -> None:
    """修改热状态中某个二级字段并写回（读-改-写，仅注入进程调用）。

    Args:
        section: 一级分组名（如 latency_ms / cache / db）。
        key: 二级字段名（如服务名或 maxmemory_bytes）。
        value: 新值。
    """
    world: dict[str, Any] = load_world()
    group: dict[str, Any] = world.setdefault(section, {})
    group[key] = value
    save_world(world)


def reset_world(*, overrides: dict[str, Any] | None = None) -> None:
    """重置热状态为默认值，可叠加场景级覆盖项（up 时调用）。

    Args:
        overrides: 场景声明的热状态覆盖（二级字典按分组合并）。
    """
    world: dict[str, Any] = json.loads(json.dumps(DEFAULT_WORLD))
    for section, value in (overrides or {}).items():
        if isinstance(value, dict) and isinstance(world.get(section), dict):
            world[section].update(value)
        else:
            world[section] = value
    save_world(world)
