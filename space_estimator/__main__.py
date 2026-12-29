"""Finds other robots with PhotonVision's cameras and serves the dashboard."""

from __future__ import annotations

import argparse
import logging
import sys

from aiohttp import web

from . import config, roster


def main() -> int:
    parser = argparse.ArgumentParser(prog="space_estimator", description=__doc__)
    parser.add_argument("--config", default="config.toml", help="settings file (default: config.toml)")
    commands = parser.add_subparsers(dest="command")
    commands.add_parser("run", help="track robots and serve the dashboard (default)")
    fetch = commands.add_parser("schedule", help="download an event's matches; needs internet")
    fetch.add_argument("event", help="event key from The Blue Alliance, such as 2027casj")
    fetch.add_argument("--key", required=True, help="API key from thebluealliance.com/account")
    args = parser.parse_args()

    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(message)s")
    try:
        cfg = config.load(args.config)
        if args.command == "schedule":
            count = roster.download_schedule(args.event, args.key, cfg.data_dir)
            print(f"Saved {count} matches for {args.event}")
            return 0
        from .engine import Engine  # slow to import, and not needed to fetch a schedule
        from .server import create_app

        engine = Engine(cfg)
    except (config.ConfigError, roster.RosterError, ValueError) as err:
        print(f"error: {err}", file=sys.stderr)
        return 1

    engine.start()
    try:
        web.run_app(
            create_app(engine),
            port=cfg.port,
            print=lambda _: print(f"Dashboard: http://localhost:{cfg.port}", flush=True),
            access_log=None,
            shutdown_timeout=0.5,  # don't wait for open dashboards when asked to stop
        )
    except OSError as err:  # usually another copy is running
        print(f"error: could not serve the dashboard: {err}", file=sys.stderr)
        return 1
    finally:
        engine.stop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
