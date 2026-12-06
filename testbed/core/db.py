"""testbed.core.db — 模拟 MySQL：sqlite 存储 + HTTP 查询端点 + 慢查询日志 + 存储配额。

配额（world.json 的 db.quota_bytes）按逻辑字节记账（runtime/db/usage.json），
超限写入返回 507 "no space left on device"，不真实写大文件；DELETE 释放记账额度。
所有 SELECT 记录到 runtime/logs/db_slow.log（含单次执行耗时，不含注入的网络延迟）。
"""
from __future__ import annotations

import json
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

from .service import MiniService, now_line
from .world import LOGS_DIR, RUNTIME_DIR, load_world

DB_DIR: Path = RUNTIME_DIR / "db"
USAGE_PATH: Path = DB_DIR / "usage.json"
_INSERT_BYTES: int = 200
_UPDATE_BYTES: int = 50


class DbState:
    """sqlite 连接 + 逻辑用量记账 + 连接数信号量（Condition 实现，可热调大小）。"""

    def __init__(self, max_connections: int) -> None:
        DB_DIR.mkdir(parents=True, exist_ok=True)
        self.conn: sqlite3.Connection = sqlite3.connect(DB_DIR / "data.sqlite", check_same_thread=False)
        self.lock: threading.Lock = threading.Lock()
        self.cond: threading.Condition = threading.Condition()
        self.max_connections: int = max_connections
        self.active: int = 0
        self.conn.executescript(
            "CREATE TABLE IF NOT EXISTS orders (id INTEGER PRIMARY KEY AUTOINCREMENT, payload TEXT, created TEXT);"
            "CREATE TABLE IF NOT EXISTS jobs (id INTEGER PRIMARY KEY AUTOINCREMENT, payload TEXT, status TEXT DEFAULT 'pending', created TEXT);"
            "CREATE TABLE IF NOT EXISTS retry_log (id INTEGER PRIMARY KEY AUTOINCREMENT, detail TEXT, created TEXT);"
        )
        self.conn.commit()

    def acquire(self, *, timeout: float) -> tuple[bool, float]:
        """获取一个连接槽位，返回 (是否成功, 等待毫秒)。"""
        t0: float = time.perf_counter()
        end: float = t0 + timeout
        with self.cond:
            while self.active >= self.max_connections:
                remain: float = end - time.perf_counter()
                if remain <= 0:
                    return False, (time.perf_counter() - t0) * 1000
                self.cond.wait(remain)
            self.active += 1
        return True, (time.perf_counter() - t0) * 1000

    def release(self) -> None:
        """归还连接槽位并唤醒等待者。"""
        with self.cond:
            self.active = max(0, self.active - 1)
            self.cond.notify()

    def usage(self) -> int:
        """读取当前逻辑已用字节（每次现读文件，注入可即时生效）。"""
        try:
            with USAGE_PATH.open("r", encoding="utf-8") as f:
                return int(json.load(f).get("used_bytes", 0))
        except (OSError, ValueError):
            return 0

    def add_usage(self, delta: int) -> int:
        """增减逻辑用量记账并落盘，返回新值。"""
        with self.lock:
            used: int = max(0, self.usage() + delta)
            with USAGE_PATH.open("w", encoding="utf-8") as f:
                json.dump({"used_bytes": used}, f)
            return used


def main() -> None:
    """db 角色进程入口：/query /exec /health /metrics。"""
    svc: MiniService = MiniService("db", 18084)
    cfg0: dict[str, Any] = svc.config
    svc.port = int(cfg0.get("listen_port", 18084))
    state: DbState = DbState(int(cfg0.get("max_connections", 8)))

    def _query(s: MiniService, q: dict[str, str], b: bytes, h: dict[str, str]) -> tuple[int, Any]:
        """/query：只读 SELECT，记录单次执行耗时到慢查询日志。"""
        sql: str = q.get("sql", "").strip()
        if not sql.upper().startswith("SELECT"):
            return 400, {"error": "only SELECT allowed on /query"}
        cfg: dict[str, Any] = s.config
        state.max_connections = int(cfg.get("max_connections", 8))
        ok, wait_ms = state.acquire(timeout=5.0)
        s.setm("conn_active", state.active)
        if wait_ms > 5:
            s.incr("conn_wait_total")
            s.incr("conn_wait_ms_total", round(wait_ms, 1))
        if not ok:
            s.incr("conn_reject_total")
            s.log("ERROR", f"连接数达到上限，拒绝查询: {sql[:80]}")
            return 503, {"error": "too many connections"}
        try:
            time.sleep(float(cfg.get("query_delay_ms", 20)) / 1000)
            t0: float = time.perf_counter()
            with state.lock:
                cur = state.conn.execute(sql)
                cols: list[str] = [d[0] for d in cur.description] if cur.description else []
                rows: list[dict[str, Any]] = [dict(zip(cols, r)) for r in cur.fetchmany(50)]
            dur_ms: float = round((time.perf_counter() - t0) * 1000, 2)
            s.incr("query_total")
            s.setm("last_query_ms", dur_ms)
            LOGS_DIR.mkdir(parents=True, exist_ok=True)
            with (LOGS_DIR / "db_slow.log").open("a", encoding="utf-8") as f:
                f.write(f"{now_line()} duration_ms={dur_ms} conn_wait_ms={round(wait_ms, 1)} sql={sql}\n")
            return 200, {"rows": rows, "duration_ms": dur_ms}
        finally:
            state.release()
            s.setm("conn_active", state.active)

    def _exec(s: MiniService, q: dict[str, str], b: bytes, h: dict[str, str]) -> tuple[int, Any]:
        """/exec：写入类 SQL，先做配额检查，超限返回 507。"""
        sql: str = b.decode("utf-8", "replace").strip()
        head: str = sql.split(" ", 1)[0].upper() if sql else ""
        if head not in ("INSERT", "UPDATE", "DELETE"):
            return 400, {"error": "only INSERT/UPDATE/DELETE allowed on /exec"}
        quota: int = int(load_world()["db"]["quota_bytes"])
        used: int = state.usage()
        if head == "INSERT" and used + _INSERT_BYTES > quota:
            s.incr("rejected_writes_total")
            s.log("ERROR", f"写入被拒绝: no space left on device (used={used}, quota={quota})")
            return 507, {"error": "no space left on device", "used_bytes": used, "quota_bytes": quota}
        with state.lock:
            cur = state.conn.execute(sql)
            state.conn.commit()
            rowcount: int = cur.rowcount
        delta: int = _INSERT_BYTES if head == "INSERT" else (_UPDATE_BYTES if head == "UPDATE" else -_INSERT_BYTES * max(rowcount, 0))
        new_used: int = state.add_usage(delta)
        s.incr("write_total")
        s.setm("used_bytes", new_used)
        return 200, {"rowcount": rowcount, "used_bytes": new_used, "quota_bytes": quota}

    def _db_metrics(s: MiniService, q: dict[str, str], b: bytes, h: dict[str, str]) -> tuple[int, Any]:
        """/metrics：通用指标叠加连接 / 用量 / 配额 / QPS。"""
        status, data = s._metrics_route(s, q, b, h)
        uptime: float = max(time.perf_counter() - s.started_at, 0.1)
        snap: dict[str, Any] = s.snapshot()
        data["used_bytes"] = state.usage()
        data["quota_bytes"] = int(load_world()["db"]["quota_bytes"])
        data["max_connections"] = state.max_connections
        data["conn_active"] = state.active
        data["qps"] = round(snap.get("query_total", 0) / uptime, 2)
        data["write_qps"] = round(snap.get("write_total", 0) / uptime, 2)
        return status, data

    svc.add_route("/query", _query)
    svc.add_route("/exec", _exec)
    svc.add_route("/metrics", _db_metrics)
    svc.serve()
