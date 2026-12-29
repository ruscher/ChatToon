"""Rumble live chat: the public SSE feed the watch page itself reads (unofficial, no login).

EXPERIMENTAL and UNOFFICIAL. Rumble's documented Live Stream API needs the streamer's own
API key and only covers their own channel; reading a public live chat as a guest is what
rumble.com's own page does over Server-Sent Events:
``GET https://web7.rumble.com/chat/api/chat/<stream id>/stream``. The first event is
``init`` (users, channels, message backlog), later ``messages`` events carry new chat
lines, ``delete_messages`` carries moderation removals, and HTTP 204 means the chat is
over. No login, read-only: ChatToon never sends, deletes or moderates anything, and never
tries to get past a challenge — when Rumble refuses, the source stops and says why.

The stream id comes from the pasted live link: an embed/chat-popup link carries it
directly, a watch link is resolved through Rumble's public oEmbed endpoint. A bare
channel link cannot be followed to "the current live" without scraping, so the streamer
pastes the live's own link (the error says so).
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
from urllib.parse import quote

import aiohttp

from ..messages import ChatMessage
from .base import Connector, FatalError, ProbeResult, RateLimited, TransientError, retry_after

log = logging.getLogger(__name__)

RUMBLE_BASE = "https://rumble.com"
CHAT_BASE = "https://web7.rumble.com/chat/api/chat"
READ_TIMEOUT = 90.0  # SSE silence before treating the connection as dropped (reconnect)
_EMBED = re.compile(r"embed/v([0-9a-z]+)", re.I)
_POPUP = re.compile(r"chat/popup/(\d+)")


def stream_id_from_text(text: str) -> int | None:
    """Numeric stream id from an embed (base 36) or chat-popup (base 10) link."""
    match = _POPUP.search(text or "")
    if match:
        return int(match.group(1))
    match = _EMBED.search(text or "")
    if match:
        try:
            return int(match.group(1), 36)
        except ValueError:
            return None
    return None


def _badges(user: dict) -> dict[str, bool]:
    raw = user.get("badges") or []
    kinds = set()
    if isinstance(raw, dict):
        kinds = {str(k).lower() for k in raw}
    elif isinstance(raw, list):
        for badge in raw:
            kinds.add(str(badge.get("slug") or badge.get("type") or badge).lower()
                      if isinstance(badge, dict) else str(badge).lower())
    return {"is_owner": bool(kinds & {"admin", "owner", "streamer"}),
            "is_moderator": "moderator" in kinds,
            "is_member": bool(kinds & {"recurring_subscription", "locals", "premium", "subscriber"}),
            "is_verified": "verified" in kinds}


def parse_message(data: dict, users: dict) -> ChatMessage | None:
    """One SSE message object -> ChatMessage (tolerant: fields vary between events)."""
    if not isinstance(data, dict) or data.get("id") is None:
        return None
    user_id = str(data.get("user_id") or data.get("channel_id") or "")
    user = users.get(user_id) or {}
    text = " ".join(str(data.get("text") or data.get("message") or "").split())
    rant = data.get("rant") if isinstance(data.get("rant"), dict) else None
    label = ""
    if rant:
        amount = rant.get("amount") or rant.get("price") or ""
        currency = str(rant.get("currency") or "USD")
        label = f"Rant {currency} {amount}".strip() if amount else "Rant"
    when = data.get("time") or data.get("created_at") or data.get("timestamp")
    try:
        timestamp = float(when) if when else time.time()
        if timestamp > 1e12:  # milliseconds
            timestamp /= 1000.0
    except (TypeError, ValueError):
        timestamp = time.time()
    return ChatMessage(
        id=str(data["id"]), author=str(user.get("username") or data.get("username") or "?"),
        author_id=user_id, text=text, timestamp=timestamp,
        event_type="paid" if rant else "message", superchat=label,
        paid_kind="rant" if rant else "", **_badges(user if isinstance(user, dict) else {}),
    )


class RumbleConnector(Connector):
    platform = "rumble"
    label = "Rumble"
    support = "experimental"  # unofficial guest SSE feed; may change without notice

    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        from .urls import detect

        self.target = detect(self.source.target, "rumble").target
        extra = self.ctx.extra
        self.rumble_base = extra.get("rumble_base", RUMBLE_BASE).rstrip("/")
        self.chat_base = extra.get("rumble_chat_base", CHAT_BASE).rstrip("/")
        self.read_timeout = float(extra.get("rumble_read_timeout", READ_TIMEOUT))
        self._session: aiohttp.ClientSession | None = None
        self._stream_id: int | None = stream_id_from_text(self.target)
        self._users: dict[str, dict] = {}
        self.display = self.source.label or "Rumble"

    async def _http(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(
                timeout=aiohttp.ClientTimeout(total=None, sock_connect=15, sock_read=self.read_timeout),
                headers={"User-Agent": self.ctx.user_agent})
        return self._session

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()

    async def _resolve_stream_id(self) -> int:
        if self._stream_id:
            return self._stream_id
        http = await self._http()
        url = f"{self.rumble_base}/api/Media/oembed.json?url={quote(self.target, safe='')}"
        async with http.get(url, headers={"Accept": "application/json"}) as resp:
            if resp.status == 404:
                raise FatalError("Rumble did not find that live. Paste the link of the live itself "
                                 "(rumble.com/…), not only the channel.", "not-found")
            if resp.status == 429:
                raise RateLimited("rumble.com rate limit", retry_after(resp.headers, 60))
            if resp.status in (401, 403):
                raise FatalError("rumble.com refused ChatToon's request; ChatToon does not try to "
                                 "get past that protection.", "blocked")
            if resp.status != 200:
                raise TransientError(f"Rumble oEmbed: HTTP {resp.status}")
            data = await resp.json(content_type=None)
        stream_id = stream_id_from_text(str((data or {}).get("html", "")))
        if not stream_id:
            raise FatalError("That Rumble link has no live chat. Paste the link of the live itself "
                             "(rumble.com/…) while it is on air.", "no-chat")
        self._stream_id = stream_id
        if isinstance(data, dict) and data.get("author_name"):
            self.display = str(data["author_name"])
        return stream_id

    def _handle_event(self, event: dict, backlog: bool) -> None:
        kind = event.get("type", "")
        data = event.get("data") if isinstance(event.get("data"), dict) else {}
        for user in data.get("users") or []:
            if isinstance(user, dict) and user.get("id") is not None:
                self._users[str(user["id"])] = user
        if kind in ("init", "messages"):
            for raw in data.get("messages") or []:
                msg = parse_message(raw, self._users)
                if msg is None:
                    continue
                if backlog and self.ctx.skip_backlog:
                    self.remember(msg.id)
                else:
                    msg.channel = self.display
                    self.emit(msg)
        elif kind in ("delete_messages", "delete_non_rant_messages"):
            for message_id in data.get("message_ids") or []:
                self.retract(message_id=str(message_id))
        # pin_message and anything else: nothing the avatar needs

    async def session(self) -> None:
        stream_id = await self._resolve_stream_id()
        http = await self._http()
        url = f"{self.chat_base}/{stream_id}/stream"
        async with http.get(url, headers={"Accept": "text/event-stream"}) as resp:
            if resp.status == 204:
                return  # chat is over: the live ended
            if resp.status == 404:
                raise FatalError("Rumble chat not found for that live (it may have ended).", "not-found")
            if resp.status == 429:
                raise RateLimited("Rumble chat rate limit", retry_after(resp.headers, 60))
            if resp.status in (401, 403):
                raise FatalError("Rumble refused the chat connection; ChatToon does not try to "
                                 "get past that protection.", "blocked")
            if resp.status != 200:
                raise TransientError(f"Rumble chat: HTTP {resp.status}")
            self.connected(self.display)
            first = True
            buffer: list[str] = []
            async for raw_line in resp.content:
                line = raw_line.decode("utf-8", "replace").rstrip("\r\n")
                if line.startswith(":"):
                    continue  # SSE comment / keepalive
                if line.startswith("data:"):
                    buffer.append(line[5:].lstrip())
                    continue
                if line == "" and buffer:
                    payload, buffer = "\n".join(buffer), []
                    try:
                        event = json.loads(payload)
                    except ValueError:
                        continue
                    if isinstance(event, dict):
                        self._handle_event(event, backlog=first and event.get("type") == "init")
                        first = False
            # stream closed by the server: chat over (a drop is retried by the supervisor
            # only when it raises; a clean close after init means the live ended)
            return

    async def probe(self) -> ProbeResult:
        try:
            await self._resolve_stream_id()
        except (FatalError, RateLimited) as e:
            return ProbeResult(False, e.code, str(e))
        except (aiohttp.ClientError, OSError, asyncio.TimeoutError, TransientError) as e:
            return ProbeResult(False, "network", type(e).__name__)
        return ProbeResult(True, "ready", "Live chat found; messages are read when the source starts.",
                           self.display)
