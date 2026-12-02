"""base.database — 数据库单例：Qdrant 向量库客户端的全局初始化与访问。"""
from __future__ import annotations

from typing import Any

from qdrant_client import QdrantClient
from qdrant_client.models import Distance, PointStruct, VectorParams

from base.config import get_section
from base.log import get_logger

logger = get_logger(__name__)

_qdrant_instance: QdrantClient | None = None


def init_database() -> None:
    """根据配置初始化 Qdrant 客户端，注册为全局单例。

    幂等：重复调用不会产生新连接。连接建立失败会立即抛出异常。
    """
    global _qdrant_instance
    if _qdrant_instance is not None:
        return

    db_cfg: dict[str, Any] = get_section("base").get("database", {})

    qdrant_cfg: dict[str, Any] = db_cfg["qdrant"]
    url: str = qdrant_cfg["url"]
    _qdrant_instance = QdrantClient(url=url, check_compatibility=False)
    logger.info("Qdrant 客户端已连接: %s", url)


def get_qdrant() -> QdrantClient:
    """获取全局 Qdrant 客户端单例。

    Returns:
        已连接的 QdrantClient 实例。

    Raises:
        RuntimeError: 尚未调用 init_database 初始化时抛出。
    """
    if _qdrant_instance is None:
        raise RuntimeError("Qdrant 客户端未初始化")
    return _qdrant_instance


def ensure_collection(name: str, size: int, *, distance: str = "COSINE") -> None:
    """确保指定名称的稠密向量 collection 存在，不存在则按维度创建。

    Args:
        name: collection 名称。
        size: 向量维度。
        distance: 距离度量（COSINE/DOT/EUCLID），默认 COSINE。
    """
    client: QdrantClient = get_qdrant()
    if client.collection_exists(name):
        return
    client.create_collection(
        collection_name=name,
        vectors_config=VectorParams(size=size, distance=Distance(distance)),
    )
    logger.info("已创建向量 collection: %s (dim=%d, distance=%s)", name, size, distance)


def upsert_points(name: str, points: list[dict[str, Any]]) -> None:
    """向指定 collection 批量写入 / 更新向量点。

    Args:
        name: collection 名称。
        points: 每项含 id、vector、payload 的字典列表。
    """
    structs: list[PointStruct] = [
        PointStruct(id=p["id"], vector=p["vector"], payload=p.get("payload", {}))
        for p in points
    ]
    get_qdrant().upsert(collection_name=name, points=structs)


def search_dense(name: str, vector: list[float], *, limit: int = 5) -> list[dict[str, Any]]:
    """在指定 collection 中按稠密向量做相似度检索。

    Args:
        name: collection 名称。
        vector: 查询向量。
        limit: 返回条数上限。

    Returns:
        命中结果列表，每项含 id、score、payload；collection 不存在时返回空列表。
    """
    client: QdrantClient = get_qdrant()
    if not client.collection_exists(name):
        return []
    response: Any = client.query_points(collection_name=name, query=vector, limit=limit)
    return [
        {"id": str(p.id), "score": float(p.score), "payload": dict(p.payload or {})}
        for p in response.points
    ]
