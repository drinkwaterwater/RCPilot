"""testbed.core.roles — HTTP 业务角色：gateway / order / user 与背景流量 loadgen。

order 内置请求槽位（worker_threads）与 DB 连接池（db_pool_size）两级并发限制，
每个请求有总预算（request_budget_ms）：排队 / 等连接耗尽预算后，调用下游只剩
极小剩余预算，会产生「调用 user-service 超时」的误导性日志（级联假象）。
"""
from __future__ import annotations

import base64
import json
import random
import threading
import time
from typing import Any
from urllib.parse import quote

import yaml

from .cache import cache_get, cache_set
from .service import MiniService, http_call, now_line
from .world import LOGS_DIR, RUNTIME_DIR


class _Gate:
    """Condition 实现的并发闸门：支持热调容量（配置热加载时同步）。"""

    def __init__(self, size: int) -> None:
        self.size: int = size
        self.in_use: int = 0
        self._cond: threading.Condition = threading.Condition()

    def resize(self, size: int) -> None:
        """热调容量并唤醒等待者。"""
        with self._cond:
            self.size = size
            self._cond.notify_all()

    def acquire(self, *, timeout: float) -> tuple[bool, float]:
        """获取一个槽位，返回 (是否成功, 等待毫秒)。"""
        t0: float = time.perf_counter()
        end: float = t0 + timeout
        with self._cond:
            while self.in_use >= self.size:
                remain: float = end - time.perf_counter()
                if remain <= 0:
                    return False, (time.perf_counter() - t0) * 1000
                self._cond.wait(remain)
            self.in_use += 1
        return True, (time.perf_counter() - t0) * 1000

    def release(self) -> None:
        """归还槽位并唤醒等待者。"""
        with self._cond:
            self.in_use = max(0, self.in_use - 1)
            self._cond.notify()

def serve_user() -> None:
    """user 角色进程入口：/profile 快速查询 + /sync 凭据鉴权接口。"""
    svc: MiniService = MiniService("user", 18082)
    svc.port = int(svc.config.get("listen_port", 18082))

    def _profile(s: MiniService, q: dict[str, str], b: bytes, h: dict[str, str]) -> tuple[int, Any]:
        """/profile：返回用户档案，正常耗时极短。"""
        time.sleep(float(s.config.get("profile_delay_ms", 10)) / 1000)
        uid: str = q.get("id", "1")
        s.incr("profile_total")
        return 200, {"id": uid, "name": f"user_{uid}", "level": "vip"}

    def _sync(s: MiniService, q: dict[str, str], b: bytes, h: dict[str, str]) -> tuple[int, Any]:
        """/sync：校验 Bearer token（base64 JSON 载荷）的 exp，过期返回 401。"""
        auth: str = h.get("Authorization", "")
        if not auth.startswith("Bearer "):
            return 401, {"error": "missing bearer token"}
        try:
            payload: dict[str, Any] = json.loads(base64.b64decode(auth[7:]).decode("utf-8"))
        except Exception:  # noqa: BLE001 - 非法 token 统一 401
            return 401, {"error": "invalid token"}
        exp: float = float(payload.get("exp", 0))
        now: float = time.time()
        if exp < now:
            s.incr("auth_expired_total")
            s.log("WARN", f"拒绝过期凭据: sub={payload.get('sub')} exp={int(exp)}")
            return 401, {"error": "token expired", "exp": int(exp), "now": int(now)}
        s.incr("sync_total")
        return 200, {"synced": True, "job_id": q.get("job_id", "")}

    svc.add_route("/profile", _profile)
    svc.add_route("/sync", _sync)
    svc.serve()

def serve_order() -> None:
    """order 角色进程入口：/order 下单链路（user → cache → DB 池 → 落库 → 入队）。"""
    svc: MiniService = MiniService("order", 18081)
    cfg0: dict[str, Any] = svc.config
    svc.port = int(cfg0.get("listen_port", 18081))
    slots: _Gate = _Gate(int(cfg0.get("worker_threads", 8)))
    pool: _Gate = _Gate(int(cfg0.get("db_pool_size", 20)))
    svc.log("INFO", f"RELEASE {cfg0.get('release', 'v0')} 启动完成")

    def _order(s: MiniService, q: dict[str, str], b: bytes, h: dict[str, str]) -> tuple[int, Any]:
        """/order：完整下单链路，含预算控制 / 重试 / 两级并发闸门。"""
        cfg: dict[str, Any] = s.config
        try:
            oid: int = int(q.get("id", "1"))
        except ValueError:
            oid = 1
        if pool.size != int(cfg.get("db_pool_size", 20)):
            pool.resize(int(cfg["db_pool_size"]))
            s.log("INFO", f"配置热加载: db_pool_size={pool.size}")
        if slots.size != int(cfg.get("worker_threads", 8)):
            slots.resize(int(cfg["worker_threads"]))
        s.incr("request_total")
        t0: float = time.perf_counter()
        deadline: float = t0 + float(cfg.get("request_budget_ms", 4000)) / 1000
        ok, slot_wait = slots.acquire(timeout=max(deadline - time.perf_counter(), 0.001))
        s.incr("slot_wait_ms_total", round(slot_wait, 1))
        s.setm("slots_in_use", slots.in_use)
        if not ok:
            s.incr("queue_reject_total")
            s.log("ERROR", f"请求排队超出预算 id={oid} (等待 {slot_wait:.0f}ms)")
            return 504, {"error": "request budget exhausted (queue wait)"}
        try:
            attempts: int = int(cfg.get("retry", 0)) + 1
            last_err: str = "unknown"
            for attempt in range(1, attempts + 1):
                remaining: float = deadline - time.perf_counter()
                if remaining <= 0.02:
                    last_err = "request budget exhausted (queue/pool wait)"
                    s.log("ERROR", f"请求预算耗尽 id={oid}（排队/等连接过久）")
                    break
                # 1) 查缓存（命中直接返回，不走 DB 链路）
                key: str = f"order:{oid}"
                cached: str | None = cache_get(cfg["cache_host"], int(cfg["cache_port"]), key)
                if cached is not None:
                    s.incr("cache_hit_total")
                    return 200, {"order_id": oid, "source": "cache",
                                 "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1)}
                s.incr("cache_miss_total")
                # 2) 获取 DB 连接（池耗尽时在此长时间等待，后续调用只剩极小剩余预算）
                remaining = deadline - time.perf_counter()
                got, wait_ms = pool.acquire(timeout=max(remaining, 0.001))
                if wait_ms > 5:
                    s.incr("pool_wait_total")
                    s.incr("pool_wait_ms_total", round(wait_ms, 1))
                s.setm("pool_in_use", pool.in_use)
                s.setm("pool_size", pool.size)
                if not got:
                    s.log("ERROR", f"获取 DB 连接失败 id={oid} (池耗尽, 等待 {wait_ms:.0f}ms)")
                    last_err = "db pool exhausted"
                    break
                try:
                    # 3) 持有连接期间调用 user-service（反模式）：剩余预算被连接等待
                    #    挤压后，客户端超时预算不足，产生「调用 user-service 超时」误导日志
                    remaining = max(deadline - time.perf_counter(), 0.001)
                    st, txt, _ = http_call(
                        "GET", f"{cfg['user_endpoint']}/profile?id={oid}",
                        timeout=min(float(cfg.get("user_timeout_ms", 1500)) / 1000, remaining),
                    )
                    if st == 0:
                        s.log("ERROR", f"调用 user-service 超时 id={oid} (剩余预算 {remaining * 1000:.0f}ms, 尝试 {attempt}/{attempts})")
                        s.incr("timeout_user_total")
                        last_err = "user-service timeout"
                        continue
                    if st != 200:
                        s.incr("upstream_error_total")
                        last_err = f"user-service http {st}"
                        continue
                    # 4) DB 查询 + 模拟事务持有连接
                    sql: str = f"SELECT id, payload FROM orders WHERE id = {oid}"
                    st2, txt2, _ = http_call(
                        "GET", f"{cfg['db_endpoint']}/query?sql={quote(sql)}",
                        timeout=min(float(cfg.get("db_timeout_ms", 2000)) / 1000,
                                    max(deadline - time.perf_counter(), 0.001)),
                    )
                    if st2 == 0:
                        s.log("WARN", f"DB 查询超时 id={oid} (尝试 {attempt}/{attempts})")
                        s.incr("timeout_db_total")
                        last_err = "db query timeout"
                        continue
                    time.sleep(float(cfg.get("db_hold_ms", 600)) / 1000)  # 模拟事务持有连接
                finally:
                    pool.release()
                    s.setm("pool_in_use", pool.in_use)
                if st2 != 200:
                    last_err = f"db http {st2}"
                    continue
                # 5) 回填缓存 + 落库 + 异步任务入队
                cache_set(cfg["cache_host"], int(cfg["cache_port"]), key,
                          json.dumps({"order_id": oid, "user": txt}, ensure_ascii=False, separators=(",", ":")))
                st3, txt3, _ = http_call(
                    "POST", f"{cfg['db_endpoint']}/exec",
                    body=f"INSERT INTO orders(payload, created) VALUES ('order-{oid}', '{now_line()}')".encode("utf-8"),
                    timeout=3.0,
                )
                if st3 == 507:
                    s.log("ERROR", f"订单落库失败 id={oid}: no space left on device")
                    s.incr("write_reject_total")
                    return 500, {"error": "order write failed: no space left on device"}
                http_call(
                    "POST", f"{cfg['db_endpoint']}/exec",
                    body=f"INSERT INTO jobs(payload, status, created) VALUES ('order-{oid}', 'pending', '{now_line()}')".encode("utf-8"),
                    timeout=3.0,
                )
                s.incr("success_total")
                return 200, {"order_id": oid, "source": "db",
                             "elapsed_ms": round((time.perf_counter() - t0) * 1000, 1)}
            s.incr("error_total")
            s.setm("last_error", last_err)
            return 504, {"error": last_err}
        finally:
            slots.release()
            s.setm("slots_in_use", slots.in_use)

    svc.add_route("/order", _order)
    svc.serve()

def serve_gateway() -> None:
    """gateway 角色进程入口：反向代理 /api/order /api/user，超时 504 / 连接失败 502。"""
    svc: MiniService = MiniService("gateway", 18080)
    svc.port = int(svc.config.get("listen_port", 18080))

    def _proxy(s: MiniService, target: str) -> tuple[int, Any]:
        """转发一次请求并按超时 / 连接失败归类网关错误。"""
        cfg: dict[str, Any] = s.config
        st, txt, ms = http_call("GET", target, timeout=float(cfg.get("timeout_ms", 3000)) / 1000)
        s.incr("request_total")
        s.setm("last_upstream_ms", round(ms, 1))
        if st == 0:
            s.incr("gw_504_total")
            s.log("WARN", f"上游超时 {target} ({ms:.0f}ms)")
            return 504, {"error": "upstream timeout", "upstream": target}
        if st == -1:
            s.incr("gw_502_total")
            s.log("ERROR", f"上游连接失败 {target}: {txt[:120]}")
            return 502, {"error": "upstream connection failed", "upstream": target}
        s.incr(f"upstream_{st}_total")
        try:
            return st, json.loads(txt)
        except ValueError:
            return st, txt

    def _api_order(s: MiniService, q: dict[str, str], b: bytes, h: dict[str, str]) -> tuple[int, Any]:
        """/api/order → order-service /order。"""
        return _proxy(s, f"{s.config['order_endpoint']}/order?id={q.get('id', '1')}")

    def _api_user(s: MiniService, q: dict[str, str], b: bytes, h: dict[str, str]) -> tuple[int, Any]:
        """/api/user → user-service /profile。"""
        return _proxy(s, f"{s.config['user_endpoint']}/profile?id={q.get('id', '1')}")

    def _health(s: MiniService, q: dict[str, str], b: bytes, h: dict[str, str]) -> tuple[int, Any]:
        """/health：探测两个直接下游的健康状态。"""
        deps: dict[str, Any] = {}
        for name in ("order_endpoint", "user_endpoint"):
            st, _, ms = http_call("GET", f"{s.config[name]}/health", timeout=1.0)
            deps[name] = {"status": st, "rtt_ms": round(ms, 1)}
        return 200, {"status": "ok", "service": "gateway", "deps": deps}

    svc.add_route("/api/order", _api_order)
    svc.add_route("/api/user", _api_user)
    svc.add_route("/health", _health)
    svc.serve()

def run_loadgen() -> None:
    """背景流量进程：按固定到达率并发请求网关（不受单请求耗时影响），使故障症状可观测。"""
    with (RUNTIME_DIR / "loadgen" / "config.yaml").open("r", encoding="utf-8") as f:
        cfg: dict[str, Any] = yaml.safe_load(f) or {}
    target: str = str(cfg.get("target", "http://127.0.0.1:18080"))
    interval: float = 1.0 / float(cfg.get("rate_per_sec", 5))
    id_range: int = int(cfg.get("id_range", 5000))
    counts: dict[int, int] = {}
    counts_lock: threading.Lock = threading.Lock()
    window_start: float = time.perf_counter()
    LOGS_DIR.mkdir(parents=True, exist_ok=True)
    log_path = LOGS_DIR / "loadgen.log"

    def _one(oid: int) -> None:
        """发一次请求并记录状态码（独立线程，不阻塞到达节奏）。"""
        st, _, _ = http_call("GET", f"{target}/api/order?id={oid}", timeout=8.0)
        with counts_lock:
            counts[st] = counts.get(st, 0) + 1

    while True:
        threading.Thread(target=_one, args=(random.randint(1, id_range),), daemon=True).start()
        if time.perf_counter() - window_start >= 10:
            with counts_lock:
                summary: str = " ".join(f"{k}x{v}" for k, v in sorted(counts.items()))
                counts.clear()
            with log_path.open("a", encoding="utf-8") as f:
                f.write(f"{now_line()} [INFO] [loadgen] 最近10s 状态分布: {summary}\n")
            window_start = time.perf_counter()
        time.sleep(interval)
