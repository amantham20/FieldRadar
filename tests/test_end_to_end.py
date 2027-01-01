"""Runs the whole pipeline against the simulated match, on a virtual clock."""

import math
from pathlib import Path

import cv2
import ntcore
import numpy as np
import pytest

from sim.world import BLUE, RED, World
from field_radar import config
from field_radar.engine import Engine
from field_radar.reader import NumberReader

SIM = Path(__file__).parents[1] / "sim" / "config.toml"


def play(
    tmp_path,
    seconds: float,
    seed: int,
    tags_only: bool = False,
    read: bool = True,
    fps: float = 10,
    black_and_white: bool = False,
):
    """Plays a match and yields (time, engine snapshot, {team: true position})."""
    cfg = config.load(SIM)
    cfg.data_dir = str(tmp_path)
    for cam in cfg.robot_cameras:
        cam.black_and_white = black_and_white
    clock = 100.0
    ntcore._setNow(int(clock * 1e6))
    nt = ntcore.NetworkTableInstance.create()
    nt.startLocal()
    engine = Engine(cfg, nt)
    engine.set_teams({"red": RED, "blue": BLUE})
    reader = NumberReader() if read else None
    frames = []
    world = World(cfg, nt, lambda name, image: frames.append((name, image)), seed, tags_only)
    for _ in range(int(seconds / 0.02)):
        clock += 0.02
        ntcore._setNow(int(clock * 1e6))
        world.step(clock, fps)
        engine.tick()
        for name, image in frames:
            if reader:
                cam = next(c for c in engine.cams if c.cfg.name == name)
                jpeg = cv2.imencode(".jpg", image, [cv2.IMWRITE_JPEG_QUALITY, 75])[1].tobytes()
                engine.read_frame(reader, cam, clock + 0.015, jpeg)
        frames.clear()
        yield clock, engine.snapshot(), {r.team: r.pos.copy() for r in world.others}
    ntcore.NetworkTableInstance.destroy(nt)


def score(run, settle: float = 4.0) -> dict:
    """Compares each robot in view with the nearest real robot of its colour."""
    start, errors, right, wrong, strays = None, [], 0, 0, 0
    for time, state, truth in run:
        start = start or time
        if time - start < settle:
            continue
        for robot in state["robots"]:
            if robot["age"] > 0.2:
                continue
            here = (robot["x"], robot["y"])
            side = {"red": RED, "blue": BLUE, None: RED + BLUE}[robot["alliance"]]
            away = {t: math.dist(here, truth[t]) for t in truth if t in side}
            if min(away.values()) > 1.5:
                strays += 1
                continue
            errors.append(min(away.values()))
            if robot["how"] in ("read", "elimination"):
                # In a pile-up the nearest robot can be a neighbour, so check the claimed one.
                right += away[robot["team"]] < 1.0
                wrong += away[robot["team"]] >= 1.0
    return {
        "samples": len(errors),
        "median_m": round(float(np.median(errors)), 3),
        "p90_m": round(float(np.percentile(errors, 90)), 3),
        "named": round((right + wrong) / len(errors), 3),
        "correct": round(right / max(right + wrong, 1), 4),
        "strays": round(strays / len(errors), 4),
    }


@pytest.mark.parametrize("seed", [1, 2])
def test_finds_and_names_robots(tmp_path, seed):
    result = score(play(tmp_path, 14, seed))
    print(result)
    assert result["samples"] > 500
    assert result["median_m"] < 0.25
    assert result["p90_m"] < 0.7
    assert result["correct"] > 0.97
    assert result["named"] > 0.6
    assert result["strays"] < 0.03


def test_positions_without_robot_code(tmp_path):
    """AprilTag cameras alone are enough to place robots on the field."""
    states = []
    result = score((states.append(s[1]["pose"]["source"]) or s for s in play(tmp_path, 8, 3, True, read=False)), 2)
    assert states[-1] == "tags"
    assert result["median_m"] < 0.3
