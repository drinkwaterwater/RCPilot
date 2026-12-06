"""agent.harness.memory — 记忆管理：非结构化记忆向量库读写 + 记忆上下文块渲染。

结构化记忆由工具直接通过 Command 写入 state.memory.structured；
本模块的 MemoryManager 负责非结构化记忆的向量化存储、语义检索，
以及将记忆分组字段（结构化全量 + 非结构化命中）渲染为上下文文本块。
"""
from __future__ import annotations

import uuid
from typing import Any

from langchain_core.messages import HumanMessage

from base import database
from base.log import get_logger
from agent.local_model import EmbeddingModel, LocalModel, get_local_model
from agent.state import (
    AgentState,
    MemoryState,
    Step,
    StructuredMemoryEntry,
    Task,
    UnstructuredMemoryEntry,
)
from agent.harness.task_state import TaskStateBlock

logger = get_logger(__name__)

_MEMORY_TYPE_LABELS: dict[str, str] = {
    "experience": "经验",
    "pattern": "模式",
    "lesson": "教训",
}

_CATEGORY_LABELS: dict[str, str] = {
    "symptom": "症状",
    "metric": "指标",
    "rejected": "排除",
    "constraint": "约束",
    "environment": "环境",
}


class MemoryManager:
    """非结构化记忆管理器：向量化存储与语义检索。"""

    def __init__(self, config: dict[str, Any]) -> None:
        """初始化管理器。

        Args:
            config: memory 相关配置字典，含 experience_collection /
                similarity_merge_threshold / unstructured_search_top_k /
                unstructured_search_min_score。

        Raises:
            KeyError: 配置缺少 experience_collection 时抛出。
            RuntimeError: 本地嵌入模型未注册或未加载时抛出。
        """
        self._config: dict[str, Any] = config
        self._collection: str = str(config["experience_collection"])
        self._merge_threshold: float = float(config.get("similarity_merge_threshold", 0.9))
        self._search_top_k: int = int(config.get("unstructured_search_top_k", 3))
        self._search_min_score: float = float(
            config.get("unstructured_search_min_score", 0.5)
        )

        local_model: LocalModel = get_local_model()
        if not local_model.is_embedding_ready():
            raise RuntimeError("本地嵌入模型未加载，MemoryManager 无法初始化")
        self._embedding: EmbeddingModel = local_model.embedding

    def save_unstructured(
        self,
        type: str,
        summary: str,
        scenarios: list[str],
        content: str,
    ) -> str:
        """保存非结构化经验记忆到向量库。

        Args:
            type: 记忆类型（experience/pattern/lesson）。
            summary: 概括文本（仅用于语义检索的 embedding 输入）。
            scenarios: 适用场景标签列表。
            content: 完整内容。

        Returns:
            结果说明文本（保存成功 / 合并更新 / 失败原因）。
        """
        if not summary and not content:
            return "save_unstructured_memory 失败: summary 与 content 均为空。"
        embed_text: str = summary or content

        try:
            vector: list[float] = self._embedding.embed(embed_text)
            dim: int = self._embedding.dim()
        except Exception as e:  # noqa: BLE001
            logger.warning("非结构化记忆向量化失败: %s", e)
            return f"非结构化记忆写入失败（向量化错误）: {e}"

        try:
            database.ensure_collection(self._collection, dim)
            similar: list[dict[str, Any]] = database.search_dense(
                self._collection, vector, limit=1
            )
            merged: bool = False
            point_id: str
            if similar and float(similar[0].get("score", 0.0)) >= self._merge_threshold:
                point_id = str(similar[0].get("id", ""))
                merged = True
                logger.info(
                    "非结构化记忆命中去重（相似度 %.3f），合并更新 id=%s",
                    float(similar[0].get("score", 0.0)), point_id,
                )
            else:
                point_id = str(uuid.uuid4())

            payload: dict[str, Any] = dict(UnstructuredMemoryEntry(
                type=type,
                summary=summary,
                scenarios=scenarios or [],
                content=content,
            ))

            database.upsert_points(
                self._collection,
                [{"id": point_id, "vector": vector, "payload": payload}],
            )
        except Exception as e:  # noqa: BLE001
            logger.warning("非结构化记忆写入失败: %s", e)
            return f"非结构化记忆写入失败: {e}"

        return "非结构化记忆已合并更新。" if merged else "非结构化记忆已保存。"

    def search_unstructured(
        self, query: str, top_k: int | None = None
    ) -> list[UnstructuredMemoryEntry]:
        """语义检索非结构化记忆（按相似度阈值过滤低相关命中）。

        Args:
            query: 检索查询文本。
            top_k: 返回条数上限；为空时使用配置 unstructured_search_top_k。

        Returns:
            命中记忆条目列表（已剔除相似度低于 unstructured_search_min_score 的结果，
            可能少于 top_k 条）；后端未就绪或无命中时返回空列表。
        """
        if not query:
            return []
        limit: int = top_k if top_k is not None else self._search_top_k
        try:
            vector: list[float] = self._embedding.embed(query)
        except Exception as e:  # noqa: BLE001
            logger.warning("非结构化记忆检索向量化失败: %s", e)
            return []

        try:
            hits: list[dict[str, Any]] = database.search_dense(
                self._collection, vector, limit=limit
            )
        except Exception as e:  # noqa: BLE001
            logger.warning("非结构化记忆检索失败: %s", e)
            return []

        results: list[UnstructuredMemoryEntry] = []
        dropped: int = 0
        for h in hits:
            score: float = float(h.get("score", 0.0))
            if score < self._search_min_score:
                dropped += 1
                continue
            payload: dict[str, Any] = h.get("payload", {}) or {}
            results.append(UnstructuredMemoryEntry(
                id=str(h.get("id", "")),
                type=str(payload.get("type", "")),
                summary=str(payload.get("summary", "")),
                scenarios=list(payload.get("scenarios", [])),
                content=str(payload.get("content", "")),
            ))
        if dropped:
            logger.debug(
                "非结构化记忆检索过滤低相关命中 %d 条（阈值 %.2f）",
                dropped, self._search_min_score,
            )
        return results


class MemoryBlock:
    """记忆层格式化器：结构化事实全量 + 按当前任务/步骤检索的非结构化命中。"""

    @staticmethod
    def format(state: AgentState) -> str:
        """渲染记忆层上下文文本块（结构化全量 + 非结构化检索命中）。

        结构化事实从 state.memory 读取，非结构化命中不进 state。
        检索能力取自模块级 MemoryManager 单例，未就绪时只输出结构化事实。

        Args:
            state: 当前 Agent 状态。

        Returns:
            记忆文本块；无任何内容时返回空字符串。
        """
        memory: MemoryState = state.get("memory") or {}
        hits: list[UnstructuredMemoryEntry] = []
        manager: MemoryManager | None = get_memory_manager()
        if manager is not None:
            query: str = MemoryBlock._build_query(state)
            if query:
                hits = manager.search_unstructured(query)
        return MemoryBlock._render(memory, hits)

    @staticmethod
    def _render(
        memory: MemoryState, hits: list[UnstructuredMemoryEntry]
    ) -> str:
        """将结构化事实与非结构化命中渲染为文本块。

        Args:
            memory: 记忆上下文分组字段。
            hits: 本轮检索命中的非结构化记忆条目。

        Returns:
            记忆文本块；两部分均为空时返回空字符串。
        """
        parts: list[str] = []

        structured: list[StructuredMemoryEntry] = list(memory.get("structured") or [])
        if structured:
            lines: list[str] = ["【已确认事实】"]
            for e in structured:
                label: str = _CATEGORY_LABELS.get(
                    e.get("category", ""), e.get("category", "")
                )
                source: str = e.get("source", "")
                tail: str = f" (来源: {source})" if source else ""
                lines.append(
                    f"[{label}] {e.get('key', '')}: {e.get('value', '')}{tail}"
                )
            parts.append("\n".join(lines))

        if hits:
            lines = ["【相关经验记忆】"]
            for h in hits:
                raw_type: str = h.get("type", "")
                type_label: str = _MEMORY_TYPE_LABELS.get(raw_type, raw_type)
                scenarios: list[str] = h.get("scenarios", []) or []
                scope: str = (
                    f" 适用场景: {'、'.join(scenarios)}" if scenarios else ""
                )
                text: str = h.get("content", "") or h.get("summary", "")
                body: str = text.replace("\n", "\n  ")
                lines.append(f"- [{type_label}]{scope}")
                lines.append(f"  {body}")
            parts.append("\n".join(lines))

        return "\n".join(parts)

    @staticmethod
    def _build_query(state: AgentState) -> str:
        """构造记忆检索查询：故障现象 + 当前子任务目标与步骤描述。

        经验记忆的 summary 以故障现象为导向，故 query 以现象事实为主体：
        优先取结构化记忆中的 symptom 条目，无则回退首条用户故障描述；
        任务/步骤定位规则统一由 TaskStateBlock 提供，与任务状态块口径一致。
        无任务时仍按现象检索，保证排查早期即可召回历史经验。

        Args:
            state: 当前 Agent 状态。

        Returns:
            查询文本；现象与任务信息均缺失时返回空字符串。
        """
        parts: list[str] = []

        memory: MemoryState = state.get("memory") or {}
        symptoms: list[str] = [
            f"{e.get('key', '')}: {e.get('value', '')}"
            for e in (memory.get("structured") or [])
            if e.get("category") == "symptom"
        ]
        phenomenon: str = (
            "；".join(symptoms)
            if symptoms
            else MemoryBlock._first_user_description(state)
        )
        if phenomenon:
            parts.append(f"故障现象：{phenomenon[:300]}")

        task: Task | None = TaskStateBlock.current_task(state)
        if task is not None:
            goal: str = str(task.get("goal", "") or "").strip()
            if goal:
                parts.append(f"当前任务：{goal}")

            step: Step | None = TaskStateBlock.current_step(state)
            if step is not None:
                desc: str = str(step.get("description", "") or "").strip()
                if desc:
                    parts.append(f"当前步骤：{desc}")

        return "\n".join(parts)

    @staticmethod
    def _first_user_description(state: AgentState) -> str:
        """取首条用户消息文本，作为无结构化症状事实时的故障现象回退。"""
        for m in state.get("messages") or []:
            if isinstance(m, HumanMessage) and isinstance(m.content, str):
                text: str = m.content.strip()
                if text:
                    return text
        return ""


_instance: MemoryManager | None = None


def get_memory_manager() -> MemoryManager | None:
    """返回模块级 MemoryManager 单例，未初始化时为 None。"""
    return _instance


def set_memory_manager(mgr: MemoryManager) -> None:
    """写入模块级 MemoryManager 单例。

    Args:
        mgr: 待注册的 MemoryManager 实例。
    """
    global _instance
    _instance = mgr
