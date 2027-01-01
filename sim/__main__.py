"""Try everything without a robot.

Starts a stand-in for the robot and PhotonVision, then the unmodified estimator, which can't
tell the difference.

    uv run python -m sim                 then open http://localhost:5802
    uv run python -m sim --world-only    only the robot and cameras
"""

from __future__ import annotations

import argparse
import json
import math
import signal
import subprocess
import sys
import time
from pathlib import Path

import cscore
import ntcore

from field_radar import config
from field_radar.photon import now

from .world import BLUE, RED, World


class Video:
    """Serves frames with the library, ports and quality PhotonVision uses."""

    def __init__(self, cameras: list[config.RobotCamera]):
        self._outputs = {}
        for i, cam in enumerate(cameras):
            mode = cscore.VideoMode.PixelFormat.kMJPEG
            source = cscore.CvSource(cam.name, mode, *cam.resolution, 30)
            server = cscore.MjpegServer(f"serve_{cam.name}", 1181 + 2 * i)
            server.setSource(source)
            server.setCompression(75)
            self._outputs[cam.name] = (source, server)

    def show(self, name: str, image) -> None:
        self._outputs[name][0].putFrame(image)


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="sim", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--world-only", action="store_true", help="don't start the estimator")
    parser.add_argument("--tags-only", action="store_true", help="robot code sends no pose")
    parser.add_argument("--faults", action="store_true", help="give the Pre-match tab something to find")
    parser.add_argument("--seconds", type=float, default=math.inf, help="stop after this long")
    parser.add_argument("--seed", type=int, default=7, help="changes how the robots drive")
    args = parser.parse_args()

    path = Path(__file__).parent / "config.toml"
    cfg = config.load(path)
    nt = ntcore.NetworkTableInstance.getDefault()
    nt.startServer(persist_filename="", listen_address="127.0.0.1")
    world = World(cfg, nt, Video(cfg.robot_cameras).show, args.seed, args.tags_only, args.faults)

    child = None
    if not args.world_only:
        data = Path(cfg.data_dir)
        data.mkdir(parents=True, exist_ok=True)
        (data / "schedule.json").write_text(json.dumps({"qm12": {"red": RED, "blue": BLUE}}))
        child = subprocess.Popen([sys.executable, "-m", "field_radar", "--config", str(path)])
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(0))  # so that the estimator is stopped too
    start = now()
    try:
        while now() - start < args.seconds:
            world.step(now())
            time.sleep(0.004)
            if child and child.poll() is not None:
                return child.returncode
    except KeyboardInterrupt:
        pass
    finally:
        if child:
            child.terminate()
            try:
                child.wait(timeout=10)
            except subprocess.TimeoutExpired:
                child.kill()
    return 0


if __name__ == "__main__":
    sys.exit(main())
