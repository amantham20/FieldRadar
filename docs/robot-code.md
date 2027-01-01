# Robot code

The coprocessor needs your robot's pose, and in return publishes where the other robots are. It all
goes over NetworkTables, so there is no vendordep to install.

## Send your pose

Every loop, publish the pose from your pose estimator, in WPILib field coordinates (origin at the
blue corner on both alliances). Field2d already matches the default `pose_topic`, which is
`/SmartDashboard/Field/Robot`:

```java
private final Field2d field = new Field2d();

SmartDashboard.putData("Field", field);    // once, in the constructor
field.setRobotPose(drivetrain.getPose());  // every loop
```

A `Pose2d` struct works too. For this one, set `pose_topic = "/Drive/Pose"` in `config.toml`:

```java
private final StructPublisher<Pose2d> posePublisher =
    NetworkTableInstance.getDefault().getStructTopic("/Drive/Pose", Pose2d.struct).publish();

posePublisher.set(drivetrain.getPose());  // every loop
```

AdvantageKit's `Logger.recordOutput("Odometry/Robot", pose)` publishes a struct to
`/AdvantageKit/RealOutputs/Odometry/Robot`.

Do this even if the coprocessor has an AprilTag camera. Other robots are placed relative to yours,
so your errors become theirs: 2° of heading error moves a robot 5 m away by 17 cm. Your pose
estimator keeps up as you drive between tags. With tags alone, the coprocessor assumes you haven't
moved since the last one it saw, and stops publishing after 2 seconds without one.

## Read the other robots

Copy `robot/java/frc/robot/vision/OpponentTracker.java` into `src/main/java/frc/robot/vision/`. It
is written for WPILib 2026.

| Method | Returns |
|---|---|
| `robots()` | every robot seen in the last second |
| `opponents()` | those on the other alliance |
| `team(254)` | that robot, if it is in view and its number is known |
| `nearestOpponent(pose)` | the opponent closest to a pose |

Each robot has a `position()`, an `alliance()` and a `team()`, which is 0 until its number is known.
Robots seen only by a black and white camera are left out until their number gives their colour.
Headings are not available. Everything comes back empty once the coprocessor has published nothing
for half a second.

This rumbles the driver's controller when an opponent is within 1.5 m behind, centre to centre:

```java
private final OpponentTracker tracker = new OpponentTracker();

// Every loop:
Pose2d pose = drivetrain.getPose();
boolean behind =
    tracker.opponents().stream()
        .map(robot -> robot.position().minus(pose.getTranslation()))
        .map(offset -> offset.rotateBy(pose.getRotation().unaryMinus())) // x is now "ahead of us"
        .anyMatch(offset -> offset.getX() < 0 && offset.getNorm() < 1.5);
controller.setRumble(RumbleType.kBothRumble, behind ? 0.5 : 0);
```

## Report to the Pre-match tab

`robot/java/frc/robot/prematch/PreMatch.java` tells the dashboard which CAN devices answer, the battery
voltage and any checks of your own. See [prematch.md](prematch.md).

## See them in AdvantageScope

Connect with `File > Connect to Robot > NetworkTables 4`, not the AdvantageKit option, which leaves
these topics out. In a 2D Field or 3D Field tab, drag `FieldRadar/Robots` to "Poses", then
right-click it there and pick "Ghost" to tell it apart from your own robot. Every robot is drawn
facing the red wall, because its real heading isn't known.

## Limits

Positions are estimates, typically 10 to 30 cm out. Robots outside the cameras' view, or hidden
behind another robot, are not reported, so an empty list doesn't mean the way is clear. Don't use
this for anything safety-critical, and don't let it steer the robot on its own until you have tested
that thoroughly.
