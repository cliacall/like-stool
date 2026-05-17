"""Telegram bot: notifications and management commands."""

from __future__ import annotations

import asyncio
import logging
from typing import TYPE_CHECKING, Any, Callable, Dict, Optional

import aiohttp

from config.settings import Settings
from database.db_manager import DatabaseManager
from utils.validators import validate_task_id, validate_twitter_username

if TYPE_CHECKING:
    from core.task_scheduler import TaskScheduler

logger = logging.getLogger(__name__)

API_BASE = "https://api.telegram.org/bot{token}"


class TelegramNotifier:
    """Send messages and handle bot commands via long polling."""

    def __init__(
        self,
        settings: Settings,
        db: DatabaseManager,
        scheduler: Optional["TaskScheduler"] = None,
        on_accounts_changed: Optional[Callable[[], Any]] = None,
    ) -> None:
        self.settings = settings
        self.db = db
        self.scheduler = scheduler
        self.on_accounts_changed = on_accounts_changed
        self._session: Optional[aiohttp.ClientSession] = None
        self._offset = 0
        self._running = False
        self._poll_task: Optional[asyncio.Task] = None

    @property
    def _api(self) -> str:
        return API_BASE.format(token=self.settings.tg_bot_token)

    async def start(self) -> None:
        if self._session is None:
            self._session = aiohttp.ClientSession()
        self._running = True
        self._poll_task = asyncio.create_task(self._poll_loop())

    async def stop(self) -> None:
        self._running = False
        if self._poll_task:
            self._poll_task.cancel()
            try:
                await self._poll_task
            except asyncio.CancelledError:
                pass
        if self._session:
            await self._session.close()
            self._session = None

    async def send_message(
        self,
        text: str,
        chat_id: Optional[str] = None,
        parse_mode: str = "HTML",
        photo_path: Optional[str] = None,
    ) -> None:
        chat = chat_id or self.settings.tg_chat_id
        assert self._session is not None

        try:
            if photo_path:
                url = f"{self._api}/sendPhoto"
                with open(photo_path, "rb") as f:
                    form = aiohttp.FormData()
                    form.add_field("chat_id", chat)
                    form.add_field("caption", text[:1024])
                    form.add_field("parse_mode", parse_mode)
                    form.add_field("photo", f, filename="image.jpg")
                    async with self._session.post(url, data=form) as resp:
                        if resp.status != 200:
                            body = await resp.text()
                            logger.error("Telegram photo send failed: %s", body)
            else:
                url = f"{self._api}/sendMessage"
                payload = {
                    "chat_id": chat,
                    "text": text[:4096],
                    "parse_mode": parse_mode,
                    "disable_web_page_preview": False,
                }
                async with self._session.post(url, json=payload) as resp:
                    if resp.status != 200:
                        body = await resp.text()
                        logger.error("Telegram send failed: %s", body)
        except Exception as exc:
            logger.error("Telegram notification error: %s", exc)

    async def notify_startup(self) -> None:
        summary = self.db.get_status_summary()
        await self.send_message(
            "✅ <b>Four Meme Bot started</b>\n"
            f"Active accounts: {summary['active_accounts']}\n"
            f"Pending tasks: {summary['pending_tasks']}"
        )

    async def notify_shutdown(self) -> None:
        await self.send_message("⏹ <b>Four Meme Bot stopped</b>")

    async def notify_new_tweet(
        self,
        username: str,
        text: str,
        tweet_url: str,
        task_id: int,
        delay_minutes: int,
        photo_path: Optional[str] = None,
    ) -> None:
        msg = (
            f"🐦 <b>New tweet from @{username}</b>\n\n"
            f"{text[:500]}\n\n"
            f"<a href=\"{tweet_url}\">View tweet</a>\n\n"
            f"📋 Launch task <code>{task_id}</code> scheduled in "
            f"<b>{delay_minutes}</b> min"
        )
        await self.send_message(msg, photo_path=photo_path)

    async def notify_launch_success(
        self,
        task_id: int,
        token_name: str,
        symbol: str,
        token_address: str,
        tx_hash: str,
        buy_link: str,
    ) -> None:
        await self.send_message(
            f"🎉 <b>Token launched</b> (task {task_id})\n"
            f"Name: {token_name} (${symbol})\n"
            f"Address: <code>{token_address}</code>\n"
            f"TX: <code>{tx_hash}</code>\n"
            f"<a href=\"{buy_link}\">Buy on Four Meme</a>"
        )

    async def notify_promo_tweet(self, promo_tweet_id: str, tweet_url: str) -> None:
        await self.send_message(
            f"📣 <b>Promo tweet posted</b>\n"
            f"<a href=\"{tweet_url}\">View promo</a>\n"
            f"ID: <code>{promo_tweet_id}</code>"
        )

    async def notify_error(self, context: str, error: str) -> None:
        await self.send_message(f"⚠️ <b>Error</b> [{context}]\n<pre>{error[:3000]}</pre>")

    async def _poll_loop(self) -> None:
        assert self._session is not None
        while self._running:
            try:
                url = f"{self._api}/getUpdates"
                params = {"offset": self._offset, "timeout": 30}
                async with self._session.get(url, params=params, timeout=35) as resp:
                    data = await resp.json()
                for update in data.get("result", []):
                    self._offset = update["update_id"] + 1
                    message = update.get("message") or update.get("edited_message")
                    if message and str(message.get("chat", {}).get("id")) == str(
                        self.settings.tg_chat_id
                    ):
                        text = message.get("text", "")
                        if text.startswith("/"):
                            await self._handle_command(text.strip())
            except asyncio.CancelledError:
                break
            except Exception as exc:
                logger.debug("Telegram poll error: %s", exc)
                await asyncio.sleep(2)

    async def _handle_command(self, text: str) -> None:
        parts = text.split()
        cmd = parts[0].lower().split("@")[0]
        args = parts[1:]

        if cmd == "/status":
            s = self.db.get_status_summary()
            await self.send_message(
                "<b>System status</b>\n"
                f"Accounts: {s['active_accounts']}\n"
                f"Pending: {s['pending_tasks']}\n"
                f"Running: {s['running_tasks']}\n"
                f"Completed: {s['completed_tasks']}\n"
                f"Failed: {s['failed_tasks']}"
            )
        elif cmd == "/tasks":
            tasks = self.db.get_pending_tasks()
            if not tasks:
                await self.send_message("No pending tasks.")
                return
            lines = [
                f"#{t.id} {t.token_symbol} @ {t.execute_at} [{t.status.value}]"
                for t in tasks[:20]
            ]
            await self.send_message("<b>Pending tasks</b>\n" + "\n".join(lines))
        elif cmd == "/cancel" and args:
            tid = validate_task_id(args[0])
            if tid is None:
                await self.send_message("Invalid task ID.")
                return
            ok = self.scheduler.cancel_task(tid) if self.scheduler else self.db.cancel_task(tid)
            await self.send_message(
                f"Task {tid} cancelled." if ok else f"Could not cancel task {tid}."
            )
        elif cmd == "/add_account" and args:
            try:
                username = validate_twitter_username(args[0])
                self.db.add_monitor_account(username)
                if self.on_accounts_changed:
                    result = self.on_accounts_changed()
                    if asyncio.iscoroutine(result):
                        await result
                await self.send_message(f"Added monitor account @{username}")
            except ValueError as exc:
                await self.send_message(str(exc))
        elif cmd == "/remove_account" and args:
            try:
                username = validate_twitter_username(args[0])
                ok = self.db.remove_monitor_account(username)
                await self.send_message(
                    f"Removed @{username}" if ok else f"Account @{username} not found."
                )
            except ValueError as exc:
                await self.send_message(str(exc))
        elif cmd in ("/help", "/start"):
            await self.send_message(
                "<b>Commands</b>\n"
                "/status - system status\n"
                "/tasks - pending tasks\n"
                "/cancel &lt;id&gt; - cancel task\n"
                "/add_account &lt;user&gt; - add Twitter monitor\n"
                "/remove_account &lt;user&gt; - remove monitor"
            )
