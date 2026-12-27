# Actuation and safety limits

How to move things in a real Gazebo, which limits the server applies to those
commands, and how sensor resources and camera images are limited.

## Make actuation work on a real Gazebo

`world_start` bridges only spawn, remove and set_pose. Until you add the pieces
below, `actuate_*` returns an error such as `ROS_BRIDGE_UNAVAILABLE`.

### 1. Load the plugins with the world

Put them in the world file (wrenches) and in the model (joints), so that they load
when Gazebo starts.

For wrenches, in the `<world>` element:

```xml
<plugin filename="gz-sim-apply-link-wrench-system" name="gz::sim::systems::ApplyLinkWrench"/>
```

For a joint position command, one block per joint in the `<model>` element (replace
`my_robot` and `arm`):

```xml
<plugin filename="gz-sim-joint-position-controller-system" name="gz::sim::systems::JointPositionController">
  <joint_name>arm</joint_name>
  <topic>/model/my_robot/joint/arm/cmd_pos</topic>
  <use_velocity_commands>true</use_velocity_commands>
  <cmd_max>2.0</cmd_max>
</plugin>
```

For velocity commands (`mode="vel"`), use a `gz::sim::systems::JointController`
plugin, which listens on `/model/<m>/joint/<j>/cmd_vel`.
[`demos/obstacle_course.py`](../../demos/obstacle_course.py) drives a robot this way.

### 2. Start the bridge

Start it with the same `GZ_PARTITION` and `ROS_DOMAIN_ID` as the server. Replace
`<w>` with the world name, `<m>` with the model and `<j>` with the joint, and keep
only the lines you need:

```bash
pixi run -e sim ros2 run ros_gz_bridge parameter_bridge \
  '/world/<w>/wrench@ros_gz_interfaces/msg/EntityWrench]gz.msgs.EntityWrench' \
  '/world/<w>/wrench/persistent@ros_gz_interfaces/msg/EntityWrench]gz.msgs.EntityWrench' \
  '/world/<w>/wrench/clear@ros_gz_interfaces/msg/Entity]gz.msgs.Entity' \
  '/model/<m>/joint/<j>/cmd_pos@std_msgs/msg/Float64]gz.msgs.Double' \
  '/model/<m>/joint/<j>/cmd_vel@std_msgs/msg/Float64]gz.msgs.Double'
```

`actuate_joint_trajectory` publishes to `/model/<m>/joint_trajectory`. Trajectories
have **not been verified** against a running Gazebo, and neither has `mode="force"`
(topic `cmd_force`).

### 3. Describe your joints

`actuate_joint` accepts only joints listed in the model manifest; any other joint
gives `UNKNOWN_JOINT`. Point `GAZEBO_MODEL_MANIFEST` at a JSON file:

```json
{"my_robot": {"joints": {
  "left_wheel": {"type": "continuous"},
  "arm": {"type": "revolute", "lower": -1.0, "upper": 1.0}
}}}
```

The server reads the file once: restart it after an edit. Without the variable it uses
[`jetank_manifest.json`](../../src/gazebo_mcp/data/jetank_manifest.json), which only
describes the `jetank` robot.

## Limits on commands

The server checks every wrench and joint command before it is sent, on every
backend and for legacy tools too.

| Limit | Variable | Default |
|-------|----------|---------|
| Force magnitude (N) | `GAZEBO_MAX_FORCE_N` | 1000 |
| Torque magnitude (N·m) | `GAZEBO_MAX_TORQUE_NM` | 500 |
| Joint velocity, `vel` mode (rad/s or m/s) | `GAZEBO_MAX_JOINT_VELOCITY` | 10 |
| Joint effort, `force` mode (N·m or N) | `GAZEBO_MAX_JOINT_EFFORT` | 500 |
| Persistent wrenches at the same time | `GAZEBO_MAX_PERSISTENT_WRENCHES` | 8 |
| Wrench commands per second and model; 0 or less switches it off | `GAZEBO_RATE_LIMIT_HZ` | 50 |
| Refuse instead of reducing (`1`, `true` or `yes`) | `GAZEBO_STRICT_BOUNDS` | off |

- **Over a limit.** By default the value is reduced to the limit and sent. Force and
  torque vectors keep their direction. The result has `clamped: true`, the values
  sent and the values you asked for. With `GAZEBO_STRICT_BOUNDS=1` the command is
  refused with `ACTUATION_BOUNDS_EXCEEDED`. A value that is not a finite number is
  always refused.
- **Joint positions.** A position outside the `lower` and `upper` of the manifest is
  refused with `JOINT_LIMIT_EXCEEDED`. Give both: a joint with only one of them has no
  position limit.
- **Trajectories.** With `joint_names`, every position is checked against the
  manifest. Without it, only the shape and the timing are checked, and positions that
  are not finite are refused.
- **Persistent wrenches.** One that would exceed the maximum is refused. Free a slot
  with `actuate_clear_wrench` or by removing the model with `scene_remove`. A
  `world_reset` removes spawned models but does not free their slots.
- **Rate limit.** It applies to `actuate_wrench`, not to joint commands. A throttled
  call fails: `ACTUATE_OP_FAILED`, or `ACTUATION_BOUNDS_EXCEEDED` with strict bounds.
  It is not queued.
- **Duration.** `actuate_wrench` does not honour `duration`. A wrench acts for one
  physics step, or with `persistent=true` until you clear it.
- **Delivery.** A command is sent once. `applied: true` means that something listens,
  not that the command had an effect. Check that with `world_step_observe`.
- **Isolation.** Everything in one `ROS_DOMAIN_ID` shares the command topics. Two
  simulations with the same model name in one domain receive each other's commands,
  even with different `GZ_PARTITION`s: give each its own domain.

## Sensor resources: notify, then read

`gz://sensor/{name}` resources do not stream data.

1. Every `resources/read` takes a new sample. `{name}` is a name from `sensor_list`.
2. `resources/subscribe` sends one `notifications/resources/updated` if a sample can
   be taken at that moment, so not on a paused world. It holds only the URI, no data.
3. Nothing in the server sends further updates on its own.

The server does not advertise the `subscribe` capability, although it handles the
request. A sample over 256,000 bytes of JSON is replaced by `SAMPLE_TOO_LARGE`. A
paused world gives no new sample, so the read fails.

## Camera images

`sensor_camera_image` returns a PNG. Frames are reduced to fit the `resolution` you
ask for, never enlarged. It fails with `IMAGE_TOO_LARGE` when the requested width or
height is over 4096 pixels, or when the encoded image is over 1.5 MB; ask for a
lower resolution then.
