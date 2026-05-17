"""Input validation utilities."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Optional

TWITTER_USERNAME_RE = re.compile(r"^[A-Za-z0-9_]{1,15}$")
ETH_ADDRESS_RE = re.compile(r"^0x[a-fA-F0-9]{40}$")


def validate_twitter_username(username: str) -> str:
    name = username.lstrip("@").strip()
    if not TWITTER_USERNAME_RE.match(name):
        raise ValueError(f"Invalid Twitter username: {username}")
    return name


def validate_image_file(path: Path, max_size_mb: int = 10) -> bool:
    if not path.exists() or not path.is_file():
        return False
    size_mb = path.stat().st_size / (1024 * 1024)
    if size_mb > max_size_mb:
        return False
    valid_suffixes = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".bmp"}
    return path.suffix.lower() in valid_suffixes


def validate_task_id(task_id: str) -> Optional[int]:
    try:
        tid = int(task_id)
        if tid <= 0:
            return None
        return tid
    except (TypeError, ValueError):
        return None
