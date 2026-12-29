"""Loading config.toml, and explaining what is wrong with it."""

from pathlib import Path

import pytest

from space_estimator.config import Config, ConfigError, Mount, RobotCamera, TagCamera, Tracking, load, parse

SMALLEST = """
team = 254

[[robot_cameras]]
name = "front"
mount = { x = 0.25, y = 0.0, z = 0.7 }
resolution = [1280, 800]
"""

COMPLETE = """
team = 254
nt_server = "10.0.0.5"
pose_topic = "/Drive/Pose"
field_layout = "k2026RebuiltAndyMark"
units = "m"
port = 5805
data_dir = "/var/lib/space"

[[robot_cameras]]
name = "front"
mount = { x = 0.25, y = 0.1, z = 0.7, pitch = 12.0, yaw = -5.0, roll = 1.0 }
resolution = [1280, 800]
stream = "http://127.0.0.1:1181/stream.mjpg"
hfov = 80.0
red_classes = [1, 3]
blue_classes = [0, 2]
min_confidence = 0.6

[[robot_cameras]]
name = "rear"
mount = { x = -0.25, y = 0.0, z = 0.9 }
resolution = [640, 480]

[[tag_cameras]]
name = "tags"
mount = { x = 0.25, y = 0.2, z = 0.4, pitch = -15.0 }

[tracking]
bumper_bottom = 0.06
bumper_top = 0.19
robot_radius = 0.45
pixel_noise = 2.0
tilt_noise = 0.5
max_range = 7.5
coast_seconds = 1.5
forget_seconds = 6.0
"""


def camera(**changes):
    return {"name": "front", "mount": mount(), "resolution": [1280, 800], **changes}


def mount(**changes):
    return {"x": 0.25, "y": 0.0, "z": 0.7, **changes}


def settings(*cameras, **changes):
    """A valid config.toml, once parsed, apart from the changes."""
    return {"team": 254, "robot_cameras": list(cameras) or [camera()], **changes}


def without(table, key):
    return {k: v for k, v in table.items() if k != key}


def test_a_complete_file_loads(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(COMPLETE)
    assert load(path) == Config(
        team=254,
        nt_server="10.0.0.5",
        pose_topic="/Drive/Pose",
        field_layout="k2026RebuiltAndyMark",
        units="m",
        port=5805,
        data_dir="/var/lib/space",
        robot_cameras=[
            RobotCamera(
                name="front",
                mount=Mount(0.25, 0.1, 0.7, pitch=12.0, yaw=-5.0, roll=1.0),
                resolution=(1280, 800),
                stream="http://127.0.0.1:1181/stream.mjpg",
                hfov=80.0,
                red_classes=[1, 3],
                blue_classes=[0, 2],
                min_confidence=0.6,
            ),
            RobotCamera("rear", Mount(-0.25, 0.0, 0.9), (640, 480)),
        ],
        tag_cameras=[TagCamera("tags", Mount(0.25, 0.2, 0.4, pitch=-15.0))],
        tracking=Tracking(0.06, 0.19, 0.45, 2.0, 0.5, 7.5, 1.5, 6.0),
    )


def test_only_a_team_and_a_camera_are_required(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text(SMALLEST)
    front = RobotCamera("front", Mount(0.25, 0.0, 0.7), (1280, 800))
    assert load(path) == Config(team=254, robot_cameras=[front], data_dir=str(tmp_path / "data"))


def test_data_dir_is_relative_to_the_config_file(tmp_path, monkeypatch):
    (tmp_path / "robot").mkdir()
    (tmp_path / "robot" / "config.toml").write_text('data_dir = "../saved"\n' + SMALLEST)
    monkeypatch.chdir(tmp_path)  # a service rarely starts in the config file's folder
    assert Path(load("robot/config.toml").data_dir).resolve() == (tmp_path / "saved").resolve()


@pytest.mark.parametrize(
    "team, address",
    [(254, "10.2.54.2"), (1678, "10.16.78.2"), (9999, "10.99.99.2"), (10234, "10.102.34.2")],
)
def test_server_address_follows_the_team_number(team, address):
    assert Config(team=team).server_address == address


def test_server_address_can_be_overridden():
    assert Config(team=254, nt_server="127.0.0.1").server_address == "127.0.0.1"


@pytest.mark.parametrize(
    "raw, named",
    [
        (without(settings(), "team"), "team"),
        (settings(team="254"), "team"),
        (settings(team=0), "team"),
        (settings(team=25600), "team"),
        (without(settings(), "robot_cameras"), "robot_cameras"),
        (settings(port=8080), "port"),  # blocked by FMS
        (settings(port=5800), "port"),  # PhotonVision's
        (settings(port=5810), "port"),  # NetworkTables'
        (settings(units="feet"), "units"),
        (settings(tracking=7.5), "tracking"),
        (settings(camera(), without(camera(), "name")), "robot_cameras #2.*name"),
        (settings(without(camera(), "resolution")), "robot_cameras #1.*resolution"),
        (settings(camera(resolution=[1280])), "front.*resolution"),
        (settings(without(camera(), "mount")), "robot_cameras #1.*mount"),
        (settings(camera(mount=0.7)), "robot_cameras #1.*mount"),
        (settings(camera(mount=without(mount(), "z"))), "robot_cameras #1.*mount.*'z'"),
        (settings(camera(mount=mount(z=0.1))), "front.*mount z"),
        (settings(camera(red_classes=[0, 1], blue_classes=[1])), "front.*class"),
        (settings(tag_cameras=[{"name": "tags"}]), "tag_cameras #1.*mount"),
    ],
)
def test_mistakes_are_explained_by_setting(raw, named):
    with pytest.raises(ConfigError, match=named):
        parse(raw)


@pytest.mark.parametrize(
    "raw, named",
    [
        (settings(team_number=254), "team_number"),
        (settings(camera(fov=70)), "robot_cameras #1.*fov"),
        (settings(camera(mount=mount(tilt=12))), "robot_cameras #1.*mount.*tilt"),
        (settings(tag_cameras=[{"name": "tags", "mount": mount(), "fps": 30}]), "tag_cameras #1.*fps"),
        (settings(tracking={"max_rnge": 7}), "tracking.*max_rnge"),
    ],
)
def test_unknown_settings_are_refused(raw, named):
    """A misspelt setting would otherwise be ignored without a word."""
    with pytest.raises(ConfigError, match=named):
        parse(raw)


@pytest.mark.parametrize(
    "raw, named",
    [
        (settings(port="5802"), "port"),
        (settings(camera(mount=mount(z="0.7"))), r"\bz\b"),
        (settings(camera(min_confidence="0.5")), "min_confidence"),
        (settings(tracking={"max_range": "7.5"}), "max_range"),
    ],
    ids=["port", "mount z", "min_confidence", "max_range"],
)
def test_numbers_in_quotes_are_explained(raw, named):
    with pytest.raises(ConfigError, match=named):
        parse(raw)


@pytest.mark.parametrize("key", ["robot_cameras", "tag_cameras"])
def test_single_brackets_around_a_camera_are_explained(key):
    """[robot_cameras] is an easy slip for [[robot_cameras]]."""
    with pytest.raises(ConfigError, match=key):
        parse(settings(**{key: without(camera(), "resolution")}))


def test_a_missing_file_is_explained(tmp_path):
    with pytest.raises(ConfigError, match="config.toml not found"):
        load(tmp_path / "config.toml")


def test_a_syntax_error_is_located(tmp_path):
    path = tmp_path / "config.toml"
    path.write_text("team = 254\nunits = ft\n")
    with pytest.raises(ConfigError, match="config.toml.*line 2"):
        load(path)
