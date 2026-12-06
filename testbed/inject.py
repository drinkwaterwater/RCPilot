"""testbed.inject — 故障注入能力库：供各场景 inject.py 组合调用的原语。

配置类注入保留原始备份（config.yaml.prev，首次修改时生成）供排查者 diff 取证；
热状态类注入写 world.json 即时生效；凭据 / 记账类注入直接改写对应运行时文件。
"""
from __future__ import annotations

import json
import shutil
import subprocess
from pathlib import Path
from typing import Any

import yaml

from .core.service import now_line
from .core.worker import CREDENTIALS_PATH, make_token
from .core.world import LOGS_DIR, PIDS_DIR, RUNTIME_DIR, patch_world


def set_config(service: str, changes: dict[str, Any]) -> None:
    """修改服务配置并保留原始备份（首次修改时生成 config.yaml.prev）。

    Args:
        service: 服务名（gateway / order / user / cache / db / worker / loadgen）。
        changes: 要覆盖的配置键值。
    """
    path: Path = RUNTIME_DIR / service / "config.yaml"
    prev: Path = path.with_suffix(".yaml.prev")
    if not prev.exists():
        shutil.copyfile(path, prev)
    with path.open("r", encoding="utf-8") as f:
        cfg: dict[str, Any] = yaml.safe_load(f) or {}
    cfg.update(changes)
    with path.open("w", encoding="utf-8") as f:
        yaml.safe_dump(cfg, f, allow_unicode=True, sort_keys=False)


def add_latency(service: str, ms: float) -> None:
    """为指定服务的每个请求注入附加延迟（毫秒），即时生效。"""
    patch_world("latency_ms", service, ms)


def set_error_rate(service: str, rate: float) -> None:
    """为指定服务注入按比例返回 500 的错误率（0-1）。"""
    patch_world("error_rate", service, rate)


def set_cpu_spin(service: str, *, enabled: bool = True) -> None:
    """启停指定服务的受限占空比 CPU 空转（制造 CPU 偏高假象，不阻塞请求）。"""
    patch_world("cpu_spin", service, enabled)


def set_hang(service: str, *, enabled: bool = True) -> None:
    """启停指定服务的响应挂起（模拟进程假死）。"""
    patch_world("hang", service, enabled)


def shrink_cache_memory(maxmemory_bytes: int) -> None:
    """收缩缓存 LRU 内存上限（字节），触发持续驱逐。"""
    patch_world("cache", "maxmemory_bytes", maxmemory_bytes)


def set_db_quota(quota_bytes: int) -> None:
    """收缩 DB 逻辑存储配额（字节），超限写入报 no space left。"""
    patch_world("db", "quota_bytes", quota_bytes)


def set_db_usage(used_bytes: int) -> None:
    """直接设置 DB 逻辑已用字节（预置接近配额的水位，加速故障显现）。"""
    path: Path = RUNTIME_DIR / "db" / "usage.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    with path.open("w", encoding="utf-8") as f:
        json.dump({"used_bytes": used_bytes}, f)


def expire_token(*, expired_ago_s: float = 900.0) -> None:
    """把 worker 凭据替换为已过期 token（exp 位于当前时间之前）。

    Args:
        expired_ago_s: 已过期多少秒（默认 15 分钟前过期）。
    """
    CREDENTIALS_PATH.parent.mkdir(parents=True, exist_ok=True)
    with CREDENTIALS_PATH.open("w", encoding="utf-8") as f:
        yaml.safe_dump({"token": make_token(exp_offset_s=-expired_ago_s)}, f)


def append_log(service: str, line: str) -> None:
    """向指定服务日志追加一行带当前时间戳的记录（如伪造发布标记）。"""
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    with (LOGS_DIR / f"{service}.log").open("a", encoding="utf-8") as f:
        f.write(f"{now_line()} [INFO] [{service}] {line}\n")


def kill_process(service: str) -> None:
    """按 pid 文件强制终止指定服务进程（模拟进程崩溃）。"""
    pid_file: Path = PIDS_DIR / f"{service}.pid"
    if not pid_file.exists():
        return
    pid: str = pid_file.read_text(encoding="utf-8").strip()
    subprocess.run(
        ["taskkill", "/F", "/T", "/PID", pid],
        capture_output=True, text=True, encoding="utf-8", errors="replace",
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    pid_file.unlink(missing_ok=True)
