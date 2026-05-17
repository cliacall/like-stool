"""APScheduler-based delayed task execution with persistence."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from typing import Awaitable, Callable, Optional

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from apscheduler.triggers.date import DateTrigger

from config.settings import Settings
from database.db_manager import DatabaseManager
from database.models import TaskStatus
from utils.helpers import sanitize_token_name, sanitize_token_symbol

logger = logging.getLogger(__name__)

TaskHandler = Callable[[int], Awaitable[None]]


class TaskScheduler:
    """Schedule and recover token launch tasks."""

    def __init__(
        self,
        settings: Settings,
        db: DatabaseManager,
        handler: TaskHandler,
    ) -> None:
        self.settings = settings
        self.db = db
        self.handler = handler
        self.scheduler = AsyncIOScheduler(timezone="UTC")
        self._job_prefix = "launch_task_"

    def start(self) -> None:
        if not self.scheduler.running:
            self.scheduler.start()
            logger.info("Task scheduler started")

    def shutdown(self, wait: bool = True) -> None:
        if self.scheduler.running:
            self.scheduler.shutdown(wait=wait)
            logger.info("Task scheduler stopped")

    def schedule_task(
        self,
        tweet_db_id: int,
        token_name: str,
        token_symbol: str,
        delay_minutes: Optional[int] = None,
    ) -> int:
        """Create DB task and register APScheduler job."""
        delay = delay_minutes if delay_minutes is not None else self.settings.default_delay_minutes
        task_id = self.db.create_task(tweet_db_id, token_name, token_symbol, delay)
        task = self.db.get_task(task_id)
        assert task is not None

        execute_at = datetime.fromisoformat(task.execute_at.replace("Z", "+00:00"))
        if execute_at.tzinfo is None:
            execute_at = execute_at.replace(tzinfo=timezone.utc)

        self._add_job(task_id, execute_at)
        logger.info("Scheduled task %s at %s (delay=%sm)", task_id, execute_at, delay)
        return task_id

    def _job_id(self, task_id: int) -> str:
        return f"{self._job_prefix}{task_id}"

    def _add_job(self, task_id: int, run_at: datetime) -> None:
        self.scheduler.add_job(
            self._run_task_wrapper,
            trigger=DateTrigger(run_date=run_at),
            id=self._job_id(task_id),
            args=[task_id],
            replace_existing=True,
            misfire_grace_time=3600,
        )

    async def _run_task_wrapper(self, task_id: int) -> None:
        task = self.db.get_task(task_id)
        if not task or task.status == TaskStatus.CANCELLED:
            logger.info("Skip task %s (cancelled or missing)", task_id)
            return
        if task.status == TaskStatus.COMPLETED:
            return

        self.db.update_task_status(task_id, TaskStatus.RUNNING)
        try:
            await self.handler(task_id)
            self.db.update_task_status(task_id, TaskStatus.COMPLETED)
        except Exception as exc:
            logger.error("Task %s failed: %s", task_id, exc, exc_info=True)
            task = self.db.get_task(task_id)
            if task and task.retry_count < self.settings.max_retries:
                self.db.update_task_status(
                    task_id,
                    TaskStatus.PENDING,
                    error_message=str(exc),
                    increment_retry=True,
                )
                retry_at = datetime.now(timezone.utc) + timedelta(
                    seconds=self.settings.retry_interval_seconds
                )
                self._add_job(task_id, retry_at)
            else:
                self.db.update_task_status(
                    task_id, TaskStatus.FAILED, error_message=str(exc)
                )

    def cancel_task(self, task_id: int) -> bool:
        ok = self.db.cancel_task(task_id)
        if ok:
            job_id = self._job_id(task_id)
            if self.scheduler.get_job(job_id):
                self.scheduler.remove_job(job_id)
        return ok

    def recover_tasks(self) -> int:
        """Re-register pending/running tasks after restart."""
        tasks = self.db.get_recoverable_tasks()
        count = 0
        now = datetime.now(timezone.utc)
        for task in tasks:
            if task.status == TaskStatus.RUNNING:
                self.db.update_task_status(task.id, TaskStatus.PENDING)

            execute_at = datetime.fromisoformat(task.execute_at.replace("Z", "+00:00"))
            if execute_at.tzinfo is None:
                execute_at = execute_at.replace(tzinfo=timezone.utc)

            if execute_at <= now:
                execute_at = now

            self._add_job(task.id, execute_at)
            count += 1
        logger.info("Recovered %s pending tasks", count)
        return count

    @staticmethod
    def derive_token_meta(
        tweet_text: str,
        name_prefix: str = "",
        symbol_prefix: str = "",
    ) -> tuple[str, str]:
        base_name = sanitize_token_name(tweet_text)
        base_symbol = sanitize_token_symbol(tweet_text)
        name = f"{name_prefix}{base_name}".strip()[:32]
        symbol = f"{symbol_prefix}{base_symbol}".strip()[:10]
        return name, symbol
