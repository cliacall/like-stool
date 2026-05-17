"""Data models and enums for SQLite persistence."""

from __future__ import annotations

from dataclasses import dataclass
from enum import Enum
from typing import Optional


class TaskStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


@dataclass
class MonitorAccount:
    id: int
    username: str
    user_id: Optional[str]
    last_tweet_id: Optional[str]
    is_active: bool
    created_at: str
    updated_at: str


@dataclass
class ProcessedTweet:
    id: int
    tweet_id: str
    author_username: str
    author_id: str
    text: str
    tweet_url: str
    media_paths: str
    saved_at: str
    status: str


@dataclass
class ScheduledTask:
    id: int
    tweet_db_id: int
    token_name: str
    token_symbol: str
    delay_minutes: int
    scheduled_at: str
    execute_at: str
    status: TaskStatus
    retry_count: int
    error_message: Optional[str]
    created_at: str
    updated_at: str


@dataclass
class LaunchRecord:
    id: int
    task_id: int
    token_address: Optional[str]
    tx_hash: Optional[str]
    block_number: Optional[int]
    buy_link: Optional[str]
    promo_tweet_id: Optional[str]
    raw_response: str
    created_at: str


@dataclass
class SystemLog:
    id: int
    level: str
    message: str
    context: str
    created_at: str
