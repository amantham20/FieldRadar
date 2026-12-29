"""Serves the dashboard and streams the live picture to it."""

from __future__ import annotations

import asyncio
import json
import logging
from pathlib import Path

from aiohttp import WSMsgType, web

from .engine import Engine
from .roster import RosterError

log = logging.getLogger(__name__)

WEB = Path(__file__).parent / "web"
RATE = 20  # updates per second; about 0.2 Mbit/s of the 7 Mbit/s a robot may use
_IN_FLIGHT = 3  # updates on their way to a browser at once


async def _fresh(request: web.Request, response: web.StreamResponse) -> None:
    """Makes browsers check for a new version, so an update can't leave a mix of old and new."""
    response.headers.setdefault("Cache-Control", "no-cache")


async def _index(_: web.Request) -> web.FileResponse:
    return web.FileResponse(WEB / "index.html")


async def _live(request: web.Request) -> web.WebSocketResponse:
    engine: Engine = request.app["engine"]
    socket = web.WebSocketResponse(heartbeat=5, compress=True)
    await socket.prepare(request)
    # The browser answers every message. Without that, a slow link would fill up with old
    # positions, which would arrive seconds late and still look live.
    slots = asyncio.Semaphore(_IN_FLIGHT)

    async def push() -> None:
        await slots.acquire()
        await socket.send_json({"field": engine.field()})
        while not socket.closed:
            await slots.acquire()
            try:
                state = json.dumps(engine.snapshot(), separators=(",", ":"))
            except Exception:  # skip this one, and let the browser see that nothing is coming
                log.exception("Could not describe the current state")
                slots.release()
                await asyncio.sleep(1)
                continue
            await socket.send_str(state)
            await asyncio.sleep(1 / RATE)

    pusher = asyncio.create_task(push())
    try:
        async for message in socket:  # runs until the browser leaves
            if message.type == WSMsgType.ERROR:
                break
            slots.release()
    finally:
        pusher.cancel()
        await asyncio.gather(pusher, return_exceptions=True)
    return socket


async def _set_roster(request: web.Request) -> web.Response:
    if request.content_type != "application/json":
        return web.json_response({"error": "Send JSON"}, status=415)
    try:
        body = await request.json()
        if not isinstance(body, dict):
            raise RosterError("Expected red and blue team lists")
        request.app["engine"].set_teams(body)
    except (json.JSONDecodeError, UnicodeDecodeError):
        return web.json_response({"error": "That is not valid JSON"}, status=400)
    except RosterError as err:
        return web.json_response({"error": str(err)}, status=400)
    return web.json_response({"ok": True})


async def _state(request: web.Request) -> web.Response:
    return web.json_response(request.app["engine"].snapshot())


def create_app(engine: Engine) -> web.Application:
    app = web.Application()
    app["engine"] = engine
    app.on_response_prepare.append(_fresh)
    app.router.add_get("/", _index)
    app.router.add_get("/live", _live)
    app.router.add_get("/api/state", _state)
    app.router.add_post("/api/roster", _set_roster)
    app.router.add_static("/web", WEB)
    return app
