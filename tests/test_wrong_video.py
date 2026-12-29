"""Noticing that a camera's stream port belongs to another camera."""

from pathlib import Path

import cv2
import pytest

from space_estimator.reader import bumper_strip, shows_bumper

PHOTOS = Path(__file__).parent / "photos"


@pytest.mark.parametrize(
    "photo, box", [("6424_air_force", (201, 50, 703, 174)), ("3223_navy", (54, 98, 544, 344))]
)
def test_real_blue_bumpers_are_recognised(photo, box):
    strip = bumper_strip(cv2.imread(str(PHOTOS / f"{photo}.jpg")), box)
    assert shows_bumper(strip, "blue")
    assert not shows_bumper(strip, "red")
