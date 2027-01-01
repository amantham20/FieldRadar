"""Shows FieldRadar's dashboard on this computer.

Browsers only install pages that come from https or from the computer itself, and the robot is
neither. So this serves the page here, and passes everything live through from the robot.

    uv run python -m viewer                  asks for the robot's address
    uv run python -m viewer --team 1234      the coprocessor at 10.12.34.11
    uv run python -m viewer --robot 127.0.0.1:5802
"""

from __future__ import annotations

import argparse
import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import urllib.request
import webbrowser
from pathlib import Path

from aiohttp import ClientError, ClientSession, ClientTimeout, TCPConnector, WSMsgType, web
from yarl import URL

from field_radar.pages import WEB, add_pages

HERE = "127.0.0.1"
PORT = 5812  # always the same, because the browser keeps an installed app and its settings per port
ROBOT_PORT = 5802
DEFAULT = f"photonvision.local:{ROBOT_PORT}"
NAME = "fieldradar-viewer"
CONNECT = ClientTimeout(total=10, connect=3)
# About one connection, so they must not be passed on.
SKIPPED = {"connection", "content-encoding", "content-length", "date", "keep-alive", "server", "transfer-encoding"}


# The robot's address


def parse_robot(text: str) -> URL:
    """Takes an address, with or without a port, or a team number."""
    text = text.strip().removeprefix("http://").rstrip("/")
    if re.fullmatch(r"[0-9]+", text):
        team = int(text)
        if not 1 <= team <= 25599:
            raise ValueError(f"{text} is not a team number")
        text = f"10.{team // 100}.{team % 100}.11"  # where PhotonVision's guide puts the coprocessor
    found = re.fullmatch(r"([A-Za-z0-9](?:[A-Za-z0-9._-]*[A-Za-z0-9])?)(?::([0-9]{1,5}))?", text)
    port = int(found[2] or ROBOT_PORT) if found else 0
    if not 1 <= port <= 65535:
        raise ValueError(f"{text!r} is not an address. It should look like {DEFAULT} or 10.12.34.11")
    return URL.build(scheme="http", host=found[1], port=port)


def address(robot: URL) -> str:
    return f"{robot.host}:{robot.port}"


def settings_file() -> Path:
    if sys.platform == "win32":
        base = os.environ.get("APPDATA") or Path.home() / "AppData" / "Roaming"
    elif sys.platform == "darwin":
        base = Path.home() / "Library" / "Application Support"
    else:
        base = os.environ.get("XDG_CONFIG_HOME") or Path.home() / ".config"
    return Path(base) / "FieldRadar" / "robot.txt"


def remembered() -> URL:
    try:
        return parse_robot(settings_file().read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return parse_robot(DEFAULT)


def remember(robot: URL) -> None:
    try:
        settings_file().parent.mkdir(parents=True, exist_ok=True)
        settings_file().write_text(address(robot) + "\n", encoding="utf-8")
    except OSError as err:
        print(f"Could not save the robot's address: {err}")


def ask() -> URL:
    usual = remembered()
    if not (sys.stdin and sys.stdin.isatty()):
        return usual
    while True:
        try:
            answer = input(f"Robot's address or team number (Enter for {address(usual)}): ").strip()
            return parse_robot(answer) if answer else usual
        except EOFError:
            return usual
        except ValueError as err:
            print(err)


# The server


class Viewer:
    def __init__(self, robot: URL):
        self.robot = robot
        self.connected: bool | None = None
        self.http: ClientSession | None = None

    async def session(self, app: web.Application):
        async with ClientSession(timeout=CONNECT, connector=TCPConnector(limit=0, ttl_dns_cache=60)) as self.http:
            yield

    def note(self, connected: bool) -> bool:
        """Says so once when the connection comes or goes."""
        changed, self.connected = connected != self.connected, connected
        if changed:
            where = address(self.robot)
            print(f"Connected to {where}" if connected else f"Can't reach {where}. Still trying", flush=True)
        return changed

    async def compare(self) -> None:
        """The page comes from this app, so the robot may expect a newer or older one."""
        for path, name in (("/", "index.html"), ("/web/app.js", "app.js")):
            try:
                async with self.http.get(self.robot.with_path(path), allow_redirects=False) as response:
                    theirs = await response.read()
            except (ClientError, TimeoutError):
                return
            if theirs.replace(b"\r\n", b"\n") != (WEB / name).read_bytes().replace(b"\r\n", b"\n"):
                print(
                    "This app and the robot have different versions of FieldRadar. If something looks wrong,\n"
                    f"open {self.robot} instead, or get the app that matches the robot.",
                    flush=True,
                )
                return

    async def live(self, request: web.Request) -> web.StreamResponse:
        try:
            # Connected first, so that the page sees a refusal and tries again.
            robot = await self.http.ws_connect(self.robot.with_path("/live"), heartbeat=5, compress=15)
        except (ClientError, TimeoutError, OSError):
            self.note(False)
            raise web.HTTPBadGateway(text="The robot does not answer") from None
        async with robot:
            page = web.WebSocketResponse(heartbeat=5, compress=False)
            await page.prepare(request)
            checking = asyncio.create_task(self.compare()) if self.note(True) else None
            # Nothing is stored or answered here: the page's answers go back to the robot, which
            # waits for them, so a slow link still can't fill up with old positions.
            ways = [asyncio.create_task(pump(robot, page)), asyncio.create_task(pump(page, robot))]
            try:
                await asyncio.wait(ways, return_when=asyncio.FIRST_COMPLETED)
                if ways[0].done() and not ways[1].done():
                    self.note(False)
            finally:
                tasks = [*ways, checking] if checking else ways
                for task in tasks:
                    task.cancel()
                await asyncio.gather(*tasks, return_exceptions=True)
                await page.close()
        return page

    async def api(self, request: web.Request) -> web.Response:
        # Only the path is taken from the request, so nothing can be sent to another computer.
        path, query = request.rel_url.raw_path, request.rel_url.raw_query_string
        target = URL.build(
            scheme="http", host=self.robot.host, port=self.robot.port, path=path, query_string=query, encoded=True
        )
        headers = {k: v for k, v in request.headers.items() if k in ("Accept", "Content-Type")}
        try:
            async with self.http.request(
                request.method, target, headers=headers, data=await request.read() or None, allow_redirects=False
            ) as response:
                body = await response.read()
        except (ClientError, TimeoutError, OSError):
            return web.json_response({"error": f"Can't reach the robot at {address(self.robot)}"}, status=502)
        kept = {k: v for k, v in response.headers.items() if k.lower() not in SKIPPED}
        return web.Response(status=response.status, headers=kept, body=body)

    async def about(self, _: web.Request) -> web.Response:
        return web.json_response({"app": NAME, "robot": address(self.robot)})


async def pump(source, target) -> None:
    async for message in source:
        if message.type == WSMsgType.TEXT:
            await target.send_str(message.data)
        elif message.type == WSMsgType.BINARY:
            await target.send_bytes(message.data)
        else:
            break


@web.middleware
async def only_this_page(request: web.Request, handler) -> web.StreamResponse:
    """Any website can send requests to this computer, so refuse those not made by our own page.

    The host is checked too: a website can point its own name at 127.0.0.1.
    """
    port = request.transport.get_extra_info("sockname")[1]
    hosts = {f"{HERE}:{port}", f"localhost:{port}"}
    origin = request.headers.get("Origin")
    if request.host not in hosts or (origin is not None and origin != f"http://{request.host}"):
        raise web.HTTPForbidden(text="Open the dashboard from this computer")
    return await handler(request)


def create_app(robot: URL) -> web.Application:
    viewer = Viewer(robot)
    app = web.Application(middlewares=[only_this_page])
    app.cleanup_ctx.append(viewer.session)
    add_pages(app)
    app.router.add_get("/live", viewer.live)
    app.router.add_route("*", "/api/{path:.*}", viewer.api)
    app.router.add_get("/viewer", viewer.about)
    return app


# Starting


def running_copy(port: int) -> str | None:
    """The robot that a copy already running on this port shows, if there is one."""
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))
    try:
        with opener.open(f"http://{HERE}:{port}/viewer", timeout=2) as response:
            about = json.load(response)
        return about["robot"] if about["app"] == NAME else None
    except (OSError, ValueError, KeyError, TypeError):
        return None


def app_browser() -> str | None:
    """Chrome or Edge, which can show a page in a window of its own."""
    if sys.platform == "win32":
        folders = [os.environ.get(name) for name in ("ProgramFiles", "ProgramFiles(x86)", "LocalAppData")]
        programs = (r"Google\Chrome\Application\chrome.exe", r"Microsoft\Edge\Application\msedge.exe")
        places = [Path(folder, program) for program in programs for folder in folders if folder]
    elif sys.platform == "darwin":
        names = ("Google Chrome", "Microsoft Edge")
        places = [Path(f"/Applications/{name}.app/Contents/MacOS/{name}") for name in names]
    else:
        names = ("google-chrome", "google-chrome-stable", "chromium", "chromium-browser", "microsoft-edge")
        return next(filter(None, map(shutil.which, names)), None)
    return next((str(place) for place in places if place.is_file()), None)


def open_page(url: str) -> None:
    browser = app_browser()
    if browser:
        try:
            quiet = subprocess.DEVNULL
            subprocess.Popen([browser, f"--app={url}"], stdout=quiet, stderr=quiet, start_new_session=True)
            return
        except OSError:
            pass
    webbrowser.open(url)


async def serve(robot: URL, port: int, browser: bool) -> None:
    runner = web.AppRunner(create_app(robot), access_log=None, shutdown_timeout=1)
    await runner.setup()
    try:
        await web.TCPSite(runner, HERE, port).start()
        url = f"http://{HERE}:{port}"
        print(f"FieldRadar is at {url}, showing the robot at {address(robot)}")
        print("Keep this window open while you use it. To stop, close it or press Ctrl+C.", flush=True)
        if browser:
            await asyncio.to_thread(open_page, url)
        await asyncio.Event().wait()
    finally:
        await runner.cleanup()


def start(args: argparse.Namespace) -> str | None:
    """Runs until stopped. Returns what went wrong, if anything."""
    given = args.robot if args.team is None else str(args.team)
    try:
        given = parse_robot(given) if given is not None else None
    except ValueError as err:
        return str(err)

    showing = running_copy(args.port)
    if showing:
        if given and address(given) != showing:
            return f"FieldRadar is already running and shows {showing}. Close it first"
        print("FieldRadar is already running. Opening its page")
        if not args.no_browser:
            open_page(f"http://{HERE}:{args.port}")
        return None

    robot = given or ask()
    if robot.host in (HERE, "localhost") and robot.port == args.port:
        return "That is this app's own address, not the robot's"
    remember(robot)
    try:
        asyncio.run(serve(robot, args.port, not args.no_browser))
    except OSError as err:
        return f"Could not start on port {args.port}: {err.strerror or err}. Try another one with --port"
    return None


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="FieldRadar", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    which = parser.add_mutually_exclusive_group()
    which.add_argument("--robot", metavar="HOST[:PORT]", help=f"the coprocessor's address, such as {DEFAULT}")
    which.add_argument("--team", type=int, metavar="N", help="use 10.TE.AM.11, for this team number")
    parser.add_argument("--port", type=int, default=PORT, help=f"port on this computer (default: {PORT})")
    parser.add_argument("--no-browser", action="store_true", help="don't open the page")
    args = parser.parse_args()

    frozen = getattr(sys, "frozen", False)
    if frozen and sys.platform == "linux":
        # PyInstaller points this at its own libraries, which would break the browser.
        original = os.environ.pop("LD_LIBRARY_PATH_ORIG", None)
        os.environ.pop("LD_LIBRARY_PATH", None)
        if original:
            os.environ["LD_LIBRARY_PATH"] = original
    try:
        problem = start(args)
    except KeyboardInterrupt:
        return 0
    if problem:
        print(f"error: {problem}", file=sys.stderr)
        if frozen and sys.platform == "win32" and sys.stdin and sys.stdin.isatty():
            input("Press Enter to close")  # or the window would be gone before it is read
        return 1
    return 0
