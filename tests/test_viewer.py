"""The laptop app: it shows the robot's data, and lets nobody else use the way to the robot."""

import asyncio
import json
import subprocess
import sys

import pytest
from aiohttp import ClientSession, WSServerHandshakeError, web
from aiohttp.test_utils import TestClient, TestServer, unused_port
from yarl import URL

from field_radar.pages import WEB
from viewer import app as viewer


class Robot:
    """Sends updates the way the real one does: at most three that the page hasn't answered."""

    def __init__(self):
        self.sent = self.answered = 0
        self.requests = []

    async def live(self, request):
        socket = web.WebSocketResponse()
        await socket.prepare(request)
        slots = asyncio.Semaphore(3)

        async def push():
            while True:
                await slots.acquire()
                self.sent += 1
                await socket.send_json({"n": self.sent})

        pusher = asyncio.create_task(push())
        async for _ in socket:
            self.answered += 1
            slots.release()
        pusher.cancel()
        return socket

    async def api(self, request):
        self.requests.append((request.method, request.path_qs, request.content_type, await request.read()))
        if request.path == "/api/away":
            raise web.HTTPFound("http://example.com/")
        return web.json_response({"error": "No"}, status=418)

    def server(self):
        app = web.Application()
        app.router.add_get("/live", self.live)
        app.router.add_route("*", "/api/{path:.*}", self.api)
        return TestServer(app)


def with_viewer(test, robot=None):
    """Runs test(client, robot). Without a robot, nothing answers at its address."""

    async def go():
        server = robot and robot.server()
        if server:
            await server.start_server()
        url = URL.build(scheme="http", host="127.0.0.1", port=server.port if server else unused_port())
        try:
            async with TestClient(TestServer(viewer.create_app(url))) as client:
                await asyncio.wait_for(test(client), 30)
        finally:
            if server:
                await server.close()

    asyncio.run(go())


def test_updates_wait_for_the_page_to_answer():
    robot = Robot()

    async def test(client):
        async with client.ws_connect("/live") as page:
            assert [(await page.receive_json())["n"] for _ in range(3)] == [1, 2, 3]
            await asyncio.sleep(0.2)
            assert robot.sent == 3
            await page.send_str("")
            assert (await page.receive_json())["n"] == 4
            await asyncio.sleep(0.2)
            assert (robot.sent, robot.answered) == (4, 1)

    with_viewer(test, robot)


def test_requests_reach_the_robot_and_its_answer_comes_back():
    robot = Robot()

    async def test(client):
        response = await client.post("/api/roster?a=1", json={"red": [254]})
        assert (response.status, await response.json()) == (418, {"error": "No"})
        assert response.headers["Cache-Control"] == "no-cache"
        response = await client.get("/api/away", allow_redirects=False)
        assert response.status == 302

    with_viewer(test, robot)
    assert robot.requests[0] == ("POST", "/api/roster?a=1", "application/json", b'{"red": [254]}')


def test_the_page_opens_without_a_robot():
    async def test(client):
        assert await (await client.get("/")).read() == (WEB / "index.html").read_bytes()
        response = await client.get("/api/prematch")
        assert response.status == 502
        assert "Can't reach the robot" in (await response.json())["error"]
        with pytest.raises(WSServerHandshakeError):
            await client.ws_connect("/live")

    with_viewer(test)


@pytest.mark.parametrize(
    "headers",
    [
        {"Host": "evil.example"},
        {"Host": "127.0.0.1"},
        {"Origin": "http://evil.example"},
        {"Origin": "null"},
        {"Origin": "http://127.0.0.1:1"},
    ],
)
def test_other_websites_are_refused(headers):
    robot = Robot()

    async def test(client):
        for path in ("/", "/viewer", "/api/state"):
            assert (await client.get(path, headers=headers)).status == 403
        assert (await client.post("/api/roster", headers=headers)).status == 403
        with pytest.raises(WSServerHandshakeError) as refusal:
            await client.ws_connect("/live", headers=headers)
        assert refusal.value.status == 403

    with_viewer(test, robot)
    assert (robot.requests, robot.sent) == ([], 0)


def test_our_own_page_is_accepted():
    async def test(client):
        origin = f"http://127.0.0.1:{client.port}"
        assert (await client.post("/api/roster", headers={"Origin": origin})).status == 418

    with_viewer(test, Robot())


def test_the_page_can_be_installed():
    async def test(client):
        response = await client.get("/web/manifest.webmanifest")
        assert response.content_type == "application/manifest+json"
        for icon in json.loads(await response.text())["icons"]:
            assert (await client.get(icon["src"])).status == 200
        response = await client.get("/sw.js")
        assert response.content_type == "text/javascript"
        script = await response.text()
        assert "%" not in script.split("const offline")[0]
        saved = json.loads(script.split("const FILES = ")[1].splitlines()[0])
        assert {"/", "/web/app.js", "/web/scene.js", "/web/install.js"} <= set(saved)
        assert not any(path.startswith(("/api", "/live")) for path in saved)
        for path in saved:
            assert (await client.get(path)).status == 200, path

    with_viewer(test)


@pytest.mark.parametrize(
    "text, expected",
    [
        ("photonvision.local", "photonvision.local:5802"),
        (" http://10.12.34.11:5803/ ", "10.12.34.11:5803"),
        ("1234", "10.12.34.11:5802"),
        ("7", "10.0.7.11:5802"),
        ("10213", "10.102.13.11:5802"),
    ],
)
def test_addresses(text, expected):
    assert viewer.address(viewer.parse_robot(text)) == expected


@pytest.mark.parametrize("text", ["", "0", "99999", "a b", "robot/evil", "me@robot", "robot:0", "robot:99999", "-x"])
def test_bad_addresses(text):
    with pytest.raises(ValueError):
        viewer.parse_robot(text)


def test_the_address_is_remembered(monkeypatch, tmp_path):
    monkeypatch.setattr(viewer, "settings_file", lambda: tmp_path / "new" / "robot.txt")
    assert viewer.address(viewer.remembered()) == viewer.DEFAULT
    viewer.remember(viewer.parse_robot("1234"))
    assert viewer.address(viewer.remembered()) == "10.12.34.11:5802"


def test_a_running_copy_is_recognised():
    async def test(client):
        assert await asyncio.to_thread(viewer.running_copy, client.port) is not None

    with_viewer(test)
    assert viewer.running_copy(unused_port()) is None


def test_a_different_version_is_mentioned(capsys):
    async def older(_):
        return web.Response(text="older")

    async def go():
        app = web.Application()
        app.router.add_get("/", older)
        async with TestServer(app) as robot, ClientSession() as http:
            shown = viewer.Viewer(robot.make_url("/"))
            shown.http = http
            await shown.compare()

    asyncio.run(go())
    assert "different versions" in capsys.readouterr().out


def test_it_needs_none_of_the_robot_packages():
    code = "import sys, viewer.app; print([m for m in ('cv2', 'numpy', 'ntcore', 'onnxruntime') if m in sys.modules])"
    assert subprocess.run([sys.executable, "-c", code], capture_output=True, text=True).stdout.strip() == "[]"
