"""RCPilot 入口文件 — python -m rcpilot 启动。"""
from __future__ import annotations

import uuid
from typing import Any

from langchain_core.messages import AIMessage

import extensions.tools  # noqa: F401  导入即触发全部工具自注册
from base.config import get_section, resolve_path
from base.log import get_logger
from agent.local_model import LocalModel, set_local_model
from agent.llm.llm import AgentLLM, set_llm
from agent.harness.context import ContextAssembler
from agent.harness.memory import MemoryManager, set_memory_manager
from agent.harness.skills import SkillManager, set_skill_manager
from agent.graph.graph import DiagnosisGraph, build_graph
from agent.state import AgentState

logger = get_logger(__name__)


def _build_diagnosis_graph() -> DiagnosisGraph:
    """按依赖顺序初始化运行时单例并构建诊断主图。

    Returns:
        可续跑的诊断主图对象。
    """
    agent_cfg: dict[str, Any] = get_section("agent")

    set_local_model(LocalModel(agent_cfg["local_model"]))
    llm: AgentLLM = AgentLLM(agent_cfg["llm"])
    set_llm(llm)

    skills: SkillManager = SkillManager(resolve_path("extensions/skills"))
    skills.discover()
    set_skill_manager(skills)

    memory_cfg: dict[str, Any] = agent_cfg.get("context", {}).get("memory", {})
    set_memory_manager(MemoryManager(memory_cfg))

    return build_graph(assembler=ContextAssembler(), llm=llm)


def _final_reply(state: AgentState) -> str:
    """提取本轮最终回复：从消息尾部向前找最近一条有正文的 AIMessage。

    Args:
        state: 图执行结束时的完整状态。

    Returns:
        回复文本；无可用正文时返回空字符串。
    """
    for msg in reversed(state.get("messages") or []):
        if isinstance(msg, AIMessage):
            content: str = str(msg.content or "").strip()
            if content:
                return content
    return ""


def _run_round(graph: DiagnosisGraph, text: str, thread_id: str) -> AgentState:
    """执行一轮诊断：若模型通过人工介入工具追问，展示问题并等待用户输入后续跑。

    Args:
        graph: 诊断主图对象。
        text: 本轮用户输入文本。
        thread_id: 会话线程 id。

    Returns:
        本轮结束时的完整状态。
    """
    state: AgentState = graph.run(text, thread_id)
    while state.get("pending_question"):
        print(f"\n[追问] {state['pending_question']}")
        answer: str = input("你的回复> ").strip()
        state = graph.run(answer, thread_id)
    return state


def main() -> None:
    """CLI 入口：输入故障描述 → 运行诊断图 → 展示追问 / 最终回复，循环直至退出。"""
    print("RCPilot 故障根因排查（输入 exit 退出）")
    graph: DiagnosisGraph = _build_diagnosis_graph()
    thread_id: str = uuid.uuid4().hex

    while True:
        try:
            description: str = input("\n故障描述> ").strip()
        except (EOFError, KeyboardInterrupt):
            break
        if not description:
            continue
        if description.lower() in {"exit", "quit"}:
            break

        try:
            state: AgentState = _run_round(graph, description, thread_id)
        except (EOFError, KeyboardInterrupt):
            break
        except Exception as e:  # noqa: BLE001
            logger.exception("本轮执行异常")
            print(f"[异常] {type(e).__name__}: {e}")
            continue

        if state.get("err_msg"):
            print(f"[错误] {state['err_msg']}")
        else:
            print(f"\n{_final_reply(state) or '（本轮无回复）'}")

    print("\n再见。")


if __name__ == "__main__":
    main()
