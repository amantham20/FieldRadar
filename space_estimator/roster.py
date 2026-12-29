"""Knows which six teams are in the current match.

There is no internet on the field, so download the event schedule beforehand:

    python -m space_estimator schedule 2027casj --key YOUR_BLUE_ALLIANCE_KEY

During a match the robot learns the match number from FMS and the teams are looked up here.
Teams typed into the dashboard are used instead until a match that is in the schedule starts.
"""

from __future__ import annotations

import contextlib
import json
import urllib.error
import urllib.request
from pathlib import Path

_TBA = "https://www.thebluealliance.com/api/v3/event/{event}/matches/simple"
# FMS match types: 0 none, 1 practice, 2 qualification, 3 elimination
_LEVELS = {2: "qm", 3: "sf"}


class RosterError(ValueError):
    pass


def check_teams(raw: dict) -> dict[str, list[int]]:
    """Validates teams typed by a person or read from a file."""
    out: dict[str, list[int]] = {}
    seen: set[int] = set()
    unknown = set(raw) - {"red", "blue", "match"}
    if unknown:
        raise RosterError(f"Expected red and blue, not {', '.join(map(str, unknown))}")
    for alliance in ("red", "blue"):
        teams = raw.get(alliance, [])
        if not isinstance(teams, list) or len(teams) > 4:
            raise RosterError(f"{alliance} should be a list of up to 4 team numbers")
        out[alliance] = []
        for team in teams:
            if isinstance(team, bool) or not isinstance(team, int) or not 1 <= team <= 25599:
                raise RosterError(f"{team!r} is not a team number")
            if team in seen:
                raise RosterError(f"Team {team} is listed twice")
            seen.add(team)
            out[alliance].append(team)
    return out


class Roster:
    def __init__(self, data_dir: str | Path):
        self._dir = Path(data_dir)
        self._typed_path = self._dir / "roster.json"
        self.teams: dict[str, list[int]] = {"red": [], "blue": []}
        self.source = "none"  # "schedule", "manual" or "none"
        self.match = ""
        self._schedule = self._read(self._dir / "schedule.json")
        self._typed = self._read(self._typed_path)  # {"match": key, "red": [...], "blue": [...]}
        self._use(self._typed, "manual")

    @staticmethod
    def _read(path: Path) -> dict:
        """A saved file, or nothing: a file damaged by a power cut must not stop startup."""
        try:
            data = json.loads(path.read_bytes())
        except (OSError, ValueError):
            return {}
        return data if isinstance(data, dict) else {}

    def _use(self, raw: dict, source: str) -> bool:
        try:
            teams = check_teams(raw)
        except (RosterError, AttributeError):
            teams = {"red": [], "blue": []}
        if not teams["red"] and not teams["blue"]:
            source = "none"
        changed = teams != self.teams
        self.teams, self.source = teams, source
        return changed

    def set_manual(self, raw: dict) -> None:
        self.teams, self.source = check_teams(raw), "manual"
        self._typed = {"match": self.match, **self.teams}
        # Written aside first, so losing power halfway can't leave a broken file.
        partial = self._typed_path.with_suffix(".tmp")
        try:
            self._dir.mkdir(parents=True, exist_ok=True)
            partial.write_text(json.dumps(self._typed))
            partial.replace(self._typed_path)
        except OSError as err:
            raise RosterError(f"Using these teams, but a restart will lose them: {err}") from None

    def set_match(self, match_type: int, number: int) -> bool:
        """Switches teams when FMS announces a new match. True if the teams changed."""
        level = _LEVELS.get(match_type)
        if not level or not number:
            return False  # not connected to FMS, which says nothing about the teams
        key = f"{level}{number}"
        if key == self.match:
            return False
        self.match = key
        if self._typed.get("match") == key:
            return self._use(self._typed, "manual")  # we restarted during this match
        if key in self._schedule:
            self._typed = {}
            with contextlib.suppress(OSError):
                self._typed_path.unlink()
            return self._use(self._schedule[key], "schedule")
        if self.source == "manual":
            return False  # nothing better to offer than what someone typed
        return self._use({}, "none")


def download_schedule(event: str, key: str, data_dir: str | Path) -> int:
    """Saves an event's match list from The Blue Alliance. Returns the number of matches."""
    request = urllib.request.Request(
        _TBA.format(event=event), headers={"X-TBA-Auth-Key": key, "User-Agent": "space-estimator"}
    )
    try:
        with urllib.request.urlopen(request, timeout=20) as reply:
            matches = json.load(reply)
    except urllib.error.HTTPError as err:
        hint = {401: "the API key was rejected", 404: f"no event called {event}"}
        raise RosterError(hint.get(err.code, f"The Blue Alliance returned {err.code}")) from None
    except OSError as err:
        raise RosterError(f"could not reach The Blue Alliance: {err}") from None
    schedule = parse_matches(matches)
    folder = Path(data_dir)
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "schedule.json").write_text(json.dumps(schedule))
    return len(schedule)


def parse_matches(matches: list[dict]) -> dict[str, dict[str, list[int]]]:
    schedule = {}
    # FMS numbers playoff matches straight through, with the finals last. The Blue Alliance
    # calls everything before the finals a set: 13 of them for eight alliances, 5 for four.
    sets = [m["set_number"] for m in matches if m["comp_level"] == "sf"]
    before_finals = max(sets, default=13)
    for match in matches:
        level = match["comp_level"]
        if level == "qm":
            key = f"qm{match['match_number']}"
        elif level == "sf":
            key = f"sf{match['set_number']}"
        elif level == "f":
            key = f"sf{before_finals + match['match_number']}"
        else:
            continue
        schedule[key] = {
            side: [int(k[3:]) for k in match["alliances"][side]["team_keys"] if k[3:].isdigit()]
            for side in ("red", "blue")
        }
    return schedule
