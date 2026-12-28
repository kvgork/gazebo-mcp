# Demos and tutorial

Three small programs that drive a real, headless Gazebo through this server. Each is
an MCP client: it starts `run_mcp.sh` and calls tools, as an AI agent would. Each one
checks its own result and ends with `PASSED` (exit code 0) or `FAILED: ...` (exit
code 1).

## Set up

You need x86-64 Linux and [pixi](https://pixi.sh). Run once, from the repository root:

```bash
./run_mcp.sh --setup
```

It installs the pixi `sim` environment with Gazebo and ROS 2 (about 1 GB to
download). The camera in the first demo needs a GPU or software OpenGL.

Each demo uses its own `GZ_PARTITION` and `ROS_DOMAIN_ID`, so it stays apart from a
Gazebo you already have running. To choose them yourself, set
both: with only `GZ_PARTITION` set, a `ROS_DOMAIN_ID` from your shell is used too. It starts its world paused: time
only moves when the demo steps it. In the worlds here one step is 1 ms.

## 1. First world

```bash
pixi run -e sim python demos/first_world.py
```

```
> world_start
> world_get_stats
  backend modern, paused: True
> sensor_camera_image
  ok   the camera returned an image
> sensor_camera_image
  ok   the camera returned an image
  ok   a second picture is the same: nothing moves yet
> scene_spawn
  ok   Gazebo confirms the ball was spawned
> scene_list_models
  ok   the ball is listed: ball, box, camera, ground_plane
> world_step_observe
  ok   the ball fell to the ground: z = 0.299 m
> sensor_camera_image
  ok   the camera returned an image
  ok   the camera sees a different picture than before
  picture saved to /tmp/ball_5w28on0o.png
> scene_remove
> world_stop
PASSED
```

What it teaches:

- `world_step_observe` steps the world, reads the poses and checks what you expect,
  all for the same moment.
- A camera publishes only while time moves, so `sensor_camera_image` takes a `step`
  argument on a paused world.

## 2. Physics check

```bash
pixi run -e sim python demos/physics_check.py
```

```
> world_start
> scene_set_state
> world_step_observe
  ok   falling as the formula says: z = 2.558 m
> world_step_observe
  ok   came to rest: z = 0.500 m
  ok   the box touches the ground
> world_run_batch
  drop from 2 m: passed=True, z = 1.558
  drop from 3 m: passed=True, z = 2.558
  drop from 5 m: passed=True, z = 4.558
  wrong on purpose: passed=False, z = 2.558
  ok   three runs passed, and only the wrong one failed
  ok   it failed on its check, not on an error
> world_stop
PASSED
```

What it teaches:

- A simulation can be tested against a formula: after 0.3 s of free fall a box is
  0.44 m lower.
- `include_contacts=true` tells what touches what. It needs a contact sensor in the
  world.
- `world_run_batch` runs several experiments, each from a reset world. A reset
  removes models spawned at runtime, so this demo uses the box of the world file.
- The last run expects something impossible: a check that cannot fail proves nothing.

## 3. Obstacle course

```bash
pixi run -e sim python demos/obstacle_course.py
```

A robot with two driven wheels goes from (0, 0) to (6, 0), around two walls. This
demo takes several minutes: about five.

```
> world_start
starting parameter_bridge for left_wheel, right_wheel
driving: one world_step_observe per tick, actuate_joint when a speed changes
  tick   0: x =  0.00, y =  0.00
  tick   5: x =  0.86, y = -0.49
  tick  10: x =  1.92, y = -1.16
  reached waypoint (2.0, -1.2)
  tick  15: x =  2.45, y = -0.66
  tick  20: x =  3.26, y =  0.30
  reached waypoint (4.0, 1.2)
  tick  25: x =  3.89, y =  1.08
  tick  30: x =  4.78, y =  0.67
  tick  35: x =  5.88, y =  0.08
  reached waypoint (6.0, 0.0)
  ok   the robot is 0.14 m from the goal (6.0, 0.0)
  ok   it stands still: it moved 0.000 m in the last tick
  ok   passed the first wall at y = -1.10
  ok   passed the second wall at y = 1.04
  ok   touched a wall in 0 of 38 observations
  ok   touched the ground in 38 of 38 observations, so contacts are reported
  ok   longest move in one tick: 0.25 m, so it never jumped
> world_stop
PASSED
```

What it teaches:

- A control loop: step 0.5 s, look, set the wheel speeds, repeat.
- The robot moves only because its wheels turn. The demo never sets its pose.
- Contacts are read at the end of each tick, not all the time in between.

### The bridge

`world_start` connects the tools that spawn, move and remove models to Gazebo. It
connects no command topics, so `actuate_joint` alone would answer
`ROS_BRIDGE_UNAVAILABLE`. The demo therefore starts one more process, a
`parameter_bridge` from `ros_gz_bridge`, for the two wheel topics, and stops it when
it is done.

Two more things are needed:

- The robot in the world file has a `JointController` plugin for each wheel, which
  listens on that topic.
- `actuate_joint` only commands joints listed in a model manifest. The demo points
  `GAZEBO_MODEL_MANIFEST` at `demos/worlds/obstacle_course_manifest.json`.

## Do it with Claude

Add the server as described in the [main README](../README.md#connect-it-to-claude),
then ask. Replace `/absolute/path/to/gazebo-mcp` with the path of your clone.

**First world**

1. "Start /absolute/path/to/gazebo-mcp/demos/worlds/playground.sdf paused and show
   me the camera on /camera."
2. "Spawn a red ball with a radius of 0.3 m at x=-1.5, z=2. Step 2 seconds and check
   that it lies on the ground. Then show me the camera again."
3. "Stop the world."

**Physics check**

1. "Start /absolute/path/to/gazebo-mcp/demos/worlds/playground.sdf paused. Lift the
   box to z=3, step 0.3 s and compare its height with the free-fall formula."
2. "Drop the box from 2, 3 and 5 m in one batch and check each against the formula."
3. "Step 2 seconds and tell me what the box touches. Then stop the world."

**Obstacle course**

Claude needs the same bridge and manifest as the demo. In one terminal, in your
clone, start the bridge and leave it running:

```bash
GZ_PARTITION=course ROS_DOMAIN_ID=43 pixi run -e sim ros2 run ros_gz_bridge parameter_bridge \
  '/model/robot/joint/left_wheel/cmd_vel@std_msgs/msg/Float64]gz.msgs.Double' \
  '/model/robot/joint/right_wheel/cmd_vel@std_msgs/msg/Float64]gz.msgs.Double'
```

In a second terminal, start Claude with the same partition and domain and with the
manifest:

```bash
GZ_PARTITION=course ROS_DOMAIN_ID=43 \
GAZEBO_MODEL_MANIFEST=/absolute/path/to/gazebo-mcp/demos/worlds/obstacle_course_manifest.json \
claude
```

1. "Start /absolute/path/to/gazebo-mcp/demos/worlds/obstacle_course.sdf paused. Set
   the joints left_wheel and right_wheel of the model robot to 2 rad/s, step 1 second
   and tell me where the robot is."
2. "Drive the robot to (6, 0) with its wheels only. There are walls at x=2 and x=4:
   pass the first on the side of negative y and the second on the side of positive y.
   Observe the contacts and tell me if you hit anything."
3. "Stop the wheels and the world."

Stop the bridge with Ctrl+C when you are done.

## When a demo fails

The lines before `FAILED` show the check or the tool that failed. The server's log is
kept in the file named after `Server log:`. See
[Troubleshooting](../README.md#troubleshooting) in the main README.
