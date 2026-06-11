"""
数据库模块 — 使用 SQLite 管理连接历史、传输记录和断点续传任务
"""

import sqlite3
import os
import datetime
from typing import Optional


class Database:
    """SQLite 数据库管理类"""

    def __init__(self, db_path: str = None):
        if db_path is None:
            # 默认在用户目录下创建数据库文件
            db_path = os.path.join(os.path.dirname(os.path.abspath(__file__)), 'ftp_client.db')
        self._db_path = db_path
        self._conn: Optional[sqlite3.Connection] = None
        self._init_db()

    def _get_conn(self) -> sqlite3.Connection:
        """获取数据库连接（懒加载）"""
        if self._conn is None:
            self._conn = sqlite3.connect(self._db_path, check_same_thread=False)
            self._conn.row_factory = sqlite3.Row
        return self._conn

    def _init_db(self):
        """初始化数据库表"""
        conn = self._get_conn()
        conn.executescript("""
            -- 连接历史
            CREATE TABLE IF NOT EXISTS connections (
                id          INTEGER PRIMARY KEY AUTOINCREMENT,
                host        TEXT    NOT NULL,
                port        INTEGER DEFAULT 21,
                username    TEXT,
                password    TEXT,
                last_used   TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            -- 传输记录
            CREATE TABLE IF NOT EXISTS transfer_history (
                id                INTEGER PRIMARY KEY AUTOINCREMENT,
                local_path        TEXT,
                remote_path       TEXT,
                direction         TEXT    CHECK(direction IN ('upload','download')),
                file_size         INTEGER,
                transferred_bytes INTEGER DEFAULT 0,
                status            TEXT    DEFAULT 'completed'
                                   CHECK(status IN ('completed','paused','failed','cancelled')),
                server_host       TEXT,
                created_at        TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );

            -- 断点续传任务
            CREATE TABLE IF NOT EXISTS resume_tasks (
                id                INTEGER PRIMARY KEY AUTOINCREMENT,
                local_path        TEXT    NOT NULL,
                remote_path       TEXT    NOT NULL,
                direction         TEXT    NOT NULL CHECK(direction IN ('upload','download')),
                file_size         INTEGER,
                transferred_bytes INTEGER DEFAULT 0,
                server_host       TEXT,
                server_port       INTEGER DEFAULT 21,
                username          TEXT,
                password          TEXT,
                status            TEXT    DEFAULT 'paused'
                                   CHECK(status IN ('paused','ready')),
                created_at        TIMESTAMP DEFAULT CURRENT_TIMESTAMP
            );
        """)
        conn.commit()

    def close(self):
        """关闭数据库连接"""
        if self._conn:
            self._conn.close()
            self._conn = None

    # ==================== 连接历史 ====================

    def save_connection(self, host: str, port: int, username: str, password: str):
        """保存或更新连接记录"""
        conn = self._get_conn()
        cursor = conn.execute(
            "SELECT id FROM connections WHERE host=? AND port=? AND username=?",
            (host, port, username)
        )
        row = cursor.fetchone()
        if row:
            conn.execute(
                "UPDATE connections SET password=?, last_used=CURRENT_TIMESTAMP WHERE id=?",
                (password, row['id'])
            )
        else:
            conn.execute(
                "INSERT INTO connections (host, port, username, password) VALUES (?,?,?,?)",
                (host, port, username, password)
            )
        conn.commit()

    def get_connections(self, limit: int = 20) -> list[dict]:
        """获取最近的连接历史"""
        conn = self._get_conn()
        cursor = conn.execute(
            "SELECT * FROM connections ORDER BY last_used DESC LIMIT ?",
            (limit,)
        )
        return [dict(row) for row in cursor.fetchall()]

    def delete_connection(self, conn_id: int):
        """删除一条连接记录"""
        conn = self._get_conn()
        conn.execute("DELETE FROM connections WHERE id=?", (conn_id,))
        conn.commit()

    # ==================== 传输记录 ====================

    def add_transfer(self, local_path: str, remote_path: str, direction: str,
                     file_size: int, transferred_bytes: int = 0,
                     status: str = 'completed', server_host: str = ''):
        """添加传输记录"""
        conn = self._get_conn()
        conn.execute(
            """INSERT INTO transfer_history
               (local_path, remote_path, direction, file_size, transferred_bytes, status, server_host)
               VALUES (?,?,?,?,?,?,?)""",
            (local_path, remote_path, direction, file_size, transferred_bytes, status, server_host)
        )
        conn.commit()

    def get_transfers(self, limit: int = 50) -> list[dict]:
        """获取最近的传输记录"""
        conn = self._get_conn()
        cursor = conn.execute(
            "SELECT * FROM transfer_history ORDER BY created_at DESC LIMIT ?",
            (limit,)
        )
        return [dict(row) for row in cursor.fetchall()]

    # ==================== 断点续传任务 ====================

    def save_resume_task(self, local_path: str, remote_path: str,
                         direction: str, file_size: int,
                         transferred_bytes: int, server_host: str,
                         server_port: int = 21, username: str = '',
                         password: str = ''):
        """保存断点续传任务"""
        conn = self._get_conn()
        # 检查是否已有相同文件的任务
        cursor = conn.execute(
            """SELECT id FROM resume_tasks
               WHERE local_path=? AND remote_path=? AND server_host=? AND status='paused'""",
            (local_path, remote_path, server_host)
        )
        row = cursor.fetchone()
        if row:
            conn.execute(
                """UPDATE resume_tasks
                   SET transferred_bytes=?, file_size=?, username=?, password=?, created_at=CURRENT_TIMESTAMP
                   WHERE id=?""",
                (transferred_bytes, file_size, username, password, row['id'])
            )
        else:
            conn.execute(
                """INSERT INTO resume_tasks
                   (local_path, remote_path, direction, file_size, transferred_bytes,
                    server_host, server_port, username, password)
                   VALUES (?,?,?,?,?,?,?,?,?)""",
                (local_path, remote_path, direction, file_size, transferred_bytes,
                 server_host, server_port, username, password)
            )
        conn.commit()

    def get_resume_tasks(self, server_host: str = '') -> list[dict]:
        """获取断点续传任务列表"""
        conn = self._get_conn()
        if server_host:
            cursor = conn.execute(
                "SELECT * FROM resume_tasks WHERE server_host=? AND status='paused' ORDER BY created_at DESC",
                (server_host,)
            )
        else:
            cursor = conn.execute(
                "SELECT * FROM resume_tasks WHERE status='paused' ORDER BY created_at DESC"
            )
        return [dict(row) for row in cursor.fetchall()]

    def delete_resume_task(self, task_id: int):
        """删除断点续传任务"""
        conn = self._get_conn()
        conn.execute("DELETE FROM resume_tasks WHERE id=?", (task_id,))
        conn.commit()

    def complete_resume_task(self, task_id: int):
        """标记断点续传任务为完成"""
        conn = self._get_conn()
        conn.execute("UPDATE resume_tasks SET status='ready' WHERE id=?", (task_id,))
        conn.commit()
