package frc.robot.prematch;

import edu.wpi.first.networktables.DoubleArrayPublisher;
import edu.wpi.first.networktables.DoublePublisher;
import edu.wpi.first.networktables.IntegerArrayPublisher;
import edu.wpi.first.networktables.IntegerPublisher;
import edu.wpi.first.networktables.NetworkTable;
import edu.wpi.first.networktables.NetworkTableInstance;
import edu.wpi.first.networktables.StringArrayPublisher;
import edu.wpi.first.wpilibj.RobotController;
import edu.wpi.first.wpilibj.Timer;
import java.util.ArrayList;
import java.util.List;
import java.util.Objects;
import java.util.function.BooleanSupplier;
import java.util.function.Function;
import java.util.function.Supplier;

/**
 * Tells FieldRadar's pre-match tab which CAN devices are answering, and the result of any checks of
 * your own.
 *
 * <p>Create one, list the devices on each CAN loop in the order the cable reaches them, and call
 * {@link #update()} from {@code robotPeriodic()}. The order matters: it is how the tab works out
 * where a cable has come apart.
 *
 * <pre>{@code
 * preMatch.loop("Left drive")
 *     .device(1, "Front left drive", "Drivetrain", () -> frontLeftDrive.isConnected())
 *     .device(2, "Front left steer", "Drivetrain", () -> frontLeftSteer.isConnected());
 * preMatch.check("Auto", () -> chooser.getSelected() == null
 *     ? PreMatch.stop("None chosen") : PreMatch.ok(chooser.getSelected().getName()));
 * }</pre>
 *
 * <p>Call it only from the main robot thread.
 */
public final class PreMatch {
  /** How much a check matters. */
  public enum Level {
    OK,
    LOOK,
    STOP
  }

  /**
   * What a check found.
   *
   * @param level how much it matters
   * @param detail a few words for the pit crew, such as "Arm is 12° from its start position"
   */
  public record Result(Level level, String detail) {}

  /** Nothing to do. */
  public static Result ok(String detail) {
    return new Result(Level.OK, detail);
  }

  /** Worth a look, but the robot can play. */
  public static Result look(String detail) {
    return new Result(Level.LOOK, detail);
  }

  /** Fix this before the match. */
  public static Result stop(String detail) {
    return new Result(Level.STOP, detail);
  }

  /** A CAN loop. Add its devices in the order the cable reaches them from the controller. */
  public final class Loop {
    private final String name;

    private Loop(String name) {
      this.name = name;
    }

    /**
     * Adds the next device along the cable.
     *
     * @param id its CAN ID
     * @param name what the pit crew calls it
     * @param group the subsystem it belongs to
     * @param answering whether it is answering now. Runs in the robot loop, so it must be quick.
     */
    public Loop device(int id, String name, String group, BooleanSupplier answering) {
      devices.add(
          new Device(
              this.name,
              id,
              Objects.requireNonNull(name),
              Objects.requireNonNull(group),
              Objects.requireNonNull(answering)));
      layoutChanged = true;
      return this;
    }
  }

  private static final class Device {
    final String loop;
    final int id;
    final String name;
    final String group;
    final BooleanSupplier answering;

    int state = UNSEEN;
    int misses;
    int drops;

    Device(String loop, int id, String name, String group, BooleanSupplier answering) {
      this.loop = loop;
      this.id = id;
      this.name = name;
      this.group = group;
      this.answering = answering;
    }

    void poll() {
      boolean answered;
      try {
        answered = answering.getAsBoolean();
      } catch (Exception | LinkageError e) {
        answered = false;
      }

      if (answered) {
        state = ANSWERING;
        misses = 0;
      } else if (state == ANSWERING && ++misses >= MISSES_TO_LOSE) {
        state = LOST;
        drops++;
      }
    }
  }

  private record LoopInfo(String name, String start) {}

  private record Check(String name, Supplier<Result> run) {}

  private static final int UNSEEN = 0;
  private static final int ANSWERING = 1;
  private static final int LOST = 2;

  private static final double PERIOD_SECONDS = 0.25;
  // One late reading is normal on a busy bus.
  private static final int MISSES_TO_LOSE = 2;

  private final List<LoopInfo> loops = new ArrayList<>();
  private final List<Device> devices = new ArrayList<>();
  private final List<Check> checks = new ArrayList<>();
  private boolean layoutChanged = true;
  private double nextUpdate = Double.NEGATIVE_INFINITY;
  private long updates;

  private final StringArrayPublisher loopNamesPub;
  private final StringArrayPublisher loopStartsPub;
  private final StringArrayPublisher loopsPub;
  private final StringArrayPublisher groupsPub;
  private final StringArrayPublisher namesPub;
  private final IntegerArrayPublisher idsPub;
  private final IntegerArrayPublisher statesPub;
  private final IntegerArrayPublisher dropsPub;
  private final StringArrayPublisher checkNamesPub;
  private final IntegerArrayPublisher checkLevelsPub;
  private final StringArrayPublisher checkDetailsPub;
  private final DoublePublisher batteryPub;
  private final DoubleArrayPublisher busPub;
  private final IntegerPublisher updatesPub;

  public PreMatch() {
    NetworkTable table = NetworkTableInstance.getDefault().getTable("FieldRadar/PreMatch");
    loopNamesPub = table.getStringArrayTopic("LoopNames").publish();
    loopStartsPub = table.getStringArrayTopic("LoopStarts").publish();
    loopsPub = table.getStringArrayTopic("Loops").publish();
    groupsPub = table.getStringArrayTopic("Groups").publish();
    namesPub = table.getStringArrayTopic("Names").publish();
    idsPub = table.getIntegerArrayTopic("Ids").publish();
    statesPub = table.getIntegerArrayTopic("States").publish();
    dropsPub = table.getIntegerArrayTopic("Drops").publish();
    checkNamesPub = table.getStringArrayTopic("CheckNames").publish();
    checkLevelsPub = table.getIntegerArrayTopic("CheckLevels").publish();
    checkDetailsPub = table.getStringArrayTopic("CheckDetails").publish();
    batteryPub = table.getDoubleTopic("Battery").publish();
    busPub = table.getDoubleArrayTopic("Bus").publish();
    updatesPub = table.getIntegerTopic("Updates").publish();
  }

  /** A CAN loop that starts at the roboRIO. */
  public Loop loop(String name) {
    return loop(name, "roboRIO");
  }

  /** A CAN loop that starts somewhere else, such as "CANivore". */
  public Loop loop(String name, String start) {
    loops.add(new LoopInfo(Objects.requireNonNull(name), Objects.requireNonNull(start)));
    layoutChanged = true;
    return new Loop(name);
  }

  /**
   * Adds a check of your own. It runs four times a second in the robot loop, enabled or not, so it
   * must be quick and must not move anything.
   */
  public void check(String name, Supplier<Result> check) {
    checks.add(new Check(Objects.requireNonNull(name), Objects.requireNonNull(check)));
  }

  /** Call every loop, from {@code robotPeriodic()}. Most calls return straight away. */
  public void update() {
    double now = Timer.getFPGATimestamp();
    if (now < nextUpdate) {
      return;
    }
    nextUpdate = now + PERIOD_SECONDS;

    devices.forEach(Device::poll);
    if (layoutChanged) {
      publishLayout();
      layoutChanged = false;
    }
    statesPub.set(devices.stream().mapToLong(device -> device.state).toArray());
    dropsPub.set(devices.stream().mapToLong(device -> device.drops).toArray());

    List<Result> results = checks.stream().map(PreMatch::run).toList();
    checkNamesPub.set(strings(checks, Check::name));
    checkLevelsPub.set(results.stream().mapToLong(result -> result.level().ordinal()).toArray());
    checkDetailsPub.set(strings(results, Result::detail));

    batteryPub.set(RobotController.getBatteryVoltage());
    var bus = RobotController.getCANStatus();
    busPub.set(
        new double[] {
          bus.percentBusUtilization,
          bus.busOffCount,
          bus.txFullCount,
          bus.receiveErrorCount,
          bus.transmitErrorCount
        });
    updatesPub.set(++updates);
  }

  private void publishLayout() {
    loopNamesPub.set(strings(loops, LoopInfo::name));
    loopStartsPub.set(strings(loops, LoopInfo::start));
    loopsPub.set(strings(devices, device -> device.loop));
    groupsPub.set(strings(devices, device -> device.group));
    namesPub.set(strings(devices, device -> device.name));
    idsPub.set(devices.stream().mapToLong(device -> device.id).toArray());
  }

  /** A check that breaks says so on the tab. It must never take the robot down with it. */
  private static Result run(Check check) {
    try {
      Result result = check.run().get();
      if (result == null || result.level() == null) {
        return stop("This check gave no result");
      }
      return result.detail() == null ? new Result(result.level(), "") : result;
    } catch (Exception | LinkageError e) {
      return stop("This check failed: " + e.getClass().getSimpleName());
    }
  }

  private static <T> String[] strings(List<T> items, Function<T, String> field) {
    return items.stream().map(field).toArray(String[]::new);
  }
}
