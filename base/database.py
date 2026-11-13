"""base.database — 数据库单例：Qdrant 向量库客户端与 SQLite 连接的全局初始化与访问。"""
from __future__ import annotations

import sqlite3
from typing import Any

from qdrant_client import QdrantClient

from base.config import get_section, resolve_path
from base.log import get_logger

logger = get_logger(__name__)

_qdrant_instance: QdrantClient | None = None
_sqlite_instance: sqlite3.Connection | None = None


def init_database() -> None:
    """根据配置初始化 Qdrant 客户端与 SQLite 连接，注册为全局单例。

    幂等：重复调用不会产生新连接。任一连接建立失败都会立即抛出异常。
    """
    global _qdrant_instance, _sqlite_instance
    if _qdrant_instance is not None and _sqlite_instance is not None:
        return

    db_cfg: dict[str, Any] = get_section("base").get("database", {})

    qdrant_cfg: dict[str, Any] = db_cfg["qdrant"]
    url: str = qdrant_cfg["url"]
    _qdrant_instance = QdrantClient(url=url)
    logger.info("Qdrant 客户端已连接: %s", url)

    sqlite_path = resolve_path(db_cfg["sqlite_path"])
    sqlite_path.parent.mkdir(parents=True, exist_ok=True)
    _sqlite_instance = sqlite3.connect(str(sqlite_path), check_same_thread=False)
    _sqlite_instance.execute("PRAGMA journal_mode=WAL")
    logger.info("SQLite 连接已建立: %s", sqlite_path)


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


def get_sqlite() -> sqlite3.Connection:
    """获取全局 SQLite 连接单例。

    Returns:
        已建立的 sqlite3.Connection 实例。

    Raises:
        RuntimeError: 尚未调用 init_database 初始化时抛出。
    """
    if _sqlite_instance is None:
        raise RuntimeError("SQLite 连接未初始化")
    return _sqlite_instance
