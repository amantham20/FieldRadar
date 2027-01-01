"""The Pre-match tab: what it works out from the robot's reports, and the list for people."""

import json

import pytest

from field_radar.config import CHECKLIST, ConfigError, parse
from field_radar.photon import CanDevice
from field_radar.prematch import Checklist, diagnose
from sim.world import RobotChecks

from test_server import browse, browser_json, clock, match  # noqa: F401

A, B, C, D = "#1 A", "#2 B", "#3 C", "#4 D"


def cable(states: str, drops=(0, 0, 0, 0)):
    """Devices A to D; "+" answers, "-" doesn't."""
    devices = [CanDevice(i + 1, "ABCD"[i], "", 1 if s == "+" else 2, drops[i]) for i, s in enumerate(states)]
    return diagnose("roboRIO", devices)


@pytest.mark.parametrize(
    "states, cut, says",
    [
        ("++++", None, []),
        ("----", 0, ["Check the cable at the roboRIO"]),
        ("+---", 1, [f"Check the cable between {A} and {B}"]),
        ("++--", 2, [f"Check the cable between {B} and {C}"]),
        ("+++-", None, [f"{D} doesn't answer. Check its cable, power"]),
        ("+-++", None, [f"{B} doesn't answer but devices past it do"]),
        ("-+--", 2, [f"{A} doesn't answer but devices past it do", f"between {B} and {C}"]),
    ],
)
def test_the_fault_is_found_from_who_answers(states, cut, says):
    found = cable(states)
    assert found.cut == cut
    assert found.level == ("stop" if says else "ok")
    assert len(found.notes) == len(says)
    for note, part in zip(found.notes, says):
        assert part in note


@pytest.mark.parametrize(
    "drops, says",
    [
        ((0, 3, 0, 0), f"{B} has dropped out 3 times"),
        ((0, 0, 0, 1), f"{D} has dropped out once"),
        ((0, 0, 2, 2), f"Wiggle the cable between {B} and {C}"),
        ((1, 1, 1, 1), "Wiggle the cable at the roboRIO"),
    ],
)
def test_devices_that_came_back_are_not_forgotten(drops, says):
    found = cable("++++", drops)
    assert (found.level, found.cut) == ("look", None)
    assert len(found.notes) == 1 and says in found.notes[0]


def test_an_empty_cable_is_fine():
    assert diagnose("roboRIO", []).level == "ok"


# The whole report


def set_control(match, bits):  # noqa: F811
    match.control = match.nt.getTable("FMSInfo").getIntegerTopic("FMSControlData").publish()
    match.control.set(bits)


def report(match, seconds=3):  # noqa: F811
    match.play(seconds)
    return browser_json(json.dumps(match.engine.prematch()))


def ready(match):  # noqa: F811
    set_control(match, 0x20)
    match.engine.set_teams({"red": [1234, 254], "blue": [118]})
    fms = match.nt.getTable("FMSInfo").getBooleanTopic("IsRedAlliance").publish()
    fms.set(True)
    match.keep = fms
    for item in CHECKLIST:
        match.engine.set_checklist(item, True)


def reports(match, faults=False):  # noqa: F811
    """Robot code that keeps reporting for as long as time passes."""
    checks, step = RobotChecks(match.nt, faults), match._step

    def both():
        checks.update(match.clock.time)
        step()

    match._step = both
    return checks


def levels(found):
    return {check["name"]: check["level"] for section in found["sections"] for check in section["checks"]}


def test_a_robot_in_order_is_ready(match):  # noqa: F811
    ready(match)
    reports(match)
    found = report(match)
    assert found["fix"] == []
    assert found["verdict"] == {"level": "ok", "text": "Ready"}
    assert [loop["answering"] for loop in found["can"]["loops"]] == [8, 8, 8]


def test_faults_are_listed_worst_first(match):  # noqa: F811
    ready(match)
    reports(match, faults=True)
    found = report(match)
    assert found["verdict"] == {"level": "stop", "text": "3 things to fix"}
    assert [fix["level"] for fix in found["fix"]] == ["stop"] * 3 + ["look"] * 2
    text = "\n".join(fix["text"] for fix in found["fix"])
    for part in ("Auto: None chosen", "between #16 Kicker motor and #13 Pigeon 2", "#24 CANcoder doesn't", "#20 Climber motor has dropped out 3 times", "battery is at 12.2 V"):
        assert part in text
    left = found["can"]["loops"][0]
    assert (left["cut"], left["answering"], left["devices"][1]["state"]) == (1, 1, "lost")


def test_silence_from_robot_code_is_never_ready(match):  # noqa: F811
    ready(match)
    found = report(match)
    assert found["can"] is None
    assert found["verdict"]["level"] == "unknown"


def test_old_reports_are_not_trusted(match):  # noqa: F811
    ready(match)
    checks = RobotChecks(match.nt)
    checks.update(match.clock.time)
    report(match, 1)
    found = report(match, 3)
    assert found["can"]["stale"]
    assert "Robot code has stopped reporting" in found["fix"][0]["text"]
    assert "Battery" not in levels(found)


def test_without_a_connection_only_that_is_reported(match):  # noqa: F811
    match.nt.stopLocal()
    found = report(match)
    assert found["fix"] == [{"level": "stop", "text": "No connection to the robot at 10.12.34.2"}]
    assert found["can"] is None


def test_the_wrong_alliance_is_noticed(match):  # noqa: F811
    ready(match)
    match.engine.set_teams({"red": [254], "blue": [1234]})
    assert "The Driver Station says red, but the teams list has us on blue" in report(match)["fix"][0]["text"]


def test_a_low_battery_is_ignored_while_driving(match):  # noqa: F811
    ready(match)
    reports(match, faults=True)
    set_control(match, 0x21)
    assert levels(report(match))["Battery"] == "ok"


def test_emergency_stop_is_reported(match):  # noqa: F811
    ready(match)
    set_control(match, 0x28)
    assert levels(report(match))["Driver Station"] == "stop"


def test_a_camera_problem_is_listed_once(match):  # noqa: F811
    ready(match)
    match.sending = False
    found = report(match)
    assert levels(found)["Camera front"] == "stop"
    assert [fix["text"] for fix in found["fix"]] == ['Camera "front" has stopped sending']


# The list for people


def test_ticks_survive_a_restart_and_damaged_files(tmp_path):
    Checklist(["a", "b"], tmp_path).set("a", True)
    assert Checklist(["a", "b"], tmp_path).shown() == [{"text": "a", "done": True}, {"text": "b", "done": False}]
    assert Checklist(["b"], tmp_path).shown() == [{"text": "b", "done": False}]
    (tmp_path / "checklist.json").write_bytes(b"\xff{")
    assert not any(item["done"] for item in Checklist(["a"], tmp_path).shown())


@pytest.mark.parametrize("bits, kept", [(0x20, True), (0x21, True), (0x30, True), (0x31, False)])
def test_ticks_are_used_up_when_a_match_starts(match, bits, kept):  # noqa: F811
    """Driving in the pit, or waiting on the field, isn't the start of a match."""
    match.engine.set_checklist(CHECKLIST[0], True)
    set_control(match, bits)
    match.play(0.2)
    assert match.engine.checklist.shown()[0]["done"] is kept
    match.engine.set_checklist(CHECKLIST[1], True)  # getting ahead on the next match's list
    match.play(0.2)
    assert match.engine.checklist.shown()[1]["done"]


@pytest.mark.parametrize(
    "body, kind, status",
    [
        ({"item": CHECKLIST[1], "done": True}, "application/json", 200),
        ({"clear": True}, "application/json", 200),
        ({"item": "something else", "done": True}, "application/json", 400),
        ({"item": CHECKLIST[1], "done": "yes"}, "application/json", 400),
        ([], "application/json", 400),
        ({"clear": True}, "text/plain", 415),
    ],
)
def test_ticking_over_http(match, body, kind, status):  # noqa: F811
    match.engine.set_checklist(CHECKLIST[0], True)

    async def visit(client):
        async with client.post("/api/checklist", data=json.dumps(body), headers={"Content-Type": kind}) as reply:
            assert reply.status == status
            assert ("error" in await reply.json()) == (status != 200)
        async with client.get("/api/prematch") as reply:
            return [item["done"] for item in browser_json(await reply.text())["checklist"]]

    done = browse(match.engine, visit)
    assert done[0] is (body != {"clear": True} or status != 200)
    assert done[1] is (status == 200 and isinstance(body, dict) and "item" in body)


@pytest.mark.parametrize("items, says", [(["a", "a"], "twice"), (["a", " "], "a list such as"), ("a", "a list such as")])
def test_a_bad_checklist_setting_is_explained(items, says):
    camera = {"name": "front", "resolution": [1280, 800], "mount": {"x": 0, "y": 0, "z": 0.7}}
    with pytest.raises(ConfigError, match=says):
        parse({"team": 1234, "robot_cameras": [camera], "checklist": items})
