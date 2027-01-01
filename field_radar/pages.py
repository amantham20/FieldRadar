"""The dashboard's files. Served by the robot, and by the laptop app in viewer/, which needs only this."""

from __future__ import annotations

import hashlib
import json
from pathlib import Path

from aiohttp import web

WEB = Path(__file__).parent / "web"


async def _fresh(request: web.Request, response: web.StreamResponse) -> None:
    """Makes browsers check for a new version, so an update can't leave a mix of old and new."""
    response.headers.setdefault("Cache-Control", "no-cache")


async def _index(_: web.Request) -> web.FileResponse:
    return web.FileResponse(WEB / "index.html")


def _service_worker() -> str:
    """Names the offline copy after its contents, so any change to the files makes a new copy."""
    files = sorted(f for f in WEB.rglob("*") if f.is_file() and f.name != "sw.js" and "LICENSE" not in f.name)
    digest = hashlib.sha256()
    for file in files:
        digest.update(file.name.encode() + file.read_bytes())
    paths = ["/", *(f"/web/{f.relative_to(WEB).as_posix()}" for f in files if f.name != "index.html")]
    script = (WEB / "sw.js").read_text(encoding="utf-8")
    return script.replace("'%VERSION%'", json.dumps(digest.hexdigest()[:16])).replace("['%FILES%']", json.dumps(paths))


def add_pages(app: web.Application) -> None:
    worker = _service_worker()

    async def service_worker(_: web.Request) -> web.Response:
        return web.Response(text=worker, content_type="text/javascript")

    app.on_response_prepare.append(_fresh)
    app.router.add_get("/", _index)
    app.router.add_get("/sw.js", service_worker)  # from /web it could only control /web
    app.router.add_static("/web", WEB)
