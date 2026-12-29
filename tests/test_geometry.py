"""Placing robots on the floor, checked against WPILib's geometry instead of our own."""

import math
from dataclasses import replace
from itertools import product

import numpy as np
import pytest
from wpimath.geometry import Pose2d, Pose3d, Rotation2d, Rotation3d, Transform2d, Transform3d, Translation3d

from space_estimator.config import Mount, Tracking
from space_estimator.geometry import CameraModel, Lens, rotation, to_field

WIDTH, HEIGHT, HFOV = 1280, 800, 70.0
FOCAL = WIDTH / 2 / math.tan(math.radians(HFOV / 2))
CFG = Tracking()
RADIUS, LOW, HIGH = CFG.robot_radius, CFG.bumper_bottom, CFG.bumper_top
LIMIT = 13.8  # squared standard deviations that 99.9% of errors stay within

FRONT = Mount(0.25, 0.0, 0.70, pitch=12)
OVER_US = Mount(-0.30, 0.0, 0.70, pitch=30)  # at our back, looking forward across the robot
MOUNTS = {
    "front": FRONT,
    "rear": Mount(-0.25, 0.0, 0.70, pitch=12, yaw=180),
    "left": Mount(0.0, 0.25, 0.70, pitch=12, yaw=90),
    "right corner": Mount(0.2, -0.2, 0.90, pitch=18, yaw=-45, roll=2),
}
every_mount = pytest.mark.parametrize("mount", MOUNTS.values(), ids=MOUNTS)


# Ground truth


def pixel(point, mount):
    """Where a robot-relative point appears, by WPILib's transforms and the pinhole formula."""
    turn = Rotation3d.fromDegrees(mount.roll, mount.pitch, mount.yaw)
    camera = Pose3d().transformBy(Transform3d(Translation3d(mount.x, mount.y, mount.z), turn))
    seen = Pose3d(Translation3d(*point), Rotation3d()).relativeTo(camera)
    assert seen.X() > 0, "the point is behind the camera"
    return np.array([WIDTH / 2 - FOCAL * seen.Y() / seen.X(), HEIGHT / 2 - FOCAL * seen.Z() / seen.X()])


def crop(shape):
    """The part of a polygon that is inside the image."""
    for axis, inward, edge in ((0, 1, 0), (0, -1, WIDTH - 1), (1, 1, 0), (1, -1, HEIGHT - 1)):
        kept = []
        for a, b in zip(shape, shape[1:] + shape[:1]):
            depth_a, depth_b = inward * (a[axis] - edge), inward * (b[axis] - edge)
            if depth_a >= 0:
                kept.append(a)
            if (depth_a < 0) != (depth_b < 0):
                kept.append(a + (b - a) * depth_a / (depth_a - depth_b))
        shape = kept
    return shape


def box_around(pixels):
    return (*np.min(pixels, axis=0), *np.max(pixels, axis=0))


def bumper_box(centre, heading, mount):
    """What a perfect detector draws: a box round all that shows of a square robot's bumper."""
    angles = math.radians(heading) + math.pi / 4 + np.arange(4) * math.pi / 2
    corners = centre + math.sqrt(2) * RADIUS * np.column_stack([np.cos(angles), np.sin(angles)])
    shown = []
    for a, b in zip(corners, np.roll(corners, -1, axis=0)):
        middle = (a + b) / 2
        if (middle - centre) @ ([mount.x, mount.y] - middle) > 0:  # this side faces the camera
            shown += crop([pixel(p, mount) for p in ((*a, HIGH), (*b, HIGH), (*b, LOW), (*a, LOW))])
    return box_around(shown)


def out_from(mount, distance, bearing):
    """The floor point this far from the camera, and this many degrees left of where it faces."""
    angle = math.radians(mount.yaw + bearing)
    return np.array([mount.x + distance * math.cos(angle), mount.y + distance * math.sin(angle)])


# The code under test


def camera(mount):
    return CameraModel(mount, (WIDTH, HEIGHT), Lens.from_fov((WIDTH, HEIGHT), HFOV))


def surprise(error, covariance):
    """How far out a position is, in squared standard deviations."""
    return error @ np.linalg.solve(covariance, error)


def check(mount, centre, heading, within):
    """The robot is found, and any error is one that the covariance owns up to."""
    position, covariance = camera(mount).locate(bumper_box(centre, heading, mount), CFG)
    error, robot = position - centre, f"robot at {centre.round(2)}, turned {heading} degrees"
    assert np.hypot(*error) < within, robot
    assert surprise(error, covariance) < LIMIT, robot


@pytest.mark.parametrize(
    "angles",
    [(10, 0, 0), (0, 20, 0), (0, 0, 90), (0, 12, 180), (3, -15, 180), (-8, 25, -135), (175, 10, 40)],
)
def test_rotation_matches_wpilib(angles):
    assert rotation(*angles) == pytest.approx(Rotation3d.fromDegrees(*angles).toMatrix())


# Finding robots


@every_mount
@pytest.mark.parametrize("distance", [1.7, 2.5, 4, 6, 9])
def test_finds_the_centre_of_a_robot(mount, distance):
    for bearing, heading in product((-12, 0, 12), (0, 20, 45, 70)):
        check(mount, out_from(mount, distance, bearing), heading, within=0.3)


@every_mount
@pytest.mark.parametrize("bearing", [-35, 35], ids=["right edge", "left edge"])
def test_robot_cut_in_half_by_the_side_of_the_image(mount, bearing):
    for distance, heading in product((2, 3, 5), (0, 20, 45, 70)):
        check(mount, out_from(mount, distance, bearing), heading, within=0.4)


@pytest.mark.parametrize("ahead, heading", [(1.45, 0), (1.1, 45), (1.4, 45)])
def test_robot_too_close_to_show_its_lower_edge(ahead, heading):
    centre = np.array([ahead, 0.0])
    assert bumper_box(centre, heading, FRONT)[3] > HEIGHT - 2, "it should run off the bottom"
    check(FRONT, centre, heading, within=0.3)


def test_close_robot_showing_only_a_corner():
    """The rest is below the image, off to one side, so the covariance has to allow for that."""
    for x, y, heading in ((1.4, 0.0, 15), (1.2, 0.4, 45), (1.2, 0.4, 60)):
        check(FRONT, np.array([x, y]), heading, within=0.8)


# Ignoring everything else


def test_nothing_above_the_horizon_is_a_robot():
    """Such as red shirts in the stands."""
    _, horizon = pixel((1e6, 0, FRONT.z), FRONT)
    for low in (horizon - 5, horizon / 2):
        assert camera(FRONT).locate((600, low - 40, 700, low), CFG) is None


@pytest.mark.parametrize("limit", [4.0, 8.0])
def test_max_range_is_obeyed(limit):
    for distance, found in ((limit - 0.5, True), (limit + 1.5, False)):
        box = bumper_box(out_from(FRONT, distance, 0), 0, FRONT)
        assert (camera(FRONT).locate(box, Tracking(max_range=limit)) is not None) == found


def test_box_reaching_inside_our_own_footprint_is_ignored():
    floor = [pixel((x, y, LOW), OVER_US) for x in (0.3, RADIUS) for y in (-0.3, 0.3)]
    assert camera(OVER_US).locate(box_around(floor), CFG) is None


def test_our_own_bumper_is_ignored():
    """From behind and above only its top shows, because our own robot hides the rest."""
    top = [pixel((x, y, HIGH), OVER_US) for x in (RADIUS - 0.08, RADIUS) for y in (-RADIUS, RADIUS)]
    assert camera(OVER_US).locate(box_around(top), CFG) is None


# Uncertainty


@every_mount
def test_uncertainty_follows_the_line_of_sight_and_grows_with_distance(mount):
    lengths = []
    for distance in (2.5, 4, 6, 9):
        centre = out_from(mount, distance, 10)
        _, covariance = camera(mount).locate(bumper_box(centre, 20, mount), CFG)
        assert covariance == pytest.approx(covariance.T)
        (short, long), axes = np.linalg.eigh(covariance)
        assert 0 < short < long
        toward = (centre - [mount.x, mount.y]) / distance
        assert abs(axes[:, 1] @ toward) > 0.99  # within 8 degrees
        lengths.append(long)
    assert np.all(np.diff(lengths) > 0)


def test_covariance_allows_for_the_errors_config_expects():
    """The tracker would take a robot further out than its covariance allows for a new one."""
    rng, beyond = np.random.default_rng(0), 0
    for _ in range(200):
        centre = out_from(FRONT, rng.uniform(2.5, 7), rng.uniform(-12, 12))
        pitch, roll = rng.normal((FRONT.pitch, FRONT.roll), CFG.tilt_noise)
        box = bumper_box(centre, rng.uniform(0, 90), replace(FRONT, pitch=pitch, roll=roll))
        position, covariance = camera(FRONT).locate(box + rng.normal(0, CFG.pixel_noise, 4), CFG)
        beyond += surprise(position - centre, covariance) > LIMIT
    assert beyond <= 4  # 2%


# Changing frames


@pytest.mark.parametrize("pose", [(3.0, 2.0, 0.0), (8.0, 4.0, math.pi / 2), (12.5, 6.0, -2.5)])
def test_to_field_matches_wpilib(pose):
    position, covariance = np.array([2.0, -0.7]), np.array([[0.5, 0.1], [0.1, 0.05]])
    expected = Pose2d(*pose).transformBy(Transform2d(*position, 0))
    moved, turned = to_field(pose, position, covariance)
    assert moved == pytest.approx([expected.X(), expected.Y()])
    assert to_field(pose, position) == pytest.approx(moved)
    for degrees in (0, 45, 90, 135):  # the spread in any direction turns with the robot
        before = Rotation2d.fromDegrees(degrees)
        after = before + Rotation2d(pose[2])
        d, e = np.array([before.cos(), before.sin()]), np.array([after.cos(), after.sin()])
        assert e @ turned @ e == pytest.approx(d @ covariance @ d)


@every_mount
def test_project_matches_wpilib(mount):
    ahead, behind = (*out_from(mount, 3, 10), LOW), (*out_from(mount, -3, 0), LOW)
    pixels = camera(mount).project([ahead, behind])
    assert pixels[0] == pytest.approx(pixel(ahead, mount))
    assert np.isnan(pixels[1]).all()


# PhotonVision's eight coefficients
WEBCAM = [-0.281, 0.025, 0.001, 0.0, 0.163, 0.0, 0.0, 0.0]
WIDE = [0.806, 0.118, 0.0, 0.0, 0.002, 1.139, 0.299, 0.014]


@pytest.mark.parametrize(
    "focal, distortion",
    [pytest.param(1068, WEBCAM, id="webcam"), pytest.param(640, WIDE, id="114 degrees")],
)
def test_lens_distortion_is_undone(focal, distortion):
    matrix = np.array([[focal, 0, 650], [0, focal, 390], [0, 0, 1.0]])
    model = CameraModel(FRONT, (WIDTH, HEIGHT), Lens(matrix, np.array(distortion)))
    pixels = np.array(list(product(range(0, WIDTH, 80), range(0, HEIGHT, 80))), float)
    rays = model.lens.rays(pixels)
    assert np.abs(rays - Lens(matrix).rays(pixels)).max() > 0.02, "the lens should bend some rays"
    points = model.origin + 3 * rays @ model.to_robot.T
    assert np.abs(model.project(points) - pixels).max() < 1
