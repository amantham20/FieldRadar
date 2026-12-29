package frc.robot.vision;

import edu.wpi.first.math.geometry.Pose2d;
import edu.wpi.first.math.geometry.Translation2d;
import edu.wpi.first.networktables.BooleanArraySubscriber;
import edu.wpi.first.networktables.IntegerArraySubscriber;
import edu.wpi.first.networktables.NetworkTable;
import edu.wpi.first.networktables.NetworkTableInstance;
import edu.wpi.first.networktables.NetworkTablesJNI;
import edu.wpi.first.networktables.StructArraySubscriber;
import edu.wpi.first.wpilibj.DriverStation;
import edu.wpi.first.wpilibj.DriverStation.Alliance;
import java.util.Comparator;
import java.util.List;
import java.util.Optional;
import java.util.stream.IntStream;

/**
 * The other robots on the field, as seen by the space estimator on the coprocessor.
 *
 * <p>Create one and call it whenever you need it; there is nothing to update. Results are empty
 * when no robot is in view, or when the coprocessor has published nothing for half a second.
 *
 * <p>Positions are estimates, typically 10 to 30 cm out. There are no headings, because the cameras
 * can't tell which way a robot is facing. The coprocessor publishes them as 0.
 */
public final class OpponentTracker {
  /**
   * Another robot.
   *
   * @param position its centre, in WPILib field coordinates (metres from the blue corner)
   * @param team its team number, or 0 if not known yet
   * @param alliance its bumper colour
   */
  public record TrackedRobot(Translation2d position, int team, Alliance alliance) {}

  private static final long MAX_AGE_MICROS = 500_000;

  private final StructArraySubscriber<Pose2d> posesSub;
  private final IntegerArraySubscriber teamsSub;
  private final BooleanArraySubscriber isRedSub;

  private List<TrackedRobot> latest = List.of();
  private long latestTime;

  public OpponentTracker() {
    NetworkTable table = NetworkTableInstance.getDefault().getTable("SpaceEstimator");
    posesSub = table.getStructArrayTopic("Robots", Pose2d.struct).subscribe(new Pose2d[0]);
    teamsSub = table.getIntegerArrayTopic("Teams").subscribe(new long[0]);
    isRedSub = table.getBooleanArrayTopic("IsRed").subscribe(new boolean[0]);
  }

  /** Every robot seen in the last second. */
  public List<TrackedRobot> robots() {
    var poses = posesSub.getAtomic();
    long[] teams = teamsSub.get();
    boolean[] isRed = isRedSub.get();

    // The three topics arrive separately. Different lengths mean an update is only partly here, so
    // keep the last complete one.
    int count = poses.value.length;
    if (teams.length == count && isRed.length == count) {
      latest =
          IntStream.range(0, count)
              .mapToObj(
                  i ->
                      new TrackedRobot(
                          poses.value[i].getTranslation(),
                          (int) teams[i],
                          isRed[i] ? Alliance.Red : Alliance.Blue))
              .toList();
      latestTime = poses.timestamp;
    }
    return NetworkTablesJNI.now() - latestTime < MAX_AGE_MICROS ? latest : List.of();
  }

  /** Robots on the other alliance. Empty until the Driver Station has told us our own. */
  public List<TrackedRobot> opponents() {
    var ours = DriverStation.getAlliance();
    return robots().stream()
        .filter(robot -> ours.isPresent() && robot.alliance() != ours.get())
        .toList();
  }

  /** The robot with this team number, if it is in view and its number is known. */
  public Optional<TrackedRobot> team(int number) {
    return robots().stream().filter(robot -> number != 0 && robot.team() == number).findFirst();
  }

  /** The opponent closest to a pose, such as our own. */
  public Optional<TrackedRobot> nearestOpponent(Pose2d pose) {
    return opponents().stream()
        .min(
            Comparator.comparingDouble(
                robot -> robot.position().getDistance(pose.getTranslation())));
  }
}
