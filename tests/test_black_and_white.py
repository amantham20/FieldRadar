"""Cameras that can't tell red from blue, so the team number has to say which alliance."""

import cv2
import numpy as np
import pytest

from field_radar import config, identity
from field_radar.photon import detections
from field_radar.reader import bumper_strip
from field_radar.tracker import Track, Tracker

from test_end_to_end import play, score
from test_reader import CONVINCING, PHOTOS, ROBOTS, reader  # noqa: F401

ROSTER = {"red": [1678, 254, 2910], "blue": [1234, 118, 6328]}
OURS = 1234


def track(number: int, alliance: str | None = None, team: int | None = None) -> Track:
    evidence = {team: 0.0, identity.OTHER: -identity.EVIDENCE_LIMIT} if team else {}
    if team:
        others = [t for teams in ROSTER.values() for t in teams if t != team]
        evidence.update(dict.fromkeys(others, -identity.EVIDENCE_LIMIT))
    state = np.array([number * 3.0, 0.0, 0.0, 0.0])  # far enough apart not to be doubles
    return Track(number, alliance, state, np.eye(4), 0.0, 0.0, hits=10, evidence=evidence)


def resolve(*tracks: Track) -> dict:
    return identity.resolve(list(tracks), ROSTER, OURS, {t.id for t in tracks})[0]


@pytest.mark.parametrize("team", [254, 6328])
def test_a_number_names_a_robot_of_unknown_colour(team):
    assert resolve(track(1, team=team))[1].team == team


def test_the_last_robot_is_named_by_elimination():
    others = [track(i, team=t) for i, t in enumerate([1678, 254, 2910, 118], 1)]
    found = resolve(*others, track(5))[5]
    assert (found.team, found.source) == (6328, "elimination")


def test_a_seen_colour_still_rules_out_the_other_alliance():
    """One camera in colour and one not: the colour one's robots keep their alliance."""
    found = resolve(track(1, "blue"), track(2, team=254))
    assert found[1].team not in ROSTER["red"]
    assert found[2].team == 254


def test_a_false_detection_cannot_crowd_out_a_robot_that_was_read():
    real = [track(i, team=t) for i, t in enumerate([1678, 254, 2910, 118, 6328], 1)]
    false = track(6)
    false.hits = 50
    found = resolve(*real, false)
    assert found[5].team == 6328
    assert found[6].team is None


@pytest.mark.parametrize("first, second", [(None, "red"), ("red", None)])
def test_the_same_robot_from_both_kinds_of_camera_is_merged(first, second):
    kept, double = track(1, first), track(1, second)
    double.id, double.hits, kept.confirmed, double.confirmed = 2, 5, True, True
    tracker = Tracker(config.Tracking(), (16.5, 8.0))
    tracker.tracks = [kept, double]
    tracker.prune(0.0)
    assert [(t.id, t.alliance) for t in tracker.tracks] == [(1, "red")]


@pytest.mark.parametrize("photo", sorted(ROBOTS))
def test_real_bumpers_are_read_without_colour(reader, photo):  # noqa: F811
    team, _, box = ROBOTS[photo]
    grey = cv2.imread(str(PHOTOS / f"{photo}.jpg"), cv2.IMREAD_GRAYSCALE)
    strip = bumper_strip(cv2.cvtColor(grey, cv2.COLOR_GRAY2BGR), box)
    scores = reader.read(strip, [team, 254, 1678, 118, 2056], black_and_white=True).scores
    assert scores[team] - max(v for t, v in scores.items() if t != team) >= CONVINCING


def test_class_is_ignored_without_colour():
    from photonlibpy.targeting.photonPipelineResult import PhotonPipelineResult
    from photonlibpy.targeting.photonTrackedTarget import PhotonTrackedTarget
    from photonlibpy.targeting.TargetCorner import TargetCorner

    corners = [TargetCorner(0, 0), TargetCorner(90, 0), TargetCorner(90, 20), TargetCorner(0, 20)]
    targets = [
        PhotonTrackedTarget(objDetectId=kind, objDetectConf=0.9, minAreaRectCorners=corners)
        for kind in (0, 1, 2)
    ]
    mount = config.Mount(0, 0, 0.7)
    camera = config.RobotCamera("mono", mount, (1280, 800), black_and_white=True)
    result = PhotonPipelineResult(targets=targets)
    result.ntReceiveTimestampMicros = 0
    assert [d.alliance for d in detections(result, camera).detections] == [None, None]


def test_finds_and_names_robots(tmp_path):
    result = score(play(tmp_path, 14, 2, black_and_white=True))
    print(result)
    assert result["median_m"] < 0.25
    assert result["correct"] > 0.97
    assert result["named"] > 0.6
    assert result["strays"] < 0.04
