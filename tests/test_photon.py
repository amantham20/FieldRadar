"""What arrives over NetworkTables from PhotonVision and robot code, and what goes back.

Messages are sent with their own timestamps instead of through ntcore._setNow, which can't be
undone: the clock would stay frozen for every test that runs afterwards.
"""

import gc
import math
import socket
import time
from dataclasses import replace
from types import SimpleNamespace

import ntcore
import pytest
import wpilib
from photonlibpy.networktables.NTTopicSet import NTTopicSet
from photonlibpy.packet import Packet
from photonlibpy.targeting.multiTargetPNPResult import MultiTargetPNPResult, PnpResult
from photonlibpy.targeting.photonPipelineResult import PhotonPipelineMetadata, PhotonPipelineResult
from photonlibpy.targeting.photonTrackedTarget import PhotonTrackedTarget
from photonlibpy.targeting.TargetCorner import TargetCorner
from robotpy_apriltag import AprilTagField, AprilTagFieldLayout
from wpimath.geometry import Pose2d, Pose3d, Rotation2d, Rotation3d, Transform3d
from wpimath.kinematics import ChassisSpeeds

from space_estimator import photon
from space_estimator.config import Config, Mount, RobotCamera
from space_estimator.photon import PhotonFeed, PoseHistory, RobotLink, detections, field_layout, pose_from_tags

VERSION = PhotonPipelineResult.photonStruct.MESSAGE_VERSION
ANOTHER_VERSION = "0" * 32
COPROCESSOR_CLOCK = 987_654_321_000  # PhotonVision's microseconds have nothing to do with ours

CAMERA = RobotCamera("front", Mount(0.25, 0.0, 0.7), (1280, 800))
TAG_MOUNT = Mount(x=0.25, y=-0.2, z=0.5, pitch=-20.0, yaw=35.0, roll=4.0)
LAYOUT = AprilTagFieldLayout.loadField(AprilTagField.k2026RebuiltWelded)
POSE_TOPIC = "/Drive/Pose"
CONFIG = Config(team=1234, pose_topic=POSE_TOPIC)


class Camera:
    """Publishes one camera's results exactly as PhotonVision does, at times the test chooses."""

    def __init__(self, nt, name="front"):
        self.topics = NTTopicSet(nt.getTable("photonvision").getSubTable(name))
        self.topics.updateEntries()

    def send(self, received, targets=(), multitag=None, latency=0.03, sequence=1):
        published = int(received * 1e6) + COPROCESSOR_CLOCK
        meta = PhotonPipelineMetadata(published - round(latency * 1e6), published, sequence, 0)
        result = PhotonPipelineResult(metadata=meta, targets=list(targets), multitagResult=multitag)
        self.topics.rawBytesEntry.set(pack(result), int(received * 1e6))


def pack(result):
    return PhotonPipelineResult.photonStruct.pack(result).getData()


def bumper(box=(600, 470, 680, 490), kind=0, confidence=0.9):
    """A robot as PhotonVision's object detector reports it."""
    u0, v0, u1, v1 = box
    corners = [TargetCorner(u0, v1), TargetCorner(u0, v0), TargetCorner(u1, v0), TargetCorner(u1, v1)]
    return PhotonTrackedTarget(minAreaRectCorners=corners, objDetectId=kind, objDetectConf=confidence)


def found(*targets, camera=CAMERA):
    return detections(PhotonPipelineResult(targets=list(targets)), camera).detections


def wait_for(condition, seconds=60):
    """Waits for the network. Generous, because the computer may be busy."""
    deadline = time.monotonic() + seconds
    while not (result := condition()):
        if time.monotonic() > deadline:
            raise TimeoutError("nothing arrived")
        time.sleep(0.005)
    return result


def networktables():
    # ntcore gives a destroyed instance's number to the next one. A publisher forgotten by an
    # earlier test would then close one of ours when Python finally collects it.
    gc.collect()
    return ntcore.NetworkTableInstance.create()


@pytest.fixture
def nt():
    """The robot's NetworkTables, without a network."""
    instance = networktables()
    instance.startLocal()
    yield instance
    ntcore.NetworkTableInstance.destroy(instance)


@pytest.fixture
def network():
    """A robot and an estimator with a real connection between them."""
    robot, estimator = networktables(), networktables()
    with socket.create_server(("127.0.0.1", 0)) as free:
        port = free.getsockname()[1]
    robot.startServer("", "127.0.0.1", 0, port)
    estimator.setServer("127.0.0.1", port)
    estimator.startClient4("space-estimator")
    yield robot, estimator
    estimator.stopClient()
    robot.stopServer()
    ntcore.NetworkTableInstance.destroy(estimator)
    ntcore.NetworkTableInstance.destroy(robot)


@pytest.fixture
def clock(monkeypatch):
    """Lets the test decide what time it is."""
    clock = SimpleNamespace(time=100.0)
    monkeypatch.setattr(photon, "now", lambda: clock.time)
    return clock


# Detections


def test_a_detection_arrives_intact(nt, clock):
    feed, camera = PhotonFeed(nt, "front"), Camera(nt)
    clock.time = 12.5
    camera.send(12.5, [bumper((600, 470, 680, 490), kind=1, confidence=0.9)], latency=0.04)
    [result] = feed.poll()
    frame = detections(result, CAMERA)
    assert frame.published == pytest.approx(12.5)
    assert frame.captured == pytest.approx(12.46)
    [robot] = frame.detections
    assert robot.box == (600, 470, 680, 490)
    assert robot.alliance == "blue"
    assert robot.confidence == pytest.approx(0.9)


def received(feed):
    return [result.ntReceiveTimestampMicros / 1e6 for result in feed.poll()]


def test_results_arrive_once_each_and_in_order(nt, clock):
    feed, camera = PhotonFeed(nt, "front"), Camera(nt)
    assert feed.poll() == []
    camera.send(100.0)
    assert received(feed) == [100.0]
    clock.time = 100.1
    for moment in (100.02, 100.06, 100.1):
        camera.send(moment)
    assert received(feed) == pytest.approx([100.02, 100.06, 100.1])
    assert feed.poll() == []


@pytest.mark.parametrize("drift", [-0.4, 0.4])
def test_clock_drift_is_cancelled_but_delays_are_not(nt, clock, drift):
    feed, camera = PhotonFeed(nt, "front"), Camera(nt)
    camera.send(clock.time)
    assert received(feed) == [100.0]
    for _ in range(80):  # 40 seconds in which the clocks drift apart
        clock.time += 0.5
        camera.send(clock.time + drift)
        newest = received(feed)
    assert newest == pytest.approx([clock.time])
    clock.time += 0.5
    camera.send(clock.time + drift - 0.2)  # held up on the way
    assert received(feed) == pytest.approx([clock.time - 0.2])


def test_an_unplugged_camera_is_silent(nt, clock):
    feed, camera = PhotonFeed(nt, "front"), Camera(nt)
    camera.send(clock.time, [bumper()], sequence=0)
    assert feed.poll() == []
    assert not feed.alive()


def test_only_red_and_blue_classes_are_robots():
    game_piece, apriltag = 2, -1
    robots = found(*(bumper(kind=kind) for kind in (0, 1, game_piece, apriltag)))
    assert [r.alliance for r in robots] == ["red", "blue"]

    camera = replace(CAMERA, red_classes=[3, 5], blue_classes=[0])
    robots = found(*(bumper(kind=kind) for kind in (0, 1, 3, 5)), camera=camera)
    assert [r.alliance for r in robots] == ["blue", "red", "red"]


def test_unsure_detections_are_ignored():
    guesses = [bumper(confidence=c) for c in (0.3, 0.49, 0.5, 0.8)]
    assert [round(r.confidence, 2) for r in found(*guesses)] == [0.5, 0.8]
    assert len(found(*guesses, camera=replace(CAMERA, min_confidence=0.6))) == 1


def test_the_box_goes_around_whichever_corners_there_are():
    tilted = [TargetCorner(600, 480), TargetCorner(640, 470), TargetCorner(680, 485), TargetCorner(640, 495)]
    target = PhotonTrackedTarget(objDetectId=0, objDetectConf=0.9)
    assert found(target) == []
    assert [r.box for r in found(replace(target, minAreaRectCorners=tilted))] == [(600, 470, 680, 495)]
    assert [r.box for r in found(replace(target, detectedCorners=tilted))] == [(600, 470, 680, 495)]


def test_a_message_cut_short_shows_no_robots(nt):
    feed, camera = PhotonFeed(nt, "front"), Camera(nt)
    whole = pack(PhotonPipelineResult(targets=[bumper()]))
    for length in (0, 1, 40, 100):
        camera.topics.rawBytesEntry.set(whole[:length])
        assert [r for result in feed.poll() for r in detections(result, CAMERA).detections] == []


@pytest.mark.parametrize(
    "type_version",
    [pytest.param(ANOTHER_VERSION, id="its own message type"), pytest.param(VERSION, id="our message type")],
)
def test_another_photonvision_version_is_reported_and_never_decoded(nt, type_version):
    feed = PhotonFeed(nt, "front")
    assert not feed.exists()
    topic = nt.getRawTopic("/photonvision/front/rawBytes")
    old = topic.publish(f"photonstruct:PhotonPipelineResult:{type_version}")
    topic.setProperty("message_uuid", ANOTHER_VERSION)
    old.set(pack(PhotonPipelineResult(targets=[bumper()])))
    assert feed.exists()
    assert feed.version_mismatch()
    assert feed.poll() == []

    old.close()  # PhotonVision restarts after an update, while we keep running
    Camera(nt).send(20)
    assert not feed.version_mismatch()
    assert len(feed.poll()) == 1


def test_frame_rate_latency_and_silence(nt, clock):
    feed, camera = PhotonFeed(nt, "front"), Camera(nt)
    assert not feed.alive()
    for _ in range(60):
        clock.time += 0.05
        camera.send(clock.time, latency=0.035)
        feed.poll()
    assert feed.alive()
    assert feed.fps == pytest.approx(20, rel=0.02)
    assert feed.latency == pytest.approx(35)
    clock.time += 1.5
    assert not feed.alive()


# Calibration


def test_calibration_appears_once_published(nt):
    feed, camera = PhotonFeed(nt, "front"), Camera(nt)
    assert feed.lens() is None
    camera.topics.cameraIntrinsicsPublisher.set([])  # what an uncalibrated camera sends
    camera.topics.cameraDistortionPublisher.set([])
    assert feed.lens() is None

    distortion = [0.1, -0.2, 0.001, 0.002, 0.05, 0.0, 0.0, 0.0]
    camera.topics.cameraIntrinsicsPublisher.set([900, 0, 640, 0, 910, 400, 0, 0, 1])
    camera.topics.cameraDistortionPublisher.set(distortion)
    lens = feed.lens()
    assert lens.matrix.tolist() == [[900, 0, 640], [0, 910, 400], [0, 0, 1]]
    assert lens.distortion.tolist() == distortion
    assert feed.lens() is lens


def test_a_new_calibration_replaces_the_old_one(nt):
    feed, camera = PhotonFeed(nt, "front"), Camera(nt)
    camera.topics.cameraIntrinsicsPublisher.set([450, 0, 320, 0, 450, 200, 0, 0, 1])
    assert feed.lens().matrix[0, 0] == 450
    camera.topics.cameraIntrinsicsPublisher.set([900, 0, 640, 0, 900, 400, 0, 0, 1])
    assert feed.lens().matrix[0, 0] == 900
    assert feed.lens().distortion is None
    camera.topics.cameraDistortionPublisher.set([0.1] * 5)  # the two arrive separately
    assert feed.lens().distortion.tolist() == [0.1] * 5


@pytest.mark.parametrize(
    "matrix",
    [
        pytest.param([900.0] * 8, id="too short"),
        pytest.param([900.0] * 10, id="too long"),
        pytest.param([0.0] * 9, id="all zero"),
        pytest.param([-900, 0, 640, 0, 900, 400, 0, 0, 1], id="negative"),
        pytest.param([math.nan] * 9, id="not numbers"),
    ],
)
def test_a_broken_calibration_is_ignored(nt, matrix):
    feed, camera = PhotonFeed(nt, "front"), Camera(nt)
    camera.topics.cameraIntrinsicsPublisher.set(matrix)
    assert feed.lens() is None


def test_broken_distortion_does_not_spoil_the_calibration(nt):
    feed, camera = PhotonFeed(nt, "front"), Camera(nt)
    camera.topics.cameraIntrinsicsPublisher.set([900, 0, 640, 0, 900, 400, 0, 0, 1])
    camera.topics.cameraDistortionPublisher.set([0.1, 0.2, 0.3])
    assert feed.lens().matrix[0, 0] == 900
    assert feed.lens().distortion is None


# Over a real connection


def test_detections_and_results_cross_the_network(network):
    robot, estimator = network
    camera, feed, link = Camera(robot), PhotonFeed(estimator, "front"), RobotLink(estimator, CONFIG)
    results = robot.getStructArrayTopic("/SpaceEstimator/Robots", Pose2d).subscribe([])
    camera.send(12.5, [bumper((600, 470, 680, 490))])
    link.publish([{"x": 1.5, "y": 2.5, "team": 254, "alliance": "red"}])

    [result] = wait_for(feed.poll)
    assert [r.box for r in detections(result, CAMERA).detections] == [(600, 470, 680, 490)]
    assert not feed.version_mismatch()
    assert [(p.X(), p.Y()) for p in wait_for(results.get)] == [(1.5, 2.5)]


def test_a_misspelled_camera_is_told_the_real_names(network):
    robot, estimator = network
    front, rear = Camera(robot, "front"), Camera(robot, "rear")
    front.send(12.5)
    rear.send(12.5)
    feed = PhotonFeed(estimator, "frnt")
    # The server answers in order, so once this gets through the names have had their chance.
    last, arrived = robot.getBooleanTopic("/last").publish(), estimator.getBooleanTopic("/last").subscribe(False)
    last.set(True)
    wait_for(arrived.get)
    assert not feed.exists()
    assert feed.other_cameras() == ["front", "rear"]


# Our own past poses


def history(*samples):
    past = PoseHistory()
    for moment, x, y, degrees in samples:
        past.add(moment, x, y, math.radians(degrees))
    return past


def test_poses_in_between_are_interpolated():
    past = history((1.0, 0, 0, 0), (2.0, 4, -2, 40), (3.0, 4, 0, 40))
    assert past.at(1.25, slack=0) == pytest.approx((1, -0.5, math.radians(10)))
    assert past.at(2.0, slack=0) == pytest.approx((4, -2, math.radians(40)))
    assert past.at(2.5, slack=0) == pytest.approx((4, -1, math.radians(40)))


@pytest.mark.parametrize(
    "before, after, halfway",
    [(170, -170, 180), (-170, 170, 180), (-10, 10, 0), (100, 80, 90), (350, 370, 0), (-179, 170, 175.5)],
)
def test_headings_turn_the_short_way(before, after, halfway):
    heading = history((1, 0, 0, before), (2, 0, 0, after)).at(1.5, slack=0)[2]
    assert math.remainder(heading - math.radians(halfway), math.tau) == pytest.approx(0, abs=1e-9)


def test_moments_outside_the_history_need_slack():
    past = history((1.0, 1, 0, 0), (2.0, 2, 0, 0))
    assert past.at(0.9, slack=0.15) == (1, 0, 0)
    assert past.at(2.1, slack=0.15) == (2, 0, 0)
    assert past.at(0.8, slack=0.15) is None
    assert past.at(2.2, slack=0.15) is None
    assert PoseHistory().at(1.0, slack=100) is None


def test_only_recent_poses_are_kept():
    past = history(*((t / 10, t / 10, 0, 0) for t in range(101)))
    assert past.latest()[0] == 10
    assert past.at(8.5, slack=0) == pytest.approx((8.5, 0, 0))
    assert past.at(7.5, slack=0) is None


@pytest.mark.parametrize(
    "bad",
    [
        pytest.param((3.0, math.nan, 0, 0), id="x is NaN"),
        pytest.param((3.0, 0, math.inf, 0), id="y is infinite"),
        pytest.param((3.0, 0, 0, math.nan), id="heading is NaN"),
        pytest.param((2.0, 9, 9, 90), id="same moment again"),
        pytest.param((1.5, 9, 9, 90), id="out of order"),
    ],
)
def test_bad_poses_leave_no_trace(bad):
    past = history((1.0, 1, 1, 0), (2.0, 2, 2, 0), bad)
    assert past.latest() == (2.0, (2, 2, 0))
    assert past.at(1.5, slack=0) == (1.5, 1.5, 0)


# Our pose from AprilTags


def camera_on_field(x, y, degrees):
    """Where the tag camera is, worked out by hand to check the code that does the reverse."""
    turn = math.radians(degrees)
    return Pose3d(
        x + math.cos(turn) * TAG_MOUNT.x - math.sin(turn) * TAG_MOUNT.y,
        y + math.sin(turn) * TAG_MOUNT.x + math.cos(turn) * TAG_MOUNT.y,
        TAG_MOUNT.z,
        Rotation3d(math.radians(TAG_MOUNT.roll), math.radians(TAG_MOUNT.pitch), turn + math.radians(TAG_MOUNT.yaw)),
    )


def tag(eye, number, ambiguity=0.05, area=1.0):
    """An AprilTag as PhotonVision reports it to a camera placed at eye."""
    seen = Transform3d(eye, LAYOUT.getTagPose(number) or Pose3d())
    return PhotonTrackedTarget(fiducialId=number, bestCameraToTarget=seen, poseAmbiguity=ambiguity, area=area)


def pose_through_photonvision(**result):
    arrived = PhotonPipelineResult.photonStruct.unpack(Packet(pack(PhotonPipelineResult(**result))))
    return pose_from_tags(arrived, TAG_MOUNT, LAYOUT)


@pytest.mark.parametrize("tags", ["several", "one"])
@pytest.mark.parametrize("x, y, degrees", [(5.0, 3.0, 0.0), (2.5, 6.0, 120.0), (14.0, 1.0, -170.0)])
def test_tags_place_us_on_the_field(tags, x, y, degrees):
    eye = camera_on_field(x, y, degrees)
    if tags == "several":
        best = Transform3d(eye.translation(), eye.rotation())
        result = {"multitagResult": MultiTargetPNPResult(PnpResult(best=best), [1, 2])}
    else:
        result = {"targets": [tag(eye, 10)]}
    pose = pose_through_photonvision(**result)
    assert pose[:2] == pytest.approx((x, y), abs=1e-6)
    assert math.remainder(pose[2] - math.radians(degrees), math.tau) == pytest.approx(0, abs=1e-6)


def test_the_largest_clear_tag_is_used():
    here, elsewhere = camera_on_field(5, 3, 0), camera_on_field(9, 6, 90)
    targets = [
        tag(elsewhere, 10, ambiguity=0.6, area=9.0),
        tag(elsewhere, 11, area=0.5),
        tag(here, 12, area=4.0),
    ]
    assert pose_through_photonvision(targets=targets) == pytest.approx((5, 3, 0), abs=1e-6)


@pytest.mark.parametrize(
    "targets",
    [
        pytest.param([], id="no tags"),
        pytest.param([tag(Pose3d(), 10, ambiguity=0.21)], id="might be mirrored"),
        pytest.param([tag(Pose3d(), 10, ambiguity=-1.0)], id="camera not calibrated"),
        pytest.param([tag(Pose3d(), 99)], id="not on this field"),
        pytest.param([bumper()], id="a robot"),
    ],
)
def test_unusable_tags_give_no_pose(targets):
    assert pose_through_photonvision(targets=targets) is None


# Robot code


def test_field2d_is_understood_without_any_settings():
    link = RobotLink(ntcore.NetworkTableInstance.getDefault(), Config(team=1234))
    field = wpilib.Field2d()
    wpilib.SmartDashboard.putData("Field", field)
    assert link.poses() == []  # it sends (0, 0) until code sets a pose
    field.setRobotPose(Pose2d(4, 2, Rotation2d.fromDegrees(90)))
    assert link.poses()[-1][1:] == pytest.approx((4, 2, math.pi / 2))


def test_poses_as_numbers(nt, clock):
    link, robot = RobotLink(nt, CONFIG), nt.getDoubleArrayTopic(POSE_TOPIC).publish()
    assert link.poses() == []
    robot.set([4.0, 2.0, 90.0], 100_000_000)
    assert link.poses() == [pytest.approx((100, 4, 2, math.pi / 2))]
    clock.time += 0.02
    robot.set([4.1, 2.0, -180.0, 9.0, 9.0, 9.0], 100_020_000)
    assert link.poses() == [pytest.approx((100.02, 4.1, 2, -math.pi))]
    assert link.poses() == []


def test_poses_as_a_struct(nt, clock):
    link, robot = RobotLink(nt, CONFIG), nt.getStructTopic(POSE_TOPIC, Pose2d).publish()
    robot.set(Pose2d(4, 2, Rotation2d(1.5)), 100_000_000)
    [pose] = link.poses()
    assert pose == pytest.approx((100, 4, 2, 1.5))


@pytest.mark.parametrize(
    "publish",
    [
        pytest.param(lambda nt: (nt.getStringTopic(POSE_TOPIC), "4, 2, 90"), id="text"),
        pytest.param(lambda nt: (nt.getDoubleTopic(POSE_TOPIC), 4.0), id="one number"),
        pytest.param(lambda nt: (nt.getBooleanTopic(POSE_TOPIC), True), id="yes or no"),
        pytest.param(lambda nt: (nt.getIntegerArrayTopic(POSE_TOPIC), [4, 2, 90]), id="whole numbers"),
        pytest.param(lambda nt: (nt.getDoubleArrayTopic(POSE_TOPIC), []), id="no numbers"),
        pytest.param(lambda nt: (nt.getDoubleArrayTopic(POSE_TOPIC), [4.0, 2.0]), id="two numbers"),
        pytest.param(lambda nt: (nt.getStructTopic(POSE_TOPIC, Pose3d), Pose3d()), id="3D pose"),
        pytest.param(lambda nt: (nt.getStructArrayTopic(POSE_TOPIC, Pose2d), [Pose2d()]), id="list of poses"),
        # Also three doubles, so only its name gives it away.
        pytest.param(lambda nt: (nt.getStructTopic(POSE_TOPIC, ChassisSpeeds), ChassisSpeeds(1, 2, 3)), id="speeds"),
    ],
)
def test_anything_else_is_not_a_pose(nt, publish):
    link = RobotLink(nt, CONFIG)
    topic, value = publish(nt)
    robot = topic.publish()
    robot.set(value)
    assert link.poses() == []


class Driving:
    """Robot code that publishes a pose, and an estimator that reads it."""

    def __init__(self, nt, clock):
        self.link, self.clock = RobotLink(nt, CONFIG), clock
        self.topic = nt.getDoubleArrayTopic(POSE_TOPIC)
        self.robot = self.topic.publish()

    def go(self, x, y, degrees, after=0.02):
        self.clock.time += after
        self.robot.set([x, y, degrees], int(self.clock.time * 1e6))
        return self.link.poses()


@pytest.fixture
def driving(nt, clock):
    return Driving(nt, clock)


def test_the_last_pose_is_held_while_robot_code_runs(driving):
    assert driving.link.held() is None
    driving.go(4.0, 2.0, 90.0)
    driving.clock.time += 60
    assert driving.link.poses() == []
    assert driving.link.held() == pytest.approx((4, 2, math.pi / 2))
    driving.go(4.001, 2.0, 90.0)
    assert driving.link.held() == pytest.approx((4.001, 2, math.pi / 2))


def test_nothing_is_held_once_robot_code_stops_publishing(driving):
    driving.go(4.0, 2.0, 90.0)
    driving.robot.close()
    assert driving.link.held() is None
    driving.robot = driving.topic.publish()  # restarted, but without a pose yet
    assert driving.link.poses() == []
    assert driving.link.held() is None


def test_nothing_is_held_once_the_connection_is_lost(network):
    server, estimator = network
    link, robot = RobotLink(estimator, CONFIG), server.getDoubleArrayTopic(POSE_TOPIC).publish()
    robot.set([4.0, 2.0, 90.0])
    wait_for(link.poses)
    assert link.held()
    server.stopServer()
    wait_for(lambda: not link.connected())
    assert link.held() is None


@pytest.mark.parametrize("bad", [math.nan, math.inf])
def test_impossible_poses_are_dropped_and_nothing_is_held(driving, bad):
    driving.go(4.0, 2.0, 90.0)
    assert driving.go(bad, 2.0, 90.0) == []
    assert driving.link.held() is None
    assert len(driving.go(4.0, 2.0, 90.0)) == 1
    assert driving.link.held()


@pytest.mark.parametrize("step", [(0.04, 0, 0), (0, 0, 2)], ids=["driving", "turning"])
def test_a_pose_that_froze_on_the_move_is_not_held_at_first(driving, step):
    for i in range(3):
        driving.go(*(start + i * change for start, change in zip((4, 2, 170), step)))
    assert driving.link.held() is None
    driving.clock.time += 0.9
    assert driving.link.held() is None
    driving.clock.time += 0.2
    assert driving.link.held()


def test_the_corner_of_the_field_is_not_a_pose(nt, clock):
    link, robot = RobotLink(nt, CONFIG), nt.getDoubleArrayTopic(POSE_TOPIC).publish()
    robot.set([0.0, 0.0, 0.0], 99_000_000)
    robot.set([0.0, 0.0, 90.0], 99_100_000)
    assert link.poses() == []
    robot.set([0.0, 2.0, 0.0], 99_200_000)
    robot.set([4.0, 0.0, 0.0], 99_300_000)
    assert [pose[1:] for pose in link.poses()] == [(0, 2, 0), (4, 0, 0)]


def test_match_and_alliance_come_from_fms(nt):
    link, fms = RobotLink(nt, CONFIG), nt.getTable("FMSInfo")
    assert link.alliance() is None
    assert link.match() == (0, 0)
    is_red = fms.getBooleanTopic("IsRedAlliance").publish()
    control = fms.getIntegerTopic("FMSControlData").publish()
    kind = fms.getIntegerTopic("MatchType").publish()
    number = fms.getIntegerTopic("MatchNumber").publish()
    is_red.set(True)  # what WPILib says before it knows
    control.set(0x01)
    assert link.alliance() is None
    control.set(0x20 | 0x01)
    kind.set(2)
    number.set(12)
    assert link.alliance() == "red"
    assert link.match() == (2, 12)
    is_red.set(False)
    assert link.alliance() == "blue"
    is_red.set(True)
    control.set(0)  # the Driver Station disconnects
    assert link.alliance() == "blue"


def test_robot_code_can_read_the_results(nt):
    link, table = RobotLink(nt, CONFIG), nt.getTable("SpaceEstimator")
    robots = table.getStructArrayTopic("Robots", Pose2d).subscribe([])
    teams = table.getIntegerArrayTopic("Teams").subscribe([])
    is_red = table.getBooleanArrayTopic("IsRed").subscribe([])
    link.publish(
        [
            {"x": 1.5, "y": 2.5, "team": 254, "alliance": "red"},
            {"x": 3.5, "y": 4.5, "team": None, "alliance": "blue"},
        ]
    )
    assert robots.get() == [Pose2d(1.5, 2.5, 0), Pose2d(3.5, 4.5, 0)]
    assert teams.get() == [254, 0]
    assert is_red.get() == [True, False]
    link.publish([])
    assert (robots.get(), teams.get(), is_red.get()) == ([], [], [])


def test_unchanged_results_are_sent_every_time(network):
    robot, estimator = network
    link, table = RobotLink(estimator, CONFIG), robot.getTable("SpaceEstimator")
    everything = ntcore.PubSubOptions(sendAll=True, keepDuplicates=True, pollStorage=20)
    subscribers = [
        table.getStructArrayTopic("Robots", Pose2d).subscribe([], everything),
        table.getIntegerArrayTopic("Teams").subscribe([], everything),
        table.getBooleanArrayTopic("IsRed").subscribe([], everything),
    ]
    parked = [{"x": 1.5, "y": 2.5, "team": 254, "alliance": "red"}]
    link.publish(parked)
    for subscriber in subscribers:  # until both sides have met, only the newest value is kept
        wait_for(subscriber.readQueue)
    for _ in range(5):
        link.publish(parked)
    for subscriber, value in zip(subscribers, ([Pose2d(1.5, 2.5, 0)], [254], [True])):
        received = []
        wait_for(lambda: received.extend(subscriber.readQueue()) or len(received) >= 5)
        assert [r.value for r in received] == [value] * 5


# The field


def test_field_layouts_load_by_name_or_from_a_file(tmp_path):
    assert field_layout("k2026RebuiltWelded") == LAYOUT
    LAYOUT.serialize(str(tmp_path / "exported.json"))
    assert field_layout(str(tmp_path / "exported.json")) == LAYOUT


def test_an_unknown_field_is_answered_with_the_known_ones():
    with pytest.raises(ValueError, match="'k2026Rebuilt' is unknown.*k2026RebuiltAndyMark, k2026RebuiltWelded"):
        field_layout("k2026Rebuilt")


def test_a_missing_layout_file_is_explained_like_other_mistakes(tmp_path):
    with pytest.raises(ValueError, match="exported.json"):
        field_layout(str(tmp_path / "exported.json"))
