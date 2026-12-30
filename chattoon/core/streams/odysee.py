"""Odysee live chat: the public commentron WebSocket (no login, read-only).

Odysee's own clients read a livestream chat from the commentron service over
``wss://sockety.odysee.tv/ws/commentron?id=<claim id>&category=<claim id>&sub_category=viewer``
(``viewer`` = read-only; ``commenter`` would need an account and is never used here).
Events: ``delta`` (new chat message, with optional LBC support amount), ``removed``
(moderation), ``viewers``/``pinned``/``setting`` (ignored). The claim id is resolved from
the pasted link through Odysee's public resolve proxy; a channel link is followed to its
current livestream through ``api.odysee.live`` (``waiting`` while offline). These are the
endpoints Odysee's open-source clients use, but they are not a documented public API:
support is "experimental" and a refusal is reported, never worked around.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time

import aiohttp

from ..messages import ChatMessage
from .base import Connector, FatalError, NotLive, ProbeResult, RateLimited, TransientError, retry_after

log = logging.getLogger(__name__)

PROXY_BASE = "https://api.na-backend.odysee.com/api/v1/proxy"
LIVE_BASE = "https://api.odysee.live"
SOCKET_URL = "wss://sockety.odysee.tv/ws/commentron"
_CLAIM_ID = re.compile(r"^[0-9a-f]{40}$")


def parse_delta(data: dict) -> ChatMessage | None:
    """commentron ``delta`` payload -> ChatMessage (tolerant field names)."""
    comment = data.get("comment") if isinstance(data, dict) else None
    if not isinstance(comment, dict):
        return None
    msg_id = comment.get("comment_id") or comment.get("id")
    if not msg_id:
        return None
    author = str(comment.get("channel_name") or "?").lstrip("@") or "?"
    try:
        support = float(comment.get("support_amount") or 0)
    except (TypeError, ValueError):
        support = 0.0
    when = comment.get("timestamp")
    try:
        timestamp = float(when) if when else time.time()
    except (TypeError, ValueError):
        timestamp = time.time()
    return ChatMessage(
        id=str(msg_id), author=author, author_id=str(comment.get("channel_id") or ""),
        text=" ".join(str(comment.get("comment") or "").split()), timestamp=timestamp,
        is_moderator=bool(comment.get("is_moderator")), is_owner=bool(comment.get("is_owner")),
        is_member=bool(comment.get("is_member") or comment.get("is_fiat")),
        event_type="paid" if support > 0 else "message",
        superchat=f"{support:g} LBC" if support > 0 else "",
        paid_kind="lbc" if support > 0 else "",
    )


class OdyseeConnector(Connector):
    platform = "odysee"
    label = "Odysee"
    support = "experimental"  # public commentron socket, not a documented API
    reconnect_when_ended = True  # a channel source waits for the next live

    def __init__(self, *args, **kw):
        super().__init__(*args, **kw)
        from .urls import detect

        detected = detect(self.source.target, "odysee")
        self.target = detected.target
        self.display = detected.display
        extra = self.ctx.extra
        self.proxy_base = extra.get("odysee_proxy_base", PROXY_BASE).rstrip("/")
        self.live_base = extra.get("odysee_live_base", LIVE_BASE).rstrip("/")
        self.socket_url = extra.get("odysee_socket_url", SOCKET_URL)
        self._session: aiohttp.ClientSession | None = None
        self._claim_id = ""

    async def _http(self) -> aiohttp.ClientSession:
        if self._session is None or self._session.closed:
            self._session = aiohttp.ClientSession(timeout=aiohttp.ClientTimeout(total=30),
                                                  headers={"User-Agent": self.ctx.user_agent})
        return self._session

    async def close(self) -> None:
        if self._session is not None and not self._session.closed:
            await self._session.close()

    async def _resolve(self) -> dict:
        """Pasted link -> claim dict (claim_id, value_type, signing channel…)."""
        http = await self._http()
        uri = "lbry://" + self.target.removeprefix("https://odysee.com/")
        async with http.post(f"{self.proxy_base}?m=resolve",
                             json={"method": "resolve", "params": {"urls": [uri]}}) as resp:
            if resp.status == 429:
                raise RateLimited("Odysee rate limit", retry_after(resp.headers, 60))
            if resp.status in (401, 403):
                raise FatalError("Odysee refused ChatToon's request; ChatToon does not try to "
                                 "get past that protection.", "blocked")
            if resp.status != 200:
                raise TransientError(f"Odysee resolve: HTTP {resp.status}")
            data = await resp.json(content_type=None)
        result = (data or {}).get("result") or {}
        claim = result.get(uri) or next(iter(result.values()), None)
        if not isinstance(claim, dict) or not _CLAIM_ID.match(str(claim.get("claim_id", ""))):
            raise FatalError("Odysee did not find that channel or live. Check the link.", "not-found")
        return claim

    async def _live_claim_id(self) -> str:
        claim = await self._resolve()
        if claim.get("value_type") != "channel":
            return str(claim["claim_id"])  # a live/video link: read its chat directly
        channel_id = str(claim["claim_id"])
        self.display = str(claim.get("name") or self.display)
        http = await self._http()
        async with http.get(f"{self.live_base}/livestream/is_live",
                            params={"channel_claim_id": channel_id}) as resp:
            if resp.status == 429:
                raise RateLimited("Odysee rate limit", retry_after(resp.headers, 60))
            if resp.status != 200:
                raise TransientError(f"Odysee is_live: HTTP {resp.status}")
            data = await resp.json(content_type=None)
        info = (data or {}).get("data") or {}
        live = info.get("Live") or info.get("live")
        active = info.get("ActiveClaim") or info.get("active_claim") or {}
        claim_id = ""
        if isinstance(active, dict):
            claim_id = str(active.get("ClaimID") or active.get("claim_id") or "")
        claim_id = claim_id or str(info.get("claim_id") or "")
        if not live or not _CLAIM_ID.match(claim_id):
            raise NotLive("That Odysee channel is not live right now.")
        return claim_id

    async def session(self) -> None:
        self._claim_id = await self._live_claim_id()
        http = await self._http()
        url = f"{self.socket_url}?id={self._claim_id}&category={self._claim_id}&sub_category=viewer"
        try:
            ws = await http.ws_connect(url, heartbeat=30, max_msg_size=1 << 20)
        except aiohttp.WSServerHandshakeError as e:
            if e.status in (401, 403):
                raise FatalError("Odysee refused the chat connection; ChatToon does not try to "
                                 "get past that protection.", "blocked") from None
            raise TransientError(f"Odysee chat handshake: HTTP {e.status}") from None
        try:
            self.connected(self.display)
            async for frame in ws:
                if frame.type != aiohttp.WSMsgType.TEXT:
                    continue
                try:
                    event = json.loads(frame.data)
                except ValueError:
                    continue
                if not isinstance(event, dict):
                    continue
                kind = event.get("type", "")
                data = event.get("data") if isinstance(event.get("data"), dict) else {}
                if kind == "delta":
                    msg = parse_delta(data)
                    if msg is not None:
                        msg.channel = self.display
                        self.emit(msg)
                elif kind == "removed":
                    comment = data.get("comment") if isinstance(data.get("comment"), dict) else {}
                    msg_id = comment.get("comment_id") or data.get("comment_id")
                    if msg_id:
                        self.retract(message_id=str(msg_id))
                # viewers / pinned / setting / livestream: nothing the avatar needs
            raise TransientError("Odysee chat connection closed")
        finally:
            await ws.close()

    async def probe(self) -> ProbeResult:
        try:
            await self._live_claim_id()
        except NotLive:
            return ProbeResult(True, "offline", channel=self.display)
        except (FatalError, RateLimited) as e:
            return ProbeResult(False, e.code, str(e))
        except (aiohttp.ClientError, OSError, asyncio.TimeoutError, TransientError) as e:
            return ProbeResult(False, "network", type(e).__name__)
        return ProbeResult(True, "live", channel=self.display)
