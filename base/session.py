"""base.session — 会话持久化：AsyncSqliteSaver 工厂 + 会话索引（供 CLI 跨重启续跑与历史列表）。

checkpointer 由 LangGraph 的 AsyncSqliteSaver 承担（落盘 data/sessions.sqlite）；
本模块额外维护一张 sessions 索引表，记录 thread_id → 标题 / 时间 / 阶段，
以便 CLI 列出历史会话、继续最近会话。索引表与 checkpointer 同库不同表，互不干扰。
"""
from __future__ import annotations

import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import aiosqlite
from langgraph.checkpoint.sqlite.aio import AsyncSqliteSaver

from base.config import get_section, resolve_path
from base.log import get_logger

logger = get_logger(__name__)


@dataclass
class SessionRecord:
    """一条会话索引记录。

    Attributes:
        thread_id: 会话线程 id（checkpointer 定位键）。
        title: 会话标题，取首条故障描述摘要。
        created_at: 创建时间（epoch 秒）。
        updated_at: 最近更新时间（epoch 秒）。
        phase: 最近一次所处诊断阶段（Phase.value）。
    """

    thread_id: str
    title: str
    created_at: float
    updated_at: float
    phase: str


def session_sqlite_path() -> Path:
    """返回会话持久化 SQLite 文件的绝对路径（读取 agent.session.sqlite_path）。

    Returns:
        解析后的绝对 Path。
    """
    cfg: dict[str, Any] = get_section("agent").get("session", {})
    return resolve_path(cfg.get("sqlite_path", "data/sessions.sqlite"))


def history_file_path() -> Path:
    """返回 CLI 输入历史文件路径（读取 agent.session.history_file）。

    Returns:
        解析后的绝对 Path。
    """
    cfg: dict[str, Any] = get_section("agent").get("session", {})
    return resolve_path(cfg.get("history_file", "data/cli_history"))


def checkpointer_context(sqlite_path: Path | None = None) -> Any:
    """构造 AsyncSqliteSaver 的异步上下文管理器（配合 async with 使用）。

    Args:
        sqlite_path: SQLite 文件路径；为空时读取配置。

    Returns:
        可通过 ``async with checkpointer_context() as saver`` 获取 AsyncSqliteSaver 的上下文管理器。
    """
    path: Path = sqlite_path or session_sqlite_path()
    path.parent.mkdir(parents=True, exist_ok=True)
    return AsyncSqliteSaver.from_conn_string(str(path))


class SessionIndex:
    """会话索引：在独立表中记录会话元信息，供历史列表与续跑选择。"""

    _DDL: str = (
        "CREATE TABLE IF NOT EXISTS sessions ("
        "thread_id TEXT PRIMARY KEY, "
        "title TEXT NOT NULL DEFAULT '', "
        "created_at REAL NOT NULL, "
        "updated_at REAL NOT NULL, "
        "phase TEXT NOT NULL DEFAULT '')"
    )

    def __init__(self, sqlite_path: Path | None = None) -> None:
        """初始化索引。

        Args:
            sqlite_path: SQLite 文件路径；为空时读取配置（与 checkpointer 同库不同表）。
        """
        self._path: Path = sqlite_path or session_sqlite_path()
        self._conn: aiosqlite.Connection | None = None

    async def open(self) -> None:
        """打开数据库连接并确保索引表存在（幂等）。"""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        self._conn = await aiosqlite.connect(str(self._path))
        await self._conn.execute("PRAGMA busy_timeout=5000")
        await self._conn.execute(self._DDL)
        await self._conn.commit()

    async def close(self) -> None:
        """关闭数据库连接（幂等）。"""
        if self._conn is not None:
            await self._conn.close()
            self._conn = None

    async def touch(
        self, thread_id: str, *, title: str | None = None, phase: str = ""
    ) -> None:
        """新增或更新一条会话索引，刷新 updated_at。

        Args:
            thread_id: 会话线程 id。
            title: 会话标题；仅在原记录标题为空时写入，避免覆盖已有标题。
            phase: 最近所处阶段。

        Raises:
            RuntimeError: 连接尚未打开时抛出。
        """
        if self._conn is None:
            raise RuntimeError("SessionIndex 尚未 open()")
        now: float = time.time()
        await self._conn.execute(
            "INSERT INTO sessions(thread_id, title, created_at, updated_at, phase) "
            "VALUES(?, ?, ?, ?, ?) "
            "ON CONFLICT(thread_id) DO UPDATE SET "
            "updated_at=excluded.updated_at, "
            "phase=excluded.phase, "
            "title=CASE WHEN sessions.title='' THEN excluded.title ELSE sessions.title END",
            (thread_id, title or "", now, now, phase),
        )
        await self._conn.commit()

    async def list_sessions(self) -> list[SessionRecord]:
        """按最近更新时间倒序返回全部会话记录。

        Returns:
            会话记录列表；无记录时返回空列表。

        Raises:
            RuntimeError: 连接尚未打开时抛出。
        """
        if self._conn is None:
            raise RuntimeError("SessionIndex 尚未 open()")
        cursor: aiosqlite.Cursor = await self._conn.execute(
            "SELECT thread_id, title, created_at, updated_at, phase "
            "FROM sessions ORDER BY updated_at DESC"
        )
        rows: list[Any] = await cursor.fetchall()
        await cursor.close()
        return [
            SessionRecord(
                thread_id=str(r[0]),
                title=str(r[1]),
                created_at=float(r[2]),
                updated_at=float(r[3]),
                phase=str(r[4]),
            )
            for r in rows
        ]

    async def latest(self) -> SessionRecord | None:
        """返回最近更新的会话记录。

        Returns:
            最近的会话记录；无记录时返回 None。
        """
        records: list[SessionRecord] = await self.list_sessions()
        return records[0] if records else None

    async def delete(self, thread_id: str) -> bool:
        """删除一条会话索引记录。

        Args:
            thread_id: 会话线程 id。

        Returns:
            是否实际删除了记录（False 表示记录不存在）。

        Raises:
            RuntimeError: 连接尚未打开时抛出。
        """
        if self._conn is None:
            raise RuntimeError("SessionIndex 尚未 open()")
        cursor: aiosqlite.Cursor = await self._conn.execute(
            "DELETE FROM sessions WHERE thread_id=?", (thread_id,)
        )
        await self._conn.commit()
        deleted: int = cursor.rowcount
        await cursor.close()
        return deleted > 0

    async def purge(self, *, keep_thread_id: str | None = None) -> int:
        """清空会话索引，可保留指定会话。

        Args:
            keep_thread_id: 需要保留的会话线程 id；为空时删除全部记录。

        Returns:
            实际删除的记录数。

        Raises:
            RuntimeError: 连接尚未打开时抛出。
        """
        if self._conn is None:
            raise RuntimeError("SessionIndex 尚未 open()")
        if keep_thread_id:
            cursor: aiosqlite.Cursor = await self._conn.execute(
                "DELETE FROM sessions WHERE thread_id<>?", (keep_thread_id,)
            )
        else:
            cursor = await self._conn.execute("DELETE FROM sessions")
        await self._conn.commit()
        deleted: int = cursor.rowcount
        await cursor.close()
        return deleted
