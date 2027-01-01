"""Loads and validates config.toml."""

from __future__ import annotations

import math
import tomllib
from dataclasses import dataclass, field, fields
from pathlib import Path
from typing import get_type_hints


class ConfigError(ValueError):
    """A problem in config.toml, worded for the person editing the file."""


@dataclass
class Mount:
    """Robot-to-camera transform: metres from the robot's centre at floor level, and degrees.

    Signs match WPILib's Rotation3d, so existing PhotonVision transforms can be copied over.
    """

    x: float  # forward
    y: float  # left
    z: float  # up from the floor
    pitch: float = 0.0  # positive points the lens down, as in WPILib
    yaw: float = 0.0  # positive turns the camera left
    roll: float = 0.0


@dataclass
class RobotCamera:
    """A camera running a PhotonVision object-detection pipeline."""

    name: str
    mount: Mount
    resolution: tuple[int, int]
    stream: str = ""  # blank disables number reading on this camera
    hfov: float = 70.0  # only used until PhotonVision publishes a calibration
    red_classes: list[int] = field(default_factory=lambda: [0])
    blue_classes: list[int] = field(default_factory=lambda: [1])
    min_confidence: float = 0.5
    black_and_white: bool = False  # it can't tell red from blue, so the team number has to


@dataclass
class TagCamera:
    """An AprilTag camera, used for our own pose when robot code does not publish one."""

    name: str
    mount: Mount


@dataclass
class Tracking:
    bumper_bottom: float = 0.05  # height of the bumper's lower edge, metres
    bumper_top: float = 0.18  # and of its upper edge, used when the lower one is out of view
    robot_radius: float = 0.42  # typical bumper face to robot centre, metres
    pixel_noise: float = 3.0  # detector box-edge error, pixels
    tilt_noise: float = 0.4  # chassis rock plus mount error, degrees
    max_range: float = 10.0
    coast_seconds: float = 1.0  # stays "live" this long after the last sighting
    forget_seconds: float = 8.0  # then shown as a ghost until this age


# For the Pre-match tab: what no sensor can see.
CHECKLIST = [
    "Fresh battery in, strap tight",
    "Battery plug tight, main breaker on",
    "Bumpers latched and the right colour",
    "No loose wires or bolts",
    "Camera lenses clean",
    "Mechanisms at their starting positions",
    "Game piece loaded",
    "Robot placed for the chosen auto",
]


@dataclass
class Config:
    team: int
    nt_server: str = ""  # blank derives 10.TE.AM.2 from the team number
    pose_topic: str = "/SmartDashboard/Field/Robot"
    field_layout: str = "k2026RebuiltWelded"
    units: str = "ft"
    port: int = 5802
    data_dir: str = "data"
    checklist: list[str] = field(default_factory=lambda: list(CHECKLIST))
    robot_cameras: list[RobotCamera] = field(default_factory=list)
    tag_cameras: list[TagCamera] = field(default_factory=list)
    tracking: Tracking = field(default_factory=Tracking)

    @property
    def server_address(self) -> str:
        return self.nt_server or f"10.{self.team // 100}.{self.team % 100}.2"


def _is_number(value) -> bool:
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _is_whole(value) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


_KINDS = {
    float: ("a number, without quotes", _is_number),
    int: ("a whole number, without quotes", _is_whole),
    str: ("text in quotes", lambda v: isinstance(v, str)),
    bool: ("true or false, without quotes", lambda v: isinstance(v, bool)),
    list[int]: ("a list such as [0]", lambda v: isinstance(v, list) and all(map(_is_whole, v))),
    list[str]: (
        'a list such as ["Battery strapped in"]',
        lambda v: isinstance(v, list) and all(isinstance(t, str) and t.strip() for t in v),
    ),
    tuple[int, int]: (
        "two whole numbers such as [1280, 800]",
        lambda v: isinstance(v, list) and len(v) == 2 and all(_is_whole(n) and n > 0 for n in v),
    ),
}


def _build(cls, raw: dict, where: str):
    if not isinstance(raw, dict):
        raise ConfigError(f"{where} should be a table of settings")
    known = {f.name for f in fields(cls)}
    unknown = set(raw) - known
    if unknown:
        raise ConfigError(
            f"{where}: unknown setting {', '.join(sorted(unknown))}. "
            f"Expected one of: {', '.join(sorted(known))}"
        )
    hints = get_type_hints(cls)
    for name, value in raw.items():
        expected, valid = _KINDS.get(hints[name], ("", None))
        if valid and not valid(value):
            raise ConfigError(f"{where}: {name} should be {expected}, not {value!r}")
    try:
        return cls(**raw)
    except TypeError as err:
        raise ConfigError(f"{where}: {str(err).split('__init__() ')[-1]}") from None


def _cameras(cls, raw, key: str) -> list:
    if not isinstance(raw, list):
        raise ConfigError(f"{key} needs double brackets, like [[{key}]]")
    return [_camera(cls, entry, f"{key} #{i}") for i, entry in enumerate(raw, 1)]


def _camera(cls, raw: dict, where: str):
    if not isinstance(raw, dict):
        raise ConfigError(f"{where} should be a table of settings")
    raw = dict(raw)
    if isinstance(raw.get("name"), str):
        where += f" ({raw['name']})"
    if "mount" not in raw:
        raise ConfigError(f"{where}: missing mount = {{ x = , y = , z = , pitch = , yaw = }}")
    raw["mount"] = _build(Mount, raw["mount"], f"{where} mount")
    return _build(cls, raw, where)


def parse(raw: dict) -> Config:
    raw = dict(raw)
    robot = _cameras(RobotCamera, raw.pop("robot_cameras", []), "robot_cameras")
    tags = _cameras(TagCamera, raw.pop("tag_cameras", []), "tag_cameras")
    tracking = _build(Tracking, raw.pop("tracking", {}), "tracking")
    if "team" not in raw:
        raise ConfigError("team is missing: set it to your team number")
    cfg = _build(Config, raw, "config")
    cfg.robot_cameras, cfg.tag_cameras, cfg.tracking = robot, tags, tracking

    if not 1 <= cfg.team <= 25599:
        raise ConfigError(f"team should be a number from 1 to 25599, not {cfg.team!r}")
    if not cfg.robot_cameras:
        raise ConfigError("add at least one [[robot_cameras]] entry")
    if not 5800 <= cfg.port <= 5810:
        raise ConfigError("port must be 5800-5810: FMS blocks everything else during matches")
    if cfg.port in (5800, 5810):
        raise ConfigError(f"port {cfg.port} is already used by PhotonVision or NetworkTables")
    if cfg.units not in ("ft", "m"):
        raise ConfigError('units should be "ft" or "m"')
    if len(set(cfg.checklist)) != len(cfg.checklist):
        raise ConfigError("checklist has the same item twice")
    for cam in cfg.robot_cameras:
        cam.resolution = tuple(cam.resolution)
        if cam.mount.z <= cfg.tracking.bumper_bottom + 0.1:
            raise ConfigError(
                f"{cam.name}: mount z = {cam.mount.z} m is level with the bumpers, so distance "
                "cannot be measured. Mount it higher, ideally above 0.5 m"
            )
        if set(cam.red_classes) & set(cam.blue_classes):
            raise ConfigError(f"{cam.name}: the same class is listed as both red and blue")
    return cfg


def load(path: str | Path) -> Config:
    path = Path(path)
    try:
        raw = tomllib.loads(path.read_text())
    except FileNotFoundError:
        raise ConfigError(f"{path} not found. Copy config.example.toml to {path}") from None
    except tomllib.TOMLDecodeError as err:
        raise ConfigError(f"{path} is not valid TOML: {err}") from None
    cfg = parse(raw)
    data = Path(cfg.data_dir)
    cfg.data_dir = str(data if data.is_absolute() else path.parent / data)
    return cfg
