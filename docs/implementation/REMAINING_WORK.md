# Remaining work

Open work only. What changed is in [`CHANGELOG.md`](../../CHANGELOG.md).

Finished and abandoned plans were removed. Read one with `git show 19a4644:docs/implementation/<file>`, also the five that were never finished: `PHASE_2_INFRASTRUCTURE.md`, `PHASE_4_WORLD_GEN.md`, `PHASE_5_OPTIONAL_ENHANCEMENTS.md`, `PHASE_6_TESTING.md`, `PHASE_7_DEMONSTRATIONS.md`.

## The JETANK robot

- **E1, open (upstream).** JETANK cannot be spawned: `arm_bearing_link` and the 6
  wheels have no `<inertial>` in the robot description. Its owner must add real
  values; do not invent them.
- **E2, after E1.** Convert the xacro to URDF and then to SDF (`gz sdf`), replace the
  `ignition-*` plugins with `gz_ros2_control`, and add controller spawners and the
  bridge topics for its joints to whatever starts the robot.
- **E3, after E2.** Live acceptance with JETANK: spawn, joint position, velocity and
  force, and wrenches.
- **E4, partly open.** Joint velocity with a `JointController` plugin: see
  [`demos/obstacle_course.py`](../../demos/obstacle_course.py). `mode="force"` and
  joint trajectories have never moved a joint in a running Gazebo.

## Actuation

- A wrench ignores `duration` (idea: schedule a `clear_wrench`), and
  `actuate_wrench` cannot target a link.
- The publisher cache is keyed by topic and ignores the message type.
- There are two force paths: `gazebo_apply_force` and `actuate_wrench`.

## Sensors

- The sensor type is guessed from the topic name. Altimeter, magnetometer and air
  pressure sensors are missed, and `health` is always `unknown`.
- The resource `subscribe` capability is advertised as false (MCP SDK 1.27.1).
- A `gz://sensor/<camera>` read returns JSON, not an image, and every read of an
  unsubscribed sensor lists all sensors first.

## Tools and code

- Object parameters of legacy tools have no nested schema (known limit of the MCP SDK
  version).
- Legacy `gazebo_list_models` output and docstrings mention `ResultFilter`, which
  this repository does not ship.
- Some error suggestions still name ROS 2 Humble and Gazebo Classic commands
  (`utils/exceptions.py`, `utils/operation_result.py`, `tools/world_tools.py`).
- mypy is advisory in CI, and there is no formatter.
- Idea: attach to a running world whose name is not configured. Today
  `WORLD_NOT_FOUND` lists the names.
- The mock physics is simple (known limit): every model weighs 1.0 kg, torque moves
  nothing, and a model holds one wrench at a time.

## Later proposals

- Remove the 46 mock-only legacy functions, or all 69 legacy tools.
- Remove `utils/metrics.py`: legacy tools write to it and nothing reads it.

## Future work

- gz-transport Python bindings instead of one CLI process per call.
- Spawn, delete and set-pose over the `gz` CLI.
- A `ControlWorld` fallback for hosts without `gz`.
- JPEG and the camera `quality` parameter.
- Runtime (post-launch) recording; seeking inside a replay.
- Contacts without a contact sensor, and contact sensors with a custom `<topic>`.
- Per-HTTP-session worlds on a real backend.
- A path root for the lifecycle tools.
- A memory cap on the launched Gazebo.
- Replaying a recording that contains a world reset (today the scene is empty).
- `confirm_unmanaged` for `sim_reset` and `gazebo_reset_simulation`, which reset a
  world this server did not start without asking.
- A camera capture of thousands of steps in a world below about 0.17x real time
  outlives its 60 s listener; it fails and says how many steps were done.
- A subscribed `gz://sensor/{name}` keeps its topic when another world is started;
  subscribe again. A resource read does not retry a ROS connection that failed when
  the session opened; a tool call does.
- `world_pause` cannot interrupt a running step; it waits for the step to end.

## Not verified

- The `classic` and `sim_interfaces` adapters against a live simulator in the current
  release.
- Reading the real-time factor setting back from Gazebo (not possible today).
- Joint force commands and joint trajectories that really move a joint.

## Rare cases found in the v0.5.0 review

- After a step request was sent twice, `_advance` waits for the world to stand still.
  If the deadline passes meanwhile, the step fails with "still advancing" although all
  steps ran, and the error does not say how many.
- Demos: Ctrl+C during the clean-up prints only `Interrupted`, not an earlier failure.
  The forced exit after 30 s prints nothing.
