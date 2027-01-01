# What hardware to buy

**Buy an Orange Pi 5 and one colour global-shutter camera, and run PhotonVision 2026.3.4 on it. Don't put a VENTUNO Q on this year's robot.** Order the camera first, because it's the part that's hard to find. Prices and stock were checked on 25 December 2026.

## Shopping list

| Part | Get this | US$ |
|---|---|---|
| Colour camera | [Arducam OV9782](https://www.arducam.com/100fps-global-shutter-color-usb-camera-board-1mp-ov9782-uvc-webcam-module-with-low-distortion-m12-lens-without-microphones-for-computer-laptop-android-device-and-raspberry-pi-arducam.html) (B0385, 70° lens) or [goBILDA's version in a case](https://www.gobilda.com/global-shutter-usb-camera-with-gobilda-case-100-fps/). goBILDA is sold out today, and [teams couldn't get Arducam's in November](https://www.chiefdelphi.com/t/526070). Arducam's store blocked our stock check. | 60 or 75 |
| Backup camera | [e-con See3CAM_24CUG](https://www.e-consystems.com/industrial-cameras/ar0234-usb3-global-shutter-camera.asp), listed in stock. PhotonVision has settings for it, but we haven't tried it. Its wide 105° lens makes far-away numbers harder to read. | 184 |
| Computer | Orange Pi 5 with 4 GB or more. [PhotonVision rates the 4 GB one](https://docs.photonvision.org/en/latest/docs/quick-start/common-setups.html) for two robot-finding cameras plus two AprilTag cameras. | [125](https://www.chiefdelphi.com/t/527091/21) to [200](https://orangepi.net/index.html) |
| 5 V regulator | [Redux Zinc-V](https://docs.reduxrobotics.com/zinc-v/electrical-specs/) (4 A, price not found) or [Pololu S13V30F5](https://www.pololu.com/product/4082) (3 A, limited stock) | 18 (Pololu) |
| Small parts | Heatsink and 5 V fan ([58 °C at most](https://docs.reduxrobotics.com/zinc-v/performance/) with both and three cameras running), industrial-grade 16 GB microSD card, 18 AWG wire | not checked |
| AprilTag camera | Only if your robot code doesn't already know where the robot is: any OV9281 | not checked |

- **Buy a colour camera.** The usual AprilTag cameras (OV9281, Thriftiest Cam, Swyft USB Camera) are [black and white](#black-and-white-cameras), so they can't tell red bumpers from blue.
- **The computer has to be one of two.** PhotonVision [finds robots on only two chips](https://docs.photonvision.org/en/latest/docs/objectDetection/about-object-detection.html): the Orange Pi 5's and the Rubik Pi 3's, which teams say [now costs over $300](https://www.chiefdelphi.com/t/527091/21).
- **Don't skip the regulator.** Hard driving can pull the battery below 7 V ([Systemcore cuts the motors at 6.75 V](https://docs.wpilib.org/en/latest/docs/software/systemcore-info/systemcore-brownouts.html)). Both regulators still give 5 V there. With too little voltage, the Pi [slows down, reboots or gets damaged](https://docs.photonvision.org/en/latest/docs/hardware/selecting-hardware.html). Give the regulator its own breaker.
- **Choose MJPEG video in PhotonVision, not YUYV.** Raw 1280x800 at 30 fps needs 490 Mbit/s, more than USB 2.0 can carry. Plug each camera straight into the Pi, not into a hub. [One team ran three cameras](https://www.chiefdelphi.com/t/467460/10) on one Orange Pi 5 without trouble.

## Is the VENTUNO Q a good idea?

Not for this robot. It would make a good bench project.

- **It can't find robots yet.** AprilTags should work, but on Qualcomm chips PhotonVision only finds robots if the board says it's a Rubik Pi. One of its developers [asked to change that in June](https://github.com/PhotonVision/photonvision/issues/2519), and the request is still open. We found nobody who has it running. It may work later: [Arduino's guide](https://docs.arduino.cc/tutorials/ventuno-q/npu-guide/) uses the same Qualcomm software.
- **It can reset when you drive hard.** It [needs at least 7 V](https://docs.arduino.cc/tutorials/ventuno-q/power-specifications/), so you'd need a regulator that holds 12 V while the battery sags.
- **It costs more and is bigger:** [$399](https://blog.arduino.cc/2026/10/19/a-letter-to-our-community-ventuno-q-reaches-its-official-price/) and 160 x 100 mm, against 100 x 62 mm for the Orange Pi 5. PhotonVision can't use its three camera connectors, so you'd still need USB cameras. Stock not checked.
- **The [2026 rules](https://firstfrc.blob.core.windows.net/frc2026/Manual/HTML/2026GameManual.htm) would allow it** (R301, R701), with Wi-Fi and Bluetooth off (R707) and no motors run from it (R712, R714).

## Mounting the camera

Mount it high, because the software works out distance from how far below the camera a bumper appears. These are the errors it expects. Nobody has measured them on a robot yet.

| Camera height | Error at 3 m (10 ft) | Error at 5 m (16 ft) |
|---|---|---|
| 0.3 m (12 in) | 30 cm | 80 cm |
| 0.5 m (20 in) | 20 cm | 45 cm |
| 0.7 m (28 in) | 15 cm | 30 cm |

- **Height:** about 0.7 m, if the size limit allows. In 2026 it was 30 in at the start of a match (R104).
- **Tilt:** 12° down at that height, or 8° at 0.5 m. At 12°, the camera sees bumpers from 0.9 m away to the far wall. Use a stiff mount and measure the angle, because being 1° wrong moves a robot 5 m away by about 70 cm.
- **Exposure:** 1 ms or less, then raise the gain until the numbers look clearly white. Turning at half a turn per second smears the picture 3 pixels per millisecond, and the strokes of a number are only 2.3 pixels wide at 5 m.
- **PhotonVision settings:** set the camera type to OV9782. Set both the resolution and the stream resolution to 1280x800, because our number reader uses the stream.
- **Range:** a sharp picture is readable to about 9.7 m (32 ft), or half that at 640 pixels wide. Expect less: PhotonVision finds robots in a copy shrunk to 640x640, where a bumper 9.7 m away is only 5 pixels tall. Don't trust anything past 5 m until you've tested it.
- **No rolling shutter:** those cameras read the picture row by row. During that same turn, a bumper read 20 ms late puts the robot 30 cm off at 5 m.

## Black and white cameras

Add `black_and_white = true` under the camera in `config.toml`. The number then has to say which alliance a robot is on:

- A robot is compared with every other team in the match, not just its alliance's.
- Until its number is known it has no colour, so leave `stream` set. The dashboard shows it in a neutral one, and robot code isn't told about it.
- In 8 simulated matches, robots in view had a firm team number 83% of the time, against 90% in colour. About the same share of those numbers were right.
- The number reader was tried on grey copies of four real bumper photos. It did worse than in colour.

**The big unknown is the detector.** The simulator finds grey robots as well as coloured ones, and a model trained on colour pictures may not. Nobody has tried it. Expect to [train your own](detector.md#train-your-own) on black and white pictures, with a single `robot` label (`red_classes = [0]`, `blue_classes = []`). A camera still uses one of the Orange Pi's two robot-finding places.

## What changes for 2027

The 2027 manual isn't out yet, so every rule number in this guide is from 2026.

- **Same:** the robot's address ([10.TE.AM.2](https://docs.wpilib.org/en/latest/docs/networking/networking-introduction/ip-configurations.html)) and the NetworkTables port (5810). Our dashboard can stay on port 5802: R704 gives teams 5800 to 5810, and up to 7 Mbit/s between the robot and the driver station.
- **New controller:** Systemcore replaces the roboRIO. It is [required, and every team gets one in the Kickoff Kit](https://www.firstinspires.org/community-blog/2026-systemcore-pricing-and-availability). This project doesn't need MotionCore.
- **Our software needs an update before it works with 2027 robot code.** [WPILib 2027](https://docs.wpilib.org/en/latest/docs/yearly-overview/yearly-changelog.html) moves the field's zero point [from the blue corner to the centre](https://docs.wpilib.org/en/latest/docs/software/basic-programming/coordinate-system.html) and turns the axes around. It also moves where the robot's position and alliance colour are published. Nothing shows an error: robots just appear in the wrong place, or not at all.
- **Don't upgrade PhotonVision yet.** Its [latest 2027 release](https://github.com/PhotonVision/photonvision/releases) is older than the current WPILib beta. When a newer one comes out, update PhotonVision, photonlibpy and this project together.
- **Publish this project's code before Kickoff on 9 January.** R303 only allows code written before Kickoff if it was already public.
