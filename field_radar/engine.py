"""Ties detections, tracking, number reading and team identity together."""

from __future__ import annotations

import logging
import math
import threading
import time
from collections import deque
from dataclasses import dataclass, field

import cv2
import numpy as np

from .config import Config, RobotCamera, TagCamera
from .geometry import CameraModel, Lens, Sighting, to_field
from .identity import Identity, add_reading, resolve
from .photon import (
    PhotonFeed,
    PoseHistory,
    RobotLink,
    connect,
    detections,
    field_layout,
    now,
    pose_from_tags,
)
from .prematch import Checklist, report
from .reader import NumberReader, bumper_strip, shows_bumper
from .roster import Roster
from .stream import VideoStream
from .tracker import Track, Tracker

log = logging.getLogger(__name__)

TICK = 0.02
CODE_POSE_AGE = 0.5  # after this long without a new pose from robot code, tags are used
HOLD = 0.1  # seconds without a new pose before the last one may be repeated
TAG_POSE_AGE = 2.0  # tags come and go, so the last pose is trusted for longer
STREAM_LAG = 0.015  # JPEG encoding time between a result and its video frame
STREAM_MATCH = 0.06  # furthest apart a video frame and a result may be
READ_AGAIN = 0.15  # seconds between readings of a robot not yet identified
RECHECK = 1.0  # and of one that is, in case two robots were swapped
SURE = 6.0  # log-likelihood lead that counts as identified
READS_PER_FRAME = 3
RESULT_WAIT = 0.04  # longest a video frame waits for the detections that belong to it
ERROR_SHOWN = 30.0  # seconds an unexpected error stays on the dashboard


@dataclass
class _Shown:
    """Where each robot was in one processed camera frame."""

    published: float
    robots: list[tuple[tuple, int]]  # (box, track id), unobstructed robots only


@dataclass
class _RobotCam:
    cfg: RobotCamera
    feed: PhotonFeed
    model: CameraModel
    video: VideoStream | None
    calibrated: bool = False
    agreement: float = 1.0  # share of recent detections that the video shows too
    shown: deque[_Shown] = field(default_factory=lambda: deque(maxlen=30))


def _obstructed(box: tuple, others: list[tuple]) -> bool:
    """True if a nearer robot's box intrudes, which would show the wrong team number."""
    u0, v0, u1, v1 = box
    for a0, b0, a1, b1 in others:
        nearer = b1 > v1
        wide = min(u1, a1) - max(u0, a0) > 0.03 * (u1 - u0)
        if nearer and wide and b0 < v1:
            return True
    return False


class Engine:
    def __init__(self, cfg: Config, nt=None):
        self.cfg = cfg
        self.nt = nt or connect(cfg)
        self.link = RobotLink(self.nt, cfg)
        self.layout = field_layout(cfg.field_layout)
        self.field_size = (self.layout.getFieldLength(), self.layout.getFieldWidth())
        self.roster = Roster(cfg.data_dir)
        self.checklist = Checklist(cfg.checklist, cfg.data_dir)
        self.tracker = Tracker(cfg.tracking, self.field_size)
        self.history = PoseHistory()
        self.pose_source = "none"  # "code", "tags" or "none"
        self.identities: dict[int, Identity] = {}
        self.read_ms = 0.0

        self.cams = [
            _RobotCam(
                cam,
                PhotonFeed(self.nt, cam.name),
                CameraModel(cam.mount, cam.resolution, Lens.from_fov(cam.resolution, cam.hfov)),
                VideoStream(cam.stream) if cam.stream else None,
            )
            for cam in cfg.robot_cameras
        ]
        self.tags: list[tuple[TagCamera, PhotonFeed]] = [
            (cam, PhotonFeed(self.nt, cam.name)) for cam in cfg.tag_cameras
        ]
        self._playing = False  # whether we are driving in a real match
        self._last_code_pose = -math.inf
        self._last_publish = 0.0
        self._last_tag_pose = -math.inf
        self._last_error = ""
        self._last_error_time = -math.inf
        self._lock = threading.RLock()
        self._stop = threading.Event()
        self._threads: list[threading.Thread] = []

    # Lifecycle

    def start(self) -> None:
        jobs = [("tracking", self._track_loop)]
        if any(cam.video for cam in self.cams):
            jobs.append(("reading", self._read_loop))
        for cam in self.cams:
            if cam.video:
                cam.video.start()
        for name, job in jobs:
            thread = threading.Thread(target=job, name=name, daemon=True)
            thread.start()
            self._threads.append(thread)

    def stop(self) -> None:
        self._stop.set()
        for cam in self.cams:
            if cam.video:
                cam.video.stop()
        for thread in self._threads:
            thread.join(timeout=2)
        self.nt.stopClient()

    def _failed(self, what: str, err: Exception) -> None:
        """Keeps running after an unexpected error: a match can't be paused to restart."""
        message = f"{what} error: {type(err).__name__}: {err}"
        self._last_error_time = now()
        if message != self._last_error:
            log.exception(message)
            self._last_error = message

    # Tracking

    def _track_loop(self) -> None:
        while not self._stop.is_set():
            started = time.monotonic()
            try:
                with self._lock:
                    self.tick()
            except Exception as err:
                self._failed("Tracking", err)
            self._stop.wait(max(0.0, TICK - (time.monotonic() - started)))

    def tick(self) -> None:
        moment = now()
        playing = self.link.enabled() and self.link.on_field()
        if playing and not self._playing:
            self.checklist.clear()  # the match has started, so these ticks are used up
        self._playing = playing
        if self.roster.set_match(*self.link.match()):
            self._forget_teams()
        self._update_pose(moment)
        for cam in self.cams:
            self._calibrate(cam)
            for result in cam.feed.poll():
                self._add_frame(cam, detections(result, cam.cfg))

        self.tracker.prune(moment)
        tracks = [t for t in self.tracker.tracks if t.confirmed]
        live = {t.id for t in tracks if self._is_live(t, moment)}
        self.identities, leftovers = resolve(tracks, self.roster.teams, self.cfg.team, live)
        if leftovers:
            self.tracker.tracks = [t for t in self.tracker.tracks if t.id not in leftovers]

        if self.pose_source != "none" and moment - self._last_publish >= 0.05:
            self._last_publish = moment
            robots = [r for r in self._robots(moment) if r["live"]]
            # Robot code can't show a question mark, so it only gets firm names.
            # Nor can it show an unknown colour, and calling that blue could make a partner an opponent.
            robots = [r for r in robots if r["alliance"]]
            self.link.publish([{**r, "team": None} if r["how"] == "guess" else r for r in robots])

    def _is_live(self, track: Track, moment: float) -> bool:
        return moment - track.last_seen < self.cfg.tracking.coast_seconds

    def _update_pose(self, moment: float) -> None:
        for sample in self.link.poses():
            self.history.add(*sample)
            self._last_code_pose = moment
        from_code = moment - self._last_code_pose < CODE_POSE_AGE
        for cam, feed in self.tags:
            for result in feed.poll():
                pose = None if from_code else pose_from_tags(result, cam.mount, self.layout)
                if pose:
                    self.history.add(result.getTimestampSeconds(), *pose)
                    self._last_tag_pose = result.getTimestampSeconds()

        # Robot code goes quiet while we stand still, so its last pose is repeated. It may also
        # have stopped updating the pose, so live tags are trusted over a repeated one.
        quiet = moment - self._last_code_pose
        held = self.link.held() if quiet > HOLD else None
        if held and (from_code or moment - self._last_tag_pose >= TAG_POSE_AGE):
            self.history.add(moment - HOLD, *held)
            from_code = True

        latest = self.history.latest()
        if from_code and latest:
            source = "code"
        elif latest and moment - latest[0] < TAG_POSE_AGE:
            source = "tags"
        else:
            source = "none"
        # Without a pose, positions are relative to us, so old field positions mean nothing.
        if (source == "none") != (self.pose_source == "none"):
            self.tracker.reset()
        self.pose_source = source

    def _calibrate(self, cam: _RobotCam) -> None:
        lens = cam.feed.lens()
        if lens and lens is not cam.model.lens:
            cam.model = CameraModel(cam.cfg.mount, cam.cfg.resolution, lens)
            cam.calibrated = True

    def _add_frame(self, cam: _RobotCam, frame) -> None:
        on_field = self.pose_source != "none"
        pose = (0.0, 0.0, 0.0)
        if on_field:
            slack = 0.15 if self.pose_source == "code" else TAG_POSE_AGE
            pose = self.history.at(frame.captured, slack)
            if pose is None:
                return
        sightings = []
        for d in frame.detections:
            located = cam.model.locate(d.box, self.cfg.tracking)
            if located:
                position, covariance = to_field(pose, *located)
                sightings.append(Sighting(position, covariance, d.box, d.alliance, d.confidence))
        tracks = self.tracker.update(sightings, frame.captured, bounded=on_field)
        boxes = [d.box for d in frame.detections]
        readable = [
            (s.box, t.id) for s, t in zip(sightings, tracks) if t and not _obstructed(s.box, boxes)
        ]
        cam.shown.append(_Shown(frame.published, readable))

    # Number reading

    def _read_loop(self) -> None:
        reader = None
        while not self._stop.is_set():
            if reader is None:
                try:
                    reader = NumberReader()
                except Exception as err:
                    self._failed("Number reading", err)
                    self._stop.wait(5.0)
                    continue
            busy = False
            for cam in self.cams:
                video = cam.video.take() if cam.video else None
                if video:
                    busy = True
                    self._await_result(cam, video[0])
                    try:
                        self.read_frame(reader, cam, *video)
                    except Exception as err:
                        self._failed("Number reading", err)
            if not busy:
                self._stop.wait(0.005)

    def _await_result(self, cam: _RobotCam, arrived: float) -> None:
        """Gives detections time to catch up, as video often gets here first."""
        while now() - arrived < RESULT_WAIT and not self._stop.is_set():
            if cam.shown and cam.shown[-1].published >= arrived - STREAM_LAG:
                return
            time.sleep(0.004)

    def read_frame(self, reader: NumberReader, cam: _RobotCam, arrived: float, jpeg: bytes) -> None:
        with self._lock:
            jobs = self._due(cam, arrived)
        if not jobs and cam.video.size and cam.video.size[0] >= cam.cfg.resolution[0]:
            return  # a shrunk stream is still decoded, to notice when it is fixed
        image = cv2.imdecode(np.frombuffer(jpeg, np.uint8), cv2.IMREAD_COLOR)
        if image is None:
            return
        cam.video.size = (image.shape[1], image.shape[0])
        sx = image.shape[1] / cam.cfg.resolution[0]
        sy = image.shape[0] / cam.cfg.resolution[1]
        for box, track, teams in jobs:
            strip = bumper_strip(image, (box[0] * sx, box[1] * sy, box[2] * sx, box[3] * sy))
            reading = None
            if strip is not None and track.alliance and not cam.cfg.black_and_white:
                cam.agreement += 0.05 * (shows_bumper(strip, track.alliance) - cam.agreement)
            if strip is not None:
                started = time.perf_counter()
                reading = reader.read(strip, teams, cam.cfg.black_and_white)
                self.read_ms += 0.1 * ((time.perf_counter() - started) * 1e3 - self.read_ms)
            with self._lock:
                track.last_read = arrived
                # The roster may have changed while the network was running.
                if reading and teams == self._candidates(track):
                    add_reading(track, reading)

    def _due(self, cam: _RobotCam, arrived: float) -> list[tuple[tuple, Track, list[int]]]:
        """Robots in this video frame most in need of a reading."""
        if not cam.shown:
            return []
        target = arrived - STREAM_LAG
        shown = min(cam.shown, key=lambda s: abs(s.published - target))
        if abs(shown.published - target) > STREAM_MATCH:
            return []
        tracks = {t.id: t for t in self.tracker.tracks}
        jobs = []
        for box, track_id in shown.robots:
            track = tracks.get(track_id)
            if track is None:
                continue
            sure = track.certainty() >= SURE
            if arrived - track.last_read >= (RECHECK if sure else READ_AGAIN):
                jobs.append((sure, track.last_read, box, track))
        jobs.sort(key=lambda j: j[:2])
        return [(box, t, self._candidates(t)) for _, _, box, t in jobs[:READS_PER_FRAME]]

    def _candidates(self, track: Track) -> list[int]:
        """Teams a robot could be: its alliance's, or everyone if its colour hasn't been seen."""
        sides = [track.alliance] if track.alliance else ["red", "blue"]
        return [t for side in sides for t in self.roster.teams.get(side, []) if t != self.cfg.team]

    def _alliance(self, track: Track, identity: Identity) -> str | None:
        """The colour a camera saw, or else that of the team the robot is firmly known to be."""
        if track.alliance or identity.source not in ("read", "elimination"):
            return track.alliance
        # The teams may just have been retyped, leaving a name that is no longer listed.
        return next((s for s, teams in self.roster.teams.items() if identity.team in teams), None)

    def _forget_teams(self) -> None:
        for track in self.tracker.tracks:
            track.evidence.clear()

    # Outside view

    def set_teams(self, raw: dict) -> None:
        with self._lock:
            before = self.roster.teams
            try:
                self.roster.set_manual(raw)
            finally:  # it also raises if the teams are in use but couldn't be saved
                if self.roster.teams != before:
                    self._forget_teams()

    def _robots(self, moment: float) -> list[dict]:
        robots = []
        listed = {str(t) for teams in self.roster.teams.values() for t in teams}
        for track in self.tracker.tracks:
            if not track.confirmed:
                continue
            state, cov = track.predicted(moment)
            x, y = float(state[0]), float(state[1])
            if self.pose_source != "none":
                x = min(max(x, 0.0), self.field_size[0])
                y = min(max(y, 0.0), self.field_size[1])
            spread, axes = np.linalg.eigh(cov[:2, :2])
            identity = self.identities.get(track.id, Identity())
            robots.append(
                {
                    "id": track.id,
                    "alliance": self._alliance(track, identity),
                    "x": round(x, 3),
                    "y": round(y, 3),
                    "vx": round(float(state[2]), 2),
                    "vy": round(float(state[3]), 2),
                    # One-sigma error ellipse: long radius, short radius, angle of the long axis.
                    "error": [
                        round(math.sqrt(max(spread[1], 0)), 2),
                        round(math.sqrt(max(spread[0], 0)), 2),
                        round(math.atan2(axes[1, 1], axes[0, 1]), 2),
                    ],
                    "age": round(max(0.0, moment - track.last_seen), 2),
                    "live": self._is_live(track, moment),
                    "team": identity.team,
                    "p": round(identity.probability, 2),
                    "how": identity.source,
                    # Digits nobody could match. A listed team would be named if they were trusted.
                    "text": "" if track.consensus() in listed else track.consensus(),
                }
            )
        return robots

    def prematch(self) -> dict:
        with self._lock:
            return report(self)

    def set_checklist(self, item: str, done: bool) -> None:
        with self._lock:
            self.checklist.set(item, done)

    def clear_checklist(self) -> None:
        with self._lock:
            self.checklist.clear()

    def camera_problems(self) -> list[tuple[str, str]]:
        """(camera, what is wrong with it), most important first."""
        out = []
        for name, feed in [(c.cfg.name, c.feed) for c in self.cams] + [
            (c.name, f) for c, f in self.tags
        ]:
            if not feed.exists():
                others = ", ".join(feed.other_cameras()) or "none"
                out.append((name, f'PhotonVision has no camera named "{name}". It has: {others}'))
            elif feed.version_mismatch():
                out.append((name, "PhotonVision and photonlibpy are different versions. Install matching ones"))
            elif not feed.alive():
                out.append((name, f'Camera "{name}" has stopped sending'))
        for cam in self.cams:
            if not cam.feed.alive():
                continue
            name, (width, height) = cam.cfg.name, cam.cfg.resolution
            centre = cam.model.lens.matrix[:2, 2] * 2
            if not cam.calibrated:
                out.append((name, f'"{name}" is not calibrated, so distances are rough'))
            elif abs(centre[0] - width) > 0.2 * width or abs(centre[1] - height) > 0.2 * height:
                out.append((name, f'"{name}" is not running at {width}x{height}. Make PhotonVision and config.toml match'))
            if cam.video and cam.agreement < 0.3:
                out.append((
                    name,
                    f'Video for "{name}" doesn\'t show the robots it finds. Its stream port is '
                    "probably another camera's",
                ))
            if cam.video and not cam.video.alive():
                out.append((name, f'No video from "{name}", so team numbers can\'t be read'))
            elif cam.video and cam.video.size and cam.video.size[0] < width:
                out.append((
                    name,
                    f'Video from "{name}" is shrunk to {cam.video.size[0]} px wide. '
                    "Set its stream resolution to full in PhotonVision",
                ))
        return out

    def _problems(self) -> list[str]:
        """What needs fixing, most important first, in words a pit crew can act on."""
        if not self.link.connected():
            return [f"No connection to the robot at {self.cfg.server_address}"]
        out = [text for _, text in self.camera_problems()]
        if self.pose_source == "none":
            out.append("Our own position is unknown, so robots are shown relative to us")
        if not self.roster.teams["red"] and not self.roster.teams["blue"]:
            out.append("No teams entered for this match")
        if now() - self._last_error_time < ERROR_SHOWN:
            out.append(self._last_error)
        return out

    def snapshot(self) -> dict:
        with self._lock:
            moment = now()
            latest = self.history.latest()
            x, y, heading = latest[1] if latest and self.pose_source != "none" else (0.0, 0.0, 0.0)
            feeds = [c.feed for c in self.cams if c.feed.alive()]
            return {
                "t": round(moment, 3),
                "team": self.cfg.team,
                "units": self.cfg.units,
                "alliance": self.link.alliance(),
                "match": self.roster.match,
                "roster": {**self.roster.teams, "source": self.roster.source},
                "pose": {
                    "source": self.pose_source,
                    "x": round(x, 3),
                    "y": round(y, 3),
                    "h": round(heading, 4),
                },
                "robots": self._robots(moment),
                "status": {
                    "connected": self.link.connected(),
                    "fps": round(min((f.fps for f in feeds), default=0.0)),
                    "latency": round(max((f.latency for f in feeds), default=0.0)),
                    "read_ms": round(self.read_ms),
                    "problems": self._problems(),
                },
            }

    def field(self) -> dict:
        """What never changes: the carpet, the AprilTags and where each camera looks."""
        tags = []
        for tag in self.layout.getTags():
            pose = tag.pose.toPose2d()
            tags.append(
                {
                    "id": tag.ID,
                    "x": round(pose.X(), 3),
                    "y": round(pose.Y(), 3),
                    "z": round(tag.pose.Z(), 3),
                    "h": round(pose.rotation().radians(), 3),
                }
            )
        views = []
        for cam in self.cams:
            forward = cam.model.to_robot[:, 2]
            half = math.atan(cam.cfg.resolution[0] / 2 / cam.model.lens.matrix[0, 0])
            views.append(
                {
                    "x": cam.cfg.mount.x,
                    "y": cam.cfg.mount.y,
                    "yaw": round(math.atan2(forward[1], forward[0]), 3),
                    "half": round(half, 3),
                }
            )
        return {"length": self.field_size[0], "width": self.field_size[1], "tags": tags, "cameras": views}
