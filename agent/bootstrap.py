"""agent.bootstrap — Agent 运行时初始化：按依赖顺序注册单例并构建诊断主图。"""
from __future__ import annotations

import time
from contextlib import contextmanager
from typing import Any, Callable, Iterator

import extensions.tools  # noqa: F401  导入即触发全部工具自注册
import extensions.mcp_services  # noqa: F401  导入即触发全部 MCP 服务自注册
import extensions.skills  # noqa: F401  导入即触发全部 Skill 自注册
from base.config import get_section
from base.log import get_logger
from agent.local_model import LocalModel, set_local_model
from agent.llm.llm import AgentLLM, set_llm
from agent.harness.context import ContextAssembler
from agent.harness.memory import MemoryManager, set_memory_manager
from agent.harness.mcp_services import (
    McpManager,
    get_mcp_services,
    set_mcp_manager,
)
from agent.harness.skills import SkillManager, get_skills, set_skill_manager
from agent.graph.graph import (
    DiagnosisGraph,
    build_graph,
    _DEFAULT_RECURSION_LIMIT,
)

logger = get_logger(__name__)

ProgressCallback = Callable[[str], None]


@contextmanager
def _stage(label: str, report: ProgressCallback) -> Iterator[None]:
    """在初始化阶段前后上报「加载中 / 就绪」进度并计时。

    Args:
        label: 阶段（模块）名称。
        report: 进度上报函数。
    """
    report(f"{label}加载中…")
    t0: float = time.perf_counter()
    yield
    report(f"{label}就绪（{time.perf_counter() - t0:.1f}s）")


async def build_diagnosis_graph(
    checkpointer: Any,
    *,
    on_progress: ProgressCallback | None = None,
) -> DiagnosisGraph:
    """按依赖顺序初始化运行时单例并构建诊断主图。

    Args:
        checkpointer: 状态持久化 checkpointer（AsyncSqliteSaver）。
        on_progress: 可选进度回调，逐阶段收到「xxx加载中… / xxx就绪（耗时）」文本。

    Returns:
        可续跑的诊断主图对象。
    """
    def report(text: str) -> None:
        """向回调转发一条进度文本（未提供回调时静默跳过）。"""
        if on_progress is not None:
            on_progress(text)

    agent_cfg: dict[str, Any] = get_section("agent")
    recursion_limit: int = int(
        agent_cfg.get("graph", {}).get("recursion_limit", _DEFAULT_RECURSION_LIMIT)
    )

    with _stage("本地嵌入模型", report):
        set_local_model(LocalModel(agent_cfg["local_model"]))

    with _stage("LLM 客户端", report):
        llm: AgentLLM = AgentLLM(agent_cfg["llm"])
        set_llm(llm)

    with _stage("技能目录", report):
        set_skill_manager(SkillManager(get_skills()))

    with _stage("记忆管理器", report):
        memory_cfg: dict[str, Any] = agent_cfg.get("context", {}).get("memory", {})
        set_memory_manager(MemoryManager(memory_cfg))

    with _stage("MCP 服务发现", report):
        mcp: McpManager = McpManager(get_mcp_services())
        await mcp.discover()
        set_mcp_manager(mcp)

    with _stage("诊断主图", report):
        graph: DiagnosisGraph = build_graph(
            assembler=ContextAssembler(), llm=llm, checkpointer=checkpointer,
            recursion_limit=recursion_limit,
        )
    return graph
