"""extensions.mcp_services.simple_rag — simple_rag 知识库 MCP 服务定义。

接入的服务端为开源项目 simple_rag（https://github.com/drinkwaterwater/simple_rag.git）。
知识库包含项目背景文档与历史故障排查报告两类集合，collection 名与连接地址按实际部署调整。
"""
from __future__ import annotations

import json
from typing import Any

from agent.harness.mcp_services import McpServiceMeta, McpToolConfig
from agent.state import Phase

_HISTORY_COLLECTION: str = "rcpilot_history_reports"
_BACKGROUND_COLLECTION: str = "rcpilot_project_background"


def _format_retrieve(value: Any) -> str:
    """把 RAG retrieve 的返回格式化为可读文本。

    Args:
        value: 归一化后的工具返回。

    Returns:
        格式化文本；错误返回 / 空命中时给出对应说明。
    """
    data: Any = value
    if isinstance(value, str):
        try:
            data = json.loads(value)
        except (TypeError, ValueError):
            return value
    if not isinstance(data, dict):
        return str(value)

    if data.get("status") == "error":
        return f"知识库检索失败: {data.get('err_msg', '未知错误')}"

    answer: str = str(data.get("answer", "") or "")
    if not answer:
        return "知识库未检索到答案。"
    return answer


SERVICE_META: McpServiceMeta = McpServiceMeta(
    mcp_name="simple_rag",
    url="http://127.0.0.1:9933/mcp",
    tools=(
        McpToolConfig(
            tool="retrieve",
            name="rag_search_history",
            description=(
                "检索历史故障排查报告知识库，获取相似故障的根因、排查路径与验证方法。"
                "query 用故障现象、关键报错词、涉及组件与环境特征构造（找相似故障）；"
                "或用机制断言 + 组件名构造（找同类机制的排查方法）。"
            ),
            fixed_args={"collection": _HISTORY_COLLECTION},
            drop_args=("top_k",),
            phases=(
                Phase.HYPOTHESIS_GENERATION.value,
                Phase.TASK_UPDATE.value,
            ),
            formatter=_format_retrieve,
        ),
        McpToolConfig(
            tool="retrieve",
            name="rag_search_background",
            description=(
                "检索项目背景知识库，了解系统架构、组件依赖、部署环境与已知薄弱点。"
                "query 用组件/服务名 + 架构/依赖/配置主题词构造。"
            ),
            fixed_args={"collection": _BACKGROUND_COLLECTION},
            drop_args=("top_k",),
            phases=(Phase.HYPOTHESIS_GENERATION.value,),
            formatter=_format_retrieve,
        ),
    ),
)
