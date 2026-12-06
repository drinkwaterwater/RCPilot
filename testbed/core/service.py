"""testbed.core.service — 通用迷你 HTTP 服务框架（纯标准库）。

每个服务实例具备：配置文件热加载（mtime 监视）、结构化日志、/health 与 /metrics
公共端点、指标计数器，以及按 world.json 热状态施加的延迟 / 错误率 / 挂起 / CPU 空转。
"""
from __future__ import annotations

import json
import os
import random
import socket
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any, Callable
from urllib.error import HTTPError, URLError
from urllib.parse import parse_qs, urlparse
from urllib.request import Request, urlopen

import yaml

from .world import LOGS_DIR, RUNTIME_DIR, load_world

RouteFn = Callable[["MiniService", dict[str, str], bytes, dict[str, str]], tuple[int, Any]]


def http_call(
    method: str,
    url: str,
    *,
    timeout: float = 3.0,
    headers: dict[str, str] | None = None,
    body: bytes | None = None,
) -> tuple[int, str, float]:
    """发起一次 HTTP 调用，异常统一转为状态码而非抛出。

    Args:
        method: HTTP 方法（GET / POST）。
        url: 完整目标 URL。
        timeout: 客户端超时秒数。
        headers: 附加请求头。
        body: 请求体字节。

    Returns:
        (状态码, 响应文本, 耗时毫秒)；超时状态码为 0，连接失败为 -1。
    """
    t0: float = time.perf_counter()
    req: Request = Request(url, method=method, headers=headers or {}, data=body)
    try:
        with urlopen(req, timeout=timeout) as resp:
            text: str = resp.read().decode("utf-8", "replace")
            return resp.status, text, (time.perf_counter() - t0) * 1000
    except HTTPError as e:
        return e.code, e.read().decode("utf-8", "replace"), (time.perf_counter() - t0) * 1000
    except (URLError, OSError) as e:
        reason: Any = getattr(e, "reason", e)
        timed_out: bool = isinstance(reason, (TimeoutError, socket.timeout)) or "timed out" in str(e).lower()
        code: int = 0 if timed_out else -1
        return code, f"{type(e).__name__}: {e}", (time.perf_counter() - t0) * 1000


def now_line() -> str:
    """返回日志用毫秒级时间戳字符串。"""
    return datetime.now().strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]


class MiniService:
    """迷你服务实例：路由表 + 配置热加载 + 日志 + 指标 + 热状态故障效果。"""

    def __init__(self, name: str, port: int) -> None:
        self.name: str = name
        self.port: int = port
        self.started_at: float = time.perf_counter()
        self._routes: dict[str, RouteFn] = {}
        self._metrics: dict[str, Any] = {}
        self._mlock: threading.Lock = threading.Lock()
        self._log_lock: threading.Lock = threading.Lock()
        self._cfg_cache: dict[str, Any] = {}
        self._cfg_mtime: float = -1.0
        self._spin_stop: threading.Event | None = None
        self._cpu_sample: tuple[float, float] = (time.process_time(), time.perf_counter())
        self.add_route("/health", lambda svc, q, b, h: (200, {"status": "ok", "service": svc.name}))
        self.add_route("/metrics", self._metrics_route)

    @property
    def config_path(self) -> Path:
        """本服务配置文件路径（runtime/<name>/config.yaml）。"""
        return RUNTIME_DIR / self.name / "config.yaml"

    @property
    def config(self) -> dict[str, Any]:
        """服务配置：按文件 mtime 热加载，修改配置即时生效。"""
        try:
            mtime: float = self.config_path.stat().st_mtime
        except OSError:
            return self._cfg_cache
        if mtime != self._cfg_mtime:
            with self.config_path.open("r", encoding="utf-8") as f:
                self._cfg_cache = yaml.safe_load(f) or {}
            self._cfg_mtime = mtime
        return self._cfg_cache

    def world(self) -> dict[str, Any]:
        """读取当前环境热状态（每请求现场读取，注入即时生效）。"""
        return load_world()

    def log(self, level: str, msg: str) -> None:
        """向 runtime/logs/<name>.log 追加一行结构化日志。

        Args:
            level: 日志级别（INFO / WARN / ERROR）。
            msg: 日志正文。
        """
        line: str = f"{now_line()} [{level}] [{self.name}] {msg}\n"
        LOGS_DIR.mkdir(parents=True, exist_ok=True)
        with self._log_lock:
            with (LOGS_DIR / f"{self.name}.log").open("a", encoding="utf-8") as f:
                f.write(line)

    def incr(self, key: str, n: float = 1) -> None:
        """累加一个数值指标（线程安全）。"""
        with self._mlock:
            self._metrics[key] = self._metrics.get(key, 0) + n

    def setm(self, key: str, value: Any) -> None:
        """设置一个指标当前值（线程安全）。"""
        with self._mlock:
            self._metrics[key] = value

    def snapshot(self) -> dict[str, Any]:
        """返回全部指标的浅拷贝。"""
        with self._mlock:
            return dict(self._metrics)

    def _metrics_route(self, svc: MiniService, q: dict[str, str], b: bytes, h: dict[str, str]) -> tuple[int, Any]:
        """/metrics 端点：指标快照 + 进程 CPU 占用 + 运行时长。"""
        data: dict[str, Any] = self.snapshot()
        data["service"] = self.name
        data["pid"] = os.getpid()
        data["uptime_s"] = round(time.perf_counter() - self.started_at, 1)
        data["config_file"] = str(self.config_path)
        return 200, data

    def add_route(self, path: str, fn: RouteFn) -> None:
        """注册一个业务路由处理函数。

        Args:
            path: URL 路径（不含 query）。
            fn: 处理函数 (svc, query, body, headers) → (状态码, 响应对象)。
        """
        self._routes[path] = fn

    def handle(
        self, method: str, path: str, query: dict[str, str], body: bytes, headers: dict[str, str]
    ) -> tuple[int, Any]:
        """请求入口：先施加热状态故障效果，再分发路由；异常转 500。"""
        if path != "/metrics":
            w: dict[str, Any] = self.world()
            if w.get("hang", {}).get(self.name):
                time.sleep(65.0)
            latency: float = float(w.get("latency_ms", {}).get(self.name, 0)) / 1000
            if latency > 0:
                time.sleep(latency)
            rate: float = float(w.get("error_rate", {}).get(self.name, 0))
            if rate > 0 and random.random() < rate:
                self.incr("injected_error_total")
                return 500, {"error": "internal error (injected)"}
        fn: RouteFn | None = self._routes.get(path)
        if fn is None:
            return 404, {"error": f"no route: {path}"}
        try:
            return fn(self, query, body, headers)
        except Exception as e:  # noqa: BLE001 - 业务异常统一转 500，保持服务存活
            self.log("ERROR", f"{path} 处理异常: {type(e).__name__}: {e}")
            self.incr("handler_error_total")
            return 500, {"error": f"{type(e).__name__}: {e}"}

    def _spin_loop(self, stop: threading.Event) -> None:
        """以约 35% 占空比空转制造 CPU 偏高假象，但不阻塞请求处理。"""
        while not stop.is_set():
            busy_end: float = time.perf_counter() + 0.35
            while time.perf_counter() < busy_end and not stop.is_set():
                pass
            stop.wait(0.65)

    def _watch_loop(self) -> None:
        """后台监视：按热状态启停 CPU 空转线程；周期采样本进程 CPU 占用。"""
        while True:
            time.sleep(1.0)
            want_spin: bool = bool(self.world().get("cpu_spin", {}).get(self.name))
            if want_spin and self._spin_stop is None:
                self._spin_stop = threading.Event()
                threading.Thread(target=self._spin_loop, args=(self._spin_stop,), daemon=True).start()
                self.log("INFO", "后台任务线程启动（compaction）")
            elif not want_spin and self._spin_stop is not None:
                self._spin_stop.set()
                self._spin_stop = None
            cpu_now: float = time.process_time()
            wall_now: float = time.perf_counter()
            d_cpu: float = cpu_now - self._cpu_sample[0]
            d_wall: float = wall_now - self._cpu_sample[1]
            if d_wall > 0:
                self.setm("cpu_percent", round(d_cpu / d_wall * 100, 1))
            self._cpu_sample = (cpu_now, wall_now)

    def serve(self) -> None:
        """启动 HTTP 服务与后台监视线程，阻塞运行至进程被终止。"""
        svc: MiniService = self

        class _Handler(BaseHTTPRequestHandler):
            """把 GET / POST 请求转发给 MiniService.handle 的薄适配层。"""

            def _dispatch(self, method: str) -> None:
                """解析请求并写回 JSON / 文本响应。"""
                parsed = urlparse(self.path)
                query: dict[str, str] = {k: v[0] for k, v in parse_qs(parsed.query).items()}
                length: int = int(self.headers.get("Content-Length") or 0)
                body: bytes = self.rfile.read(length) if length else b""
                headers: dict[str, str] = {k: v for k, v in self.headers.items()}
                status, payload = svc.handle(method, parsed.path, query, body, headers)
                if isinstance(payload, (dict, list)):
                    data: bytes = json.dumps(payload, ensure_ascii=False).encode("utf-8")
                    ctype: str = "application/json; charset=utf-8"
                else:
                    data = str(payload).encode("utf-8")
                    ctype = "text/plain; charset=utf-8"
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Content-Length", str(len(data)))
                self.end_headers()
                self.wfile.write(data)

            def do_GET(self) -> None:
                """处理 GET 请求。"""
                self._dispatch("GET")

            def do_POST(self) -> None:
                """处理 POST 请求。"""
                self._dispatch("POST")

            def log_message(self, format: str, *args: Any) -> None:
                """屏蔽默认 stderr 访问日志（业务日志走 svc.log）。"""

        threading.Thread(target=self._watch_loop, daemon=True).start()
        server: ThreadingHTTPServer = ThreadingHTTPServer(("127.0.0.1", self.port), _Handler)
        self.log("INFO", f"服务启动，监听 127.0.0.1:{self.port}")
        server.serve_forever()
