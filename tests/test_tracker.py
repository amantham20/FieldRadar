"""Following robots from frame to frame: one track each, for as long as it should last."""

import math
from itertools import combinations, permutations

import numpy as np
import pytest

from space_estimator.config import Tracking
from space_estimator.geometry import Sighting
from space_estimator.identity import OTHER
from space_estimator.tracker import GATE, Tracker, assign

FIELD = (16.5, 8.0)
FRAME = 0.05  # seconds


def see(x, y, alliance="red", error=0.1):
    """One robot in one frame, claiming this much measurement error in metres."""
    return Sighting(np.array([x, y], float), np.eye(2) * error**2, (0, 0, 9, 9), alliance, 0.9)


def parked(*where, **how):
    return lambda t: see(*where, **how)


def play(tracker, start, end, *robots, seed=None, frame=FRAME):
    """Films robots, each a function from time to sighting. Returns the last frame's tracks.

    A seed adds as much measurement noise as the sightings claim to have.
    """
    noise = np.random.default_rng(seed)
    for t in np.arange(start, end - frame / 2, frame):
        sightings = [robot(t) for robot in robots]
        for s in sightings if seed is not None else ():
            s.position = noise.multivariate_normal(s.position, s.covariance)
        tracks = tracker.update(sightings, t, bounded=True)
        tracker.prune(t)
    return tracks


@pytest.fixture
def tracker():
    return Tracker(Tracking(), FIELD)


# Pairing sightings with tracks


def cheapest(cost):
    """The most pairs possible, for the least total cost, found by trying everything."""
    rows, cols = cost.shape
    options = [
        list(zip(chosen, order))
        for size in range(min(rows, cols) + 1)
        for chosen in combinations(range(rows), size)
        for order in permutations(range(cols), size)
    ]
    allowed = [pairs for pairs in options if all(np.isfinite(cost[p]) for p in pairs)]
    return min(allowed, key=lambda pairs: (-len(pairs), sum(cost[p] for p in pairs)))


def test_assign_is_optimal():
    rng = np.random.default_rng(0)
    for _ in range(300):
        cost = rng.uniform(0, GATE / 4, rng.integers(0, 5, 2))  # some have no rows or no columns
        cost[rng.random(cost.shape) < 0.4] = np.inf
        assert sorted(assign(cost)) == cheapest(cost), cost


def test_returned_tracks_line_up_with_the_sightings(tracker):
    """The number reader relies on it to know whose bumper is in which box."""
    a, b = play(tracker, 0, 1, parked(4, 4), parked(8, 4))
    assert tracker.update([see(8, 4), see(-5, 4), see(4, 4)], 1.0, bounded=True) == [b, None, a]


def test_red_never_matches_blue(tracker):
    """Not even when one is seen exactly where the other was, or both are measured as overlapping."""
    (red,) = play(tracker, 0, 1, parked(4, 4, "red"))
    (blue,) = play(tracker, 1, 2, parked(4, 4, "blue"))
    play(tracker, 2, 3, parked(4, 4, "red"), parked(4.2, 4, "blue"))
    assert tracker.tracks == [red, blue]
    assert (red.alliance, blue.alliance) == ("red", "blue")


PASSES = {
    "head on": (lambda t: see(3 + 3 * t, 4), lambda t: see(9 - 3 * t, 4.9)),
    "overtaking": (lambda t: see(3 + 3 * t, 4), lambda t: see(5 + 1.5 * t, 4.9)),
    "crossing": (lambda t: see(3 + 2 * t, 4), lambda t: see(6, 5.6 - 2 * t)),
}


@pytest.mark.parametrize("one, two", PASSES.values(), ids=PASSES)
def test_robots_that_almost_touch_in_passing_keep_their_own_tracks(one, two):
    for seed in range(5):
        tracker = Tracker(Tracking(), FIELD)
        tracks = play(tracker, 0, 0.5, one, two, seed=seed)
        play(tracker, 0.5, 2.5, one, two, seed=seed + 100)
        for track, robot in zip(tracks, (one, two)):
            assert math.dist(track.state[:2], robot(2.45).position) < 0.5


def test_a_hidden_robot_is_not_mistaken_for_one_in_plain_view():
    """It should stay on the map where it was last seen, and the visible one keep its own number."""
    for gap in (2, 8):
        tracker = Tracker(Tracking(), FIELD)
        visible, hidden = play(tracker, 0, 1, parked(4, 4), parked(4 + gap, 4), seed=0)
        (latest,) = play(tracker, 1, 4, parked(4, 4), seed=1)
        assert latest is visible
        assert hidden in tracker.tracks
        assert math.dist(hidden.state[:2], (4 + gap, 4)) < 0.5


def test_a_robot_cannot_jump_across_the_field(tracker):
    """12 m in 1.5 s would be 8 m/s, so it must be a different robot, with a different number."""
    (hidden,) = play(tracker, 0, 1, parked(2, 4))
    (other,) = tracker.update([see(14, 4)], 0.95 + 1.5, bounded=True)
    assert other is not hidden


def test_a_robot_that_comes_back_into_view_keeps_its_track(tracker):
    (hidden,) = play(tracker, 0, 1, parked(4, 4))
    (found,) = tracker.update([see(5.5, 4)], 0.95 + 1.5, bounded=True)
    assert found is hidden


def test_a_robot_that_was_out_of_view_is_less_certain_of_its_team(tracker):
    """Whoever turns up near where it was may be a partner, so one sighting can't restore it."""
    (robot,) = play(tracker, 0, 1, parked(4, 4))
    robot.evidence = {254: 0.0, 1678: -10.0}
    tracker.update([see(4, 4)], 1.1, bounded=True)
    assert robot.certainty() == 10
    (found,) = tracker.update([see(5, 4)], 2.6, bounded=True)
    assert found is robot
    assert 0 < robot.certainty() < 6


@pytest.mark.parametrize("gap, fades", [(0.9, True), (4, False)])
def test_team_beliefs_fade_only_when_robots_could_have_swapped(tracker, gap, fades):
    robots = parked(4, 4, error=0.7), parked(4 + gap, 4, error=0.7)
    a, b = play(tracker, 0, 1, *robots)
    a.evidence, b.evidence = {254: 0.0, 1678: -10.0}, {254: -10.0, 1678: 0.0}
    play(tracker, 1, 2, *robots)
    leads = [a.certainty(), b.certainty()]
    assert max(leads) < 5 if fades else leads == [10, 10]


@pytest.mark.parametrize(
    "evidence, lead",
    [
        ({}, 0),
        ({254: 0.0, 1678: -7.0, OTHER: -9.0}, 7),
        ({254: 0.0, 1678: -7.0, OTHER: -2.0}, 2),
        ({254: 0.0, 1678: -7.0, OTHER: 3.0}, 0),
    ],
)
def test_certainty_is_the_lead_over_every_other_explanation(tracker, evidence, lead):
    """A number missing from the roster counts too, or a stranger would pass for a sure match."""
    (track,) = play(tracker, 0, FRAME, parked(4, 4))
    track.evidence = evidence
    assert track.certainty() == lead


# Deciding what is a robot


def test_a_robot_is_believed_only_after_repeated_sightings(tracker):
    (first,) = play(tracker, 0, FRAME, parked(4, 4))
    assert not first.confirmed
    (later,) = play(tracker, FRAME, 1, parked(4, 4))
    assert later is first and later.confirmed


def test_a_false_detection_disappears(tracker):
    (robot,) = play(tracker, 0, 1, parked(4, 4))
    _, ghost = tracker.update([see(4, 4), see(12, 2)], 1.0, bounded=True)
    play(tracker, 1.05, 3, parked(4, 4))
    assert tracker.tracks == [robot]
    assert not ghost.confirmed


@pytest.mark.parametrize("bounded", [True, False])
def test_off_field_sightings_are_ignored_only_when_bounded(tracker, bounded):
    """Without a pose, positions are relative to us, so any value is normal."""
    against_the_wall, outside = tracker.update([see(-0.1, 4), see(-3, 4)], 0.0, bounded)
    assert against_the_wall in tracker.tracks
    assert (outside is None) == bounded
    assert len(tracker.tracks) == (1 if bounded else 2)


def test_one_robot_boxed_twice_becomes_one_track(tracker):
    (robot,) = play(tracker, 0, 0.5, parked(4, 4))
    play(tracker, 0.5, 2, parked(4, 4), parked(4.3, 4))
    assert [t for t in tracker.tracks if t.confirmed] == [robot]


def test_two_robots_touching_stay_two_tracks(tracker):
    robots = play(tracker, 0, 2, parked(4, 4), parked(4.85, 4), seed=0)
    assert [t for t in tracker.tracks if t.confirmed] == robots


def test_a_double_between_two_touching_robots_removes_neither(tracker):
    """The detector boxes both of them, and once more around where they meet."""
    play(tracker, 0, 1, parked(4, 4), parked(4.43, 4), parked(4.86, 4))
    spots = [float(t.state[0]) for t in tracker.tracks if t.confirmed]
    assert spots == pytest.approx([4, 4.86], abs=0.1)


# Following a robot


def test_velocity_is_learned(tracker):
    (track,) = play(tracker, 0, 1.5, lambda t: see(3 + 2 * t, 6 - t))
    assert math.dist(track.state[2:], (2, -1)) < 0.35 * math.hypot(2, 1)


def test_a_swerving_robot_keeps_its_track(tracker):
    """Round a 1 m circle at 2.5 m/s, like a robot dodging a defender."""

    def robot(t):
        return see(6 + math.cos(2.5 * t), 4 + math.sin(2.5 * t))

    (track,) = play(tracker, 0, 0.5, robot)
    play(tracker, 0.5, 4, robot, seed=0)
    assert math.dist(track.state[:2], robot(3.95).position) < 0.4


def test_a_fast_robot_is_followed_at_a_low_frame_rate(tracker):
    """A small computer may only manage 5 frames a second, in which time this one goes 0.9 m."""
    (track,) = play(tracker, 0, 2, lambda t: see(2 + 4.5 * t, 4), frame=0.2)
    assert tracker.tracks == [track]
    assert track.confirmed


def test_an_unseen_robot_coasts_then_is_forgotten():
    tracker = Tracker(Tracking(forget_seconds=3.0), FIELD)
    (track,) = play(tracker, 0, 1.5, lambda t: see(3 + 2 * t, 4))
    seen = track.last_seen
    start, soon, later = (track.predicted(seen + wait)[0][0] for wait in (0, 0.3, 8))
    assert 0.2 < soon - start < 0.7  # carries on at about 2 m/s
    assert later - start < 5  # but not off the field
    play(tracker, 1.5, seen + 2.9)
    assert tracker.tracks == [track]
    play(tracker, seen + 2.9, seen + 3.2)
    assert tracker.tracks == []


def test_a_late_frame_does_not_disturb_a_track(tracker):
    """Frames from two cameras can arrive out of order."""

    def robot(t):
        return see(3 + 2 * t, 4)

    (track,) = play(tracker, 0, 1.5, robot)
    newest, state = track.time, track.state.copy()
    (late,) = tracker.update([robot(newest - 0.08)], newest - 0.08, bounded=True)
    assert late is track
    assert track.time == track.last_seen == newest
    assert math.dist(track.state[:2], state[:2]) < 0.1
    assert math.dist(track.state[2:], state[2:]) < 0.5
    assert np.linalg.eigvalsh(track.cov).min() > 0
    (after,) = play(tracker, 1.5, 2.5, robot)
    assert after is track
    assert math.dist(track.state[:2], robot(2.45).position) < 0.2
