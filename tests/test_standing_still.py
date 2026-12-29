"""Our own position while robot code has nothing new to say, on a virtual clock."""

import math

import ntcore
import pytest

from space_estimator import config
from space_estimator.engine import Engine

RAW = {
    "team": 1234,
    "robot_cameras": [{"name": "front", "resolution": [1280, 800], "mount": {"x": 0.2, "y": 0.0, "z": 0.7}}],
}


class Robot:
    def __init__(self, tmp_path):
        self.clock = 100.0
        self.tick_clock(0)
        self.nt = ntcore.NetworkTableInstance.create()
        self.nt.startLocal()
        self.engine = Engine(config.parse({**RAW, "data_dir": str(tmp_path)}), self.nt)
        self.pose = self.nt.getDoubleArrayTopic("/SmartDashboard/Field/Robot").publish()

    def tick_clock(self, dt):
        self.clock += dt
        ntcore._setNow(int(self.clock * 1e6))

    def run(self, seconds, pose):
        """Robot code calls pose(t) every 20 ms. NetworkTables drops whatever hasn't changed."""
        for i in range(round(seconds / 0.02)):
            self.tick_clock(0.02)
            if pose:
                self.pose.set(list(pose(i * 0.02)))
            self.engine.tick()
        return self.engine.snapshot()["pose"]


@pytest.fixture
def robot(tmp_path):
    robot = Robot(tmp_path)
    yield robot
    ntcore.NetworkTableInstance.destroy(robot.nt)


def test_a_parked_robot_keeps_its_position(robot):
    pose = robot.run(6, lambda t: (3.0, 2.0, 90.0))
    assert (pose["source"], pose["x"], pose["y"]) == ("code", 3.0, 2.0)
    assert pose["h"] == pytest.approx(math.pi / 2, abs=1e-3)


def test_robot_code_stopping_ends_it(robot):
    robot.run(1, lambda t: (3.0, 2.0, 90.0))
    robot.pose.close()
    assert robot.run(3, None)["source"] == "none"


def test_a_broken_pose_is_not_covered_up(robot):
    robot.run(1, lambda t: (3.0, 2.0, 90.0))
    assert robot.run(3, lambda t: (math.nan, 2.0, 90.0))["source"] == "none"


def test_field2d_default_is_not_a_position(robot):
    assert robot.run(1, lambda t: (0.0, 0.0, 0.0))["source"] == "none"


def test_a_stall_while_driving_is_not_mistaken_for_parking(robot):
    robot.run(1, lambda t: (3.0 + 3 * t, 2.0, 0.0))
    robot.run(0.5, None)
    assert robot.engine.link.held() is None

