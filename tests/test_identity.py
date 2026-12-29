"""Naming robots from what was read off their bumpers and who else is on the field."""

import random

import numpy as np
import pytest

from space_estimator.identity import add_reading, resolve
from space_estimator.reader import Reading
from space_estimator.tracker import Track

OURS = 1234
RED, BLUE = [1678, 254, 2910], [OURS, 118, 6328]
ROSTER = {"red": RED, "blue": BLUE}
DEFINITE = ("read", "elimination")  # as opposed to "guess"


def see(track, number, times=1):
    """Shows the camera a sharp picture of a number, scored the way NumberReader would."""
    teams = [t for t in ROSTER[track.alliance] if t != OURS]
    for _ in range(times):
        add_reading(track, Reading(str(number), {t: -0.5 if t == number else -20.0 for t in teams}))


def robot(id, number=None, x=None, alliance="red", times=3):
    """A tracked robot whose number, if given, was read clearly. Robots are 4 m apart by default."""
    state = np.array([4.0 * id if x is None else x, 4.0, 0.0, 0.0])
    track = Track(id, alliance, state, np.eye(4) * 0.01, time=0.0, last_seen=0.0, hits=50, confirmed=True)
    if number:
        see(track, number, times)
    return track


def names(tracks, live=None, roster=ROSTER):
    """{track id: (team, source)}, with every robot in view unless live says otherwise."""
    found, _ = resolve(tracks, roster, OURS, {t.id for t in tracks} if live is None else live)
    return {id: (who.team, who.source) for id, who in found.items()}


def test_an_empty_field_is_fine():
    assert names([]) == {}


# One robot


def test_clear_readings_name_a_robot():
    assert names([robot(1, 254)]) == {1: (254, "read")}


def test_an_ambiguous_reading_does_not():
    """A lone 2 fits 254 and 2910 equally well."""
    track = robot(1)
    add_reading(track, Reading("2", {1678: -20.0, 254: -3.0, 2910: -3.0}))
    assert names([track]) == {1: (None, None)}


def test_half_a_number_does_not_make_a_known_robot_a_stranger():
    """Cut-off numbers fit nobody in the roster, but the next clear one should settle it."""
    track = robot(1, 254)
    for _ in range(2):
        add_reading(track, Reading("5", {1678: -30.0, 254: -25.0, 2910: -30.0}))
    see(track, 254)
    assert names([track]) == {1: (254, "read")}


def test_a_bumper_without_digits_says_nothing():
    track = robot(1)
    assert not add_reading(track, Reading("", dict.fromkeys(RED, 0.0)))
    assert not track.evidence


def test_one_misread_does_not_rename_a_robot():
    track = robot(1, 1678, times=20)
    see(track, 254)
    assert names([track])[1][0] == 1678


def test_later_readings_correct_a_wrong_name():
    track = robot(1, 1678, times=20)
    see(track, 254, times=10)
    assert names([track]) == {1: (254, "read")}


@pytest.mark.parametrize("partners", [[], [1678, 254]], ids=["alone", "both partners known"])
def test_a_number_missing_from_the_roster_is_not_forced_to_fit(partners):
    """A substitute must not be given the name of the team it replaced."""
    stranger = robot(9, 9999)
    found = names([stranger, *(robot(i, team) for i, team in enumerate(partners))])
    assert found[9] == (None, None)
    assert stranger.consensus() == "9999"  # the dashboard can still show what it says


@pytest.mark.parametrize("roster", [{"red": [], "blue": []}, {"red": [], "blue": [OURS]}, {}])
def test_without_a_roster_nobody_is_named(roster):
    track = robot(1)
    for _ in range(5):
        add_reading(track, Reading("254", {}))
    assert set(names([track, robot(2, alliance="blue")], roster=roster).values()) == {(None, None)}
    assert track.consensus() == "254"


# Robots together


def test_teammates_never_share_a_team():
    found = names([robot(1, 254), robot(2, 254), robot(3, 1678)])
    assert [team for team, _ in found.values()].count(254) <= 1


def test_our_own_team_is_never_assigned():
    lookalike = robot(1, alliance="blue")
    for _ in range(5):
        add_reading(lookalike, Reading("1234", {OURS: -0.5, 118: -20.0, 6328: -20.0}))
    partners = [robot(2, 118, alliance="blue"), robot(3, 6328, alliance="blue")]
    assert names([lookalike, *partners])[1] == (None, None)


@pytest.mark.parametrize("seed", range(20))
def test_any_readings_give_unique_teams_from_the_right_alliance(seed):
    rng = random.Random(seed)
    tracks = [robot(i, x=rng.uniform(0, 16), alliance=rng.choice(["red", "blue"])) for i in range(7)]
    for track in tracks:
        for _ in range(rng.randrange(5)):
            add_reading(track, Reading("?", {t: rng.uniform(-20, 0) for t in ROSTER[track.alliance]}))
    found = names(tracks)
    for alliance, listed in ROSTER.items():
        teams = [found[t.id][0] for t in tracks if t.alliance == alliance and found[t.id][0]]
        assert len(teams) == len(set(teams))
        assert set(teams) <= set(listed) - {OURS}


@pytest.mark.parametrize(
    "alliance, seen, last", [("red", [1678, 254], 2910), ("blue", [118], 6328)], ids=["opponents", "partners"]
)
def test_the_last_unread_robot_is_named_by_elimination(alliance, seen, last):
    tracks = [robot(i, team, alliance=alliance) for i, team in enumerate(seen)]
    assert names([*tracks, robot(9, alliance=alliance)])[9] == (last, "elimination")


@pytest.mark.parametrize(
    "x, live",
    [
        (4.7, {1, 2, 3}),  # beside robot 1, so perhaps robot 1 tracked twice
        (12.0, {1, 3}),  # robot 2 is out of view, and this may be it coming back
    ],
    ids=["beside a partner", "partner out of view"],
)
def test_no_elimination_when_there_is_another_explanation(x, live):
    tracks = [robot(1, 1678), robot(2, 254), robot(3, x=x)]
    assert names(tracks, live)[3][1] not in DEFINITE


@pytest.mark.parametrize("seen", [[1678], [1678, 254]], ids=str)
def test_no_elimination_from_an_incomplete_roster(seen):
    """Only two teams were typed in, so an unread robot may be the one left out."""
    tracks = [robot(i, team) for i, team in enumerate(seen)]
    assert names([*tracks, robot(9)], roster={"red": [1678, 254], "blue": BLUE})[9] == (None, None)


@pytest.mark.parametrize("extra", [1, 2])
def test_false_detections_do_not_unname_robots_already_read(extra):
    real = [robot(i, team) for i, team in enumerate(RED)]
    found = names(real + [robot(10 + i) for i in range(extra)])
    assert [found[t.id][0] for t in real] == RED


def test_a_robot_keeps_its_name_when_an_unread_partner_pulls_up():
    found = names([robot(1, 1678), robot(2, 254), robot(3, x=5.0)])
    assert found[1][0] == 1678


def test_robots_read_as_different_teams_stay_certain_side_by_side():
    found = names([robot(1, 1678), robot(2, 254, x=5.0)])
    assert found == {1: (1678, "read"), 2: (254, "read")}


def test_a_track_left_behind_by_a_robot_seen_elsewhere_is_reported():
    lost, unrelated, returned = robot(1, 254), robot(2, 1678), robot(3, 254)
    found, leftovers = resolve([lost, unrelated, returned], ROSTER, OURS, live={3})
    assert leftovers == {1}
    assert (found[2].team, found[3].team) == (1678, 254)


def test_a_track_left_behind_is_recognised_by_its_number_once_its_belief_has_faded():
    lost, returned = robot(1, 254), robot(2, 254)
    lost.evidence = {}
    assert resolve([lost, returned], ROSTER, OURS, live={2})[1] == {1}
