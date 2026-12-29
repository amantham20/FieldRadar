"""Knowing who is in the match, from a downloaded schedule or teams typed by hand."""

import contextlib
import io
import json
import re
import urllib.request
from urllib.error import HTTPError, URLError

import pytest

from space_estimator.roster import Roster, RosterError, check_teams, download_schedule, parse_matches

QUALIFICATION, ELIMINATION = 2, 3  # as robots report them in FMSInfo/MatchType
NOBODY = {"red": [], "blue": []}
FIRST = {"red": [1678, 254, 2910], "blue": [1234, 118, 6328]}
SECOND = {"red": [4414, 971, 604], "blue": [973, 5940, 8033]}
TYPED = {"red": [1, 2, 3], "blue": [4, 5, 6]}
EVENT, KEY = "2027casj", "s3cret"


def entry(level, set_number, number, teams):
    """A match as The Blue Alliance's /event/{key}/matches/simple lists it."""
    return {
        "key": f"{EVENT}_{level}{number}" if level == "qm" else f"{EVENT}_{level}{set_number}m{number}",
        "event_key": EVENT,
        "comp_level": level,
        "set_number": set_number,
        "match_number": number,
        "alliances": {
            side: {
                "score": -1,
                "team_keys": [f"frc{t}" for t in teams[side]],
                "surrogate_team_keys": [],
                "dq_team_keys": [],
            }
            for side in ("red", "blue")
        },
        "winning_alliance": "",
        "time": 1804356000,
        "predicted_time": 1804356000,
        "actual_time": None,
    }


QUALS = [entry("qm", 1, 1, FIRST), entry("qm", 1, 2, SECOND)]


def scheduled(folder, matches=QUALS):
    """A roster whose schedule was downloaded beforehand."""
    (folder / "schedule.json").write_text(json.dumps(parse_matches(matches)))
    return Roster(folder)


# Checking teams


@pytest.mark.parametrize(
    "raw, complaint",
    [
        ({"red": [True]}, "True"),
        ({"red": ["254"]}, "'254'"),
        ({"red": [254.0]}, "254.0"),
        ({"red": [None]}, "None"),
        ({"blue": [0]}, "0"),
        ({"blue": [-254]}, "-254"),
        ({"blue": [25600]}, "25600"),
        ({"red": [254, 254]}, "254"),
        ({"red": [254], "blue": [118, 254]}, "254"),
        ({"red": [1, 2, 3, 4, 5]}, "red"),
        ({"blue": "254"}, "blue"),
        ({"blue": {"254": 1}}, "blue"),
        ({"blue": None}, "blue"),
    ],
)
def test_bad_teams_are_refused(raw, complaint):
    with pytest.raises(RosterError, match=re.escape(complaint)):
        check_teams(raw)


def test_good_teams_are_accepted():
    assert check_teams({"red": [1, 254, 10234, 25599]}) == {"red": [1, 254, 10234, 25599], "blue": []}


def test_a_refused_entry_changes_nothing(tmp_path):
    roster = Roster(tmp_path)
    roster.set_manual(TYPED)
    with pytest.raises(RosterError):
        roster.set_manual({"red": [254, 254]})
    assert roster.teams == Roster(tmp_path).teams == TYPED


# Following the match


def test_a_match_change_loads_the_schedule(tmp_path):
    roster = scheduled(tmp_path)
    assert roster.set_match(QUALIFICATION, 1)
    assert (roster.teams, roster.source) == (FIRST, "schedule")
    assert not roster.set_match(QUALIFICATION, 1)  # True would make the engine forget every robot
    assert roster.set_match(QUALIFICATION, 2)
    assert roster.teams == SECOND


@pytest.mark.parametrize("match_type", [0, 1], ids=["no match", "practice"])
def test_only_scheduled_kinds_of_match_load_teams(tmp_path, match_type):
    roster = scheduled(tmp_path)
    assert not roster.set_match(match_type, 1)
    assert roster.teams == NOBODY


def test_a_match_missing_from_the_schedule_clears_the_last_ones_teams(tmp_path):
    roster = scheduled(tmp_path)
    roster.set_match(QUALIFICATION, 1)
    assert roster.set_match(QUALIFICATION, 99)
    assert (roster.teams, roster.source) == (NOBODY, "none")


def test_a_match_missing_from_the_schedule_keeps_typed_teams(tmp_path):
    roster = scheduled(tmp_path)
    roster.set_match(QUALIFICATION, 1)
    roster.set_manual(TYPED)
    assert not roster.set_match(QUALIFICATION, 99)
    assert (roster.teams, roster.source) == (TYPED, "manual")


def test_typed_teams_override_the_schedule_until_the_next_match(tmp_path):
    roster = scheduled(tmp_path)
    roster.set_match(QUALIFICATION, 1)
    roster.set_manual(TYPED)
    roster.set_match(QUALIFICATION, 1)
    assert roster.teams == TYPED
    roster.set_match(QUALIFICATION, 2)
    assert roster.teams == SECOND
    assert Roster(tmp_path).teams == NOBODY  # and a restart doesn't bring them back


def test_a_mistake_in_the_schedule_does_not_keep_the_last_matchs_teams(tmp_path):
    roster = scheduled(tmp_path, [QUALS[0], entry("qm", 1, 2, {"red": [254, 254, 604], "blue": []})])
    roster.set_match(QUALIFICATION, 1)
    with contextlib.suppress(RosterError):  # complaining is fine
        roster.set_match(QUALIFICATION, 2)
    assert roster.teams != FIRST


# Restarting


def test_typed_teams_survive_a_restart(tmp_path):
    Roster(tmp_path / "new folder").set_manual(TYPED)
    restarted = Roster(tmp_path / "new folder")
    assert (restarted.teams, restarted.source) == (TYPED, "manual")


@pytest.mark.parametrize("computer", ["coprocessor", "robot"])
def test_typed_teams_survive_a_restart_during_their_match(tmp_path, computer):
    roster = scheduled(tmp_path)
    roster.set_match(QUALIFICATION, 1)
    roster.set_manual(TYPED)
    if computer == "coprocessor":
        roster = Roster(tmp_path)
    roster.set_match(0, 0)  # reported until the robot hears from FMS again
    roster.set_match(QUALIFICATION, 1)
    assert roster.teams == TYPED


@pytest.mark.parametrize("name", ["roster.json", "schedule.json"])
@pytest.mark.parametrize(
    "junk",
    [
        b"",
        b'{"red": [16',
        bytes(64),
        b"\xff\xd8\x9d",
    ],
    ids=["empty", "cut short", "zeroed", "not text"],
)
def test_corrupt_files_do_not_stop_startup(tmp_path, name, junk):
    """Robots lose power without warning, often while writing."""
    (tmp_path / name).write_bytes(junk)
    roster = Roster(tmp_path)
    assert not roster.set_match(QUALIFICATION, 1)
    assert roster.teams == NOBODY


@pytest.mark.parametrize(
    "saved",
    [
        {"red": [254, 254]},
        {"red": "254"},
        [254],
    ],
    ids=str,
)
def test_impossible_saved_teams_do_not_stop_startup(tmp_path, saved):
    (tmp_path / "roster.json").write_text(json.dumps(saved))
    assert Roster(tmp_path).teams == NOBODY


# The Blue Alliance


@pytest.mark.parametrize(
    "semifinals",
    [
        13,
        5,
    ],
    ids=["eight alliances", "four alliances"],
)
def test_playoff_matches_are_found_by_fms_number(tmp_path, semifinals):
    """FMS counts straight through a double-elimination bracket and on into the finals.

    District championships with four divisions use the shorter bracket: see DOUBLE_ELIM_4_MAPPING
    in The Blue Alliance's source.
    """
    stages = [("sf", n, 1) for n in range(1, semifinals + 1)] + [("f", 1, n) for n in (1, 2, 3)]
    playing = [{"red": [10 * n + 1, 10 * n + 2], "blue": [10 * n + 3]} for n in range(1, len(stages) + 1)]
    roster = scheduled(tmp_path, QUALS + [entry(*stage, teams) for stage, teams in zip(stages, playing)])
    for number, teams in enumerate(playing, 1):
        roster.set_match(ELIMINATION, number)
        assert roster.teams == teams, f"playoff match {number}"


def test_a_teams_second_robot_is_not_taken_for_its_first(tmp_path):
    """Off-season events call it 254B. Its place is left open rather than given to 254."""
    roster = scheduled(tmp_path, [entry("qm", 1, 1, {"red": ["254B", 1678, 2910], "blue": FIRST["blue"]})])
    roster.set_match(QUALIFICATION, 1)
    assert roster.teams == {"red": [1678, 2910], "blue": FIRST["blue"]}


def answer(monkeypatch, reply):
    """Replaces the internet with one reply, or one error. Returns the requests made."""
    requests = []

    def urlopen(request, **_):
        requests.append(request)
        if isinstance(reply, Exception):
            raise reply
        return io.BytesIO(json.dumps(reply).encode())

    monkeypatch.setattr(urllib.request, "urlopen", urlopen)
    return requests


def test_a_downloaded_schedule_is_used(monkeypatch, tmp_path):
    answer(monkeypatch, QUALS)
    assert download_schedule(EVENT, KEY, tmp_path / "new folder") == 2
    roster = Roster(tmp_path / "new folder")
    roster.set_match(QUALIFICATION, 2)
    assert roster.teams == SECOND


def test_the_api_key_is_only_sent_as_a_header(monkeypatch, tmp_path):
    requests = answer(monkeypatch, QUALS)
    download_schedule(EVENT, KEY, tmp_path)
    [request] = requests
    assert request.full_url == f"https://www.thebluealliance.com/api/v3/event/{EVENT}/matches/simple"
    assert request.data is None
    assert [name.lower() for name, value in request.header_items() if KEY in value] == ["x-tba-auth-key"]
    assert KEY not in (tmp_path / "schedule.json").read_text()


@pytest.mark.parametrize(
    "problem, message",
    [
        (HTTPError("", 401, "Unauthorized", {}, None), "key was rejected"),
        (HTTPError("", 404, "Not Found", {}, None), f"no event called {EVENT}"),
        (HTTPError("", 503, "Service Unavailable", {}, None), "503"),
        (URLError("nodename nor servname provided"), "could not reach The Blue Alliance"),
        (TimeoutError("timed out"), "could not reach The Blue Alliance"),
    ],
    ids=["401", "404", "503", "no network", "timeout"],
)
def test_a_failed_download_is_explained_and_keeps_the_old_schedule(monkeypatch, tmp_path, problem, message):
    scheduled(tmp_path)
    answer(monkeypatch, problem)
    with pytest.raises(RosterError, match=message) as error:
        download_schedule(EVENT, KEY, tmp_path)
    assert KEY not in str(error.value)
    roster = Roster(tmp_path)
    roster.set_match(QUALIFICATION, 1)
    assert roster.teams == FIRST
