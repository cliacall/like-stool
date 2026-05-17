"""Load and validate application settings from environment variables."""

from __future__ import annotations

import os
from dataclasses import dataclass, field
from functools import lru_cache
from pathlib import Path
from typing import List

from dotenv import load_dotenv

# Load .env from project root (four_meme_bot/)
_PROJECT_ROOT = Path(__file__).resolve().parent.parent
load_dotenv(_PROJECT_ROOT / ".env")


def _env(key: str, default: str | None = None) -> str | None:
    return os.getenv(key, default)


def _env_int(key: str, default: int) -> int:
    raw = os.getenv(key)
    if raw is None or raw.strip() == "":
        return default
    return int(raw)


def _env_float(key: str, default: float) -> float:
    raw = os.getenv(key)
    if raw is None or raw.strip() == "":
        return default
    return float(raw)


def _env_bool(key: str, default: bool = False) -> bool:
    raw = os.getenv(key, "").strip().lower()
    if not raw:
        return default
    return raw in ("1", "true", "yes", "on")


def _parse_csv(value: str | None) -> List[str]:
    if not value:
        return []
    return [item.strip() for item in value.split(",") if item.strip()]


@dataclass
class Settings:
    """Central configuration object."""

    # Twitter (X) API
    x_api_bearer_token: str = ""
    x_api_key: str = ""
    x_api_secret: str = ""
    x_access_token: str = ""
    x_access_token_secret: str = ""

    # Telegram
    tg_bot_token: str = ""
    tg_chat_id: str = ""

    # Four Meme
    four_meme_api_key: str = ""
    four_meme_api_base_url: str = "https://four.meme/meme-api/v1"
    four_meme_wallet_private_key: str = ""
    four_meme_wallet_address: str = ""
    bsc_rpc_url: str = "https://bsc-dataseed.binance.org"
    four_meme_raised_amount: float = 24.0
    four_meme_token_label: str = "Meme"
    four_meme_buy_link_template: str = "https://four.meme/token/{token_address}"

    # System
    monitor_interval: int = 30
    default_delay_minutes: int = 5
    data_save_dir: Path = field(default_factory=lambda: _PROJECT_ROOT / "data")
    database_path: Path = field(default_factory=lambda: _PROJECT_ROOT / "bot.db")

    # Monitor targets
    monitor_accounts: List[str] = field(default_factory=list)
    mention_accounts: List[str] = field(default_factory=list)
    promo_hashtags: List[str] = field(default_factory=lambda: ["#FourMeme", "#BSC", "#Meme"])

    # Token defaults (can be overridden per task)
    default_token_name_prefix: str = ""
    default_token_symbol_prefix: str = ""

    # Concurrency & retry
    max_concurrent_requests: int = 3
    max_retries: int = 3
    retry_interval_seconds: int = 10

    # Logging
    log_level: str = "INFO"
    log_file: Path = field(default_factory=lambda: _PROJECT_ROOT / "logs" / "bot.log")

    @classmethod
    def from_env(cls) -> "Settings":
        data_dir = Path(_env("DATA_SAVE_DIR", str(_PROJECT_ROOT / "data")))
        db_path = Path(_env("DATABASE_PATH", str(_PROJECT_ROOT / "bot.db")))
        log_file = Path(_env("LOG_FILE", str(_PROJECT_ROOT / "logs" / "bot.log")))

        return cls(
            x_api_bearer_token=_env("X_API_BEARER_TOKEN", "") or "",
            x_api_key=_env("X_API_KEY", "") or "",
            x_api_secret=_env("X_API_SECRET", "") or "",
            x_access_token=_env("X_ACCESS_TOKEN", "") or "",
            x_access_token_secret=_env("X_ACCESS_TOKEN_SECRET", "") or "",
            tg_bot_token=_env("TG_BOT_TOKEN", "") or "",
            tg_chat_id=_env("TG_CHAT_ID", "") or "",
            four_meme_api_key=_env("FOUR_MEME_API_KEY", "") or "",
            four_meme_api_base_url=_env(
                "FOUR_MEME_API_BASE_URL", "https://four.meme/meme-api/v1"
            )
            or "https://four.meme/meme-api/v1",
            four_meme_wallet_private_key=_env("FOUR_MEME_WALLET_PRIVATE_KEY", "") or "",
            four_meme_wallet_address=_env("FOUR_MEME_WALLET_ADDRESS", "") or "",
            bsc_rpc_url=_env("BSC_RPC_URL", "https://bsc-dataseed.binance.org") or "",
            four_meme_raised_amount=_env_float("FOUR_MEME_RAISED_AMOUNT", 24.0),
            four_meme_token_label=_env("FOUR_MEME_TOKEN_LABEL", "Meme") or "Meme",
            four_meme_buy_link_template=_env(
                "FOUR_MEME_BUY_LINK_TEMPLATE",
                "https://four.meme/token/{token_address}",
            )
            or "https://four.meme/token/{token_address}",
            monitor_interval=_env_int("MONITOR_INTERVAL", 30),
            default_delay_minutes=_env_int("DEFAULT_DELAY_MINUTES", 5),
            data_save_dir=data_dir,
            database_path=db_path,
            monitor_accounts=_parse_csv(_env("MONITOR_ACCOUNTS")),
            mention_accounts=_parse_csv(_env("MENTION_ACCOUNTS")),
            promo_hashtags=_parse_csv(_env("PROMO_HASHTAGS", "#FourMeme,#BSC,#Meme")),
            default_token_name_prefix=_env("DEFAULT_TOKEN_NAME_PREFIX", "") or "",
            default_token_symbol_prefix=_env("DEFAULT_TOKEN_SYMBOL_PREFIX", "") or "",
            max_concurrent_requests=_env_int("MAX_CONCURRENT_REQUESTS", 3),
            max_retries=_env_int("MAX_RETRIES", 3),
            retry_interval_seconds=_env_int("RETRY_INTERVAL_SECONDS", 10),
            log_level=_env("LOG_LEVEL", "INFO") or "INFO",
            log_file=log_file,
        )

    def validate(self) -> List[str]:
        """Return list of missing required configuration keys."""
        errors: List[str] = []
        if not self.x_api_bearer_token and not (
            self.x_api_key and self.x_api_secret and self.x_access_token
        ):
            errors.append("Twitter: set X_API_BEARER_TOKEN or full OAuth1 credentials")
        if not self.tg_bot_token:
            errors.append("TG_BOT_TOKEN is required")
        if not self.tg_chat_id:
            errors.append("TG_CHAT_ID is required")
        if not self.four_meme_wallet_private_key:
            errors.append("FOUR_MEME_WALLET_PRIVATE_KEY is required for token creation")
        return errors

    def ensure_dirs(self) -> None:
        """Create required directories."""
        self.data_save_dir.mkdir(parents=True, exist_ok=True)
        (self.data_save_dir / "tweets").mkdir(parents=True, exist_ok=True)
        (self.data_save_dir / "images").mkdir(parents=True, exist_ok=True)
        self.log_file.parent.mkdir(parents=True, exist_ok=True)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    settings = Settings.from_env()
    settings.ensure_dirs()
    return settings
