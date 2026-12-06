"""s2_retry_storm 场景注入：缓存内存收缩 + 重试放大（双故障叠加）。"""
from __future__ import annotations

from testbed.inject import set_config, shrink_cache_memory


def apply() -> None:
    """缓存上限缩到 32KB 触发持续驱逐；order 重试 0→3 且 DB 超时 2000→30ms。"""
    shrink_cache_memory(32 * 1024)                             # 根因 1：命中率崩塌，请求穿透 DB
    set_config("order", {"retry": 3, "db_timeout_ms": 30})     # 根因 2：激进超时 + 重试放大流量
