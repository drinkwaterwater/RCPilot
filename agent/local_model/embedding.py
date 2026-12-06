"""agent.local_model.embedding — 本地嵌入模型：负责加载与文本向量化。"""
from __future__ import annotations

from pathlib import Path
from typing import Any

from agent.local_model.downloader import ensure_model_local
from base.log import get_logger

logger = get_logger(__name__)


class EmbeddingModel:
    """本地嵌入模型：封装 SentenceTransformer 的加载与编码逻辑。

    加载策略：优先从 model_dir 下的本地目录离线加载，
    本地缺失时先从魔塔社区（ModelScope）下载到该目录后再加载。
    """

    def __init__(self, model_dir: Path, model_id: str) -> None:
        """初始化并加载指定的嵌入模型。

        Args:
            model_dir: 本地模型根目录。
            model_id: 魔塔社区模型 id。

        Raises:
            RuntimeError: 模型下载或加载失败时抛出。
        """
        self._model_id: str = model_id
        self._model_dir: Path = model_dir
        self._model: Any = self._load()

    @property
    def model_id(self) -> str:
        """嵌入模型的魔塔社区模型 id。"""
        return self._model_id

    def _load(self) -> Any:
        """加载嵌入模型：本地存在则直接离线加载，否则先下载再离线加载。

        Returns:
            已加载的 SentenceTransformer 模型实例。

        Raises:
            RuntimeError: 模型加载失败时抛出。
        """
        from sentence_transformers import SentenceTransformer

        path: Path = ensure_model_local(self._model_dir, self._model_id)
        try:
            model: Any = SentenceTransformer(str(path), local_files_only=True)
        except Exception as e:  # noqa: BLE001 - 加载失败统一转为 RuntimeError
            raise RuntimeError(f"加载本地嵌入模型 {self._model_id} 失败: {e}") from e

        logger.info("已加载本地嵌入模型: %s (%s)", self._model_id, path)
        return model

    def embed(self, text: str) -> list[float]:
        """将文本向量化。

        Args:
            text: 待向量化的文本。

        Returns:
            归一化后的稠密向量（float 列表）。
        """
        vector: Any = self._model.encode(text, normalize_embeddings=True, show_progress_bar=False)
        return [float(x) for x in vector]

    def dim(self) -> int:
        """返回嵌入模型的向量维度（兼容 sentence-transformers 新旧方法名）。"""
        if hasattr(self._model, "get_embedding_dimension"):
            return int(self._model.get_embedding_dimension())
        return int(self._model.get_sentence_embedding_dimension())
