"""testbed_probe 工具：查询故障演练环境各服务的内部监控指标。

模拟生产环境「查监控系统」的排查动作；只读 HTTP GET，无需审批。
"""
from __future__ import annotations

import json

from agent.harness.tools import ToolMeta
from testbed.core.service import http_call

_ENDPOINTS: dict[str, str] = {
    "gateway": "http://127.0.0.1:18080/metrics",
    "order": "http://127.0.0.1:18081/metrics",
    "user": "http://127.0.0.1:18082/metrics",
    "cache": "http://127.0.0.1:18086/info",
    "db": "http://127.0.0.1:18084/metrics",
    "worker": "http://127.0.0.1:18087/metrics",
}

TOOL_META: ToolMeta = ToolMeta(
    name="query_testbed_metrics",
    handler="query_testbed_metrics",
    description=(
        "查询故障演练环境中指定服务的内部监控指标（只读，模拟查监控系统）。"
        "service 取值：gateway / order / user / cache / db / worker。"
        "返回该服务的请求计数、错误计数、连接池 / 队列 / 缓存命中率等内部指标，"
        "用于验证当前假设；环境未启动时会返回连接失败说明。"
    ),
)


def query_testbed_metrics(service: str) -> str:
    """读取指定演练服务的观测端点并返回结果文本。

    Args:
        service: 服务名（gateway / order / user / cache / db / worker）。

    Returns:
        指标 JSON / INFO 文本或错误说明（ToolNode 自动包装为 ToolMessage）。
    """
    name: str = str(service or "").strip().lower()
    url: str | None = _ENDPOINTS.get(name)
    if url is None:
        content: str = f"[未查询] 未知服务: {service}。可选: {', '.join(_ENDPOINTS)}"
    else:
        status, text, ms = http_call("GET", url, timeout=3.0)
        if status == 200:
            try:
                content = f"[{name} 指标]\n{json.dumps(json.loads(text), ensure_ascii=False, indent=2)}"
            except ValueError:
                content = f"[{name} 指标]\n{text}"
        else:
            content = f"[查询失败] {name} ({url}) http={status}: {text[:200]}（演练环境可能未启动）"
    return content
