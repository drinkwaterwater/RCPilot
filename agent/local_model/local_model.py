"""agent.local_model.local_model — 本地模型管理器：统一注册与承载各类本地模型。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from agent.local_model.embedding import EmbeddingModel
from base.config import resolve_path

_LOCAL_MODEL_INSTANCE: "LocalModel | None" = None


def set_local_model(mgr: "LocalModel") -> None:
    """注册全局 LocalModel 单例。

    Args:
        mgr: LocalModel 实例。
    """
    global _LOCAL_MODEL_INSTANCE
    _LOCAL_MODEL_INSTANCE = mgr


def get_local_model() -> "LocalModel":
    """获取全局 LocalModel 单例。

    Returns:
        已注册的本地模型管理器实例。

    Raises:
        RuntimeError: 尚未调用 set_local_model 注册时抛出。
    """
    if _LOCAL_MODEL_INSTANCE is None:
        raise RuntimeError("LocalModel 单例未注册")
    return _LOCAL_MODEL_INSTANCE


class LocalModel:
    """本地模型管理器：按配置加载并持有各类本地模型，供上层按类型取用。

    管理器本身不实现具体模型逻辑，仅负责生命周期与访问入口。
    """

    def __init__(self, config: dict[str, Any]) -> None:
        """按配置加载本地模型。

        Args:
            config: agent.local_model 配置节，含 model_dir、embedding_model。

        Raises:
            KeyError: 配置缺少 model_dir 或 embedding_model 时抛出。
            RuntimeError: 模型加载或下载失败时抛出。
        """
        self._model_dir: Path = resolve_path(str(config["model_dir"]))
        self._embedding: EmbeddingModel = EmbeddingModel(
            self._model_dir, str(config["embedding_model"])
        )

    @property
    def model_dir(self) -> Path:
        """本地模型根目录。"""
        return self._model_dir

    @property
    def embedding(self) -> EmbeddingModel:
        """本地嵌入模型实例。"""
        return self._embedding

    def is_embedding_ready(self) -> bool:
        """嵌入模型是否已成功加载。"""
        return self._embedding is not None
