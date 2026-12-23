"""SQLite 存储层：内置 30,000 条仿真任务数据，支持动态开关联合索引以复现慢查询与优化前后压测对比。"""

from __future__ import annotations

import os
import random
import sqlite3
import threading
import time
from pathlib import Path
from typing import Any

def get_db_path() -> Path:
    return Path(
        os.getenv("QA_TARGET_DB", Path(__file__).resolve().parent.parent / "target_app_data.db")
    )


_DB_LOCK = threading.Lock()
_CONN_REGISTRY_LOCK = threading.Lock()
_OPEN_CONNS: list[sqlite3.Connection] = []
_THREAD_LOCAL = threading.local()
INDEX_NAME = "idx_tasks_owner_status_created"


def get_conn(db_path: Path | None = None) -> sqlite3.Connection:
    """返回独立的 SQLite 连接（用于 DDL/初始化等单次管理操作）。"""
    path = db_path or get_db_path()
    conn = sqlite3.connect(str(path), check_same_thread=False, timeout=15.0)
    conn.row_factory = sqlite3.Row
    return conn


def get_pooled_conn(db_path: Path | None = None) -> sqlite3.Connection:
    """线程级连接复用，消除每次 HTTP 请求反复 open/close SQLite 文件句柄的开销。"""
    path_str = str(db_path or get_db_path())
    cache: dict[str, sqlite3.Connection] = getattr(_THREAD_LOCAL, "conns", None)
    if cache is None:
        cache = {}
        _THREAD_LOCAL.conns = cache
    conn = cache.get(path_str)
    if conn is None:
        conn = sqlite3.connect(path_str, check_same_thread=False, timeout=15.0)
        conn.row_factory = sqlite3.Row
        cache[path_str] = conn
        with _CONN_REGISTRY_LOCK:
            _OPEN_CONNS.append(conn)
    return conn


def close_all_conns() -> None:
    """服务关闭时统一释放全部复用连接（避免临时目录文件锁残留）。"""
    with _CONN_REGISTRY_LOCK:
        for conn in _OPEN_CONNS:
            try:
                conn.close()
            except Exception:
                pass
        _OPEN_CONNS.clear()
    cache = getattr(_THREAD_LOCAL, "conns", None)
    if cache is not None:
        cache.clear()


def init_db(db_path: Path | None = None, seed_rows: int = 30000, with_index: bool = True) -> dict[str, Any]:
    """初始化表结构并按需写入压测基线数据。"""
    path = db_path or get_db_path()
    with _DB_LOCK:
        conn = get_conn(path)
        try:
            conn.execute("PRAGMA journal_mode=WAL;")
            conn.execute("PRAGMA synchronous=NORMAL;")
            conn.execute(
                """
                CREATE TABLE IF NOT EXISTS tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    title TEXT NOT NULL,
                    owner TEXT NOT NULL,
                    status TEXT NOT NULL,
                    priority INTEGER NOT NULL,
                    payload TEXT NOT NULL,
                    created_at REAL NOT NULL
                );
                """
            )
            cur = conn.execute("SELECT COUNT(*) AS cnt FROM tasks;")
            existing = int(cur.fetchone()["cnt"])
            if existing < seed_rows:
                rng = random.Random(202612)
                statuses = ["pending", "running", "done", "failed"]
                base_ts = time.time() - 86400 * 30
                rows = []
                for i in range(existing, seed_rows):
                    owner = f"user_{i % 200:03d}"
                    status = statuses[i % len(statuses)]
                    priority = (i % 5) + 1
                    title = f"eval_job_{i:05d}"
                    payload = f"batch={i % 50};model=qwen2.5;seed={rng.randint(1, 9999)}"
                    created_at = base_ts + i * 0.5
                    rows.append((title, owner, status, priority, payload, created_at))
                conn.executemany(
                    "INSERT INTO tasks (title, owner, status, priority, payload, created_at) VALUES (?, ?, ?, ?, ?, ?);",
                    rows,
                )
            if with_index:
                conn.execute(
                    f"CREATE INDEX IF NOT EXISTS {INDEX_NAME} ON tasks (owner, status, created_at DESC);"
                )
            else:
                conn.execute(f"DROP INDEX IF EXISTS {INDEX_NAME};")
            conn.commit()
            total = int(conn.execute("SELECT COUNT(*) AS cnt FROM tasks;").fetchone()["cnt"])
            return {"db_path": str(path), "total_rows": total, "index_enabled": with_index}
        finally:
            conn.close()


def set_index_enabled(enabled: bool, db_path: Path | None = None) -> dict[str, Any]:
    """切换联合索引开关，用于真实复现 EXPLAIN 全表扫描 vs 索引扫描性能差异。"""
    path = db_path or get_db_path()
    with _DB_LOCK:
        conn = get_conn(path)
        try:
            if enabled:
                conn.execute(
                    f"CREATE INDEX IF NOT EXISTS {INDEX_NAME} ON tasks (owner, status, created_at DESC);"
                )
            else:
                conn.execute(f"DROP INDEX IF EXISTS {INDEX_NAME};")
            conn.commit()
            plan = explain_task_query("user_042", "done", path)
            return {"index_enabled": enabled, "explain_plan": plan}
        finally:
            conn.close()


def explain_task_query(owner: str, status: str, db_path: Path | None = None) -> list[str]:
    conn = get_conn(db_path)
    try:
        rows = conn.execute(
            """
            EXPLAIN QUERY PLAN
            SELECT id, title, owner, status, priority, created_at
            FROM tasks
            WHERE owner = ? AND status = ?
            ORDER BY created_at DESC
            LIMIT 20 OFFSET 0;
            """,
            (owner, status),
        ).fetchall()
        return [str(r["detail"]) for r in rows]
    finally:
        conn.close()
