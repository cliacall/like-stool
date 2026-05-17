"""SQLite database operations."""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Dict, Iterator, List, Optional

from database.models import (
    LaunchRecord,
    MonitorAccount,
    ProcessedTweet,
    ScheduledTask,
    SystemLog,
    TaskStatus,
)


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


class DatabaseManager:
    """Thread-safe SQLite access layer."""

    def __init__(self, db_path: Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        self._lock = threading.RLock()
        self._init_schema()

    @contextmanager
    def _connect(self) -> Iterator[sqlite3.Connection]:
        with self._lock:
            conn = sqlite3.connect(self.db_path, check_same_thread=False)
            conn.row_factory = sqlite3.Row
            try:
                yield conn
                conn.commit()
            except Exception:
                conn.rollback()
                raise
            finally:
                conn.close()

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS monitor_accounts (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    username TEXT NOT NULL UNIQUE,
                    user_id TEXT,
                    last_tweet_id TEXT,
                    is_active INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS processed_tweets (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tweet_id TEXT NOT NULL UNIQUE,
                    author_username TEXT NOT NULL,
                    author_id TEXT NOT NULL,
                    text TEXT NOT NULL,
                    tweet_url TEXT NOT NULL,
                    media_paths TEXT NOT NULL DEFAULT '[]',
                    saved_at TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'saved'
                );

                CREATE TABLE IF NOT EXISTS scheduled_tasks (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    tweet_db_id INTEGER NOT NULL,
                    token_name TEXT NOT NULL,
                    token_symbol TEXT NOT NULL,
                    delay_minutes INTEGER NOT NULL,
                    scheduled_at TEXT NOT NULL,
                    execute_at TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'pending',
                    retry_count INTEGER NOT NULL DEFAULT 0,
                    error_message TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL,
                    FOREIGN KEY (tweet_db_id) REFERENCES processed_tweets(id)
                );

                CREATE TABLE IF NOT EXISTS launch_records (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    task_id INTEGER NOT NULL,
                    token_address TEXT,
                    tx_hash TEXT,
                    block_number INTEGER,
                    buy_link TEXT,
                    promo_tweet_id TEXT,
                    raw_response TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL,
                    FOREIGN KEY (task_id) REFERENCES scheduled_tasks(id)
                );

                CREATE TABLE IF NOT EXISTS system_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    level TEXT NOT NULL,
                    message TEXT NOT NULL,
                    context TEXT NOT NULL DEFAULT '{}',
                    created_at TEXT NOT NULL
                );

                CREATE INDEX IF NOT EXISTS idx_tasks_status
                    ON scheduled_tasks(status);
                CREATE INDEX IF NOT EXISTS idx_tasks_execute_at
                    ON scheduled_tasks(execute_at);
                """
            )

    # --- Monitor accounts ---

    def add_monitor_account(self, username: str, user_id: Optional[str] = None) -> int:
        now = _utc_now()
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO monitor_accounts (username, user_id, created_at, updated_at)
                VALUES (?, ?, ?, ?)
                ON CONFLICT(username) DO UPDATE SET
                    is_active = 1,
                    user_id = COALESCE(excluded.user_id, monitor_accounts.user_id),
                    updated_at = excluded.updated_at
                """,
                (username.lower(), user_id, now, now),
            )
            if cur.lastrowid:
                return int(cur.lastrowid)
            row = conn.execute(
                "SELECT id FROM monitor_accounts WHERE username = ?",
                (username.lower(),),
            ).fetchone()
            return int(row["id"])

    def remove_monitor_account(self, username: str) -> bool:
        with self._connect() as conn:
            cur = conn.execute(
                "UPDATE monitor_accounts SET is_active = 0, updated_at = ? WHERE username = ?",
                (_utc_now(), username.lower()),
            )
            return cur.rowcount > 0

    def get_active_accounts(self) -> List[MonitorAccount]:
        with self._connect() as conn:
            rows = conn.execute(
                "SELECT * FROM monitor_accounts WHERE is_active = 1 ORDER BY username"
            ).fetchall()
        return [self._row_monitor(r) for r in rows]

    def update_account_last_tweet(self, username: str, tweet_id: str, user_id: Optional[str] = None) -> None:
        with self._connect() as conn:
            conn.execute(
                """
                UPDATE monitor_accounts
                SET last_tweet_id = ?, user_id = COALESCE(?, user_id), updated_at = ?
                WHERE username = ?
                """,
                (tweet_id, user_id, _utc_now(), username.lower()),
            )

    def seed_accounts(self, usernames: List[str]) -> None:
        for name in usernames:
            self.add_monitor_account(name)

    # --- Tweets ---

    def tweet_exists(self, tweet_id: str) -> bool:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT 1 FROM processed_tweets WHERE tweet_id = ?", (tweet_id,)
            ).fetchone()
        return row is not None

    def save_tweet(
        self,
        tweet_id: str,
        author_username: str,
        author_id: str,
        text: str,
        tweet_url: str,
        media_paths: List[str],
    ) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO processed_tweets
                (tweet_id, author_username, author_id, text, tweet_url, media_paths, saved_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tweet_id,
                    author_username,
                    author_id,
                    text,
                    tweet_url,
                    json.dumps(media_paths),
                    _utc_now(),
                ),
            )
            return int(cur.lastrowid)

    def get_tweet_by_db_id(self, db_id: int) -> Optional[ProcessedTweet]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM processed_tweets WHERE id = ?", (db_id,)).fetchone()
        return self._row_tweet(row) if row else None

    # --- Tasks ---

    def create_task(
        self,
        tweet_db_id: int,
        token_name: str,
        token_symbol: str,
        delay_minutes: int,
    ) -> int:
        now = datetime.now(timezone.utc)
        execute_at = now + timedelta(minutes=delay_minutes)
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO scheduled_tasks
                (tweet_db_id, token_name, token_symbol, delay_minutes,
                 scheduled_at, execute_at, status, created_at, updated_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    tweet_db_id,
                    token_name,
                    token_symbol,
                    delay_minutes,
                    now.isoformat(),
                    execute_at.isoformat(),
                    TaskStatus.PENDING.value,
                    _utc_now(),
                    _utc_now(),
                ),
            )
            return int(cur.lastrowid)

    def get_pending_tasks(self) -> List[ScheduledTask]:
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM scheduled_tasks
                WHERE status IN ('pending', 'running')
                ORDER BY execute_at ASC
                """
            ).fetchall()
        return [self._row_task(r) for r in rows]

    def get_task(self, task_id: int) -> Optional[ScheduledTask]:
        with self._connect() as conn:
            row = conn.execute("SELECT * FROM scheduled_tasks WHERE id = ?", (task_id,)).fetchone()
        return self._row_task(row) if row else None

    def update_task_status(
        self,
        task_id: int,
        status: TaskStatus,
        error_message: Optional[str] = None,
        increment_retry: bool = False,
    ) -> None:
        with self._connect() as conn:
            if increment_retry:
                conn.execute(
                    """
                    UPDATE scheduled_tasks
                    SET status = ?, error_message = ?, retry_count = retry_count + 1, updated_at = ?
                    WHERE id = ?
                    """,
                    (status.value, error_message, _utc_now(), task_id),
                )
            else:
                conn.execute(
                    """
                    UPDATE scheduled_tasks
                    SET status = ?, error_message = ?, updated_at = ?
                    WHERE id = ?
                    """,
                    (status.value, error_message, _utc_now(), task_id),
                )

    def cancel_task(self, task_id: int) -> bool:
        task = self.get_task(task_id)
        if not task or task.status not in (TaskStatus.PENDING, TaskStatus.RUNNING):
            return False
        self.update_task_status(task_id, TaskStatus.CANCELLED)
        return True

    def get_recoverable_tasks(self) -> List[ScheduledTask]:
        """Tasks that should resume after restart."""
        with self._connect() as conn:
            rows = conn.execute(
                """
                SELECT * FROM scheduled_tasks
                WHERE status IN ('pending', 'running')
                AND execute_at <= datetime('now', '+1 day')
                ORDER BY execute_at ASC
                """
            ).fetchall()
        return [self._row_task(r) for r in rows]

    # --- Launch records ---

    def save_launch_record(
        self,
        task_id: int,
        token_address: Optional[str],
        tx_hash: Optional[str],
        block_number: Optional[int],
        buy_link: Optional[str],
        promo_tweet_id: Optional[str],
        raw_response: Dict[str, Any],
    ) -> int:
        with self._connect() as conn:
            cur = conn.execute(
                """
                INSERT INTO launch_records
                (task_id, token_address, tx_hash, block_number, buy_link,
                 promo_tweet_id, raw_response, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    task_id,
                    token_address,
                    tx_hash,
                    block_number,
                    buy_link,
                    promo_tweet_id,
                    json.dumps(raw_response),
                    _utc_now(),
                ),
            )
            return int(cur.lastrowid)

    # --- System logs ---

    def log_system(self, level: str, message: str, context: Optional[Dict[str, Any]] = None) -> None:
        with self._connect() as conn:
            conn.execute(
                "INSERT INTO system_logs (level, message, context, created_at) VALUES (?, ?, ?, ?)",
                (level, message, json.dumps(context or {}), _utc_now()),
            )

    def get_status_summary(self) -> Dict[str, Any]:
        with self._connect() as conn:
            accounts = conn.execute(
                "SELECT COUNT(*) AS c FROM monitor_accounts WHERE is_active = 1"
            ).fetchone()["c"]
            pending = conn.execute(
                "SELECT COUNT(*) AS c FROM scheduled_tasks WHERE status = 'pending'"
            ).fetchone()["c"]
            running = conn.execute(
                "SELECT COUNT(*) AS c FROM scheduled_tasks WHERE status = 'running'"
            ).fetchone()["c"]
            completed = conn.execute(
                "SELECT COUNT(*) AS c FROM scheduled_tasks WHERE status = 'completed'"
            ).fetchone()["c"]
            failed = conn.execute(
                "SELECT COUNT(*) AS c FROM scheduled_tasks WHERE status = 'failed'"
            ).fetchone()["c"]
        return {
            "active_accounts": accounts,
            "pending_tasks": pending,
            "running_tasks": running,
            "completed_tasks": completed,
            "failed_tasks": failed,
        }

    @staticmethod
    def _row_monitor(row: sqlite3.Row) -> MonitorAccount:
        return MonitorAccount(
            id=row["id"],
            username=row["username"],
            user_id=row["user_id"],
            last_tweet_id=row["last_tweet_id"],
            is_active=bool(row["is_active"]),
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )

    @staticmethod
    def _row_tweet(row: sqlite3.Row) -> ProcessedTweet:
        return ProcessedTweet(
            id=row["id"],
            tweet_id=row["tweet_id"],
            author_username=row["author_username"],
            author_id=row["author_id"],
            text=row["text"],
            tweet_url=row["tweet_url"],
            media_paths=row["media_paths"],
            saved_at=row["saved_at"],
            status=row["status"],
        )

    @staticmethod
    def _row_task(row: sqlite3.Row) -> ScheduledTask:
        return ScheduledTask(
            id=row["id"],
            tweet_db_id=row["tweet_db_id"],
            token_name=row["token_name"],
            token_symbol=row["token_symbol"],
            delay_minutes=row["delay_minutes"],
            scheduled_at=row["scheduled_at"],
            execute_at=row["execute_at"],
            status=TaskStatus(row["status"]),
            retry_count=row["retry_count"],
            error_message=row["error_message"],
            created_at=row["created_at"],
            updated_at=row["updated_at"],
        )
