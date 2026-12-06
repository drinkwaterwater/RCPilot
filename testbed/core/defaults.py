"""testbed.core.defaults — 各角色服务的默认配置（scenario.yaml 可按角色覆盖）。"""
from __future__ import annotations

from typing import Any

DEFAULT_CONFIGS: dict[str, dict[str, Any]] = {
    "gateway": {
        "listen_port": 18080,
        "timeout_ms": 3000,                            # 网关上游超时
        "order_endpoint": "http://127.0.0.1:18081",
        "user_endpoint": "http://127.0.0.1:18082",
    },
    "order": {
        "listen_port": 18081,
        "user_endpoint": "http://127.0.0.1:18082",
        "cache_host": "127.0.0.1",
        "cache_port": 18083,
        "db_endpoint": "http://127.0.0.1:18084",
        "db_pool_size": 20,                            # DB 连接池容量
        "db_hold_ms": 600,                             # 查询后模拟事务持有连接的时长
        "request_budget_ms": 4000,                     # 单请求总预算（含排队/等连接）
        "user_timeout_ms": 1500,                       # 调用 user-service 客户端超时
        "db_timeout_ms": 2000,                         # DB 查询客户端超时
        "retry": 0,                                    # 失败重试次数
        "worker_threads": 8,                           # 请求处理槽位数
        "release": "v2.3.0",
    },
    "user": {
        "listen_port": 18082,
        "profile_delay_ms": 10,
    },
    "cache": {
        "tcp_port": 18083,
        "info_port": 18086,
    },
    "db": {
        "listen_port": 18084,
        "max_connections": 8,
        "query_delay_ms": 20,                          # 单次查询模拟执行耗时
    },
    "worker": {
        "metrics_port": 18087,
        "db_endpoint": "http://127.0.0.1:18084",
        "user_endpoint": "http://127.0.0.1:18082",
        "poll_interval_s": 0.3,
        "batch_size": 3,
    },
    "loadgen": {
        "target": "http://127.0.0.1:18080",
        "rate_per_sec": 5,
        "id_range": 5000,
    },
}

PORT_KEYS: dict[str, str] = {
    "gateway": "listen_port",
    "order": "listen_port",
    "user": "listen_port",
    "cache": "tcp_port",
    "db": "listen_port",
    "worker": "metrics_port",
}

DEFAULT_SERVICES: list[str] = ["db", "cache", "user", "order", "gateway", "worker", "loadgen"]
