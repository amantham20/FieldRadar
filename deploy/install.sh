#!/usr/bin/env bash
grep -q $'\r' "$0" && sed -i 's/\r$//' "$0" && exec bash "$0" "$@" # undo Windows line endings

# Installs or updates the space estimator next to PhotonVision. Copy the project to the Orange Pi,
# connect it to the internet, and run this from the project folder:
#
#     sudo bash deploy/install.sh
#
# It is safe to run again. It keeps your config.toml and does not touch PhotonVision.

set -euo pipefail
umask 022

APP=/opt/space-estimator
NAME=space-estimator # the service, and the user it runs as
UV_VERSION=0.13.17
UV_SHA256=2eefc2d3869caf3d37b709ac7c06b5edf41fedae286a0c0d98f62ee20f8980b4

step() { printf '\n== %s\n' "$*"; }
fail() {
  printf '\nerror: %s\n' "$*" >&2
  exit 1
}
as_service() { runuser -u "$NAME" -- env ORT_DISABLE_TELEMETRY=1 "$APP/.venv/bin/python" "$@"; }
trap '[[ $? -eq 0 ]] || echo "Not finished. Fix the problem above, then run this again." >&2' EXIT

# Check first, change nothing yet

[[ $EUID -eq 0 ]] || fail "run this with sudo: sudo bash deploy/install.sh"
[[ $(uname -m) == aarch64 ]] || fail "this needs a 64-bit ARM computer such as an Orange Pi 5, not $(uname -m)"
glibc=$(getconf GNU_LIBC_VERSION 2>/dev/null || echo "glibc 0.0")
IFS=. read -r major minor _ <<<"${glibc#glibc }"
((major > 2 || (major == 2 && minor >= 35))) ||
  fail "this needs glibc 2.35 or newer, and this system has $major.$minor. Install a current PhotonVision image"

cd "$(dirname "$0")/.."
[[ $(pwd -P) != "$APP" ]] || fail "copy the project to your home folder and run this from there"
for file in pyproject.toml uv.lock config.example.toml deploy/space-estimator.service \
  space_estimator/__main__.py space_estimator/models/number_reader.onnx; do
  [[ -f $file ]] || fail "$file is missing. Copy the project to this computer again"
done
free_kb=$(df --output=avail -k /opt | tail -n 1)
((free_kb > 1500000)) || fail "this needs 1.5 GB of free disk space"

# Python and its packages, all inside $APP. The service user can't read uv's usual place, /root.

export UV_CACHE_DIR=$APP/uv/cache UV_PYTHON_INSTALL_DIR=$APP/uv/python UV_PROJECT_ENVIRONMENT=$APP/.venv
export UV_NO_CONFIG=1 UV_NO_BUILD=1 UV_COMPILE_BYTECODE=1
uv=$APP/uv/uv
mkdir -p "$APP/uv"

if [[ $("$uv" --version 2>/dev/null || true) != "uv $UV_VERSION "* ]]; then
  step "Downloading uv $UV_VERSION, the Python installer"
  curl --fail --location --silent --show-error --retry 3 --output "$uv.tar.gz" \
    "https://github.com/astral-sh/uv/releases/download/$UV_VERSION/uv-aarch64-unknown-linux-gnu.tar.gz" ||
    fail "could not download uv. Check that this computer is online and its clock is right (type: date)"
  echo "$UV_SHA256  $uv.tar.gz" | sha256sum --check --quiet || fail "the uv download is damaged"
  tar -xzf "$uv.tar.gz" -C "$APP/uv" --strip-components=1 uv-aarch64-unknown-linux-gnu/uv
  rm "$uv.tar.gz"
fi

step "Installing Python 3.12 and packages (about 150 MB the first time)"
"$uv" sync --locked --no-dev --managed-python --python 3.12 || fail "could not install the Python packages"

if ! "$APP/.venv/bin/python" -c "import cv2" 2>/dev/null; then
  step "Installing system libraries that OpenCV needs"
  # Suspending needrestart stops apt from restarting other services, such as PhotonVision.
  export DEBIAN_FRONTEND=noninteractive NEEDRESTART_SUSPEND=1
  { apt-get update &&
    apt-get install -y --no-install-recommends -o DPkg::Lock::Timeout=300 libgl1 libglib2.0-0 libxcb1; } ||
    fail "apt could not install the libraries. If it says it is locked, wait a few minutes"
fi

# The program

step "Installing the program in $APP"
id "$NAME" >/dev/null 2>&1 ||
  useradd --system --user-group --no-create-home --home-dir "$APP" --shell /usr/sbin/nologin "$NAME"
install -d -o "$NAME" -g "$NAME" "$APP/data"

rm -rf "$APP/space_estimator.new"
cp -R space_estimator "$APP/space_estimator.new"
find "$APP/space_estimator.new" -name __pycache__ -prune -exec rm -rf {} +
chmod -R u=rwX,go=rX "$APP/space_estimator.new"
rm -rf "$APP/space_estimator"
mv "$APP/space_estimator.new" "$APP/space_estimator"

if [[ -e $APP/config.toml ]]; then
  echo "Kept your settings in $APP/config.toml"
elif [[ -f config.toml ]]; then
  install -m 644 config.toml "$APP/config.toml"
else
  install -m 644 config.example.toml "$APP/config.toml"
fi

cd "$APP"
as_service -c "from space_estimator import engine, reader, server; reader.NumberReader()" ||
  fail "the program does not run on this computer. The reason is above"

cd - >/dev/null
sed 's/\r$//' deploy/space-estimator.service >"/etc/systemd/system/$NAME.service"
systemctl daemon-reload
systemctl enable --quiet "$NAME"
sync # the robot may lose power at any moment

# Start it, if the settings are filled in

cd "$APP"
read_port='
import sys
from space_estimator import config
try:
    print(config.load("config.toml").port)
except config.ConfigError as err:
    sys.exit(str(err))
'
if port=$(as_service -c "$read_port" 2>&1); then
  step "Starting"
  systemctl restart "$NAME"
  for _ in {1..60}; do
    curl --fail --silent --output /dev/null "http://127.0.0.1:$port/api/state" && break
    sleep 1
  done
  if ! curl --fail --silent --output /dev/null "http://127.0.0.1:$port/api/state"; then
    journalctl -u "$NAME" -n 20 --no-pager
    fail "installed, but the dashboard did not start. The log is above"
  fi
  step "Installed and running"
else
  step "Installed, but not started: config.toml needs your settings"
  echo "$port"
  echo
  echo "Edit:       sudo nano $APP/config.toml"
  echo "Then start: sudo systemctl restart $NAME"
  port=5802
fi

echo "Dashboard:  http://$(hostname).local:$port"
for address in $(hostname -I); do
  [[ $address == *:* ]] || echo "            http://$address:$port"
done
echo "Logs:       sudo journalctl -u $NAME -f"
