#!/usr/bin/env python3
"""
Four Meme Auto Launch Bot - entry point.

Monitors Twitter accounts, schedules token launches on Four Meme,
posts promo tweets, and sends Telegram notifications.
"""

from __future__ import annotations

import asyncio
import json
import signal
import sys
from pathlib import Path

# Ensure project root is on sys.path
_ROOT = Path(__file__).resolve().parent
if str(_ROOT) not in sys.path:
    sys.path.insert(0, str(_ROOT))

from config.settings import get_settings
from core.four_meme_api import FourMemeAPIError, FourMemeClient
from core.task_scheduler import TaskScheduler
from core.telegram_bot import TelegramNotifier
from core.twitter_monitor import TwitterMonitor, TweetData
from database.db_manager import DatabaseManager
from database.models import TaskStatus
from utils.helpers import sanitize_token_name, sanitize_token_symbol
from utils.logger import audit, get_logger, setup_logging

logger = get_logger(__name__)


class FourMemeBot:
    """Orchestrates monitoring, scheduling, launching, and notifications."""

    def __init__(self) -> None:
        self.settings = get_settings()
        setup_logging(self.settings.log_level, self.settings.log_file)

        self.db = DatabaseManager(self.settings.database_path)
        self.twitter = TwitterMonitor(self.settings, self.db)
        self.four_meme = FourMemeClient(self.settings)
        self.scheduler = TaskScheduler(self.settings, self.db, self._execute_launch_task)
        self.telegram = TelegramNotifier(
            self.settings,
            self.db,
            scheduler=self.scheduler,
        )
        self._running = False
        self._monitor_task: asyncio.Task | None = None

    async def start(self) -> None:
        errors = self.settings.validate()
        if errors:
            for err in errors:
                logger.error("Config error: %s", err)
            raise RuntimeError("Invalid configuration: " + "; ".join(errors))

        if self.settings.monitor_accounts:
            self.db.seed_accounts(self.settings.monitor_accounts)

        await self.twitter.start()
        await self.telegram.start()
        self.scheduler.start()
        recovered = self.scheduler.recover_tasks()
        logger.info("Recovered %s tasks on startup", recovered)

        await self.telegram.notify_startup()
        self._running = True
        self._monitor_task = asyncio.create_task(self._monitor_loop())
        audit(logger, "bot_started", accounts=len(self.db.get_active_accounts()))

    async def stop(self) -> None:
        self._running = False
        if self._monitor_task:
            self._monitor_task.cancel()
            try:
                await self._monitor_task
            except asyncio.CancelledError:
                pass
        await self.telegram.notify_shutdown()
        await self.telegram.stop()
        await self.twitter.close()
        self.scheduler.shutdown(wait=False)
        audit(logger, "bot_stopped")

    async def _monitor_loop(self) -> None:
        while self._running:
            try:
                tweets = await self.twitter.poll_all_accounts()
                for tweet in tweets:
                    await self._on_new_tweet(tweet)
            except Exception as exc:
                logger.error("Monitor loop error: %s", exc, exc_info=True)
                await self.telegram.notify_error("monitor_loop", str(exc))
            await asyncio.sleep(self.settings.monitor_interval)

    async def _on_new_tweet(self, tweet: TweetData) -> None:
        """Save tweet, create delayed launch task, notify Telegram."""
        if not tweet.media_paths:
            logger.info("Skipping tweet %s: no downloadable images", tweet.tweet_id)
            return

        self.twitter.save_tweet_json(tweet)
        tweet_db_id = self.db.save_tweet(
            tweet_id=tweet.tweet_id,
            author_username=tweet.author_username,
            author_id=tweet.author_id,
            text=tweet.text,
            tweet_url=tweet.tweet_url,
            media_paths=tweet.media_paths,
        )

        name, symbol = TaskScheduler.derive_token_meta(
            tweet.text,
            self.settings.default_token_name_prefix,
            self.settings.default_token_symbol_prefix,
        )
        if not name:
            name = sanitize_token_name(tweet.text)
        if not symbol:
            symbol = sanitize_token_symbol(tweet.text)

        task_id = self.scheduler.schedule_task(
            tweet_db_id=tweet_db_id,
            token_name=name,
            token_symbol=symbol,
            delay_minutes=self.settings.default_delay_minutes,
        )

        photo = tweet.media_paths[0] if tweet.media_paths else None
        await self.telegram.notify_new_tweet(
            username=tweet.author_username,
            text=tweet.text,
            tweet_url=tweet.tweet_url,
            task_id=task_id,
            delay_minutes=self.settings.default_delay_minutes,
            photo_path=photo,
        )
        audit(
            logger,
            "tweet_detected",
            tweet_id=tweet.tweet_id,
            task_id=task_id,
            author=tweet.author_username,
        )

    async def _execute_launch_task(self, task_id: int) -> None:
        """Run Four Meme launch + promo tweet for a scheduled task."""
        task = self.db.get_task(task_id)
        if not task:
            raise ValueError(f"Task {task_id} not found")

        tweet = self.db.get_tweet_by_db_id(task.tweet_db_id)
        if not tweet:
            raise ValueError(f"Tweet record missing for task {task_id}")

        media_paths = json.loads(tweet.media_paths)
        image_path = Path(media_paths[0]) if media_paths else None
        if image_path is None or not image_path.exists():
            raise FourMemeAPIError("No valid image found for token launch")

        await self.telegram.send_message(
            f"⏳ Executing launch task <code>{task_id}</code> "
            f"({task.token_name} / ${task.token_symbol})"
        )

        loop = asyncio.get_running_loop()
        result = await loop.run_in_executor(
            None,
            lambda: self.four_meme.launch_token(
                name=task.token_name,
                symbol=task.token_symbol,
                description=tweet.text[:500],
                image_path=image_path,
                twitter_url=tweet.tweet_url,
                submit_chain=True,
            ),
        )

        token_address = result.token_address or "pending"
        buy_link = result.buy_link or self.settings.four_meme_buy_link_template.format(
            token_address=token_address
        )

        self.db.save_launch_record(
            task_id=task_id,
            token_address=result.token_address,
            tx_hash=result.tx_hash,
            block_number=result.block_number,
            buy_link=buy_link,
            promo_tweet_id=None,
            raw_response=result.raw,
        )

        await self.telegram.notify_launch_success(
            task_id=task_id,
            token_name=task.token_name,
            symbol=task.token_symbol,
            token_address=token_address,
            tx_hash=result.tx_hash or "n/a",
            buy_link=buy_link,
        )

        if result.token_address:
            promo_text = self.twitter.build_promo_text(
                token_name=task.token_name,
                token_symbol=task.token_symbol,
                token_address=result.token_address,
                buy_link=buy_link,
                source_username=tweet.author_username,
                source_tweet_url=tweet.tweet_url,
            )
            promo_id = await loop.run_in_executor(
                None,
                lambda: self.twitter.post_tweet_sync(promo_text, media_paths),
            )
            promo_url = f"https://x.com/i/status/{promo_id}"
            await self.telegram.notify_promo_tweet(promo_id, promo_url)
            audit(logger, "promo_tweet_posted", task_id=task_id, promo_id=promo_id)

        audit(
            logger,
            "launch_completed",
            task_id=task_id,
            tx=result.tx_hash,
            token=result.token_address,
        )


async def _async_main() -> None:
    bot = FourMemeBot()
    loop = asyncio.get_running_loop()
    stop_event = asyncio.Event()

    def _signal_handler() -> None:
        logger.info("Shutdown signal received")
        stop_event.set()

    for sig in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(sig, _signal_handler)
        except NotImplementedError:
            pass

    await bot.start()
    try:
        await stop_event.wait()
    finally:
        await bot.stop()


def main() -> None:
    try:
        asyncio.run(_async_main())
    except KeyboardInterrupt:
        logger.info("Interrupted by user")
    except Exception as exc:
        logger.critical("Fatal error: %s", exc, exc_info=True)
        sys.exit(1)


if __name__ == "__main__":
    main()
