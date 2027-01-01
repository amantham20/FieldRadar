# FieldRadar

Finds the other robots on an FRC field, reads their team numbers and shows where they are on a live
dashboard. It runs beside PhotonVision on the robot's coprocessor and also sends the positions to
your robot code.

![The dashboard, following our robot](docs/dashboard.png)

It has been tested in simulation and on photos of real bumpers. **It has not yet run on an Orange Pi
or a robot.**

## Try it on a laptop

You need [uv](https://docs.astral.sh/uv/), but no robot and no cameras.

```
uv run python -m sim
```

Open http://localhost:5802. The simulator drives six robots around, draws what the cameras would
see and sends it out the way PhotonVision does. The rest is the real program.

## What the robot needs

| | |
|---|---|
| A computer that can find robots | Orange Pi 5 with PhotonVision 2026.3.4. See [docs/hardware.md](docs/hardware.md) |
| A camera, ideally colour | A [black and white one](docs/hardware.md#black-and-white-cameras) works in simulation, but names fewer robots |
| A bumper detector | A model for PhotonVision, not included here. See [docs/detector.md](docs/detector.md) |
| Your own position | From your robot code (best) or an AprilTag camera. See [docs/robot-code.md](docs/robot-code.md) |

To see the Pre-match tab find some faults, add `--faults` and press `3`.

## Set it up

1. In PhotonVision, calibrate each camera, then give the robot-finding camera an Object Detection
   pipeline with your bumper model. Set the stream resolution to full size, and the exposure to 1 ms
   or less.
2. Install this on the Orange Pi: [docs/install.md](docs/install.md).
3. Edit `config.toml`: your team, the camera names, and where each camera is mounted.
4. Open the dashboard on port 5802. Whatever still needs fixing is listed at the bottom.
5. Park a robot at a measured distance and compare. If distances are always too long or too short,
   check the camera's height and tilt first: 1° of tilt moves a robot 5 m away by about 70 cm.

## Before a match

Press `3` for the **Pre-match** tab. It draws the robot's CAN wiring and works out where a cable is
likely broken, checks the battery, cameras, alliance and teams, and has a list to tick by hand. The CAN
and battery checks need a small class in your robot code: [docs/prematch.md](docs/prematch.md).

The dashboard can also be [downloaded as an app](docs/app.md) for the Driver Station laptop.

## At an event

There is no internet on the field, so download the match schedule beforehand. The six teams then
change by themselves as each match starts. To type them in instead, press **Teams**.
[docs/install.md](docs/install.md#a-new-event) has the steps, including deleting the last event's
schedule.

On the dashboard, press `1` to follow your robot, `2` for the whole field, `3` for pre-match checks and `T` for day or night.
**While the robot is enabled, don't press Space or Enter:** the Driver Station listens for them in every
window, as emergency stop and disable.

- A solid number plate means the team is known. `254?` is a best guess, and `?` is not known.
- A faded robot is out of view, shown where it was last seen.
- The lighter floor is what the cameras can see. Empty dark floor doesn't mean nobody is there.

## How it works

1. PhotonVision finds bumpers in the picture.
2. A bumper's lower edge is always about the same height off the floor, so where it appears in the
   picture gives its distance.
3. Your robot's position turns that into a place on the field, and a tracker follows each robot from
   frame to frame.
4. The bumper is cut out of the video and compared with only the teams in this match, which is far
   more reliable than reading any number at all.
5. Evidence adds up over several readings. Two robots can't be the same team, so seeing two of an
   alliance also names the third.

## How accurate it is

In simulated matches, counting only robots in view:

| | 10 pictures a second (8 matches) | 20 pictures a second (4 matches) |
|---|---|---|
| Typical position error | 16 cm | 15 cm |
| 9 out of 10 are within | 39 cm | 43 cm |
| Robots given a firm team number | 90% | 87% |
| Firm team numbers that are right | 99.1% (worst match 95.7%) | 99.6% (worst match 99.3%) |

The simulator adds detector noise, missed robots and false detections, but it is kinder than a real
field. **Expect worse on a robot, and measure it there.**

- **Close robots** are placed least well, about half a metre off when nearly touching, because only a
  corner of the bumper is in view. Tilting the camera further down helps.
- **Wrong numbers** mostly come from robots that cross paths while out of view.

- **Reading range:** numbers were readable down to about 9 pixels tall on sharp photos. That is about
  9.7 m with a 1280-pixel-wide, 70° camera, or half that at 640 pixels. Motion blur cuts it quickly.
- **Direction:** the cameras can't tell which way another robot is facing, so that is never shown.

## What's where

| | |
|---|---|
| `field_radar/` | The program. `engine.py` ties it together |
| `field_radar/web/` | The dashboard |
| `sim/` | The simulator |
| `robot/java/` | Classes for robot code: reading the results, and reporting to the Pre-match tab |
| `viewer/` | The laptop app |
| `build.py` | `uv run python build.py` tests and packages everything into `dist/` |
| `deploy/`, `config.example.toml` | Installer and settings for the Orange Pi |
| `tests/` | `uv run pytest` |

The 2027 control system changes several things this relies on: [docs/2027.md](docs/2027.md).

## Licence

FieldRadar is under the [MIT licence](LICENSE). The bundled libraries, fonts and model listed below keep
their own.

## Credits

The number reader is [PaddleOCR](https://github.com/PaddlePaddle/PaddleOCR)'s English PP-OCRv5 model
(Apache-2.0). The dashboard uses [three.js](https://threejs.org) (MIT) and the Barlow typeface (OFL).
Test photos are public domain, credited in `tests/photos/CREDITS.md`. Detection models have their own
licences: see [docs/detector.md](docs/detector.md).
