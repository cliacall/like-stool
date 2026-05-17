"""Common helper functions."""

from __future__ import annotations

import asyncio
import hashlib
import re
import time
from functools import wraps
from typing import Any, Awaitable, Callable, TypeVar

T = TypeVar("T")


def retry_async(
    max_retries: int = 3,
    delay: float = 1.0,
    exceptions: tuple = (Exception,),
):
    """Decorator for async functions with exponential backoff."""

    def decorator(func: Callable[..., Awaitable[T]]) -> Callable[..., Awaitable[T]]:
        @wraps(func)
        async def wrapper(*args: Any, **kwargs: Any) -> T:
            last_exc: Exception | None = None
            for attempt in range(max_retries + 1):
                try:
                    return await func(*args, **kwargs)
                except exceptions as exc:
                    last_exc = exc
                    if attempt >= max_retries:
                        break
                    wait = delay * (2**attempt)
                    await asyncio.sleep(wait)
            assert last_exc is not None
            raise last_exc

        return wrapper

    return decorator


def retry_sync(
    max_retries: int = 3,
    delay: float = 1.0,
    exceptions: tuple = (Exception,),
):
    """Decorator for sync functions with exponential backoff."""

    def decorator(func: Callable[..., T]) -> Callable[..., T]:
        @wraps(func)
        def wrapper(*args: Any, **kwargs: Any) -> T:
            last_exc: Exception | None = None
            for attempt in range(max_retries + 1):
                try:
                    return func(*args, **kwargs)
                except exceptions as exc:
                    last_exc = exc
                    if attempt >= max_retries:
                        break
                    time.sleep(delay * (2**attempt))
            assert last_exc is not None
            raise last_exc

        return wrapper

    return decorator


def sanitize_token_symbol(text: str, max_len: int = 10) -> str:
    """Build a valid token symbol from arbitrary text."""
    cleaned = re.sub(r"[^A-Za-z0-9]", "", text.upper())
    if not cleaned:
        cleaned = "MEME"
    return cleaned[:max_len]


def sanitize_token_name(text: str, max_len: int = 32) -> str:
    """Build token name from tweet text."""
    name = re.sub(r"\s+", " ", text.strip())
    if not name:
        return "Meme Token"
    return name[:max_len]


def file_sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(8192), b""):
            h.update(chunk)
    return h.hexdigest()


def build_tweet_url(username: str, tweet_id: str) -> str:
    return f"https://x.com/{username}/status/{tweet_id}"
