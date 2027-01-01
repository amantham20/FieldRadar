"""Follows each robot over time with a constant-velocity Kalman filter."""

from __future__ import annotations

import itertools
import math
from collections import Counter, deque
from dataclasses import dataclass, field
from functools import lru_cache

import numpy as np

from .config import Tracking
from .geometry import Sighting

SPEED = 1.5  # m/s along each axis, typical of a robot nothing is known about
GATE = 13.8  # squared Mahalanobis distance containing 99.9% of true matches (2 dof)
NEWCOMER = 4.0  # a match less likely than this is a new robot; same scale as the matching cost
CONFIRM_HITS = 4  # sightings before a new robot is believed
CONFIRM_WINDOW = 0.6  # seconds a new robot may go unseen before being discarded
VELOCITY_FADE = 0.8  # seconds for an unseen robot's assumed speed to decay
FIELD_MARGIN = 0.6  # metres outside the carpet still accepted, to allow for error
MIXUP = 6.0  # if swapping two robots would cost less than this, they may have swapped
UNSEEN = 0.3  # seconds out of view after which a match may be with a different robot
FAMILIAR = 2.0  # log-odds, before measuring how near, that it is still the same robot
DOUBT = 0.5  # seconds for a possibly swapped robot's team to become uncertain
OVERLAP = 0.45  # two robots' centres can't be this close, so it is one robot tracked twice


@dataclass(eq=False)
class Track:
    id: int
    alliance: str | None
    state: np.ndarray  # x, y, vx, vy
    cov: np.ndarray
    time: float
    last_seen: float
    hits: int = 1
    confirmed: bool = False
    evidence: dict[int, float] = field(default_factory=dict)  # team -> log-likelihood
    last_read: float = -math.inf
    doubted: float = -math.inf  # when its team was last weakened by a possible mix-up
    texts: deque[str] = field(default_factory=lambda: deque(maxlen=7))

    def consensus(self) -> str:
        """The number most recent readings agree on, whether or not it is in the roster."""
        text, count = Counter(self.texts).most_common(1)[0] if self.texts else ("", 0)
        return text if count >= 3 else ""

    def certainty(self) -> float:
        """How far the likeliest team is ahead of any other explanation, in log-likelihood."""
        best = max((t for t in self.evidence if t > 0), key=self.evidence.get, default=None)
        rest = [v for t, v in self.evidence.items() if t != best]
        return max(0.0, self.evidence[best] - max(rest)) if best and rest else 0.0

    def limit_belief(self, most: float) -> None:
        """Scales the evidence down so that no team leads by more than this."""
        strongest = max(map(abs, self.evidence.values()), default=0.0)
        if strongest > most:
            scale = max(0.0, most) / strongest
            self.evidence = {team: value * scale for team, value in self.evidence.items()}

    def predicted(self, now: float) -> tuple[np.ndarray, np.ndarray]:
        dt = max(0.0, now - self.time)
        # Robots do not hold a straight line for long, so unseen motion fades out.
        fade = math.exp(-dt / VELOCITY_FADE)
        travel = VELOCITY_FADE * (1 - fade)
        f = np.eye(4)
        f[0, 2] = f[1, 3] = travel
        f[2, 2] = f[3, 3] = fade
        # Random motion puts back the speed that fading takes away, so an unseen robot's spread
        # stays within what it could drive, however the time is split into frames.
        drift = 2 * VELOCITY_FADE * (dt - travel) - travel**2
        both = travel**2 / VELOCITY_FADE
        noise = np.kron([[drift, both], [both, 1 - fade**2]], np.eye(2)) * SPEED**2
        return f @ self.state, f @ self.cov @ f.T + noise

    def update(self, position, covariance, now: float) -> None:
        self.state, self.cov = self.predicted(now)
        self.time = max(self.time, now)
        s = self.cov[:2, :2] + covariance
        gain = self.cov[:, :2] @ np.linalg.inv(s)
        self.state = self.state + gain @ (position - self.state[:2])
        self.cov = self.cov - gain @ self.cov[:2, :]
        self.cov = (self.cov + self.cov.T) / 2


def assign(cost: np.ndarray) -> list[tuple[int, int]]:
    """Cheapest one-to-one pairing of rows to columns; infinite entries are forbidden.

    Exact, by dynamic programming over which columns are taken. There are never more than a
    handful of robots, so this is quicker than importing SciPy.
    """
    rows, cols = cost.shape
    unmatched = GATE * 2  # pairing anything inside the gate beats leaving it unpaired

    @lru_cache(maxsize=None)
    def best(row: int, taken: int) -> tuple[float, tuple]:
        if row == rows:
            return 0.0, ()
        total, pairs = best(row + 1, taken)
        result = (total + unmatched, pairs)
        for col in range(cols):
            if not taken >> col & 1 and np.isfinite(cost[row, col]):
                total, pairs = best(row + 1, taken | 1 << col)
                total += float(cost[row, col])
                if total < result[0]:
                    result = (total, ((row, col), *pairs))
        return result

    return list(best(0, 0)[1])


class Tracker:
    def __init__(self, cfg: Tracking, field_size: tuple[float, float]):
        self.cfg = cfg
        self.field_size = field_size
        self.tracks: list[Track] = []
        self._ids = itertools.count(1)

    def reset(self) -> None:
        self.tracks.clear()

    def _on_field(self, position) -> bool:
        return all(-FIELD_MARGIN <= p <= s + FIELD_MARGIN for p, s in zip(position, self.field_size))

    def update(self, sightings: list[Sighting], now: float, bounded: bool) -> list[Track | None]:
        """Applies one camera frame. Returns the track matched to each sighting."""
        matched: list[Track | None] = [None] * len(sightings)
        usable = [i for i, s in enumerate(sightings) if not bounded or self._on_field(s.position)]
        predicted = [t.predicted(now) for t in self.tracks]

        cost = np.full((len(usable), len(self.tracks)), np.inf)
        for row, i in enumerate(usable):
            seen = sightings[i]
            for col, (track, (state, cov)) in enumerate(zip(self.tracks, predicted)):
                if seen.alliance and track.alliance and seen.alliance != track.alliance:
                    continue
                gap = seen.position - state[:2]
                spread = cov[:2, :2] + seen.covariance
                distance = float(gap @ np.linalg.solve(spread, gap))
                # A vague track is close to everything, so its vagueness has to count against it.
                unlikely = distance + math.log(np.linalg.det(spread))
                if distance < GATE and unlikely < NEWCOMER:
                    # Prefer established robots over newly guessed ones at equal distance.
                    cost[row, col] = unlikely + (0 if track.confirmed else 2)

        pairs = assign(cost)
        self._doubt_mixups(cost, pairs, now)
        for row, col in pairs:
            seen, track = sightings[usable[row]], self.tracks[col]
            if now - track.time > UNSEEN:
                # Its team can't be surer than that this is still the same robot.
                track.limit_belief(FAMILIAR + (NEWCOMER - cost[row, col]) / 2)
            track.update(seen.position, seen.covariance, now)
            track.last_seen = max(track.last_seen, now)
            track.alliance = track.alliance or seen.alliance
            track.hits += 1
            track.confirmed = track.confirmed or track.hits >= CONFIRM_HITS
            matched[usable[row]] = track

        for i in usable:
            if matched[i] is None:
                seen = sightings[i]
                cov = np.zeros((4, 4))
                cov[:2, :2] = seen.covariance
                cov[2, 2] = cov[3, 3] = 2.0**2
                state = np.array([*seen.position, 0.0, 0.0])
                track = Track(next(self._ids), seen.alliance, state, cov, now, now)
                self.tracks.append(track)
                matched[i] = track
        return matched

    def _doubt_mixups(self, cost: np.ndarray, pairs: list[tuple[int, int]], now: float) -> None:
        """Weakens team beliefs of robots close enough to have been mistaken for each other."""
        row_of = {col: row for row, col in pairs}
        mixed = set()
        for row, col in pairs:
            for other in range(cost.shape[1]):
                if other == col or not np.isfinite(cost[row, other]):
                    continue
                extra = cost[row, other] - cost[row, col]
                if other in row_of:
                    extra += cost[row_of[other], col] - cost[row_of[other], other]
                if extra < MIXUP:
                    mixed |= {col, other}
        for col in mixed:
            track = self.tracks[col]
            keep = math.exp(-max(0.0, now - max(track.time, track.doubted)) / DOUBT)
            track.doubted = max(track.doubted, now)
            track.evidence = {team: value * keep for team, value in track.evidence.items()}

    def _merge_doubles(self) -> None:
        ranked = sorted((t for t in self.tracks if t.confirmed), key=lambda t: -t.hits)
        for i, kept in enumerate(ranked):
            if kept not in self.tracks:
                continue
            for other in ranked[i + 1 :]:
                if (
                    other in self.tracks
                    and (None in (kept.alliance, other.alliance) or kept.alliance == other.alliance)
                    and abs(kept.time - other.time) < 0.2
                    and math.dist(kept.state[:2], other.state[:2]) < OVERLAP
                ):
                    kept.alliance = kept.alliance or other.alliance
                    self.tracks.remove(other)

    def prune(self, now: float) -> None:
        self._merge_doubles()
        self.tracks = [
            t
            for t in self.tracks
            if now - t.last_seen < (self.cfg.forget_seconds if t.confirmed else CONFIRM_WINDOW)
        ]
