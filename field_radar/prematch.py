"""What to check before a match: the robot's own reports, this program's, and a list for people.

Robot code reports CAN devices in wiring order, which says more than a list of missing ones would.
When everything past a point is silent, the cable is broken there. When later devices still
answer, the cable is fine and the silent device has a problem of its own.
"""

from __future__ import annotations

import json
import shutil
from dataclasses import dataclass, field
from pathlib import Path
from typing import TYPE_CHECKING

from .photon import CanDevice, RobotReport

if TYPE_CHECKING:
    from .engine import Engine

OK, LOOK, STOP, UNKNOWN = "ok", "look", "stop", "unknown"
_WORST = {STOP: 0, LOOK: 1, UNKNOWN: 2, OK: 3}
_STATES = {0: "unseen", 1: "ok", 2: "lost"}

FRESH_BATTERY = 12.5  # volts at rest; a charged battery reads 12.7 or more
FLAT_BATTERY = 12.0
BUSY_BUS = 0.9  # share of the roboRIO's CAN bus in use
BUS_ERRORS = 96  # at this many, the CAN standard itself calls the bus unhealthy
HOT, TOO_HOT = 75.0, 85.0  # Celsius; the Orange Pi's chip slows itself down at about 85
LITTLE_DISK = 200e6  # bytes


@dataclass
class Check:
    name: str
    level: str
    detail: str
    fixes: list[str] = field(default_factory=list)  # for the list of things to fix, if it isn't OK

    def shown(self) -> dict:
        return {"name": self.name, "level": self.level, "detail": self.detail}


def _times(count: int) -> str:
    return "once" if count == 1 else f"{count} times"


def _label(device: CanDevice) -> str:
    return f"#{device.id} {device.name}"


@dataclass
class Diagnosis:
    level: str = OK
    cut: int | None = None  # index of the first device past the likely break
    notes: list[str] = field(default_factory=list)


def diagnose(start: str, devices: list[CanDevice]) -> Diagnosis:
    """Works out the likeliest fault on one cable run, from which devices answer."""
    silent = [d.state != 1 for d in devices]
    if all(silent):
        note = f"Nothing answers. Check the cable at the {start}, and that the devices have power"
        return Diagnosis(STOP, 0, [note]) if devices else Diagnosis()

    found = Diagnosis()
    end = len(devices) - silent[::-1].index(False)  # just past the last one that answers
    for device in (d for d, quiet in zip(devices[:end], silent) if quiet):
        found.notes.append(
            f"{_label(device)} doesn't answer but devices past it do, so the cable is fine. "
            "Check its power and CAN ID"
        )
    if len(devices) - end == 1:
        found.notes.append(f"{_label(devices[end])} doesn't answer. Check its cable, power and CAN ID")
    elif end < len(devices):
        found.cut = end
        found.notes.append(
            f"Nothing answers after #{devices[end - 1].id}. Check the cable between "
            f"{_label(devices[end - 1])} and {_label(devices[end])}"
        )
    if found.notes:
        found.level = STOP

    # One that came back is easy to miss, and is how a loose connector starts.
    loose = [d for d in devices if d.state == 1 and d.drops]
    if loose:
        found.level = STOP if found.level == STOP else LOOK
        first = devices.index(loose[0])
        if len(loose) > 1 and loose == devices[first:]:
            near = f"between {_label(devices[first - 1])} and {_label(loose[0])}" if first else f"at the {start}"
            found.notes.append(f"Everything from #{loose[0].id} on has dropped out and come back. Wiggle the cable {near}")
        else:
            found.notes += [
                f"{_label(d)} has dropped out {_times(d.drops)} and come back. Check its connectors" for d in loose
            ]
    return found


class Checklist:
    """Things only a person can check. Ticks are kept on disk, as changing the battery restarts us."""

    def __init__(self, items: list[str], data_dir: str | Path):
        self.items = items
        self._path = Path(data_dir) / "checklist.json"
        try:
            done = json.loads(self._path.read_bytes())
        except (OSError, ValueError):
            done = []
        self._done = {i for i in items if isinstance(done, list) and i in done}

    def set(self, item: str, done: bool) -> None:
        if item not in self.items:
            raise ValueError("That is not on the checklist. Reload the page")
        (self._done.add if done else self._done.discard)(item)
        self._save()

    def clear(self) -> None:
        if self._done:
            self._done.clear()
            self._save()

    def _save(self) -> None:
        # Without a disk the ticks still work until a restart, so a failure isn't worth an error.
        partial = self._path.with_suffix(".tmp")
        try:
            self._path.parent.mkdir(parents=True, exist_ok=True)
            partial.write_text(json.dumps(sorted(self._done)))
            partial.replace(self._path)
        except OSError:
            pass

    def shown(self) -> list[dict]:
        return [{"text": item, "done": item in self._done} for item in self.items]


def temperature() -> float | None:
    """The hottest part of this computer's chip, where Linux reports it."""
    found = []
    for path in Path("/sys/class/thermal").glob("thermal_zone*/temp"):
        try:
            found.append(int(path.read_text()) / 1000)
        except (OSError, ValueError):
            continue
    return max((t for t in found if 0 < t < 150), default=None)


def _coprocessor(data_dir: str) -> list[Check]:
    checks = []
    heat = temperature()
    if heat is not None:
        level = STOP if heat >= TOO_HOT else LOOK if heat >= HOT else OK
        checks.append(Check("Temperature", level, f"{heat:.0f} °C", [f"The coprocessor is at {heat:.0f} °C. Check its fan"]))
    folder = Path(data_dir).absolute()
    while not folder.exists():
        folder = folder.parent
    free = shutil.disk_usage(folder).free
    checks.append(
        Check("Free space", LOOK if free < LITTLE_DISK else OK, f"{free / 1e9:.1f} GB", ["The coprocessor's disk is nearly full"])
    )
    return checks


def _robot(engine: Engine, robot: RobotReport | None) -> list[Check]:
    link = engine.link
    checks = [Check("Connection", OK, engine.cfg.server_address)]
    if link.stopped():
        checks.append(Check("Driver Station", STOP, "Emergency stop", ["Emergency stop is pressed. Restart the robot"]))
    elif link.driver_station():
        checks.append(Check("Driver Station", OK, "On the field" if link.on_field() else "Connected"))
    else:
        checks.append(Check("Driver Station", LOOK, "Not connected", ["The Driver Station isn't connected to the robot"]))
    if robot is None:
        return [*checks, Check("Robot code checks", UNKNOWN, "Not set up")]
    if robot.stale:
        text = "Robot code has stopped reporting, so its checks are old"
        return [*checks, Check("Robot code", STOP, "Not reporting", [text])]
    if robot.battery is not None:
        volts = f"{robot.battery:.1f} V"
        level = OK if robot.battery >= FRESH_BATTERY else LOOK if robot.battery >= FLAT_BATTERY else STOP
        if link.enabled():
            level = OK  # motors pull it down, which says nothing about its charge
        checks.append(Check("Battery", level, volts, [f"The battery is at {volts}. Put in a charged one"]))
    for name, number, detail in robot.checks:
        level = {0: OK, 1: LOOK}.get(number, STOP)
        checks.append(Check(name, level, detail, [f"{name}: {detail}" if detail else name]))
    return checks


def _match(engine: Engine, alliance: str | None) -> list[Check]:
    roster, us = engine.roster, engine.cfg.team
    teams = roster.teams
    count = len(teams["red"]) + len(teams["blue"])
    checks = []
    if count:
        source = "from the schedule" if roster.source == "schedule" else "typed in"
        checks.append(Check("Teams", OK, f"{count} {source}"))
        listed = next((side for side in teams if us in teams[side]), None)
        if listed is None:
            checks.append(Check("Our team", LOOK, "Not in this match", [f"{us} isn't one of this match's teams. Check the teams"]))
        elif engine.link.alliance() not in (None, listed):
            ours = engine.link.alliance()
            text = f"The Driver Station says {ours}, but the teams list has us on {listed}"
            checks.append(Check("Our team", STOP, "Wrong alliance", [text]))
    else:
        checks.append(Check("Teams", LOOK, "Not entered", ["No teams entered for this match"]))
    if alliance:
        checks.append(Check("Bumpers", OK, f"Should be {alliance}"))
    return checks


def _vision(engine: Engine) -> list[Check]:
    checks = []
    problems = engine.camera_problems()
    feeds = [(c.cfg.name, c.feed) for c in engine.cams] + [(c.name, f) for c, f in engine.tags]
    for name, feed in feeds:
        wrong = [text for camera, text in problems if camera == name]
        if wrong:
            level = LOOK if feed.alive() else STOP
            checks.append(Check(f"Camera {name}", level, "Needs fixing" if feed.alive() else "No pictures", wrong))
        else:
            checks.append(Check(f"Camera {name}", OK, f"{feed.fps:.0f} fps"))
    source = {"code": "From robot code", "tags": "From AprilTags"}.get(engine.pose_source)
    missing = "Our own position is unknown. Check robot code, or point a camera at an AprilTag"
    checks.append(Check("Our position", OK if source else LOOK, source or "Unknown", [missing]))
    return checks


def _can(robot: RobotReport | None) -> tuple[dict | None, list[tuple[str, str]]]:
    """The wiring as the dashboard draws it, and what is wrong with it."""
    if robot is None or not robot.loops:
        return None, []
    fixes, loops = [], []
    for loop in robot.loops:
        found = diagnose(loop.start, loop.devices)
        fixes += [(found.level, f"{loop.name}: {note}") for note in found.notes]
        loops.append(
            {
                "name": loop.name,
                "start": loop.start,
                "level": found.level,
                "answering": sum(d.state == 1 for d in loop.devices),
                "total": len(loop.devices),
                "cut": found.cut,
                "notes": found.notes,
                "devices": [
                    {"id": d.id, "name": d.name, "group": d.group, "state": _STATES.get(d.state, "unseen"), "drops": d.drops}
                    for d in loop.devices
                ],
            }
        )
    bus = None
    if robot.bus:
        used, off, _, receive, transmit = robot.bus
        detail, level = f"{used:.0%} used", OK
        if off or max(receive, transmit) >= BUS_ERRORS:
            level, detail = LOOK, f"{detail}, with errors"
            fixes.append((LOOK, "The roboRIO's CAN bus has errors. Check for loose wires and that both ends are terminated"))
        elif used > BUSY_BUS:
            level = LOOK
            fixes.append((LOOK, f"The roboRIO's CAN bus is {detail}. Slow down status frames that aren't needed"))
        bus = {"level": level, "detail": detail}
    return {"stale": robot.stale, "bus": bus, "loops": loops}, [] if robot.stale else fixes


def _verdict(fixes: list[tuple[str, str]], ticks: list[dict], unknown: bool) -> dict:
    def things(count: int) -> str:
        return f"{count} thing{'s' * (count != 1)}"

    stops = sum(level == STOP for level, _ in fixes)
    left = sum(not tick["done"] for tick in ticks)
    if stops:
        return {"level": STOP, "text": f"{things(stops)} to fix"}
    if fixes:
        return {"level": LOOK, "text": f"{things(len(fixes))} to look at"}
    if left:
        return {"level": UNKNOWN, "text": f"{left} left to tick"}
    if unknown:
        return {"level": UNKNOWN, "text": "Nothing wrong found, but robot code isn't checked"}
    return {"level": OK, "text": "Ready"}


def report(engine: Engine) -> dict:
    """Everything on the dashboard's Pre-match tab."""
    link, teams = engine.link, engine.roster.teams
    alliance = link.alliance() or next((side for side in teams if engine.cfg.team in teams[side]), None)
    ticks = engine.checklist.shown()
    can, can_fixes = None, []
    if link.connected():
        robot = link.report()
        can, can_fixes = _can(robot)
        sections = [
            ("Robot", _robot(engine, robot)),
            ("Match", _match(engine, alliance)),
            ("Vision", _vision(engine)),
            ("Coprocessor", _coprocessor(engine.cfg.data_dir)),
        ]
    else:  # the cameras report through the robot too, so nothing else can be known
        text = f"No connection to the robot at {engine.cfg.server_address}"
        sections = [
            ("Robot", [Check("Connection", STOP, "None", [text])]),
            ("Coprocessor", _coprocessor(engine.cfg.data_dir)),
        ]
    checks = [check for _, group in sections for check in group]
    fixes = [
        (check.level, text)
        for check in checks
        if check.level in (STOP, LOOK)
        for text in check.fixes
    ] + can_fixes
    fixes = list(dict.fromkeys(fixes))  # two cameras can have the same problem
    fixes.sort(key=lambda fix: _WORST[fix[0]])
    return {
        "verdict": _verdict(fixes, ticks, any(c.level == UNKNOWN for c in checks)),
        "match": engine.roster.match,
        "alliance": alliance,
        "team": engine.cfg.team,
        "fix": [{"level": level, "text": text} for level, text in fixes],
        "sections": [{"title": title, "checks": [c.shown() for c in group]} for title, group in sections],
        "can": can,
        "checklist": ticks,
    }
