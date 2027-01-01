"""Everything that touches NetworkTables or PhotonLib lives here.

PhotonLib and PhotonVision must be the same release: the message format carries a version id,
which is checked before decoding.
"""

from __future__ import annotations

import math
import struct
from collections import deque
from dataclasses import dataclass

import ntcore
import numpy as np
from photonlibpy.packet import Packet
from photonlibpy.targeting.photonPipelineResult import PhotonPipelineResult
from robotpy_apriltag import AprilTagField, AprilTagFieldLayout
from wpimath.geometry import (
    Pose2d,
    Pose3d,
    Rotation2d,
    Rotation3d,
    Transform3d,
    Translation3d,
)

from .config import Config, Mount, RobotCamera
from .geometry import Lens

_VERSION = PhotonPipelineResult.photonStruct.MESSAGE_VERSION
_FAST = ntcore.PubSubOptions(periodic=0.01, sendAll=True, keepDuplicates=True, pollStorage=20)
_MAX_AMBIGUITY = 0.2  # single-tag poses above this are often mirrored
_CLOCK_WINDOW = 30.0  # seconds over which clock drift is measured
_STOPPING = 1.0  # seconds after which a robot that was moving can be taken to have stopped
_ENABLED, _STOPPED, _FMS_ATTACHED, _DS_ATTACHED = 0x01, 0x08, 0x10, 0x20  # bits in FMSControlData
_REPORT_AGE = 2.0  # seconds without an update before robot code's checks count as old


def now() -> float:
    """Seconds on the clock used by every timestamp in this program."""
    return ntcore._now() / 1e6


class _Clock:
    """Keeps another computer's timestamps in step with ours.

    NetworkTables compares clocks once, when it connects, and never corrects for drift. The
    quickest recent message shows how far apart they are now.
    """

    def __init__(self) -> None:
        self._delays: deque[tuple[float, float]] = deque()  # increasing, so the first is least

    def correct(self, sent: float) -> float:
        moment = now()
        delay = moment - sent
        while self._delays and self._delays[-1][1] >= delay:
            self._delays.pop()
        self._delays.append((moment, delay))
        while moment - self._delays[0][0] > _CLOCK_WINDOW:
            self._delays.popleft()
        return sent + self._delays[0][1]


@dataclass
class Detection:
    box: tuple[float, float, float, float]
    alliance: str | None
    confidence: float


@dataclass
class Frame:
    captured: float
    published: float
    detections: list[Detection]


class PhotonFeed:
    """Results from one PhotonVision camera."""

    def __init__(self, nt: ntcore.NetworkTableInstance, name: str):
        self.name = name
        self._nt = nt
        table = nt.getTable("photonvision").getSubTable(name)
        self._topic = table.getRawTopic("rawBytes")
        self._sub = self._topic.subscribe(
            f"photonstruct:PhotonPipelineResult:{_VERSION}", b"", _FAST
        )
        self._matrix = table.getDoubleArrayTopic("cameraIntrinsics").subscribe([])
        self._distortion = table.getDoubleArrayTopic("cameraDistortion").subscribe([])
        # Clients are only told about topics they ask for. This lets us name the other cameras.
        self._names = ntcore.MultiSubscriber(
            nt, ["/photonvision/"], ntcore.PubSubOptions(topicsOnly=True)
        )
        self._clock = _Clock()
        self._calibration: tuple = ()
        self._lens: Lens | None = None
        self.last_result = -math.inf
        self.latency = 0.0
        self.fps = 0.0

    def poll(self) -> list[PhotonPipelineResult]:
        """New results, oldest first."""
        messages = self._sub.readQueue()
        if not messages or self.version_mismatch():
            return []
        results = []
        for message in messages:
            if not message.value:
                continue
            result = PhotonPipelineResult.photonStruct.unpack(Packet(message.value))
            if result.metadata.sequenceID == 0:
                continue  # sent over and over while the camera is unplugged
            moment = self._clock.correct(message.time / 1e6)
            result.ntReceiveTimestampMicros = int(moment * 1e6)
            results.append(result)
            gap = moment - self.last_result
            if 0 < gap < 1:
                self.fps += 0.1 * (1 / gap - self.fps)
            self.last_result = moment
            self.latency = result.getLatencyMillis()
        return results

    def version_mismatch(self) -> bool:
        remote = self._topic.getProperty("message_uuid")
        return bool(remote) and str(remote).strip('"') != _VERSION

    def exists(self) -> bool:
        return self._topic.exists()

    def alive(self) -> bool:
        return now() - self.last_result < 1.0

    def lens(self) -> Lens | None:
        """Calibration from PhotonVision, or None if the camera isn't calibrated.

        It changes with the pipeline and resolution. The same object is returned until it does.
        """
        matrix, distortion = self._matrix.get(), self._distortion.get()
        if len(matrix) == 9 and matrix[0] > 0 and (matrix, distortion) != self._calibration:
            self._calibration = (matrix, distortion)
            usable = len(distortion) in (4, 5, 8, 12, 14)
            self._lens = Lens(
                np.array(matrix).reshape(3, 3), np.array(distortion) if usable else None
            )
        return self._lens

    def other_cameras(self) -> list[str]:
        tables = self._nt.getTable("photonvision").getSubTables()
        return sorted(
            t for t in tables if self._nt.getTopic(f"/photonvision/{t}/rawBytes").exists()
        )


def detections(result: PhotonPipelineResult, cam: RobotCamera) -> Frame:
    """Bumper boxes in one object-detection result."""
    found = []
    for target in result.targets:
        kind = target.objDetectId
        if kind in cam.red_classes:
            alliance = "red"
        elif kind in cam.blue_classes:
            alliance = "blue"
        else:
            continue  # a game piece, or an AprilTag from the wrong pipeline
        if cam.black_and_white:
            alliance = None  # whatever the model says, it couldn't see the colour
        corners = target.minAreaRectCorners or target.detectedCorners
        if target.objDetectConf < cam.min_confidence or not corners:
            continue
        xs, ys = [c.x for c in corners], [c.y for c in corners]
        found.append(Detection((min(xs), min(ys), max(xs), max(ys)), alliance, target.objDetectConf))
    return Frame(result.getTimestampSeconds(), result.ntReceiveTimestampMicros / 1e6, found)


class PoseHistory:
    """Our own recent poses, so a frame can be placed where the robot was when it was taken."""

    def __init__(self, seconds: float = 2.0):
        self._seconds = seconds
        self._poses: deque[tuple[float, float, float, float]] = deque()

    def add(self, time: float, x: float, y: float, heading: float) -> None:
        if not all(math.isfinite(v) for v in (x, y, heading)):
            return
        if self._poses and time <= self._poses[-1][0]:
            return
        self._poses.append((time, x, y, heading))
        while time - self._poses[0][0] > self._seconds:
            self._poses.popleft()

    def latest(self) -> tuple[float, tuple[float, float, float]] | None:
        return (self._poses[-1][0], self._poses[-1][1:]) if self._poses else None

    def at(self, time: float, slack: float) -> tuple[float, float, float] | None:
        """Pose at a moment. Moments just outside the history use its nearest end."""
        if not self._poses:
            return None
        if time >= self._poses[-1][0]:
            return self._poses[-1][1:] if time - self._poses[-1][0] <= slack else None
        later = self._poses[-1]
        for earlier in reversed(self._poses):
            if earlier[0] <= time:
                span = later[0] - earlier[0]
                k = (time - earlier[0]) / span if span else 0.0
                turn = math.remainder(later[3] - earlier[3], math.tau)
                return (
                    earlier[1] + k * (later[1] - earlier[1]),
                    earlier[2] + k * (later[2] - earlier[2]),
                    earlier[3] + k * turn,
                )
            later = earlier
        return later[1:] if later[0] - time <= slack else None


def _camera_transform(mount: Mount) -> Transform3d:
    return Transform3d(
        Translation3d(mount.x, mount.y, mount.z),
        Rotation3d(*(math.radians(a) for a in (mount.roll, mount.pitch, mount.yaw))),
    )


def pose_from_tags(
    result: PhotonPipelineResult, mount: Mount, layout: AprilTagFieldLayout
) -> tuple[float, float, float] | None:
    """Our pose from the AprilTags in one result, or None if they aren't good enough."""
    multi = result.multitagResult
    if multi is not None and multi.fiducialIDsUsed:
        best = multi.estimatedPose.best
        camera = Pose3d(best.translation(), best.rotation())
    else:
        tags = [t for t in result.targets if t.fiducialId > 0 and 0 <= t.poseAmbiguity < _MAX_AMBIGUITY]
        if not tags:
            return None
        target = max(tags, key=lambda t: t.area)
        tag = layout.getTagPose(target.fiducialId)
        if tag is None:
            return None
        camera = tag.transformBy(target.bestCameraToTarget.inverse())
    robot = camera.transformBy(_camera_transform(mount).inverse()).toPose2d()
    return robot.X(), robot.Y(), robot.rotation().radians()


@dataclass
class CanDevice:
    id: int
    name: str
    group: str  # the subsystem it belongs to
    state: int  # 0: never answered, 1: answering, 2: has stopped answering
    drops: int  # times it has stopped since robot code started


@dataclass
class CanLoop:
    name: str
    start: str  # what the cable starts at
    devices: list[CanDevice]  # in wiring order


@dataclass
class RobotReport:
    """What PreMatch.java in robot code says about the robot."""

    stale: bool
    loops: list[CanLoop]
    checks: list[tuple[str, int, str]]  # name, level, detail
    battery: float | None
    bus: list[float] | None  # share used, bus-off count, full count, receive and transmit errors


class _ReportFeed:
    def __init__(self, nt: ntcore.NetworkTableInstance):
        table = nt.getTable("FieldRadar/PreMatch")
        words = lambda name: table.getStringArrayTopic(name).subscribe([])  # noqa: E731
        numbers = lambda name: table.getIntegerArrayTopic(name).subscribe([])  # noqa: E731
        self._loops = [words("LoopNames"), words("LoopStarts")]
        self._devices = [words("Loops"), numbers("Ids"), words("Names"), words("Groups"), numbers("States"), numbers("Drops")]
        self._checks = [words("CheckNames"), numbers("CheckLevels"), words("CheckDetails")]
        self._battery = table.getDoubleTopic("Battery").subscribe(math.nan)
        self._bus = table.getDoubleArrayTopic("Bus").subscribe([])
        self._updates = table.getIntegerTopic("Updates").subscribe(-1)
        self._last = (-1, -math.inf)  # the latest update, and when it was first noticed
        self._whole: dict[str, list[tuple]] = {"loops": [], "devices": [], "checks": []}

    def _rows(self, name: str, topics: list) -> list[tuple]:
        """Arrays arrive one by one. Different lengths mean some are still on their way."""
        columns = [topic.get() for topic in topics]
        if len({len(column) for column in columns}) == 1:
            self._whole[name] = list(zip(*columns))
        return self._whole[name]

    def read(self) -> RobotReport | None:
        update = self._updates.get()
        if update < 0:
            self._last = (-1, -math.inf)
            return None
        if update != self._last[0]:
            self._last = (update, now())
        devices: dict[str, list[CanDevice]] = {}
        for loop, *device in self._rows("devices", self._devices):
            devices.setdefault(loop, []).append(CanDevice(*device))
        battery, bus = self._battery.get(), self._bus.get()
        return RobotReport(
            stale=now() - self._last[1] > _REPORT_AGE,
            loops=[CanLoop(n, s, devices[n]) for n, s in self._rows("loops", self._loops) if n in devices],
            checks=self._rows("checks", self._checks),
            battery=battery if math.isfinite(battery) else None,
            bus=bus if len(bus) == 5 and all(map(math.isfinite, bus)) else None,
        )


class RobotLink:
    """The robot's side of NetworkTables: our pose, the match, and the published results."""

    def __init__(self, nt: ntcore.NetworkTableInstance, cfg: Config):
        self._nt = nt
        self._pose_topic = nt.getTopic(cfg.pose_topic)
        self._pose = self._pose_topic.genericSubscribe(_FAST)
        fms = nt.getTable("FMSInfo")
        self._is_red = fms.getBooleanTopic("IsRedAlliance").subscribe(True)
        self._match_type = fms.getIntegerTopic("MatchType").subscribe(0)
        self._match_number = fms.getIntegerTopic("MatchNumber").subscribe(0)
        self._control = fms.getIntegerTopic("FMSControlData").subscribe(0)
        self._alliance: str | None = None
        self._clock = _Clock()
        self._last: tuple[float, float, float, float] | None = None
        self._moving = False
        self._report = _ReportFeed(nt)
        out = nt.getTable("FieldRadar")
        # Robot code takes silence to mean we have stopped, so unchanged positions are resent.
        self._robots = out.getStructArrayTopic("Robots", Pose2d).publish(_FAST)
        self._teams = out.getIntegerArrayTopic("Teams").publish(_FAST)
        self._red = out.getBooleanArrayTopic("IsRed").publish(_FAST)

    def connected(self) -> bool:
        return self._nt.isConnected()

    def poses(self) -> list[tuple[float, float, float, float]]:
        """New (time, x, y, heading) samples from robot code.

        Accepts a Pose2d struct, or the [x, y, degrees] array that Field2d publishes.
        """
        out = []
        for value in self._pose.readQueue():
            moment = self._clock.correct(value.time() / 1e6)
            if value.isDoubleArray() and len(value.value()) >= 3:
                x, y, degrees = value.value()[:3]
                out.append((moment, x, y, math.radians(degrees)))
            elif value.isRaw() and self._pose_topic.getTypeString() == "struct:Pose2d":
                out.append((moment, *struct.unpack("<3d", value.value())))
        # (0, 0) is the corner of the field: Field2d's default until code sets a real pose.
        out = [p for p in out if p[1] or p[2]]
        for sample in out:
            valid = all(map(math.isfinite, sample))
            if valid and self._last and sample[0] > self._last[0]:
                gap = sample[0] - self._last[0]
                turn = math.remainder(sample[3] - self._last[3], math.tau)
                travel = math.dist(sample[1:3], self._last[1:3])
                self._moving = max(travel, abs(turn)) > 0.2 * gap
            self._last = sample if valid else None
        return [p for p in out if all(map(math.isfinite, p))]

    def held(self) -> tuple[float, float, float] | None:
        """The last pose, while robot code is running but has nothing new to say.

        Neither Field2d nor AdvantageKit resends an unchanged pose, so silence usually means we
        are standing still. If we were moving, robot code has stalled instead.
        """
        if not self._pose_topic.exists():
            self._last = None
        if self._last is None or self._moving and now() - self._last[0] < _STOPPING:
            return None
        return self._last[1:]

    def match(self) -> tuple[int, int]:
        return self._match_type.get(), self._match_number.get()

    def alliance(self) -> str | None:
        """Our alliance colour, or None until a Driver Station has set it."""
        if self._control.get() & _DS_ATTACHED:  # before that, WPILib always reports red
            self._alliance = "red" if self._is_red.get() else "blue"
        return self._alliance

    def driver_station(self) -> bool:
        return bool(self._control.get() & _DS_ATTACHED)

    def on_field(self) -> bool:
        return bool(self._control.get() & _FMS_ATTACHED)

    def enabled(self) -> bool:
        return bool(self._control.get() & _ENABLED)

    def stopped(self) -> bool:
        return bool(self._control.get() & _STOPPED)

    def report(self) -> RobotReport | None:
        """Robot code's own checks, or None if it doesn't send any."""
        return self._report.read()

    def publish(self, robots: list[dict]) -> None:
        """Sends field positions to robot code. Heading is always 0: it can't be seen."""
        self._robots.set([Pose2d(r["x"], r["y"], Rotation2d()) for r in robots])
        self._teams.set([r["team"] or 0 for r in robots])
        self._red.set([r["alliance"] == "red" for r in robots])


def connect(cfg: Config) -> ntcore.NetworkTableInstance:
    nt = ntcore.NetworkTableInstance.create()
    nt.setServer(cfg.server_address)
    nt.startClient4("field-radar")
    return nt


def field_layout(name: str) -> AprilTagFieldLayout:
    """A season's layout from WPILib by name, or a layout file exported from PhotonVision."""
    if name.endswith(".json"):
        try:
            return AprilTagFieldLayout(name)
        except RuntimeError as err:
            raise ValueError(f"field_layout {name!r} could not be read: {err}") from None
    try:
        return AprilTagFieldLayout.loadField(getattr(AprilTagField, name))
    except AttributeError:
        names = [n for n in dir(AprilTagField) if n.startswith("k2")]
        raise ValueError(f"field_layout {name!r} is unknown. Known: {', '.join(names)}") from None
