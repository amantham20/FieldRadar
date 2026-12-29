# Robot detector

PhotonVision needs a model that finds red and blue bumpers. This project doesn't include one. The
quickest to try is [Spy Glass](https://huggingface.co/fairportrobotics/spy-glass), a free YOLO11n
model from FRC Team 578.

**Nobody on this project has tested Spy Glass on a real robot with this code.** We haven't run the
conversion below either. The steps come from reading PhotonVision v2026.3.4's source and docs.

## Get one running

PhotonVision on an Orange Pi 5 only runs
[640x640 YOLOv5, YOLOv8 and YOLO11 models](https://docs.photonvision.org/en/latest/docs/objectDetection/opi.html),
converted to `.rknn`. Convert in Google Colab, not on a laptop: a `.pt` file can run hidden code
when it is opened.

1. Open [PhotonVision's notebook in Colab](https://colab.research.google.com/github/PhotonVision/photonvision/blob/v2026.3.4/scripts/rknn_conversion.ipynb).
2. Pick `Runtime > Change runtime type > Runtime Version > 2026.07`. The
   [newest version](https://research.google.com/colaboratory/runtime-version-faq.html) uses Python
   3.13, which the converter doesn't support.
3. Add a cell that downloads the model and some pictures. The converter needs at least 300 pictures
   to shrink the model to 8-bit numbers. They don't need labels.

   ```
   !hf download fairportrobotics/spy-glass model11n.pt --local-dir .
   !hf download fairportrobotics/spy-glass-data --repo-type dataset --include "train/images/*" --local-dir pictures
   ```

4. Run the notebook's cells in order, with these three lines changed. Skip the manual install and
   Roboflow cells. After any restart, run the "Create ONNX/RKNN" setup cell again.

   ```
   create_onnx(model_path="model11n.pt", version="yolov11")
   %pip install rknn-toolkit2==2.3.2
   create_rknn(img_dir="pictures/train/images", model_path="model11n.onnx", rknn_output="bumpers-yolo11n.rknn")
   ```

   PhotonVision's own YOLO11 model was built with 2.3.2. Without the number you get a newer version
   that may not work with it.
5. Download `bumpers-yolo11n.rknn`. In PhotonVision, open `Settings > Object Detection > Import Model`:

   | Field | Enter |
   |---|---|
   | Model File | `bumpers-yolo11n.rknn` |
   | Labels | `red_robot,blue_robot,game_piece` |
   | Width, Height | `640`, `640` |
   | Model Version | `YOLO11` |

6. Set the camera's pipeline type to Object Detection, then **choose your model in the Object
   Detection tab**. PhotonVision may start on its own fuel model, and this project would show
   every ball as a red robot.
7. Put a red bumper in front of the camera, then a blue one. Check the dashboard shows the right
   colour each time.

Later, convert again with pictures from your own cameras.

## Class numbers

PhotonVision reports a class number, not a name: the label's position in the list, counting from 0.
Type every label, in the order the model was trained with.

Spy Glass matches the defaults in `config.toml`: `red_classes = [0]` and `blue_classes = [1]`. For
another model, look at `names` in its `data.yaml`. Many datasets put blue first, so you would swap
the two numbers.

## PhotonVision settings

| Setting | Start with | Why |
|---|---|---|
| Resolution | same as `config.toml` | More than 640 pixels doesn't help detection, but it helps number reading |
| Stream Resolution | same as Resolution | The number reader uses this video. Don't watch it from the driver station in a match: it uses a lot of bandwidth |
| Exposure | 3 ms or less | See below |
| Camera Gain | raise until bumpers are clear | Makes up for the short exposure |
| Confidence | 0.4 | The default, 0.9, is far too strict. `min_confidence` in `config.toml` (0.5) filters again, so lower both if robots are missed |
| NMS Threshold | 0.45 (default) | Try 0.6 if two touching robots show up as one |
| Maximum Targets | 50 | The biggest boxes are kept first, so game pieces can push out distant robots |

Number reading fails when blur reaches about 30% of the digits' height, or 1.1 inches on the
smallest legal digits. Turning at 180° per second with a robot 3 m away, that takes 3 ms. Most USB
cameras on Linux
[count exposure in 0.1 ms steps](https://docs.kernel.org/userspace-api/media/v4l/ext-ctrls-camera.html),
so 3 ms is usually 30.

Expect about 30 detections a second per camera, though we haven't measured it. PhotonVision's
[benchmark](https://docs.photonvision.org/en/latest/docs/benchmarks/rknn-model-benchmarks.html) of
23 ms per picture allows 43 at best. A developer got
[33 with two cameras](https://github.com/PhotonVision/photonvision/pull/1744), and one team
[about 20](https://www.chiefdelphi.com/t/yolo11-in-frc/476371).

## Where Spy Glass may struggle

Its model card reports a detection score (mAP50, where 1 is perfect) of 0.91 for red and 0.85 for
blue, on 191 of its own pictures and before conversion. We looked through
[all 764](https://huggingface.co/datasets/fairportrobotics/spy-glass-data):

- Only about 70 come from a camera on a robot. People took most of the rest.
- Only 1 robot in 9 looks as small as one 5 m from a 70° camera.
- Only 6 pictures have no robot, so watch for false alarms on red and blue shirts and field parts.

## Train your own

1. **Collect.** Set Stream Resolution to full, then call
   [`camera.takeInputSnapshot()`](https://docs.photonvision.org/en/latest/docs/programming/photonlib/getting-target-data.html)
   from robot code, up to twice a second. `Export Settings` downloads the pictures.
2. **Aim for 300 to 500 of your own**, plus a public set. That is our estimate of a useful start.
   Ultralytics recommends
   [1,500 pictures and 10,000 examples per class](https://docs.ultralytics.com/yolov5/tutorials/tips_for_best_training_results/).
3. **Include the hard cases:** your cameras at their real height, robots 1 to 8 m away, and bumpers
   that are blurred, partly hidden or cut off. Leave robots out of up to 1 picture in 10, and show
   red and blue shirts and field parts instead.
4. **Label** `red_bumper` first, then `blue_bumper`. Draw one tight box per robot around all the
   bumper you can see, not one per side. The box's edges set the robot's position.
5. **Split by match.** Keep whole matches for validation, or near-identical frames will inflate the
   score.
6. **Train** in Colab or on a computer with an NVIDIA GPU:

   ```
   pip install "ultralytics<8.4"
   yolo detect train model=yolo11n.pt data=data.yaml imgsz=640 epochs=100
   ```

   PhotonVision can't run the YOLO26 models in newer examples. The version limit is a precaution,
   because the notebook's converter is based on 8.3. Don't add hue or greyscale changes: colour is
   what you are teaching.
7. **Convert** `runs/detect/train/weights/best.pt` the same way, with your own pictures and labels.

We found no public set filmed mainly from a robot. These two can fill gaps:

| Set | Pictures | Classes, in order | Licence | Updated |
|---|---|---|---|---|
| [Spy Glass](https://huggingface.co/datasets/fairportrobotics/spy-glass-data), Team 578 | 764, mostly photos | red, blue, game piece | Apache-2.0 | Feb 2025 |
| [Parallax](https://huggingface.co/datasets/TeamParadox/parallax-bumper-detector), Team 2102 | 759, mostly match broadcasts, 214 with no bumper | **blue, red** | CC BY 4.0 | Dec 2026 |

Renumber the classes before mixing them. Roboflow Universe has more, such as
[bumpers-detection-v2](https://universe.roboflow.com/scouting-data/bumpers-detection-v2-mtyw4). We
only saw those in search results, so check the licence, date and labels yourself.

## Licences

This isn't legal advice, so ask a mentor. Spy Glass is marked GPL, but it was trained with
Ultralytics' software. [Ultralytics says](https://www.ultralytics.com/license) such models are
AGPL-3.0 unless you buy a licence. That would cover your own model too.

- **If you publish your code,** the simplest safe choice is to release the whole project under
  AGPL-3.0, with the model and its training files.
- **If you don't,** the
  [licence itself](https://github.com/ultralytics/ultralytics/blob/main/LICENSE) allows private use.
  You owe others the source when you give them a copy, or let them use your modified version over a
  network. But Ultralytics says any project that isn't open source needs a paid licence. We can't
  settle that, so ask them or publish.

**Kickoff deadline:** rule R303 in the
[2026 manual](https://firstfrc.blob.core.windows.net/frc2026/Manual/2026GameManual.pdf) only allows
robot software made before Kickoff if its source was public by then. We read that as including models.
The next [Kickoff](https://www.firstinspires.org/robotics/frc/kickoff) is January 9, 2027. Check the
2027 manual when it comes out.
