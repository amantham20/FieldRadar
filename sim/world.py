"""The simulated match. Publishes exactly what a robot running PhotonVision would.

Detections are packed by PhotonLib, and every projection uses WPILib's geometry classes rather
than the estimator's own, so a mistake there shows up as an error instead of cancelling out.
"""

from __future__ import annotations

import math
import random
from collections import deque

import cv2
import numpy as np
from photonlibpy.networktables.NTTopicSet import NTTopicSet
from photonlibpy.targeting.multiTargetPNPResult import MultiTargetPNPResult, PnpResult
from photonlibpy.targeting.photonPipelineResult import PhotonPipelineMetadata, PhotonPipelineResult
from photonlibpy.targeting.photonTrackedTarget import PhotonTrackedTarget
from photonlibpy.targeting.TargetCorner import TargetCorner
from wpimath.geometry import Pose2d, Pose3d, Rotation2d, Rotation3d, Transform3d, Translation3d

from field_radar import config
from field_radar.photon import field_layout

RED, BLUE = [1678, 254, 2910], [1234, 118, 6328]
CLOTH = {"red": (40, 30, 190), "blue": (170, 70, 25)}  # BGR
SIZE = 0.84  # bumper-to-bumper, metres
BUMPER = (0.05, 0.19)  # bottom and top of the bumper, metres
DIGITS = 0.1  # digit height, metres
LATENCY = 0.04
CORNERS = [(1, 1), (1, -1), (-1, -1), (-1, 1)]


class Robot:
    """Drives between random points, slowing for corners and turning as it pleases."""

    def __init__(self, team: int, alliance: str, start, rng: random.Random, field):
        self.team, self.alliance, self.rng, self.field = team, alliance, rng, field
        self.pos, self.vel = np.array(start, float), np.zeros(2)
        self.heading, self.spin = rng.uniform(-math.pi, math.pi), 0.0
        self.top_speed = rng.uniform(1.5, 3.0)
        self._pick()

    def _pick(self) -> None:
        length, width = self.field
        self.goal = np.array([self.rng.uniform(1, length - 1), self.rng.uniform(1, width - 1)])
        self.turn = self.rng.uniform(-math.pi, math.pi)

    def step(self, dt: float, others: list["Robot"]) -> None:
        to_goal = self.goal - self.pos
        distance = np.linalg.norm(to_goal)
        if distance < 0.5:
            self._pick()
        want = to_goal / max(distance, 1e-6) * min(self.top_speed, 1.5 * distance)
        for other in others:
            away = self.pos - other.pos
            gap = np.linalg.norm(away)
            if 1e-6 < gap < 1.6:
                want += away / gap * (1.6 - gap) * 5
        change = want - self.vel
        limit = 4.0 * dt
        self.vel += change * min(1.0, limit / max(np.linalg.norm(change), 1e-6))
        self.pos = np.clip(self.pos + self.vel * dt, 0.45, np.array(self.field) - 0.45)
        error = math.remainder(self.turn - self.heading, math.tau)
        self.spin += min(max(2 * error - self.spin, -5 * dt), 5 * dt)
        self.heading += self.spin * dt


class Camera:
    """One PhotonVision camera: renders the scene and publishes what the detector would find."""

    def __init__(self, cfg, nt, faces, rng, show):
        self.cfg, self.faces, self.rng, self.show = cfg, faces, rng, show
        self.w, self.h = cfg.resolution
        self.f = self.w / 2 / math.tan(math.radians(cfg.hfov) / 2)
        self.mount = transform(cfg.mount)
        self.topics = NTTopicSet(nt.getTable("photonvision").getSubTable(cfg.name))
        self.topics.updateEntries()
        self.topics.cameraIntrinsicsPublisher.set([self.f, 0, self.w / 2, 0, self.f, self.h / 2, 0, 0, 1])
        self.topics.cameraDistortionPublisher.set([0.0] * 8)
        self.pending: deque = deque()
        self.sequence = 1

    def pixels(self, pose: Pose3d, points) -> np.ndarray | None:
        """Pinhole projection using WPILib's geometry, independent of the code under test."""
        out = []
        for x, y, z in points:
            p = (Translation3d(x, y, z) - pose.translation()).rotateBy(-pose.rotation())
            if p.X() < 0.1:
                return None
            out.append((self.w / 2 - self.f * p.Y() / p.X(), self.h / 2 - self.f * p.Z() / p.X()))
        return np.array(out, np.float32)

    def capture(self, me: Robot, robots: list[Robot], moment: float) -> None:
        pose = Pose3d(Pose2d(*me.pos, Rotation2d(me.heading))).transformBy(self.mount)
        image = np.full((self.h, self.w, 3), (92, 94, 96), np.uint8)
        horizon = int(self.h / 2 - self.f * math.tan(math.radians(self.cfg.mount.pitch)))
        image[: max(0, horizon)] = (58, 52, 50)
        eye = np.array([pose.X(), pose.Y()])

        targets, boxes = [], []
        for robot in sorted(robots, key=lambda r: -np.linalg.norm(r.pos - eye)):
            box = self._draw(image, pose, eye, robot)
            if box is not None:
                boxes.append((robot, box))
        for i, (robot, box) in enumerate(boxes):
            hidden = max((self._covered(box, b) for _, b in boxes[i + 1 :]), default=0.0)
            if hidden > 0.5 or self.rng.random() < 0.04 or box[2] - box[0] < 14:
                continue
            targets.append(self._target(box, 0 if robot.alliance == "red" else 1))
        if self.rng.random() < 0.02:  # the detector sometimes sees robots that aren't there
            u, v = self.rng.uniform(100, self.w - 200), self.rng.uniform(horizon + 40, self.h - 60)
            targets.append(self._target((u, v, u + 90, v + 20), self.rng.randint(0, 1)))
        self.pending.append((moment, image, targets))

    @staticmethod
    def _covered(box, by) -> float:
        w = min(box[2], by[2]) - max(box[0], by[0])
        h = min(box[3], by[3] + 1000) - max(box[1], by[1] - 60)
        return max(0, w) * max(0, h) / max((box[2] - box[0]) * (box[3] - box[1]), 1e-6)

    def _draw(self, image, pose, eye, robot):
        c, s = math.cos(robot.heading), math.sin(robot.heading)
        half = SIZE / 2
        ring = [robot.pos + half * np.array([a * c - b * s, a * s + b * c]) for a, b in CORNERS]
        seen = []
        for i in range(4):
            a, b = ring[i], ring[(i + 1) % 4]
            outward = (a + b) / 2 - robot.pos
            if outward @ (eye - (a + b) / 2) <= 0:
                continue
            # Seen from outside, the face's left edge comes first when walking clockwise.
            left, right = b, a
            inner = [robot.pos + (p - robot.pos) * 0.75 for p in (left, right)]
            body = self.pixels(pose, [(*inner[0], 0.7), (*inner[1], 0.7), (*inner[1], 0.1), (*inner[0], 0.1)])
            if body is not None:
                cv2.fillConvexPoly(image, body.astype(np.int32), (70, 72, 74), cv2.LINE_AA)
            quad = self.pixels(pose, [(*left, BUMPER[1]), (*right, BUMPER[1]), (*right, BUMPER[0]), (*left, BUMPER[0])])
            if quad is None:
                return None
            seen.append(quad)
        for quad in seen:
            face = self.faces[robot.team]
            fh, fw = face.shape[:2]
            if np.abs(quad).max() > 20000:
                continue
            # Shrink the texture first, or distant digits turn to noise.
            shrink = min(1.0, max(np.ptp(quad[:, 0]) / fw, 0.02) * 1.5)
            small = cv2.resize(face, None, fx=shrink, fy=shrink, interpolation=cv2.INTER_AREA)
            sh, sw = small.shape[:2]
            warp = cv2.getPerspectiveTransform(np.float32([[0, 0], [sw, 0], [sw, sh], [0, sh]]), quad)
            cv2.warpPerspective(small, warp, (self.w, self.h), dst=image, borderMode=cv2.BORDER_TRANSPARENT)
        if not seen:
            return None
        # A detector only boxes the part of the bumper that is inside the image.
        frame = np.float32([[0, 0], [self.w - 1, 0], [self.w - 1, self.h - 1], [0, self.h - 1]])
        parts = [cv2.intersectConvexConvex(quad, frame)[1] for quad in seen]
        parts = [p.reshape(-1, 2) for p in parts if p is not None]
        if not parts:
            return None
        points = np.vstack(parts)
        (u0, v0), (u1, v1) = points.min(axis=0), points.max(axis=0)
        return (u0, v0, u1, v1) if u1 - u0 > 4 and v1 - v0 > 2 else None

    def _target(self, box, kind: int) -> PhotonTrackedTarget:
        noisy = [float(v) + self.rng.gauss(0, 1.5) for v in box]
        u0, u1 = (min(max(u, 0), self.w - 1) for u in noisy[::2])
        v0, v1 = (min(max(v, 0), self.h - 1) for v in noisy[1::2])
        corners = [TargetCorner(u0, v1), TargetCorner(u1, v1), TargetCorner(u1, v0), TargetCorner(u0, v0)]
        return PhotonTrackedTarget(
            yaw=math.degrees(math.atan((u0 + u1 - self.w) / 2 / self.f)),
            minAreaRectCorners=corners,
            objDetectId=kind,
            objDetectConf=self.rng.uniform(0.6, 0.95),
        )

    def deliver(self, moment: float) -> None:
        """Releases frames once PhotonVision would have finished processing them."""
        while self.pending and moment - self.pending[0][0] >= LATENCY:
            captured, image, targets = self.pending.popleft()
            send(self.topics, captured, moment, self.sequence, targets)
            self.sequence += 1
            noisy = cv2.add(cv2.GaussianBlur(image, (3, 3), 0), NOISE[self.sequence % len(NOISE)][: self.h, : self.w])
            if self.cfg.black_and_white:
                noisy = cv2.cvtColor(cv2.cvtColor(noisy, cv2.COLOR_BGR2GRAY), cv2.COLOR_GRAY2BGR)
            self.show(self.cfg.name, noisy)


NOISE = [np.random.default_rng(i).integers(0, 14, (800, 1280, 3), np.uint8) for i in range(4)]


def send(topics: NTTopicSet, captured, published, sequence, targets, multitag=None) -> None:
    meta = PhotonPipelineMetadata(int(captured * 1e6), int(published * 1e6), sequence, 0)
    result = PhotonPipelineResult(metadata=meta, targets=targets, multitagResult=multitag)
    topics.rawBytesEntry.set(PhotonPipelineResult.photonStruct.pack(result).getData())
    topics.heartbeatPublisher.set(sequence)


def bumper_face(team: int, alliance: str) -> np.ndarray:
    """One side of a bumper with its number, at 1 mm per pixel."""
    height, width = round((BUMPER[1] - BUMPER[0]) * 1000), round(SIZE * 1000)
    face = np.full((height, width, 3), CLOTH[alliance], np.uint8)
    text, font = str(team), cv2.FONT_HERSHEY_DUPLEX
    scale = DIGITS * 1000 / cv2.getTextSize("0", font, 1, 1)[0][1]
    (tw, th), _ = cv2.getTextSize(text, font, scale, 14)
    cv2.putText(face, text, ((width - tw) // 2, (height + th) // 2), font, scale, (240, 240, 240), 14, cv2.LINE_AA)
    return face


def transform(m: config.Mount) -> Transform3d:
    angles = (math.radians(a) for a in (m.roll, m.pitch, m.yaw))
    return Transform3d(Translation3d(m.x, m.y, m.z), Rotation3d(*angles))


# The simulated robot's wiring, in order along each cable: subsystem, CAN ID and name.
WIRING = {
    "Left drive": [
        ("Kicker", 16, "Kicker motor"), ("IMU", 13, "Pigeon 2"),
        ("Front left", 1, "Drive"), ("Front left", 2, "Steer"), ("Front left", 9, "CANcoder"),
        ("Back left", 5, "Drive"), ("Back left", 6, "Steer"), ("Back left", 11, "CANcoder"),
    ],
    "Mechanisms": [
        ("Launcher", 18, "Flywheel"), ("Launcher", 19, "Hood motor"), ("Launcher", 23, "Hood CANcoder"),
        ("Turret", 17, "Turret motor"), ("Turret", 24, "CANcoder"),
        ("Intake", 14, "Intake motor"), ("Intake", 21, "Deploy motor"), ("Intake", 22, "CANcoder"),
    ],
    "Right drive": [
        ("Conveyor", 15, "Conveyor motor"), ("Climber", 20, "Climber motor"),
        ("Front right", 3, "Drive"), ("Front right", 4, "Steer"), ("Front right", 10, "CANcoder"),
        ("Back right", 7, "Drive"), ("Back right", 8, "Steer"), ("Back right", 12, "CANcoder"),
    ],
}  # fmt: skip


class RobotChecks:
    """Publishes what PreMatch.java would. With faults: a broken cable, a dead device, a loose plug."""

    def __init__(self, nt, faults: bool = False):
        table = nt.getTable("FieldRadar/PreMatch")
        rows = [(loop, *device) for loop, devices in WIRING.items() for device in devices]
        ids = [row[2] for row in rows]
        states, drops = [1] * len(rows), [0] * len(rows)
        if faults:
            for device in (13, 1, 2, 9, 5, 6, 11):
                states[ids.index(device)] = 2
            states[ids.index(24)] = 0
            drops[ids.index(20)] = 3
        words = {
            "LoopNames": list(WIRING),
            "LoopStarts": ["roboRIO"] * len(WIRING),
            "Loops": [row[0] for row in rows],
            "Groups": [row[1] for row in rows],
            "Names": [row[3] for row in rows],
            "CheckNames": ["Auto", "Controllers"],
            "CheckDetails": ["None chosen" if faults else "Four piece, left", "Both plugged in"],
        }
        numbers = {"Ids": ids, "States": states, "Drops": drops, "CheckLevels": [2 if faults else 0, 0]}
        self._keep = [
            *((table.getStringArrayTopic(k).publish(), v) for k, v in words.items()),
            *((table.getIntegerArrayTopic(k).publish(), v) for k, v in numbers.items()),
            (table.getDoubleTopic("Battery").publish(), 12.2 if faults else 12.8),
            (table.getDoubleArrayTopic("Bus").publish(), [0.45, 0.0, 0.0, 0.0, 0.0]),
        ]
        for topic, value in self._keep:
            topic.set(value)
        self._updates = table.getIntegerTopic("Updates").publish()

    def update(self, moment: float) -> None:
        self._updates.set(int(moment * 4))


class World:
    """The match: six robots, FMS, our robot code and PhotonVision.

    show(camera name, image) is called for every video frame.
    """

    def __init__(self, cfg: config.Config, nt, show, seed: int = 7, tags_only: bool = False, faults: bool = False):
        self.checks = RobotChecks(nt, faults)
        self.tags_only, self.rng = tags_only, random.Random(seed)
        layout = field_layout(cfg.field_layout)
        field = (layout.getFieldLength(), layout.getFieldWidth())

        fms = nt.getTable("FMSInfo")
        self._keep = [
            fms.getBooleanTopic("IsRedAlliance").publish(),
            fms.getIntegerTopic("MatchType").publish(),
            fms.getIntegerTopic("MatchNumber").publish(),
            fms.getIntegerTopic("FMSControlData").publish(),
        ]
        for topic, value in zip(self._keep, (False, 2, 12, 0x30 if faults else 0x31)):  # 0x01: enabled
            topic.set(value)
        self._pose = nt.getDoubleArrayTopic(cfg.pose_topic).publish()
        self._truth = nt.getStructArrayTopic("/Sim/Robots", Pose2d).publish()
        self._teams = nt.getIntegerArrayTopic("/Sim/Teams").publish()

        self.robots = []
        for side, teams in (("red", RED), ("blue", BLUE)):
            for i, team in enumerate(teams):
                start = (field[0] - 2 if side == "red" else 2, 1.5 + 2.5 * i)
                self.robots.append(Robot(team, side, start, self.rng, field))
        self.me = next(r for r in self.robots if r.team == cfg.team)
        self.me.top_speed = 1.6
        self.others = [r for r in self.robots if r is not self.me]

        faces = {r.team: bumper_face(r.team, r.alliance) for r in self.robots}
        self.cameras = [Camera(c, nt, faces, self.rng, show) for c in cfg.robot_cameras]
        self._tag_mount = transform(cfg.tag_cameras[0].mount)
        self._tags = NTTopicSet(nt.getTable("photonvision").getSubTable(cfg.tag_cameras[0].name))
        self._tags.updateEntries()
        self._last: float | None = None
        self._next_frame, self._sequence = 0.0, 1

    def step(self, moment: float, fps: float = 20) -> None:
        dt = min(moment - self._last, 0.05) if self._last is not None else 0.0
        self._last = moment
        self.checks.update(moment)
        for robot in self.robots:
            robot.step(dt, [r for r in self.robots if r is not robot])
        me, gauss = self.me, self.rng.gauss
        if not self.tags_only:
            heading = math.degrees(me.heading) + gauss(0, 0.2)
            self._pose.set([me.pos[0] + gauss(0, 0.01), me.pos[1] + gauss(0, 0.01), heading])
        self._truth.set([Pose2d(*r.pos, Rotation2d(r.heading)) for r in self.others])
        self._teams.set([r.team for r in self.others])
        if moment >= self._next_frame:
            self._next_frame = max(self._next_frame + 1 / fps, moment + 0.5 / fps)
            for camera in self.cameras:
                camera.capture(me, self.others, moment)
            eye = Pose3d(Pose2d(*me.pos, Rotation2d(me.heading))).transformBy(self._tag_mount)
            best = PnpResult(best=Transform3d(eye.translation(), eye.rotation()))
            send(self._tags, moment, moment, self._sequence, [], MultiTargetPNPResult(best, [1, 2]))
            self._sequence += 1
        for camera in self.cameras:
            camera.deliver(moment)
