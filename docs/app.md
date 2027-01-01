# The laptop app

The dashboard as a program on your laptop. It opens before the robot is on and connects by itself.
It shows the same page as `http://photonvision.local:5802`, which still works without it. The Orange Pi
needs FieldRadar [installed](install.md) either way.

## Get it

Download the file for your laptop from the
[latest release](https://github.com/amantham20/FieldRadar/releases/latest). There is nothing to unpack.

| | |
|---|---|
| Windows | `FieldRadar-windows-x86_64.exe` |
| Mac with an Apple chip | `FieldRadar-macos-arm64` |
| Linux | `FieldRadar-linux-x86_64` |

For an Intel Mac, [build it](#build-everything) on that Mac.

**Your laptop will warn you the first time,** because the app isn't signed. Do this at home, as it may
need an administrator.

- **Windows:** on "Windows protected your PC", press **More info**, then **Run anyway**.
- **Mac:** in Terminal, run `chmod +x ~/Downloads/FieldRadar-macos-arm64`. Open the file, close the
  warning, then go to System Settings > Privacy & Security and press **Open Anyway**.
- **Linux:** no warning, but run `chmod +x FieldRadar-linux-x86_64` first.

To check a download, compare it with `SHA256SUMS` in the release.

## Run it

Open it, and type the Orange Pi's address or your team number. Press Enter to use the address from last
time. A team number means `10.TE.AM.11`, so 1234 is `10.12.34.11`. The page then opens, in its own window
if you have Chrome or Edge.

Keep the text window open while you use the dashboard. Closing it stops the app.

From a terminal you can skip the question:

```
FieldRadar-windows-x86_64.exe --team 1234
FieldRadar-windows-x86_64.exe --robot photonvision.local:5802
```

If it says the app and the robot have different versions, update whichever is older. Until then, use the
robot's own page if something looks wrong.

## Install the page

To get an icon like any other app, open http://127.0.0.1:5812 in Chrome or Edge while FieldRadar is
running, and press the install button in the address bar. **The icon only opens the page.** FieldRadar
still has to be running for it to show live data.

Browsers don't offer this on the robot's own address, because it isn't https.

## Build everything

You need [uv](https://docs.astral.sh/uv/) and this project.

```
uv run python build.py
```

This runs the tests, then puts these in `dist/`:

| | |
|---|---|
| `FieldRadar-...` | The laptop app, for the kind of computer you built it on |
| `fieldradar-coprocessor.tar.gz` | What the Orange Pi needs |
| `fieldradar-robot-java.zip` | The classes for your robot code |
| `SHA256SUMS` | Checksums |

`--skip-tests` leaves out the tests, and `--app-only` builds only the laptop app. To run the app without
building it, use `uv run python -m viewer`.

To install on the Orange Pi from the package, in place of step 2 in [install.md](install.md):

```
scp fieldradar-coprocessor.tar.gz photon@photonvision.local:
ssh photon@photonvision.local
rm -rf field-radar && tar -xzf fieldradar-coprocessor.tar.gz
```

## Make a release

GitHub builds all three apps for every pull request and every push to main. Pushing a version tag also
publishes them:

```
git tag v0.1.0
git push origin v0.1.0
```
