"""Tests the number reader on made-up network output, drawn bumpers and four real robots."""

from __future__ import annotations

import functools
import itertools
import math
from pathlib import Path

import cv2
import numpy as np
import pytest

from space_estimator import identity
from space_estimator.reader import NumberReader, _greedy, bumper_strip, find_numbers, score_texts

PHOTOS = Path(__file__).parent / "photos"  # see CREDITS.md there
ROBOTS = {  # photo: team, digit height and bumper box, in pixels
    "6424_air_force": (6424, 52, (201, 50, 703, 174)),
    "3223_navy": (3223, 44, (54, 98, 544, 344)),  # written as 32 | 23 around a gap
    "233_nasa_demo": (233, 30, (113, 38, 395, 132)),
    "233_nasa_group": (233, 28, (116, 30, 406, 104)),
}
SIZES = ["full", 24, 16, 12, 9]  # digit height in pixels
TEAMS = [
    *(6424, 6429, 6242, 6434, 6224, 6124, 642, 424, 64),
    *(3223, 3233, 3323, 3225, 3228, 322, 223, 32, 23),
    *(233, 333, 238, 235, 33, 2333, 2233),
    *(254, 1678, 118, 1114, 2056, 971, 4414, 6328),
]
# After one reading with a lead this big, identity.py has the leader at 9 to 1 over its rival.
CONVINCING = math.log(identity.CERTAIN / (1 - identity.CERTAIN)) / identity.READING_WEIGHT

OUTER, INNER = 10, 11  # score-table columns for a gap outside and inside a number
RED, BLUE = (40, 30, 190), (170, 70, 25)  # bumper cloth, BGR
GREY = (95, 95, 95)


@pytest.fixture(scope="module")
def reader():
    return NumberReader(threads=1)


def real_strip(photo: str, digits="full", blur: float = 0.0) -> np.ndarray:
    """A real robot's bumper with digits that many pixels tall, smeared by blur digit heights."""
    _, height, box = ROBOTS[photo]
    image = cv2.imread(str(PHOTOS / f"{photo}.jpg"))
    if blur:
        image = cv2.blur(image, (round(blur * height), 1))
    k = 1 if digits == "full" else digits / height
    image = cv2.resize(image, None, fx=k, fy=k, interpolation=cv2.INTER_AREA)
    return bumper_strip(image, [v * k for v in box])


def draw(*numbers: str, slopes=(0.0, 0.0), digits: int = 40, cloth=BLUE) -> np.ndarray:
    """A bumper with a number on each face. Sloping faces meet at the corner nearest the camera."""
    wide, tall, font, size = 520, 150, cv2.FONT_HERSHEY_DUPLEX, 4.6  # digits are 100 tall
    corner = max(map(abs, slopes)) * wide
    faces = []
    for number, slope in zip(numbers, slopes):
        face = np.full((tall, wide, 3), cloth, np.uint8)
        (w, h), _ = cv2.getTextSize(number, font, size, 14)
        at = ((wide - w) // 2, (tall + h) // 2)
        cv2.putText(face, number, at, font, size, (240, 240, 240), 14, cv2.LINE_AA)
        lean = np.float32([[1, 0, 0], [slope, 1, 20 + corner - max(0.0, slope) * wide]])
        faces.append(cv2.warpAffine(face, lean, (wide, int(tall + 40 + corner)), borderValue=GREY))
    k = digits / 100
    return cv2.resize(np.hstack(faces), None, fx=k, fy=k, interpolation=cv2.INTER_AREA)


def lead(scores: dict[int, float], team: int) -> tuple[float, int]:
    """How far a team is ahead of its closest rival, and who that is."""
    rival = max((t for t in scores if t != team), key=scores.get)
    return scores[team] - scores[rival], rival


# --- Real robots ---


def near_misses(team: int) -> set[int]:
    """Numbers with one digit misread, added or missed, and every part of the number."""
    s, ends = str(team), range(len(str(team)) + 1)
    texts = {s[:i] + d + s[j:] for i in ends for j in (i, i + 1) for d in ["", *"0123456789"]}
    texts |= {s[i:j] for i, j in itertools.combinations(ends, 2)}
    return {int(t) for t in texts if t and t[0] != "0" and int(t) < 12000} - {team}


@pytest.fixture(scope="module")
def photo_scores(reader):
    @functools.cache
    def scores(photo, digits):
        teams = {*TEAMS, *near_misses(ROBOTS[photo][0])}
        return reader.read(real_strip(photo, digits), sorted(teams)).scores

    return scores


@pytest.mark.parametrize("digits", SIZES)
@pytest.mark.parametrize("photo", ROBOTS)
def test_real_robot_beats_other_teams(photo_scores, photo, digits):
    team, scores = ROBOTS[photo][0], photo_scores(photo, digits)
    ahead, rival = lead({t: scores[t] for t in TEAMS}, team)
    print(f"{photo} {digits}: {team} beats {rival} by {ahead:.2f}")
    assert ahead > 0, f"{rival} beats {team}"


@pytest.mark.parametrize("digits", SIZES)
@pytest.mark.parametrize("photo", ROBOTS)
def test_real_robot_beats_every_near_miss(photo_scores, photo, digits):
    team, scores = ROBOTS[photo][0], photo_scores(photo, digits)
    ahead, rival = lead({t: scores[t] for t in (team, *near_misses(team))}, team)
    print(f"{photo} {digits}: {team} beats {rival} by {ahead:.2f}")
    assert ahead > 0, f"{rival} beats {team}"


@pytest.mark.parametrize("blur", [0.25, 0.5, 1.0, 1.5])
@pytest.mark.parametrize("digits", [24, 12])
@pytest.mark.parametrize("photo", ROBOTS)
def test_motion_blur_makes_it_unsure_not_wrong(reader, photo, digits, blur):
    """Smearing may hide the number, but one frame must not be enough to name the wrong team."""
    team = ROBOTS[photo][0]
    ahead, rival = lead(reader.read(real_strip(photo, digits, blur), TEAMS).scores, team)
    print(f"{photo} {digits} blur {blur}: {team} against {rival} {ahead:+.2f}")
    assert ahead > -CONVINCING, f"{rival} beats {team} by {-ahead:.1f}"


def test_box_around_the_whole_robot_reads_the_same_number(reader):
    """The top of this box is above the image, as with a robot close to the camera."""
    image = cv2.imread(str(PHOTOS / "6424_air_force.jpg"))
    strip = bumper_strip(image, (197, -112, 701, 178))
    assert lead(reader.read(strip, TEAMS).scores, 6424)[0] > 0


# --- score_texts ---


@functools.cache
def spellings(text: str, frames: int) -> np.ndarray:
    """Table columns for every way to label the frames with digits and gaps that spells the text.

    This is the definition of CTC: a digit repeated in neighbouring frames counts once, so a
    double digit needs a gap in between.
    """
    digits = text.replace(" ", "")
    edges = {0, *itertools.accumulate(map(len, text.split()))}  # digits seen when outside a number
    found = []
    for labels in itertools.product(["gap", *sorted(set(digits))], repeat=frames):
        seen, columns, previous = "", [], "gap"
        for label in labels:
            if label == "gap":
                columns.append(OUTER if len(seen) in edges else INNER)
            else:
                seen += label if label != previous else ""
                columns.append(int(label))
            previous = label
        if seen == digits:
            found.append(columns)
    return np.array(found, int).reshape(-1, frames)


def slow_scores(table: np.ndarray, texts: list[str]) -> list[float]:
    frames = np.arange(len(table))
    return [table[frames, spellings(t, len(table))].sum(axis=1).max(initial=-np.inf) for t in texts]


@pytest.mark.parametrize("frames", range(1, 8))
def test_score_texts_matches_trying_every_alignment(frames):
    # Repeated digits, different lengths in one batch, two copies, and too long for the table.
    texts = ["4", "11", "25", "118", "254", "1551", "4 4", "25 25", "11 11"]
    rng = np.random.default_rng(frames)
    for _ in range(40):
        table = np.log(rng.dirichlet(np.full(12, 0.5), frames))
        np.testing.assert_allclose(score_texts(table, texts), slow_scores(table, texts))


def test_text_longer_than_the_table_is_impossible():
    table = np.log(np.full((3, 12), 1 / 12))
    enough = score_texts(table, ["4", "11", "254"])  # 11 needs a gap in between
    np.testing.assert_allclose(enough, 3 * np.log(1 / 12))
    assert (score_texts(table, ["1551", "118", "1678", "11 11", "25 25"]) < -1e6).all()
    assert (score_texts(table[:1], ["11", "254", "4 4"]) < -1e6).all()


def test_batch_does_not_change_a_score():
    """Short texts are padded to the longest one in the batch."""
    table = np.log(np.random.default_rng(0).dirichlet(np.full(12, 0.3), 60))
    texts = ["1", "10233 10233", "11", "254", "1551 1551", "9999", "118 118", "8 8"]
    alone = [score_texts(table, [text])[0] for text in texts]
    np.testing.assert_allclose(score_texts(table, texts), alone)


def spell(path: str) -> np.ndarray:
    """Confident network output for a path of digits, "-" blanks and "x" for other characters."""
    table = np.full((len(path), 12), 0.001)
    for row, label in zip(table, path):
        if label.isdigit():
            row[int(label)] = 0.99
        else:
            row[OUTER] = 0.99  # the best non-digit of any kind
            row[INNER] = 0.99 if label == "-" else 0.001
    return np.log(table)


def test_two_copies_may_have_clutter_between_them_but_one_number_may_not():
    texts = ["25 25", "2525", "25"]
    copies, split, single = score_texts(spell("-22-5-xx-2-55-"), texts)
    assert copies == pytest.approx(14 * math.log(0.99))
    assert copies - split > 10 and copies - single > 10
    copies, split, _ = score_texts(spell("-22-5----2-55-"), texts)
    assert copies == split == pytest.approx(14 * math.log(0.99))


@pytest.mark.parametrize("path, right, wrong", [
    ("-1-1-", "11", ["1", "111", "1 1 1"]),
    ("-111-", "1", ["11", "1 1"]),
    ("--1-11-8-", "118", ["18", "1118", "11", "1188"]),
    ("1-55-5-1", "1551", ["151", "15551", "551", "155"]),
])
def test_repeated_digits_are_counted(path, right, wrong):
    assert _greedy(spell(path)) == right
    best, *rest = score_texts(spell(path), [right, *wrong])
    assert best == pytest.approx(len(path) * math.log(0.99))
    assert best - max(rest) > 5


# --- bumper_strip ---

PIXELS = np.dstack(np.meshgrid(np.arange(640), np.arange(480)))  # every pixel holds its own (u, v)


def covered(box, **kwargs):
    """Which part of a 640x480 image the strip is, as a box."""
    strip = bumper_strip(PIXELS, box, **kwargs)
    return None if strip is None else (*strip[0, 0].tolist(), *(strip[-1, -1] + 1).tolist())


def test_bumper_box_is_used_whole_with_a_little_padding():
    assert covered((100, 200, 300, 250), pad=0) == (100, 200, 300, 250)
    u0, v0, u1, v1 = covered((100, 200, 300, 250))
    assert 80 <= u0 < 100 and 300 < u1 <= 320
    assert 195 <= v0 < 200 and 250 < v1 <= 255


@pytest.mark.parametrize("box, inside", [
    ((-60, 200, 140, 240), (0, 200, 140, 240)),
    ((560, 200, 760, 240), (560, 200, 640, 240)),
    ((100, -20, 300, 20), (100, 0, 300, 20)),
    ((100, 450, 300, 500), (100, 450, 300, 480)),
    ((-50, 440, 700, 520), (0, 440, 640, 480)),
])
def test_box_partly_outside_the_image_is_clipped(box, inside):
    assert covered(box, pad=0) == inside
    u0, v0, u1, v1 = covered(box)
    assert 0 <= u0 <= inside[0] and 0 <= v0 <= inside[1]
    assert inside[2] <= u1 <= 640 and inside[3] <= v1 <= 480


def test_whole_robot_box_is_trimmed_to_the_bumper():
    u0, v0, u1, v1 = covered((200, 100, 400, 400), pad=0)
    assert (u0, u1, v1) == (200, 400, 400)
    assert 320 < v0 < 370  # a bumper is 5 inches tall on a robot about 3 feet wide


def test_smallest_legible_bumper():
    assert covered((100, 100, 300, 110)) is not None
    assert covered((100, 100, 300, 109)) is None  # even though padding makes it 10 tall


@pytest.mark.parametrize("box", [
    (100, 100, 130, 108),  # too short to read
    (100, 100, 112, 300),  # too narrow
    (100, 100, 100, 100),
    (300, 240, 100, 200),  # inside out
    (700, 100, 900, 140),  # right of the image
    (-300, 100, -100, 140),
    (100, 500, 300, 540),
    (100, -60, 300, -20),
    (100, 300, 300, 620),  # whole robot with its bumper below the image
])
def test_nothing_legible_gives_none(box):
    assert covered(box) is None


# --- find_numbers ---


def test_blank_cloth_has_no_numbers(reader):
    # The left half of this robot's bumper has nothing written on it.
    cloth = cv2.imread(str(PHOTOS / "233_nasa_demo.jpg"))[88:130, 117:222]
    assert find_numbers(cloth) == []
    reading = reader.read(cloth, [1, 11, 233, 254])
    assert reading.text == ""
    assert len(set(reading.scores.values())) == 1  # says nothing about any team


@pytest.mark.parametrize("width", [200, 1])
@pytest.mark.parametrize("colour", [(255, 255, 255), (0, 0, 0), RED, BLUE])
def test_one_colour_has_no_numbers(width, colour):
    assert find_numbers(np.full((40, width, 3), colour, np.uint8)) == []


def test_one_pixel_wide_slice_of_a_digit_does_not_crash(reader):
    strip = np.full((40, 1, 3), BLUE, np.uint8)
    strip[16:24] = 240
    assert len(find_numbers(strip)) <= 1
    assert set(reader.read(strip, [1, 254]).scores) == {1, 254}


def test_white_text_must_be_on_coloured_cloth():
    assert len(find_numbers(draw("254"))) == 1
    assert find_numbers(draw("254", cloth=GREY)) == []


def marks(crop: np.ndarray) -> list[tuple[int, float, int]]:
    """Left edge, middle and height of each white digit in a crop, left to right."""
    _, mask = cv2.threshold(crop.min(axis=2), 130, 255, cv2.THRESH_BINARY)
    stats = cv2.connectedComponentsWithStats(mask)[2][1:]
    return sorted((x, y + h / 2, h) for x, y, _, h, _ in stats.tolist() if h > 0.4 * len(crop))


@pytest.mark.parametrize("digits", [40, 16])
@pytest.mark.parametrize("slopes", [(0.25, -0.1), (0.05, -0.3), (0.2, -0.2)])
def test_each_face_is_levelled_on_its_own(slopes, digits):
    crops = find_numbers(draw("1678", "25", slopes=slopes, digits=digits))
    assert [len(marks(crop)) for crop in crops] == [4, 2]  # from left to right
    for crop in crops:
        _, middles, heights = zip(*marks(crop))
        assert max(middles) - min(middles) < 0.1 * max(heights)


# --- read ---


@pytest.mark.parametrize("digits", [40, 12])
@pytest.mark.parametrize("cloth", [RED, BLUE])
def test_every_digit_seen_has_to_be_explained(reader, cloth, digits):
    long, _ = lead(reader.read(draw("254", cloth=cloth, digits=digits), [25, 254]).scores, 254)
    short, _ = lead(reader.read(draw("25", cloth=cloth, digits=digits), [25, 254]).scores, 25)
    assert long > CONVINCING and short > CONVINCING


@pytest.mark.parametrize("number", [11, 118, 254, 1551, 10233])
def test_number_on_two_faces(reader, number):
    strip = draw(str(number), str(number), slopes=(0.2, -0.2))
    ahead, rival = lead(reader.read(strip, [number, *near_misses(number)]).scores, number)
    assert ahead > 0, f"{rival} beats {number}"


def test_no_teams_still_gives_text(reader):
    reading = reader.read(draw("254"), [])
    assert reading.text == "254"
    assert reading.scores == {}


def test_one_team(reader):
    right, wrong = (reader.read(draw("254"), [team]).scores for team in (254, 1678))
    assert right == {254: pytest.approx(0, abs=0.1)}
    assert list(wrong) == [1678] and wrong[1678] < -CONVINCING


def test_score_does_not_depend_on_the_other_teams(reader):
    strip = real_strip("3223_navy", 24)
    scores = reader.read(strip, TEAMS).scores
    assert max(scores.values()) < 1e-3  # zero is a perfect match
    for team in (3223, 32, 6424):
        assert reader.read(strip, [team]).scores == {team: pytest.approx(scores[team])}
