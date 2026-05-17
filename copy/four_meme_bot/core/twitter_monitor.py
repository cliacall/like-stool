"""Twitter (X) API v2 monitor: fetch tweets and download media."""

from __future__ import annotations

import asyncio
import json
import logging
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Dict, List, Optional

import aiohttp
import requests
from requests_oauthlib import OAuth1

from config.settings import Settings
from database.db_manager import DatabaseManager
from utils.helpers import build_tweet_url, retry_async
from utils.validators import validate_image_file, validate_twitter_username

logger = logging.getLogger(__name__)

API_BASE = "https://api.twitter.com/2"


@dataclass
class TweetData:
    tweet_id: str
    author_username: str
    author_id: str
    text: str
    created_at: str
    tweet_url: str
    media_paths: List[str] = field(default_factory=list)
    has_media: bool = False


class TwitterMonitor:
    """Monitor Twitter accounts for new tweets with optional media."""

    def __init__(self, settings: Settings, db: DatabaseManager) -> None:
        self.settings = settings
        self.db = db
        self._semaphore = asyncio.Semaphore(settings.max_concurrent_requests)
        self._session: Optional[aiohttp.ClientSession] = None
        self._oauth1 = OAuth1(
            settings.x_api_key,
            settings.x_api_secret,
            settings.x_access_token,
            settings.x_access_token_secret,
        )

    async def start(self) -> None:
        if self._session is None:
            timeout = aiohttp.ClientTimeout(total=60)
            self._session = aiohttp.ClientSession(timeout=timeout)

    async def close(self) -> None:
        if self._session:
            await self._session.close()
            self._session = None

    def _headers(self) -> Dict[str, str]:
        return {"Authorization": f"Bearer {self.settings.x_api_bearer_token}"}

    @retry_async(max_retries=3, delay=2.0, exceptions=(aiohttp.ClientError, asyncio.TimeoutError))
    async def _get_json(self, url: str, params: Optional[Dict[str, Any]] = None) -> Dict[str, Any]:
        assert self._session is not None
        async with self._semaphore:
            async with self._session.get(url, headers=self._headers(), params=params) as resp:
                if resp.status == 429:
                    retry_after = int(resp.headers.get("Retry-After", "60"))
                    logger.warning("Twitter rate limit, sleeping %ss", retry_after)
                    await asyncio.sleep(retry_after)
                    raise aiohttp.ClientError("Rate limited")
                resp.raise_for_status()
                return await resp.json()

    async def resolve_user_id(self, username: str) -> str:
        username = validate_twitter_username(username)
        url = f"{API_BASE}/users/by/username/{username}"
        data = await self._get_json(url, {"user.fields": "id,username"})
        user = data.get("data")
        if not user:
            raise ValueError(f"Twitter user not found: {username}")
        return str(user["id"])

    async def fetch_new_tweets(self, username: str, since_id: Optional[str] = None) -> List[TweetData]:
        """Fetch tweets newer than since_id for a user."""
        username = validate_twitter_username(username)
        user_id = await self.resolve_user_id(username)

        params: Dict[str, Any] = {
            "max_results": 10,
            "tweet.fields": "created_at,attachments,author_id",
            "expansions": "attachments.media_keys,author_id",
            "media.fields": "url,preview_image_url,type",
            "user.fields": "username",
        }
        if since_id:
            params["since_id"] = since_id

        url = f"{API_BASE}/users/{user_id}/tweets"
        payload = await self._get_json(url, params)

        tweets_raw = payload.get("data", [])
        if not tweets_raw:
            return []

        includes = payload.get("includes", {})
        media_map = {m["media_key"]: m for m in includes.get("media", [])}
        users = {u["id"]: u for u in includes.get("users", [])}

        results: List[TweetData] = []
        for tw in reversed(tweets_raw):
            tweet_id = tw["id"]
            if self.db.tweet_exists(tweet_id):
                continue

            author = users.get(tw.get("author_id", user_id), {"username": username})
            author_name = author.get("username", username)
            media_paths: List[str] = []
            attachments = tw.get("attachments", {})
            media_keys = attachments.get("media_keys", [])
            has_media = bool(media_keys)

            for key in media_keys:
                media = media_map.get(key)
                if not media:
                    continue
                media_url = media.get("url") or media.get("preview_image_url")
                if media_url and media.get("type") in ("photo", "animated_gif"):
                    path = await self._download_media(tweet_id, media_url, len(media_paths))
                    if path:
                        media_paths.append(path)

            tweet = TweetData(
                tweet_id=tweet_id,
                author_username=author_name,
                author_id=str(tw.get("author_id", user_id)),
                text=tw.get("text", ""),
                created_at=tw.get("created_at", ""),
                tweet_url=build_tweet_url(author_name, tweet_id),
                media_paths=media_paths,
                has_media=has_media,
            )
            results.append(tweet)

        return results

    async def _download_media(self, tweet_id: str, url: str, index: int) -> Optional[str]:
        assert self._session is not None
        save_dir = self.settings.data_save_dir / "images" / tweet_id
        save_dir.mkdir(parents=True, exist_ok=True)
        ext = ".jpg"
        if ".png" in url:
            ext = ".png"
        elif ".gif" in url:
            ext = ".gif"
        dest = save_dir / f"media_{index}{ext}"

        try:
            async with self._semaphore:
                async with self._session.get(url) as resp:
                    resp.raise_for_status()
                    content = await resp.read()
            dest.write_bytes(content)
            if validate_image_file(dest):
                return str(dest)
            dest.unlink(missing_ok=True)
        except Exception as exc:
            logger.error("Failed to download media %s: %s", url, exc)
        return None

    def save_tweet_json(self, tweet: TweetData) -> Path:
        save_dir = self.settings.data_save_dir / "tweets"
        save_dir.mkdir(parents=True, exist_ok=True)
        path = save_dir / f"{tweet.tweet_id}.json"
        path.write_text(
            json.dumps(
                {
                    "tweet_id": tweet.tweet_id,
                    "author_username": tweet.author_username,
                    "author_id": tweet.author_id,
                    "text": tweet.text,
                    "created_at": tweet.created_at,
                    "tweet_url": tweet.tweet_url,
                    "media_paths": tweet.media_paths,
                },
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        return path

    async def poll_all_accounts(self) -> List[TweetData]:
        """Poll every active monitor account."""
        accounts = self.db.get_active_accounts()
        all_tweets: List[TweetData] = []

        for account in accounts:
            try:
                tweets = await self.fetch_new_tweets(account.username, account.last_tweet_id)
                if tweets:
                    latest_id = max(t.tweet_id for t in tweets)
                    self.db.update_account_last_tweet(
                        account.username, latest_id, account.user_id
                    )
                all_tweets.extend(tweets)
            except Exception as exc:
                logger.error("Error polling @%s: %s", account.username, exc, exc_info=True)
                self.db.log_system("ERROR", f"Poll failed for @{account.username}", {"error": str(exc)})

        return all_tweets

    def post_tweet_sync(self, text: str, media_paths: Optional[List[str]] = None) -> str:
        """Publish a promotional tweet (sync, uses OAuth1)."""
        media_ids: List[str] = []
        if media_paths:
            for path in media_paths[:4]:
                mid = self._upload_media(path)
                if mid:
                    media_ids.append(mid)

        payload: Dict[str, Any] = {"text": text[:280]}
        if media_ids:
            payload["media"] = {"media_ids": media_ids}

        resp = requests.post(
            f"{API_BASE}/tweets",
            auth=self._oauth1,
            json=payload,
            timeout=30,
        )
        if resp.status_code == 429:
            raise RuntimeError("Twitter rate limit on post")
        resp.raise_for_status()
        data = resp.json()
        return str(data["data"]["id"])

    def _upload_media(self, file_path: str) -> Optional[str]:
        """Upload media via v1.1 API (required for media attach)."""
        url = "https://upload.twitter.com/1.1/media/upload.json"
        with open(file_path, "rb") as f:
            resp = requests.post(
                url,
                auth=self._oauth1,
                files={"media": f},
                timeout=60,
            )
        if resp.status_code != 200:
            logger.error("Media upload failed: %s", resp.text)
            return None
        return str(resp.json().get("media_id_string"))

    def build_promo_text(
        self,
        token_name: str,
        token_symbol: str,
        token_address: str,
        buy_link: str,
        source_username: str,
        source_tweet_url: str,
    ) -> str:
        mentions = " ".join(f"@{u}" for u in self.settings.mention_accounts)
        hashtags = " ".join(self.settings.promo_hashtags)
        lines = [
            f"🚀 New token launched: {token_name} (${token_symbol})",
            f"Contract: {token_address}",
            f"Buy: {buy_link}",
            f"Inspired by @{source_username}",
            source_tweet_url,
        ]
        if mentions:
            lines.append(mentions)
        if hashtags:
            lines.append(hashtags)
        text = "\n".join(lines)
        return text[:280]
