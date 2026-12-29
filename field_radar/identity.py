"""Decides which team each tracked robot is.

Each number reading nudges a robot's belief towards the teams it resembles. Beliefs are then
resolved together: two robots can't be the same team, so seeing two known alliance partners
identifies the third even if its number was never readable.
"""

from __future__ import annotations

import itertools
import math
from dataclasses import dataclass

from .reader import Reading
from .tracker import Track

READING_WEIGHT = 0.5  # neighbouring frames share the same blur, so count each one for less
READING_LIMIT = 6.0  # most that one reading can favour one team over another
STRANGER_LIMIT = 2.5  # most it can favour "not in the roster": half a number fits nobody either
EVIDENCE_LIMIT = 10.0  # keeps old beliefs correctable after two robots cross paths
CERTAIN = 0.90
LIKELY = 0.60
OTHER = 0  # stands in for "a number that is not in the roster"
_OTHER_SCORE = -5.0  # a roster number must fit about this well to beat OTHER
_PHANTOM = math.log(0.03)  # chance that a track is a false detection
_DOUBLE = math.log(0.4)  # or, with a partner this close by, the same robot tracked twice
_CROWDED = 1.4  # metres between centres
_MAX_JOINT = 5  # robots per alliance resolved together
ALLIANCE_SIZE = 3


@dataclass
class Identity:
    team: int | None = None
    probability: float = 0.0
    source: str | None = None  # "read", "elimination" or "guess"


def add_reading(track: Track, reading: Reading) -> bool:
    """Folds one reading into a robot's belief. Returns False if it carried no information."""
    if not reading.text:
        return False
    track.texts.append(reading.text)
    if not reading.scores:
        return False
    scores = {**reading.scores, OTHER: _OTHER_SCORE}
    top = max(reading.scores.values())
    for team, score in scores.items():
        weighed = READING_WEIGHT * (score - top)
        weighed = min(max(weighed, -READING_LIMIT), STRANGER_LIMIT if team == OTHER else 0.0)
        track.evidence[team] = track.evidence.get(team, 0.0) + weighed
    peak = max(v for t, v in track.evidence.items() if t != OTHER)
    for team, value in track.evidence.items():
        track.evidence[team] = min(max(value - peak, -EVIDENCE_LIMIT), EVIDENCE_LIMIT)
    return True


def _name(choice_p: dict[int, float], total: float, evidence: dict[int, float]) -> Identity:
    team, weight = max(choice_p.items(), key=lambda kv: kv[1])
    p = weight / total
    if team <= 0 or p < LIKELY:
        return Identity()
    if p < CERTAIN:
        return Identity(team, p, "guess")
    # Would this robot's own number have been enough?
    own = {t: math.exp(evidence.get(t if t > 0 else OTHER, 0.0)) for t in choice_p}
    read = bool(evidence) and own[team] / sum(own.values()) >= CERTAIN
    return Identity(team, p, "read" if read else "elimination")


def _joint(group: list[Track], slots: list[int]) -> dict[int, Identity]:
    """Averages over every way of giving the group distinct teams, or no team at all.

    A track has no team if it is a false detection, or if it is a second track of a robot that
    is already in the group. Its own readings are weighed against both explanations.
    """

    def fit(track: Track, team: int) -> float:
        return track.evidence.get(team if team > 0 else OTHER, 0.0)

    # A double defers to whichever nearby track is better identified, never the reverse.
    standing = [(track.certainty(), track.hits, -track.id) for track in group]
    originals = [
        [
            j
            for j, other in enumerate(group)
            if standing[j] > standing[i]
            and math.dist(track.state[:2], other.state[:2]) < _CROWDED
        ]
        for i, track in enumerate(group)
    ]
    belief = [dict.fromkeys(slots, 0.0) for _ in group]
    total = 0.0
    for choice in itertools.product([*slots, None], repeat=len(group)):
        named = [c for c in choice if c is not None]
        if len(named) != len(set(named)):
            continue
        score = 0.0
        for i, (track, c) in enumerate(zip(group, choice)):
            if c is not None:
                score += fit(track, c)
                continue
            doubled = [_DOUBLE + fit(track, choice[j]) for j in originals[i] if choice[j] is not None]
            score += max([_PHANTOM + track.evidence.get(OTHER, 0.0), *doubled])
        weight = math.exp(score)
        total += weight
        for i, c in enumerate(choice):
            if c is not None:
                belief[i][c] += weight
    return {t.id: _name(b, total, t.evidence) for t, b in zip(group, belief)}


def resolve(
    tracks: list[Track], roster: dict[str, list[int]], own_team: int, live: set[int]
) -> tuple[dict[int, Identity], set[int]]:
    """Best team for every track, given that each team is on the field at most once.

    Only robots in view (ids in live) are resolved together. A robot out of view may since have
    come back as a new track, so it can't be used to rule teams out. Also returns the ids of
    such leftovers: out-of-view tracks whose team has been spotted somewhere else.
    """
    result = {t.id: Identity() for t in tracks}
    leftovers: set[int] = set()
    for alliance in ("red", "blue"):
        listed = roster.get(alliance, [])
        # Teams missing from the roster still take up a place on the field.
        slots = [t for t in listed if t != own_team]
        slots += [-i for i in range(1, ALLIANCE_SIZE - len(listed) + 1)]
        if not any(s > 0 for s in slots):
            continue
        group = [t for t in tracks if t.alliance == alliance]
        seen = sorted((t for t in group if t.id in live), key=lambda t: -t.hits)[:_MAX_JOINT]
        result.update(_joint(seen, slots) if seen else {})
        in_view = {result[t.id].team for t in seen if result[t.id].source in ("read", "elimination")}
        for track in group:
            if track.id not in live:
                identity = _joint([track], slots)[track.id]
                # What it said still counts after a gap has worn its belief away.
                if in_view & {identity.team, *map(int, filter(None, [track.consensus()]))}:
                    leftovers.add(track.id)
                result[track.id] = identity
    return result, leftovers
