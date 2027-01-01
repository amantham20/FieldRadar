# Pre-match checks

The Pre-match tab shows what needs fixing before the robot goes on the field. Press `3` on the
dashboard, or open `http://<coprocessor>:5802/#prematch`.

It shows the cameras, the coprocessor and the checklist with no changes to robot code. To add the
CAN wiring, the battery and checks of your own, copy one Java file into your robot project.

This has been compiled and run on a desktop, but not yet tried on a real robot. Unplug a device on
purpose, and check the tab notices, before you rely on it.

## Read the CAN wiring

Each loop is drawn in the order the cable reaches its devices.

| What you see | Likely cause |
|---|---|
| Everything past one device is silent | The cable between the last device that answers and the first that doesn't |
| Everything on the loop is silent | The cable at the controller, or the robot's power |
| One device is silent, but later ones answer | That device's power or CAN ID. The cable is carrying on past it |
| A device answers but has drop-outs | A loose connector, at that device or just before it |
| Everything from one device on has dropped out | A loose cable just before the first of them |

Two things can mislead you:

- The last device on a loop looks the same whether its cable or its power has failed. So do several
  at the end that share a breaker. Check their lights: a dark device has no power.
- A broken cable also cuts off the terminator at the far end, so devices before the break can drop
  out too. Fix the break first.

Drop-outs are counted since robot code started. Wiggle each connector and watch for the count to go
up. A device that has never answered doesn't count any.

## Add it to robot code

Copy `robot/java/frc/robot/prematch/PreMatch.java` into `src/main/java/frc/robot/prematch/`. It is
written for WPILib 2026 and needs no vendordep of its own.

List the devices in wiring order, starting from the controller. Trace the cable to get this right,
because CAN ID order is rarely the same and the wrong order points at the wrong cable.

```java
private final PreMatch preMatch = new PreMatch();

public Robot() {
  preMatch
      .loop("Mechanisms") // starts at the roboRIO
      .device(16, "Kicker motor", "Kicker", () -> answers(kicker))
      .device(13, "Pigeon 2", "Drivetrain", () -> pigeon.isConnected())
      .device(17, "Intake motor", "Intake", () -> answers(intake));

  preMatch
      .loop("Drive", "CANivore")
      .device(1, "Front left drive", "Drivetrain", () -> frontLeftDrive.isConnected())
      .device(2, "Front left steer", "Drivetrain", () -> frontLeftSteer.isConnected());
}

@Override
public void robotPeriodic() {
  preMatch.update();
}
```

If a loop runs out of both sides of the roboRIO, list each side as its own loop. Leave out anything
you have no way to ask.

`update()` does its work four times a second. A device is lost after two misses in a row, so one
late message isn't a drop-out.

## Ask a device whether it answers

**CTRE, Phoenix 6:** call `isConnected()` on any device, such as a `TalonFX`, `CANcoder` or
`Pigeon2`. It is false once the device's version signal is over half a second old. It reads the
latest value received, so it doesn't hold up the robot loop. Don't turn that signal off with
`optimizeBusUtilization(0)`; the default of 4 Hz is fine.

**REV, REVLib 2026:** a `SparkMax` or `SparkFlex` has no such method. Read something it sends
regularly, then see whether that worked:

```java
private static boolean answers(SparkBase spark) {
  spark.getBusVoltage();
  return spark.getLastError() == REVLibError.kOk;
}
```

- Keep the two lines together, on the main robot thread. REVLib keeps one last error for all the
  devices used on a thread.
- REVLib reports an error once the message is over 500 ms old, or over 2.1 times its period if that
  is longer. It may also print this on the Driver Station, as it does for any other reading.
- Don't use `getFaults()` on its own. It describes what the Spark last said, not whether it is there.
- In simulation this is true even when there is no Spark.

REV's documentation describes that timeout but doesn't give this as a way to find missing devices,
so unplug a Spark to try it.

## Add checks of your own

A check returns `ok`, `look` (worth a look) or `stop` (fix this first), with a few words on what it
found:

```java
// Give the chooser no default option, so that nothing chosen reads as null.
preMatch.check("Auto", () -> {
  Command auto = autoChooser.getSelected();
  return auto == null ? PreMatch.stop("None chosen") : PreMatch.ok(auto.getName());
});

preMatch.check("Controllers", () -> {
  if (!DriverStation.isJoystickConnected(0)) return PreMatch.stop("Driver's is unplugged");
  if (!DriverStation.isJoystickConnected(1)) return PreMatch.stop("Operator's is unplugged");
  return PreMatch.ok("Both plugged in");
});

preMatch.check("Arm", () -> {
  double off = Math.abs(arm.getAngleDegrees() - ARM_START_DEGREES);
  String detail = String.format("%.0f° from its start position", off);
  return off < 3 ? PreMatch.ok(detail) : PreMatch.look(detail);
});
```

Checks run in the robot loop, even while enabled, so keep them quick and never move anything from
one. If a check throws an exception it shows as failed and the robot carries on.

## Change the checklist

Things only a person can see are ticked by hand. Put your own list in `config.toml`, above the first
`[[robot_cameras]]` block, then restart FieldRadar:

```toml
checklist = [
    "Fresh battery in, strap tight",
    "Bumpers latched and the right colour",
    "Game piece loaded",
]
```

Ticks survive a battery change, and clear by themselves when a match starts on a real field.
