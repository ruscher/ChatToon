"""Rumble (SSE) and Odysee (commentron WS) connectors: parsing, URLs, local fakes only."""

import asyncio
import json

import pytest
from aiohttp import web

from chattoon.core.config import SourceConfig
from chattoon.core.streams.base import ConnectorContext
from chattoon.core.streams.manager import connector_class
from chattoon.core.streams.odysee import OdyseeConnector, parse_delta
from chattoon.core.streams.rumble import RumbleConnector, parse_message, stream_id_from_text
from chattoon.core.streams.urls import UrlError, detect

CLAIM = "a" * 40
LIVE_CLAIM = "b" * 40


def test_urls():
    assert detect("https://rumble.com/v123abc-live.html").platform == "rumble"
    assert detect("https://rumble.com/embed/v2abc").target.endswith("embed/v2abc")
    assert detect("meucanal", "rumble").target == "https://rumble.com/c/meucanal"
    assert detect("https://odysee.com/@canal:1").platform == "odysee"
    assert detect("https://odysee.com/@canal:1/live:2").kind == "video"
    assert detect("@canal", "odysee").target == "https://odysee.com/@canal"
    with pytest.raises(UrlError):
        detect("https://odysee.com/$/settings")
    with pytest.raises(UrlError):
        detect("https://rumble.com/login")


def test_registry():
    assert connector_class("rumble") is RumbleConnector
    assert connector_class("odysee") is OdyseeConnector


def test_rumble_stream_id_and_parse():
    assert stream_id_from_text("https://rumble.com/chat/popup/12345") == 12345
    assert stream_id_from_text('<iframe src="https://rumble.com/embed/v2abc/">') == int("2abc", 36)
    users = {"7": {"id": 7, "username": "Ana", "badges": ["moderator", "verified"]}}
    msg = parse_message({"id": 99, "user_id": 7, "text": " oi  mundo ", "time": 1700000000}, users)
    assert (msg.author, msg.text, msg.is_moderator, msg.is_verified) == ("Ana", "oi mundo", True, True)
    rant = parse_message({"id": 100, "user_id": 7, "text": "valeu",
                          "rant": {"amount": 5, "currency": "USD"}}, users)
    assert rant.is_paid and rant.superchat == "Rant USD 5" and rant.paid_kind == "rant"
    assert parse_message({"text": "sem id"}, users) is None


def test_odysee_parse_delta():
    msg = parse_delta({"comment": {"comment_id": "c1", "comment": "olá", "channel_name": "@bob",
                                   "channel_id": CLAIM, "timestamp": 1700000000, "support_amount": 2.5}})
    assert (msg.author, msg.text, msg.is_paid, msg.superchat) == ("bob", "olá", True, "2.5 LBC")
    assert parse_delta({"comment": {"comment": "sem id"}}) is None
    assert parse_delta({}) is None


async def _serve(app):
    runner = web.AppRunner(app)
    await runner.setup()
    site = web.TCPSite(runner, "127.0.0.1", 0)
    await site.start()
    return runner, runner.addresses[0][1]


def test_rumble_sse_session_skips_backlog():
    async def main():
        async def stream(request):
            resp = web.StreamResponse(headers={"Content-Type": "text/event-stream"})
            await resp.prepare(request)
            init = {"type": "init", "data": {"users": [{"id": 7, "username": "Ana"}],
                    "messages": [{"id": 1, "user_id": 7, "text": "antiga"}]}}
            new = {"type": "messages", "data": {"users": [],
                   "messages": [{"id": 2, "user_id": 7, "text": "nova"}]}}
            for event in (init, new):
                await resp.write(f"data: {json.dumps(event)}\n\n".encode())
            await resp.write_eof()
            return resp

        app = web.Application()
        app.router.add_get("/chat/api/chat/123/stream", stream)
        runner, port = await _serve(app)
        got, statuses = [], []
        ctx = ConnectorContext(extra={"rumble_chat_base": f"http://127.0.0.1:{port}/chat/api/chat"})
        source = SourceConfig(platform="rumble", target="https://rumble.com/chat/popup/123")
        connector = RumbleConnector(source, got.append, statuses.append, ctx)
        try:
            await asyncio.wait_for(connector.session(), 10)
        finally:
            await connector.close()
            await runner.cleanup()
        assert [m.text for m in got] == ["nova"]  # backlog skipped, dedup by id
        assert got[0].platform == "rumble"

    asyncio.run(main())


def test_odysee_ws_session():
    async def main():
        async def resolve(request):
            body = await request.json()
            uri = body["params"]["urls"][0]
            return web.json_response({"result": {uri: {"claim_id": CLAIM, "value_type": "channel",
                                                       "name": "@canal"}}})

        async def is_live(request):
            return web.json_response({"data": {"Live": True,
                                               "ActiveClaim": {"ClaimID": LIVE_CLAIM}}})

        async def socket(request):
            assert request.query["id"] == LIVE_CLAIM
            assert request.query["sub_category"] == "viewer"
            ws = web.WebSocketResponse()
            await ws.prepare(request)
            await ws.send_json({"type": "viewers", "data": {"connected": 3}})
            await ws.send_json({"type": "delta", "data": {"comment": {
                "comment_id": "c9", "comment": "oi odysee", "channel_name": "@ana",
                "channel_id": CLAIM, "timestamp": 1700000000}}})
            await ws.close()
            return ws

        app = web.Application()
        app.router.add_post("/proxy", resolve)
        app.router.add_get("/livestream/is_live", is_live)
        app.router.add_get("/ws/commentron", socket)
        runner, port = await _serve(app)
        got = []
        ctx = ConnectorContext(extra={
            "odysee_proxy_base": f"http://127.0.0.1:{port}/proxy",
            "odysee_live_base": f"http://127.0.0.1:{port}",
            "odysee_socket_url": f"ws://127.0.0.1:{port}/ws/commentron"})
        source = SourceConfig(platform="odysee", target="https://odysee.com/@canal")
        connector = OdyseeConnector(source, got.append, lambda s: None, ctx)
        try:
            with pytest.raises(Exception):  # socket closes -> TransientError for the supervisor
                await asyncio.wait_for(connector.session(), 10)
        finally:
            await connector.close()
            await runner.cleanup()
        assert [(m.author, m.text, m.platform) for m in got] == [("ana", "oi odysee", "odysee")]

    asyncio.run(main())
