"""testbed.core.worker — 后台 worker 进程：消费任务队列并调用 user-service 同步。

凭据从 runtime/worker/credentials.yaml 每次现读（注入过期 token 即时生效）；
调用返回 401 时记录 ERROR 日志、写 retry_log 表并保留任务待下轮重试（无限重试），
形成日志风暴与 DB 配额消耗的次生现象。队列深度等指标经 HTTP /metrics 暴露。
"""
from __future__ import annotations

import base64
import json
import threading
import time
from pathlib import Path
from typing import Any
from urllib.parse import quote

import yaml

from .service import MiniService, http_call
from .world import RUNTIME_DIR

CREDENTIALS_PATH: Path = RUNTIME_DIR / "worker" / "credentials.yaml"


def make_token(*, exp_offset_s: float) -> str:
    """构造简化 JWT 风格的 base64 JSON token（sub=worker，iat=当前时间）。

    Args:
        exp_offset_s: 过期时间相对当前的偏移秒数（负值即已过期）。

    Returns:
        标准 base64 编码的 token 文本。
    """
    now: float = time.time()
    payload: dict[str, Any] = {"sub": "worker", "iat": int(now), "exp": int(now + exp_offset_s)}
    return base64.b64encode(json.dumps(payload).encode("utf-8")).decode("ascii")


def _read_token() -> tuple[str, int]:
    """现读凭据文件，返回 (token, exp)；缺失或非法返回 ("", 0)。"""
    try:
        with CREDENTIALS_PATH.open("r", encoding="utf-8") as f:
            token: str = str((yaml.safe_load(f) or {}).get("token", ""))
        payload: dict[str, Any] = json.loads(base64.b64decode(token).decode("utf-8"))
        return token, int(payload.get("exp", 0))
    except Exception:  # noqa: BLE001 - 凭据缺失按空 token 处理
        return "", 0


def main() -> None:
    """worker 角色进程入口：消费循环线程 + /metrics HTTP 观测面。"""
    svc: MiniService = MiniService("worker", 18087)
    svc.port = int(svc.config.get("metrics_port", 18087))

    def _loop() -> None:
        """消费循环：取 pending 任务 → 携 token 调 /sync → 成功销账 / 401 无限重试。"""
        last_depth_at: float = 0.0
        while True:
            cfg: dict[str, Any] = svc.config
            db: str = str(cfg.get("db_endpoint", "http://127.0.0.1:18084"))
            user: str = str(cfg.get("user_endpoint", "http://127.0.0.1:18082"))
            token, exp = _read_token()
            svc.setm("token_exp", exp)
            batch: int = int(cfg.get("batch_size", 3))
            list_sql: str = f"SELECT id FROM jobs WHERE status = 'pending' ORDER BY id LIMIT {batch}"
            st, txt, _ = http_call("GET", f"{db}/query?sql={quote(list_sql)}", timeout=3.0)
            if st == 200:
                for row in json.loads(txt).get("rows", []):
                    job_id: int = int(row["id"])
                    st2, txt2, _ = http_call(
                        "GET", f"{user}/sync?job_id={job_id}",
                        timeout=3.0, headers={"Authorization": f"Bearer {token}"},
                    )
                    if st2 == 200:
                        http_call("POST", f"{db}/exec",
                                  body=f"UPDATE jobs SET status='done' WHERE id={job_id}".encode("utf-8"), timeout=3.0)
                        svc.incr("processed_total")
                    elif st2 == 401:
                        svc.incr("retry_total")
                        svc.setm("last_error", "user-service 401 token expired")
                        svc.log("ERROR", f"user-service 返回 401 token expired (job={job_id})，保留任务待重试")
                        st3, txt3, _ = http_call(
                            "POST", f"{db}/exec",
                            body=f"INSERT INTO retry_log(detail, created) VALUES ('job {job_id} sync 401', '{time.strftime('%Y-%m-%d %H:%M:%S')}')".encode("utf-8"),
                            timeout=3.0,
                        )
                        if st3 == 507:
                            svc.log("ERROR", "retry_log 写入失败: no space left on device")
                    else:
                        svc.log("WARN", f"/sync 异常响应 job={job_id}: http {st2}")
                    time.sleep(0.2)
            if time.perf_counter() - last_depth_at >= 2:
                depth_sql: str = "SELECT COUNT(*) AS n FROM jobs WHERE status = 'pending'"
                st4, txt4, _ = http_call("GET", f"{db}/query?sql={quote(depth_sql)}", timeout=3.0)
                if st4 == 200:
                    rows: list[dict[str, Any]] = json.loads(txt4).get("rows", [])
                    svc.setm("queue_depth", int(rows[0]["n"]) if rows else 0)
                last_depth_at = time.perf_counter()
            time.sleep(float(cfg.get("poll_interval_s", 0.3)))

    threading.Thread(target=_loop, daemon=True).start()
    svc.serve()
