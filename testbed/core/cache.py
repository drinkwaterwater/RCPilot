"""testbed.core.cache — 模拟 Redis：TCP KV 服务（数据面）+ HTTP INFO（观测面）。

数据面走简化行协议（PING / GET / SET / DBSIZE / INFO / QUIT），LRU 驱逐上限
从 world.json 的 cache.maxmemory_bytes 实时读取；观测面暴露 /info（Redis 风格文本）
与 /metrics（JSON），供排查者用 curl 直接取证。
"""
from __future__ import annotations

import socket
import socketserver
import threading
from collections import OrderedDict
from typing import Any

import yaml

from .service import MiniService
from .world import RUNTIME_DIR, load_world


class CacheStore:
    """线程安全的 LRU KV 存储，带命中 / 驱逐统计。"""

    def __init__(self) -> None:
        self._lock: threading.Lock = threading.Lock()
        self._data: OrderedDict[str, str] = OrderedDict()
        self._used: int = 0
        self.hits: int = 0
        self.misses: int = 0
        self.evicted_keys: int = 0
        self.sets: int = 0

    def get(self, key: str) -> str | None:
        """读取一个 key；命中时刷新 LRU 位置并累计命中数。"""
        with self._lock:
            if key in self._data:
                self._data.move_to_end(key)
                self.hits += 1
                return self._data[key]
            self.misses += 1
            return None

    def set(self, key: str, value: str, *, maxmemory: int) -> None:
        """写入一个 key，超出内存上限时按 LRU 驱逐最旧条目。

        Args:
            key: 键名。
            value: 值文本。
            maxmemory: 当前内存上限（字节），来自热状态。
        """
        with self._lock:
            if key in self._data:
                self._used -= len(key) + len(self._data[key])
            self._data[key] = value
            self._data.move_to_end(key)
            self._used += len(key) + len(value)
            self.sets += 1
            while self._used > maxmemory and self._data:
                old_key, old_val = self._data.popitem(last=False)
                self._used -= len(old_key) + len(old_val)
                self.evicted_keys += 1

    def stats(self) -> dict[str, Any]:
        """返回统计快照（供 INFO 文本与 /metrics 共用）。"""
        with self._lock:
            total: int = self.hits + self.misses
            return {
                "keyspace_hits": self.hits,
                "keyspace_misses": self.misses,
                "evicted_keys": self.evicted_keys,
                "total_sets": self.sets,
                "total_keys": len(self._data),
                "used_memory": self._used,
                "hit_rate": round(self.hits / total, 4) if total else 0.0,
            }

    def info_text(self) -> str:
        """渲染 Redis INFO 风格文本（排查者 curl /info 直接可读）。"""
        s: dict[str, Any] = self.stats()
        maxmemory: int = int(load_world()["cache"]["maxmemory_bytes"])
        lines: list[str] = [
            "# Server",
            "redis_mode:standalone",
            "# Stats",
            f"keyspace_hits:{s['keyspace_hits']}",
            f"keyspace_misses:{s['keyspace_misses']}",
            f"evicted_keys:{s['evicted_keys']}",
            f"total_sets:{s['total_sets']}",
            f"hit_rate:{s['hit_rate']}",
            "# Memory",
            f"used_memory:{s['used_memory']}",
            f"maxmemory:{maxmemory}",
            "maxmemory_policy:allkeys-lru",
            "# Keyspace",
            f"db0:keys={s['total_keys']}",
        ]
        return "\n".join(lines) + "\n"


def cache_get(host: str, port: int, key: str, *, timeout: float = 0.5) -> str | None:
    """TCP 客户端：GET 一个 key，未命中或异常返回 None。"""
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.sendall(f"GET {key}\n".encode("utf-8"))
            line: str = sock.makefile("r", encoding="utf-8").readline().strip()
            return None if line in ("nil", "") else line
    except OSError:
        return None


def cache_set(host: str, port: int, key: str, value: str, *, timeout: float = 0.5) -> bool:
    """TCP 客户端：SET 一个 key，返回是否成功。"""
    try:
        with socket.create_connection((host, port), timeout=timeout) as sock:
            sock.sendall(f"SET {key} {value}\n".encode("utf-8"))
            return sock.makefile("r", encoding="utf-8").readline().strip() == "OK"
    except OSError:
        return False


def main() -> None:
    """cache 角色进程入口：TCP 数据面 + HTTP 观测面并行服务。"""
    with (RUNTIME_DIR / "cache" / "config.yaml").open("r", encoding="utf-8") as f:
        cfg: dict[str, Any] = yaml.safe_load(f) or {}
    tcp_port: int = int(cfg.get("tcp_port", 18083))
    info_port: int = int(cfg.get("info_port", 18086))
    store: CacheStore = CacheStore()

    class _TcpHandler(socketserver.BaseRequestHandler):
        """简化行协议处理器：每行一条命令，响应一行文本。"""

        def handle(self) -> None:
            """循环读取命令行并执行，直至连接关闭或 QUIT。"""
            f = self.request.makefile("r", encoding="utf-8")
            out = self.request.makefile("w", encoding="utf-8", newline="\n")
            for raw in f:
                parts: list[str] = raw.strip().split(" ", 2)
                cmd: str = parts[0].upper() if parts else ""
                if cmd == "PING":
                    out.write("PONG\n")
                elif cmd == "GET" and len(parts) >= 2:
                    val: str | None = store.get(parts[1])
                    out.write((val if val is not None else "nil") + "\n")
                elif cmd == "SET" and len(parts) >= 3:
                    maxmemory: int = int(load_world()["cache"]["maxmemory_bytes"])
                    store.set(parts[1], parts[2], maxmemory=maxmemory)
                    out.write("OK\n")
                elif cmd == "DBSIZE":
                    out.write(f"{store.stats()['total_keys']}\n")
                elif cmd == "INFO":
                    out.write(store.info_text().replace("\n", "\\n") + "\n")
                elif cmd == "QUIT":
                    break
                else:
                    out.write("ERR unknown command\n")
                out.flush()

    class _TcpServer(socketserver.ThreadingTCPServer):
        """允许端口快速复用的线程化 TCP 服务器。"""

        allow_reuse_address: bool = True
        daemon_threads: bool = True

    tcp: _TcpServer = _TcpServer(("127.0.0.1", tcp_port), _TcpHandler)
    threading.Thread(target=tcp.serve_forever, daemon=True).start()

    svc: MiniService = MiniService("cache", info_port)
    svc.add_route("/info", lambda s, q, b, h: (200, store.info_text()))

    def _cache_metrics(s: MiniService, q: dict[str, str], b: bytes, h: dict[str, str]) -> tuple[int, Any]:
        """/metrics：通用指标叠加缓存统计与当前内存上限。"""
        status, data = s._metrics_route(s, q, b, h)
        data.update(store.stats())
        data["maxmemory"] = int(load_world()["cache"]["maxmemory_bytes"])
        data["tcp_port"] = tcp_port
        return status, data

    svc.add_route("/metrics", _cache_metrics)
    svc.log("INFO", f"缓存数据面启动，TCP 127.0.0.1:{tcp_port}")
    svc.serve()
