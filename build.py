"""Tests and builds everything, into dist/.

    uv run python build.py                 everything
    uv run python build.py --skip-tests    without the tests
    uv run python build.py --app-only      only the laptop app, for the system this runs on
"""

from __future__ import annotations

import argparse
import hashlib
import os
import platform
import shutil
import signal
import socket
import subprocess
import sys
import tarfile
import tempfile
import time
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
DIST, BUILD = ROOT / "dist", ROOT / "build"
# What deploy/install.sh needs, and the licence, which has to go with every copy.
COPROCESSOR = ("field_radar", "deploy", "pyproject.toml", "uv.lock", "config.example.toml", "LICENSE")
PATIENCE = 60  # seconds for the app to start, because virus scanners read new programs first


class BuildError(Exception):
    pass


def step(text: str) -> None:
    print(f"\n== {text}", flush=True)


def run(problem: str, *command: str | Path) -> None:
    if subprocess.run([str(part) for part in command], cwd=ROOT).returncode:
        raise BuildError(problem)


def files_in(folder: Path) -> list[Path]:
    found = [f for f in sorted(folder.rglob("*")) if f.is_file()]
    return [f for f in found if "__pycache__" not in f.parts and f.name != ".DS_Store"]


def pack_coprocessor() -> None:
    def tidy(info: tarfile.TarInfo) -> tarfile.TarInfo:
        info.uid = info.gid = 0
        info.uname = info.gname = "root"
        info.mode = 0o755 if info.name.endswith(".sh") else 0o644
        return info

    with tarfile.open(DIST / "fieldradar-coprocessor.tar.gz", "w:gz") as archive:
        for name in COPROCESSOR:
            path = ROOT / name
            if not path.exists():
                raise BuildError(f"{name} is missing")
            for file in files_in(path) if path.is_dir() else [path]:
                archive.add(file, f"field-radar/{file.relative_to(ROOT).as_posix()}", filter=tidy)


def pack_robot_code() -> None:
    source = ROOT / "robot" / "java"
    files = files_in(source)
    if not files:
        raise BuildError("robot/java is empty")
    with zipfile.ZipFile(DIST / "fieldradar-robot-java.zip", "w", zipfile.ZIP_DEFLATED) as archive:
        for file in files:
            archive.write(file, file.relative_to(source).as_posix())


def build_app() -> Path:
    system = {"win32": "windows", "darwin": "macos"}.get(sys.platform, sys.platform)
    machine = {"amd64": "x86_64", "aarch64": "arm64"}.get(platform.machine().lower(), platform.machine().lower())
    name = f"FieldRadar-{system}-{machine}"
    web = ROOT / "field_radar" / "web"
    run(
        "PyInstaller could not build the app. The reason is above",
        *(sys.executable, "-m", "PyInstaller", "--noconfirm", "--clean", "--log-level", "WARN"),
        *("--onefile", "--console", "--name", name, "--icon", web / "icon-512.png"),
        *("--paths", ROOT, "--add-data", f"{web}{os.pathsep}field_radar/web"),
        *("--distpath", DIST, "--workpath", BUILD, "--specpath", BUILD),
        ROOT / "viewer" / "__main__.py",
    )
    app = DIST / (name + (".exe" if sys.platform == "win32" else ""))
    if not app.is_file():
        raise BuildError(f"PyInstaller finished without making {app.name}")
    return app


def check_app(app: Path) -> None:
    """Starts it and loads the page, because a missing file only shows when it runs."""
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        port = probe.getsockname()[1]
    opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    with tempfile.TemporaryDirectory() as home:  # so that it doesn't change the saved address
        env = os.environ | {"HOME": home, "APPDATA": home, "XDG_CONFIG_HOME": home}
        command = [app, "--robot", "127.0.0.1:9", "--port", str(port), "--no-browser"]
        process = subprocess.Popen(command, env=env, start_new_session=sys.platform != "win32")
        try:
            give_up = time.monotonic() + PATIENCE
            while True:
                try:
                    for path in ("/", "/sw.js", "/web/app.js", "/web/manifest.webmanifest", "/web/icon-512.png"):
                        opener.open(f"http://127.0.0.1:{port}{path}", timeout=5).close()
                    return
                except OSError as err:
                    if process.poll() is not None or time.monotonic() > give_up:
                        raise BuildError(f"the app was built but does not work: {err}") from None
                    time.sleep(0.2)
        finally:
            # The app is two processes, one unpacking the other.
            if sys.platform == "win32":
                subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], stdout=subprocess.DEVNULL)
            elif process.poll() is None:
                os.killpg(process.pid, signal.SIGINT)
            try:
                process.wait(timeout=15)
            except subprocess.TimeoutExpired:
                process.kill()


def write_sums() -> None:
    files = sorted(f for f in DIST.iterdir() if f.is_file())
    lines = [f"{hashlib.sha256(f.read_bytes()).hexdigest()}  {f.name}\n" for f in files]
    (DIST / "SHA256SUMS").write_text("".join(lines), encoding="utf-8", newline="\n")


def main() -> int:
    parser = argparse.ArgumentParser(
        prog="build.py", description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter
    )
    parser.add_argument("--skip-tests", action="store_true", help="don't run the tests first")
    parser.add_argument("--app-only", action="store_true", help="build only the laptop app")
    args = parser.parse_args()
    try:
        if not args.skip_tests:
            step("Running the tests")
            run("tests failed, so nothing was built", sys.executable, "-m", "pytest", "-q")
        shutil.rmtree(DIST, ignore_errors=True)
        DIST.mkdir(exist_ok=True)
        if not args.app_only:
            step("Packing the coprocessor's files and the robot code")
            pack_coprocessor()
            pack_robot_code()
        step("Building the laptop app")
        app = build_app()
        step("Checking that the app starts")
        check_app(app)
        write_sums()
    except (BuildError, OSError) as err:
        print(f"\nerror: {err}", file=sys.stderr)
        return 1
    step("Built")
    for file in sorted(DIST.iterdir()):
        print(f"{file.stat().st_size / 1e6:7.1f} MB  dist/{file.name}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
