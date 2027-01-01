"""Scores how well a bumper image matches each team number that could be on it.

Only a handful of teams are in a match, so this never asks "what does this say?". It asks
"how much worse than the best possible reading is 254? And 1678?", which still gives a
useful answer when digits are blurred or half hidden.
"""

from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

import cv2
import numpy as np

os.environ.setdefault("ORT_DISABLE_TELEMETRY", "1")  # it reports usage to Microsoft otherwise
import onnxruntime  # noqa: E402

MODEL = Path(__file__).parent / "models" / "number_reader.onnx"
MIN_BUMPER_PIXELS = 10  # bumpers shorter than this have illegible digits
_HEIGHT = 48  # input height of the network
_OUTER, _INNER = 10, 11  # score-table columns after the ten digits
_JUNK_DIGIT = 3.0  # cost of dismissing one digit as clutter, in log-likelihood
_MAX_REGIONS = 3
_CONTRAST = 25  # how far above its surroundings a pixel must be to count as white, without colour
_DARKER = 0.75  # how bright the cloth around a digit may be, without colour to tell it by


@dataclass
class Reading:
    text: str  # best free-form reading, for display only
    scores: dict[int, float]  # log-likelihood per team relative to a perfect match, <= 0


def bumper_strip(image: np.ndarray, box, pad: float = 0.08) -> np.ndarray | None:
    """Cuts the bumper out of a frame.

    Boxes from bumper-only models are used whole. Boxes around a complete robot are trimmed to
    the bottom, where the bumper is. The padding absorbs motion between frame and detection.
    """
    u0, v0, u1, v1 = box
    w = u1 - u0
    h = min(v1 - v0, 0.28 * w)
    v0 = v1 - h
    rows, cols = image.shape[:2]
    if h < MIN_BUMPER_PIXELS:
        return None
    left, right = int(max(0, u0 - pad * w)), int(min(cols, u1 + pad * w))
    top, bottom = int(max(0, v0 - pad * h)), int(min(rows, v1 + pad * h))
    if right - left < 16 or bottom - top < MIN_BUMPER_PIXELS:
        return None
    return image[top:bottom, left:right]


def shows_bumper(strip: np.ndarray, alliance: str) -> bool:
    """Whether enough of the image is the colour of this alliance's bumpers."""
    hue, saturation, _ = cv2.split(cv2.cvtColor(strip, cv2.COLOR_BGR2HSV))
    right_hue = (hue < 12) | (hue > 160) if alliance == "red" else (hue > 90) & (hue < 140)
    return float((right_hue & (saturation > 80)).mean()) > 0.10


def find_numbers(strip: np.ndarray, black_and_white: bool = False) -> list[np.ndarray]:
    """Straightened crops of each white number on a coloured bumper, left to right.

    A black and white camera shows no colour, so there the cloth only has to be darker.

    A robot seen at a corner shows its number on two faces that slope in different directions,
    so each is levelled separately.
    """
    scale = 4 if strip.shape[0] < 60 else 2 if strip.shape[0] < 120 else 1
    image = cv2.resize(strip, None, fx=scale, fy=scale, interpolation=cv2.INTER_CUBIC)
    # White is bright in all three channels; red and blue cloth are dark in at least one. Without
    # colour, cloth is only darker than the digits on it.
    white = cv2.normalize(image.min(axis=2), None, 0, 255, cv2.NORM_MINMAX)
    saturation = cv2.cvtColor(image, cv2.COLOR_BGR2HSV)[..., 1]
    if black_and_white:  # lit grey cloth can be as bright as the floor, so compare with what is nearby
        block = 2 * (white.shape[0] // 3) + 1
        mask = cv2.adaptiveThreshold(
            white, 255, cv2.ADAPTIVE_THRESH_MEAN_C, cv2.THRESH_BINARY, block, -_CONTRAST
        )
    else:
        _, mask = cv2.threshold(white, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)
    count, labels, stats, _ = cv2.connectedComponentsWithStats(mask)
    rows, cols = mask.shape

    digits = []
    for i in range(1, count):
        x, y, w, h, area = (int(v) for v in stats[i])
        if y == 0 or y + h == rows:
            continue  # runs off the strip, so it isn't on the bumper
        if not 0.18 * rows < h < 0.8 * rows or not 0.12 * h <= w <= 1.6 * h or area < 0.15 * w * h:
            continue
        around = np.s_[max(0, y - 3) : min(rows, y + h + 3), max(0, x - 3) : min(cols, x + w + 3)]
        outside = labels[around] != i
        if black_and_white:
            digit = np.median(white[around][~outside])
            on_cloth = np.median(white[around][outside]) <= _DARKER * digit
        else:
            on_cloth = np.median(saturation[around][outside]) >= 70
        if on_cloth:
            digits.append((x, y, w, h))

    lines: list[list[tuple[int, int, int, int]]] = []
    for digit in sorted(digits):
        x, y, w, h = digit
        for line in lines:
            px, py, pw, ph = line[-1]
            size, gap = max(h, ph), x - (px + pw)
            drift = abs((y + h / 2) - (py + ph / 2))
            if gap < 0.9 * size and 0.6 < h / ph < 1.67 and drift < 0.55 * size:
                line.append(digit)
                break
        else:
            lines.append([digit])

    lines = sorted(lines, key=lambda line: -sum(w * h for _, _, w, h in line))[:_MAX_REGIONS]
    crops = []
    for line in sorted(lines):
        box = np.array(line, float)
        size = float(np.median(box[:, 3]))
        mid_x, mid_y = box[:, 0] + box[:, 2] / 2, box[:, 1] + box[:, 3] / 2
        slope = float(np.polyfit(mid_x, mid_y, 1)[0]) if len(line) > 1 else 0.0
        left = box[0, 0] - 0.4 * size
        width = int((box[:, 0] + box[:, 2]).max() - box[0, 0] + 0.8 * size)
        height = int(1.35 * size)
        # Bumper faces recede sideways, which slopes the baseline but keeps digits upright.
        top = mid_y.mean() + slope * (left - mid_x.mean()) - height / 2
        shear = np.float32([[1, 0, left], [slope, 1, top]])
        crops.append(
            cv2.warpAffine(
                image,
                shear,
                (width, height),
                flags=cv2.INTER_LINEAR | cv2.WARP_INVERSE_MAP,
                borderMode=cv2.BORDER_REPLICATE,
            )
        )
    return crops


def score_texts(table: np.ndarray, texts: list[str]) -> np.ndarray:
    """Log-likelihood of the best alignment of each text to the network output.

    table is (time, 12): ten digits, then the best non-digit outside and inside a number. This is
    a Viterbi pass over the CTC states "gap d1 gap d2 ... gap". Every digit seen has to be
    explained, so 25 is a poor match for an image of 254. A space in a text separates two copies.
    """
    states = []
    for text in texts:
        row, previous = [_OUTER], None
        for i, char in enumerate(text):
            if char != " ":
                last = i + 1 == len(text) or text[i + 1] == " "
                row += [int(char), _OUTER if last else _INNER]
        states.append(row)
    size = max(map(len, states))
    ends = np.array([len(row) - 1 for row in states])
    column = np.array([row + [12] * (size - len(row)) for row in states])
    # The gap between two different digits is optional.
    skip = np.zeros(column.shape, bool)
    skip[:, 3::2] = (column[:, 3::2] != column[:, 1:-2:2]) & (column[:, 3::2] < 10)

    emit = np.column_stack([table, np.full(len(table), -np.inf)])[:, column]
    best = np.full((len(texts), size + 2), -np.inf)  # two spare columns stand in for "before"
    best[:, 2:4] = emit[0, :, :2]
    for frame in emit[1:]:
        jump = np.where(skip, best[:, :-2], -np.inf)
        best[:, 2:] = np.maximum(np.maximum(best[:, 2:], best[:, 1:-1]), jump) + frame
    pick = np.arange(len(texts))
    return np.maximum(best[pick, ends + 2], best[pick, ends + 1])


def _greedy(table: np.ndarray) -> str:
    path = table.argmax(axis=1)
    return "".join(str(k) for i, k in enumerate(path) if k < 10 and (i == 0 or path[i - 1] != k))


class NumberReader:
    def __init__(self, model: str | Path = MODEL, threads: int = 2):
        opts = onnxruntime.SessionOptions()
        opts.intra_op_num_threads = threads
        opts.log_severity_level = 3
        self._net = onnxruntime.InferenceSession(
            str(model), opts, providers=["CPUExecutionProvider"]
        )
        self._input = self._net.get_inputs()[0].name
        # Network classes are: blank, the listed characters, space.
        chars = self._net.get_modelmeta().custom_metadata_map["character"].splitlines()
        self._digits = [chars.index(d) + 1 for d in "0123456789"]
        self._gaps = [0, len(chars) + 1]

    def _table(self, image: np.ndarray) -> np.ndarray:
        width = int(np.clip(round(image.shape[1] * _HEIGHT / image.shape[0]), 48, 480))
        image = cv2.resize(image, (width, _HEIGHT), interpolation=cv2.INTER_CUBIC)
        blob = (image.astype(np.float32) / 127.5 - 1.0).transpose(2, 0, 1)[None]
        probs = self._net.run(None, {self._input: blob})[0][0]
        letters = probs.copy()
        letters[:, self._digits] = 0
        inner = probs[:, self._gaps].max(axis=1)
        table = np.column_stack([probs[:, self._digits], letters.max(axis=1), inner])
        return np.log(np.maximum(table, 1e-7))

    @staticmethod
    def _fit(table: np.ndarray, texts: list[str]) -> np.ndarray:
        """Score per text, never worse than writing the region off as clutter."""
        best = table.max(axis=1)
        # A smear that only faintly looks like digits costs little to dismiss.
        clutter = max(-_JUNK_DIGIT * len(_greedy(table)), (table[:, _OUTER] - best).sum())
        return np.maximum(score_texts(table, texts) - best.sum(), clutter)

    def read(self, strip: np.ndarray, teams: list[int], black_and_white: bool = False) -> Reading:
        """Scores each team against everything written on the bumper."""
        whole = self._table(strip)
        regions = [self._table(crop) for crop in find_numbers(strip, black_and_white)]
        text = max((_greedy(t) for t in [*regions, whole]), key=len)
        if not teams:
            return Reading(text, {})
        singles = [str(t) for t in teams]

        # The full strip can show the number on two faces.
        doubles = [f"{t} {t}" for t in teams]
        total = np.maximum(self._fit(whole, singles), self._fit(whole, doubles))

        fits = [self._fit(r, singles) for r in regions]
        layouts = [sum(fits)] if fits else [0.0]
        for i in range(len(regions) - 1):
            # Numbers may be split around a gap in the bumper, such as 32|23.
            joined = np.vstack([regions[i], regions[i + 1]])
            joined[:, _OUTER] = joined[:, _INNER] = np.maximum(joined[:, _OUTER], joined[:, _INNER])
            layouts.append(self._fit(joined, singles) + sum(fits[:i] + fits[i + 2 :]))
        total = total + np.max(np.broadcast_arrays(*layouts), axis=0)
        return Reading(text, dict(zip(teams, total.tolist())))
