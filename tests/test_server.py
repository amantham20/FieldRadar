"""The dashboard's side of the program, and the problems it reports to the pit crew."""

import asyncio
import gc
import json
import math
import re
from types import SimpleNamespace

import cv2
import ntcore
import numpy as np
import pytest
from aiohttp.test_utils import TestClient, TestServer
from photonlibpy.networktables.NTTopicSet import NTTopicSet
from photonlibpy.targeting.multiTargetPNPResult import MultiTargetPNPResult, PnpResult
from photonlibpy.targeting.photonPipelineResult import PhotonPipelineMetadata, PhotonPipelineResult
from photonlibpy.targeting.photonTrackedTarget import PhotonTrackedTarget
from photonlibpy.targeting.TargetCorner import TargetCorner
from wpimath.geometry import Rotation3d, Transform3d
from yarl import URL

from space_estimator import engine as engine_module
from space_estimator import photon
from space_estimator.config import Config, Mount, RobotCamera, TagCamera
from space_estimator.engine import Engine
from space_estimator.server import WEB, create_app

PATIENCE = 60  # seconds, because the computer may be busy
FULL, SMALL = (1280, 800), (640, 400)
TEAMS = {"red": [254, 1678, 971], "blue": [118, 148]}
VERSION = PhotonPipelineResult.photonStruct.MESSAGE_VERSION
A_ROBOT = PhotonTrackedTarget(
    minAreaRectCorners=[TargetCorner(u, v) for u, v in ((600, 490), (600, 470), (680, 470), (680, 490))],
    objDetectId=0,
    objDetectConf=0.9,
)

SNAPSHOT = {"t", "team", "units", "alliance", "match", "roster", "pose", "robots", "status"}
ROBOT = {"id", "alliance", "x", "y", "vx", "vy", "error", "age", "live", "team", "p", "how", "text"}


class Video:
    """Stands in for VideoStream, which has its own tests."""

    def __init__(self):
        self.size, self.running = None, True

    def alive(self):
        return self.running


class Match:
    """A robot in perfect order. Tests break one thing, let time pass, and look at the engine."""

    def __init__(self, nt, clock, data_dir):
        self.nt, self.clock = nt, clock
        self.name, self.sending, self.version = "front", True, VERSION
        self.calibrated_for, self.frame_size = FULL, FULL
        self.pose, self.tag_pose, self.robots = [4.0, 4.0, 0.0], None, []
        self._cameras, self._pose = {}, None
        cfg = Config(
            team=1234,
            pose_topic="/pose",
            data_dir=str(data_dir),
            robot_cameras=[RobotCamera("front", Mount(0.25, 0.0, 0.7, pitch=12.0), FULL)],
            tag_cameras=[TagCamera("tags", Mount(0.0, 0.0, 0.5))],
        )
        self.engine = Engine(cfg, nt)
        self.video = self.engine.cams[0].video = Video()
        self.engine.set_teams(TEAMS)

    def _camera(self, name):
        if name not in self._cameras:
            self._cameras[name] = NTTopicSet(self.nt.getTable("photonvision").getSubTable(name))
            self._cameras[name].updateEntries()
        return self._cameras[name]

    def _send(self, name, **result):
        moment = int(self.clock.time * 1e6)
        meta = PhotonPipelineMetadata(moment - 30_000, moment, 1, 0)
        data = PhotonPipelineResult.photonStruct.pack(PhotonPipelineResult(metadata=meta, **result)).getData()
        self._camera(name).rawBytesEntry.set(data, moment)

    def play(self, seconds, step=0.05):
        self.sources = []  # of our own position, as time passes
        for _ in range(round(seconds / step)):
            self.clock.time += step
            self._step()
            if self.engine.pose_source not in self.sources[-1:]:
                self.sources.append(self.engine.pose_source)
        return self.engine.snapshot()

    def _step(self):
        if self.pose is None:
            self._pose = None  # robot code stops, and its topic goes with it
        else:
            self._pose = self._pose or self.nt.getDoubleArrayTopic("/pose").publish()
            self._pose.set(self.pose, int(self.clock.time * 1e6))

        front = self._camera(self.name)
        matrix = []
        if self.calibrated_for:
            width, height = self.calibrated_for
            matrix = [0.714 * width, 0, width / 2, 0, 0.714 * width, height / 2, 0, 0, 1]
        front.cameraIntrinsicsPublisher.set(matrix)
        self.nt.getTopic(f"/photonvision/{self.name}/rawBytes").setProperty("message_uuid", self.version)
        if self.sending:
            self._send(self.name, targets=self.robots)

        seen = None
        if self.tag_pose:
            x, y, degrees = self.tag_pose
            best = Transform3d(x, y, 0.5, Rotation3d(0, 0, math.radians(degrees)))
            seen = MultiTargetPNPResult(PnpResult(best=best), [1, 2])
        self._send("tags", multitagResult=seen)

        self.engine.tick()
        width, height = self.frame_size
        jpeg = cv2.imencode(".jpg", np.zeros((height, width, 3), np.uint8))[1].tobytes()
        nobody = SimpleNamespace(read=lambda strip, teams: None)
        self.engine.read_frame(nobody, self.engine.cams[0], self.clock.time, jpeg)


@pytest.fixture
def clock(monkeypatch):
    clock = SimpleNamespace(time=100.0)
    for module in (photon, engine_module):
        monkeypatch.setattr(module, "now", lambda: clock.time)
    return clock


@pytest.fixture
def match(clock, tmp_path):
    gc.collect()  # see networktables() in test_photon.py
    nt = ntcore.NetworkTableInstance.create()
    nt.startLocal()
    yield Match(nt, clock, tmp_path / "data")
    ntcore.NetworkTableInstance.destroy(nt)


def browse(engine, visit):
    """Runs visit(client) against a real server on a free port."""

    async def run():
        async with TestClient(TestServer(create_app(engine))) as client:
            return await asyncio.wait_for(visit(client), PATIENCE)

    return asyncio.run(run())


def browser_json(text):
    """Like JSON.parse, which refuses the NaN and Infinity that Python lets through."""

    def refuse(word):
        raise AssertionError(f"{word} is not JSON")

    return json.loads(text, parse_constant=refuse)


def post(match, body, content_type="application/json"):
    async def visit(client):
        headers = {"Content-Type": content_type}
        async with client.post("/api/roster", data=body, headers=headers) as response:
            return response.status, await response.text()

    return browse(match.engine, visit)


# Pages


def test_the_page_and_everything_it_needs_is_served():
    files = [f for f in WEB.rglob("*") if f.is_file()]
    types = {".js": "text/javascript", ".css": "text/css", ".html": "text/html", ".svg": "image/svg+xml"}

    async def visit(client):
        async with client.get("/") as page:
            assert page.status == 200
            assert page.content_type == "text/html"
            assert page.headers["Cache-Control"] == "no-cache"
            assert await page.read() == (WEB / "index.html").read_bytes()
        for file in files:
            async with client.get(f"/web/{file.relative_to(WEB).as_posix()}") as response:
                assert response.status == 200, file
                assert response.headers["Cache-Control"] == "no-cache", file
                assert await response.read() == file.read_bytes(), file
                if file.suffix in types:
                    assert response.content_type == types[file.suffix], file

    browse(None, visit)


def test_the_page_works_without_the_internet():
    sources = [f for f in WEB.iterdir() if f.suffix in (".html", ".css", ".js")]
    text = "\n".join(f.read_text() for f in sources)
    needed = set(re.findall(r"/web/([\w./-]+\.\w+)", text))
    assert needed
    assert [name for name in needed if not (WEB / name).is_file()] == []
    assert re.findall(r"""(?:src|href)=["'](?:https?:)?//|(?:url\(|import\(|from\s)\s*["']?(?:https?:)?//""", text) == []


@pytest.mark.parametrize(
    "path",
    [
        "/web/../server.py",
        "/web/%2e%2e/server.py",
        "/web/..%2fserver.py",
        "/web/%2e%2e%2f%2e%2e%2fpyproject.toml",
        "/web/vendor/../../server.py",
        "/web/..%5cserver.py",
        "/web//etc/passwd",
        "/web/%2fetc%2fpasswd",
    ],
)
def test_files_outside_the_web_folder_are_refused(path):
    async def visit(client):
        url = URL(f"http://127.0.0.1:{client.port}{path}", encoded=True)  # sent exactly as written
        async with client.session.get(url) as response:
            return response.status

    assert browse(None, visit) in (403, 404)


# Live picture


@pytest.mark.parametrize("robots", [[], [A_ROBOT]], ids=["nobody in view", "one robot"])
def test_a_browser_gets_the_field_and_then_snapshots(match, robots):
    match.robots = robots
    match.play(1)

    async def visit(client):
        async with client.ws_connect("/live") as socket:
            messages = []
            for _ in range(8):
                messages.append(browser_json(await socket.receive_str()))
                await socket.send_str("")  # as app.js does
            return messages

    first, *snapshots = browse(match.engine, visit)
    assert first.keys() == {"field"}
    field = first["field"]
    assert field.keys() == {"length", "width", "tags", "cameras"}
    assert len(field["tags"]) == 32
    assert all(tag.keys() == {"id", "x", "y", "z", "h"} for tag in field["tags"])
    assert [camera.keys() for camera in field["cameras"]] == [{"x", "y", "yaw", "half"}]
    for state in snapshots:
        assert state.keys() == SNAPSHOT
        assert state["roster"] == {**TEAMS, "source": "manual"}
        assert state["pose"] == {"source": "code", "x": 4, "y": 4, "h": 0}
        assert state["status"].keys() == {"connected", "fps", "latency", "read_ms", "problems"}
        assert len(state["robots"]) == len(robots)
        for robot in state["robots"]:
            assert robot.keys() == ROBOT
            assert robot["alliance"] == "red"
            assert (robot["x"], robot["y"]) == pytest.approx((6.64, 4), abs=0.05)


def test_updates_wait_for_a_browser_that_falls_behind(match, monkeypatch):
    taken = []
    snapshot = match.engine.snapshot
    monkeypatch.setattr(match.engine, "snapshot", lambda: taken.append(1) or snapshot())

    async def visit(client):
        async with client.ws_connect("/live") as socket:
            for _ in range(3):
                await socket.receive_str()
            with pytest.raises(asyncio.TimeoutError):
                await socket.receive_str(timeout=0.5)
            assert len(taken) == 2  # so none are waiting to be sent, either
            await socket.send_str("")
            await socket.receive_str()

    browse(match.engine, visit)


def test_the_state_can_be_fetched_once(match):
    match.play(1)

    async def visit(client):
        async with client.get("/api/state") as response:
            return browser_json(await response.text())

    assert browse(match.engine, visit) == json.loads(json.dumps(match.engine.snapshot()))


@pytest.mark.parametrize("leave", ["closes the page", "loses the network"])
def test_a_browser_that_leaves_is_forgotten(match, leave):
    async def visit(client):
        before = asyncio.all_tasks()
        socket = await client.ws_connect("/live")
        for _ in range(3):
            await socket.receive_str()
        assert len(asyncio.all_tasks()) > len(before)
        if leave == "closes the page":
            await socket.close()
        else:
            socket._response.connection.transport.abort()
        while asyncio.all_tasks() - before:  # browse() gives up if this never ends
            await asyncio.sleep(0.01)

    browse(match.engine, visit)


# Entering teams


def test_typed_teams_are_used_and_saved(match):
    status, _ = post(match, '{"red": [1, 2, 3], "blue": [4, 5, 6]}')
    assert status == 200
    assert match.engine.snapshot()["roster"] == {"red": [1, 2, 3], "blue": [4, 5, 6], "source": "manual"}
    again = Engine(match.engine.cfg, match.nt)
    assert again.roster.teams == {"red": [1, 2, 3], "blue": [4, 5, 6]}


@pytest.mark.parametrize(
    "body, message",
    [
        pytest.param('{"red": [254', "not valid JSON", id="cut short"),
        pytest.param("", "not valid JSON", id="nothing"),
        pytest.param("[254, 1678]", "Expected red and blue team lists", id="a list"),
        pytest.param("null", "Expected red and blue team lists", id="null"),
        pytest.param('{"red": null}', "red should be a list of up to 4 team numbers", id="null teams"),
        pytest.param('{"blue": "254"}', "blue should be a list of up to 4 team numbers", id="text"),
        pytest.param('{"red": [1, 2, 3, 4, 5]}', "red should be a list of up to 4", id="five teams"),
        pytest.param('{"red": ["254"]}', "'254' is not a team number", id="number as text"),
        pytest.param('{"red": [null]}', "None is not a team number", id="null team"),
        pytest.param('{"red": [NaN]}', "nan is not a team number", id="not a number"),
        pytest.param('{"red": [254], "blue": [254]}', "Team 254 is listed twice", id="both alliances"),
        pytest.param(
            b'{"red": ["\xff"]}',
            "not valid JSON",
            id="not UTF-8",
        ),
    ],
)
def test_bad_teams_are_explained_and_change_nothing(match, body, message):
    status, text = post(match, body)
    assert status == 400, text
    assert message in browser_json(text)["error"]
    assert match.engine.roster.teams == TEAMS


@pytest.mark.parametrize("content_type", ["text/plain", "application/x-www-form-urlencoded"])
def test_only_json_is_accepted(match, content_type):
    # Other websites can send these types from a visitor's browser without asking.
    status, text = post(match, '{"red": [1]}', content_type)
    assert status == 415
    assert browser_json(text)["error"]
    assert match.engine.roster.teams == TEAMS


def test_teams_that_cannot_be_saved_are_still_used(match, tmp_path):
    (tmp_path / "file").touch()
    match.engine.roster._dir = tmp_path / "file"  # no folder can be made here
    match.engine.roster._typed_path = tmp_path / "file" / "roster.json"
    status, text = post(match, '{"red": [1], "blue": [2]}')
    assert status == 400
    assert "Using these teams, but a restart will lose them" in browser_json(text)["error"]
    assert match.engine.roster.teams == {"red": [1], "blue": [2]}


# Problems


def test_a_robot_in_order_has_no_problems(match):
    assert match.play(5)["status"]["problems"] == []


def test_without_a_connection_nothing_else_matters(match):
    match.nt.stopLocal()
    assert match.play(1)["status"]["problems"] == ["No connection to the robot at 10.12.34.2"]


PROBLEMS = [
    ({"name": "Arducam"}, 'PhotonVision has no camera named "front". It has: Arducam, tags'),
    ({"version": "0" * 32}, "PhotonVision and photonlibpy are different versions. Install matching ones"),
    ({"sending": False}, 'Camera "front" has stopped sending'),
    ({"calibrated_for": None}, '"front" is not calibrated, so distances are rough'),
    (
        {"calibrated_for": (640, 480)},
        '"front" is not running at 1280x800. Make PhotonVision and config.toml match',
    ),
    (
        {"frame_size": SMALL},
        'Video from "front" is shrunk to 640 px wide. Set its stream resolution to full in PhotonVision',
    ),
    ({"pose": None}, "Our own position is unknown, so robots are shown relative to us"),
]


@pytest.mark.parametrize("change, message", PROBLEMS)
def test_each_problem_is_reported_by_itself(match, change, message):
    for name, value in change.items():
        setattr(match, name, value)
    assert match.play(3)["status"]["problems"] == [message]


@pytest.mark.parametrize("change, message", PROBLEMS)
def test_each_problem_goes_away_once_fixed(match, change, message):
    working = {name: getattr(match, name) for name in change}
    for name, value in change.items():
        setattr(match, name, value)
    if message not in match.play(3)["status"]["problems"]:
        pytest.fail("it was not reported")
    for name, value in working.items():
        setattr(match, name, value)
    assert match.play(3)["status"]["problems"] == []


def test_missing_video_and_teams_are_reported(match):
    match.video.running = False
    match.engine.set_teams({})
    assert match.play(1)["status"]["problems"] == [
        "No video from \"front\", so team numbers can't be read",
        "No teams entered for this match",
    ]


# Our own position


def test_tags_take_over_when_robot_code_stops(match):
    assert match.play(1)["pose"]["source"] == "code"
    match.pose, match.tag_pose = None, (5.0, 3.0, 90.0)
    assert match.play(1)["pose"] == {"source": "tags", "x": 5, "y": 3, "h": 1.5708}
    match.tag_pose = None
    assert match.play(3)["pose"]["source"] == "none"


@pytest.mark.parametrize("before", [None, [4.0, 4.0, 0.0]], ids=["from the start", "after good poses"])
def test_tags_take_over_when_robot_code_sends_nonsense(match, before):
    match.pose = before
    match.play(1)
    match.pose, match.tag_pose = [math.nan, math.nan, math.nan], (5.0, 3.0, 0.0)
    assert match.play(3)["pose"] == {"source": "tags", "x": 5, "y": 3, "h": 0}


def test_a_parked_robot_keeps_a_fresh_pose_and_its_robots(match):
    match.robots = [A_ROBOT]
    [robot] = match.play(1)["robots"]
    [same] = match.play(5)["robots"]
    assert match.sources == ["code"]
    assert same["id"] == robot["id"]
    moment, pose = match.engine.history.latest()
    assert match.clock.time - moment < 0.15  # further from a camera frame than this, it isn't used
    assert pose == (4, 4, 0)
    match.pose = [4.5, 4.0, 0.0]
    assert match.play(0.05)["pose"]["x"] == 4.5


def test_visible_tags_are_trusted_over_a_pose_that_stopped_changing(match):
    match.tag_pose = (5.0, 3.0, 0.0)
    assert match.play(3)["pose"] == {"source": "tags", "x": 5, "y": 3, "h": 0}
    match.tag_pose = None
    assert match.play(3)["pose"] == {"source": "code", "x": 4, "y": 4, "h": 0}


def test_losing_sight_of_the_tags_does_not_lose_our_position(match):
    match.tag_pose = (4.0, 4.0, 0.0)
    match.play(3)
    match.tag_pose = None
    match.play(3, step=0.02)
    assert match.sources == ["tags", "code"]
