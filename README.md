# Gazebo MCP Server

> **ROS2 Model Context Protocol Server for Gazebo Simulation**

Enable AI assistants like Claude to control Gazebo simulations, spawn and manage models, query world and physics properties, drive robots, and gather sensor data through a standardized MCP interface.

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![ROS2 Humble | Jazzy](https://img.shields.io/badge/ROS2-Humble%20%7C%20Jazzy-blue.svg)](https://docs.ros.org/en/jazzy/)
[![Gazebo Harmonic](https://img.shields.io/badge/Gazebo-Harmonic-orange.svg)](https://gazebosim.org/)

<!-- mcp-name: io.github.kvgork/gazebo-mcp -->

## Features

The server offers **30 lean tools** over stdio (25 over HTTP) to run, inspect and
drive a Gazebo simulation, plus the `gz://sensor/{name}` resources. 69 legacy
`gazebo_*` tools are available on request.

| Transport | Default | `GAZEBO_MCP_ALLOW_LIFECYCLE=1` | plus `GAZEBO_LEGACY_TOOLS=1` | plus `GAZEBO_SIM_TOOLS=1` |
|-----------|---------|--------------------------------|------------------------------|---------------------------|
| stdio     | 30      | 30 (always has lifecycle)      | 99                           | +5                        |
| `--http`  | 25      | 30                             | 94 (99 with lifecycle)       | +5                        |

- Start, stop, validate, save, record and replay worlds, headless.
- Pause, resume, reset and step, with real sim time.
- Spawn, move, remove and list models.
- Step, observe and check expectations in one call; run batches of experiments.
- Camera images, sensor samples and contacts.

A tool reports what Gazebo did or returns an error code. A value it cannot know is
`null`. Upgrading from 0.3.0? Read the breaking changes in
[`CHANGELOG.md`](CHANGELOG.md).

## Connect it to Claude

This server drives a real simulator, so it needs Gazebo and either `pixi` or a
ROS2 install on the same machine — see [Prerequisites](#prerequisites) first. No
plugin or package install can provide those for you.

**As a Claude Code plugin** (the repository is its own marketplace):

```
/plugin marketplace add kvgork/gazebo-mcp
/plugin install gazebo-mcp@gazebo-mcp
/gazebo-mcp:setup
```

The last command installs the Gazebo and ROS2 environment with
[pixi](https://pixi.sh): once, about 1 GB to download and 4.5 GB on disk. Until then the
server fails to connect. Afterwards, open `/mcp` and reconnect `gazebo`. Plugin updates
reuse the environment.

The plugin registers one stdio server, launched via `run_mcp.sh`, which prefers
this repo's pixi environment and falls back to a sourced system ROS2.

**Registering it by hand** (any MCP client), after cloning and `./run_mcp.sh --setup`:

```bash
claude mcp add gazebo -- /path/to/gazebo-mcp/run_mcp.sh
```

Or point your client's config at the console script directly:

```json
{
  "mcpServers": {
    "gazebo": {
      "command": "gazebo-mcp-server",
      "env": { "GAZEBO_BACKEND": "modern", "GAZEBO_WORLD_NAME": "empty" }
    }
  }
}
```

`python -m gazebo_mcp` is equivalent if a console script on `PATH` is awkward for
your client. Set `GAZEBO_BACKEND=mock` to explore the tools with no simulator at
all.

`run_mcp.sh` uses the pixi `sim` environment, which contains Gazebo. Install it once
with `./run_mcp.sh --setup`; without it the launcher stops and says so.

> **Mock data is only served when you ask for it.** With no Gazebo the tools
> return errors. `GAZEBO_BACKEND=mock` gives a made-up world.

Release process and MCP-registry status: [`RELEASING.md`](RELEASING.md). Version
history: [`CHANGELOG.md`](CHANGELOG.md).

## Quick Start

### Prerequisites

- **ROS2**: Humble or Jazzy (LTS recommended)
- **Gazebo**: Modern Gazebo (Fortress, Garden, or Harmonic) - **Primary Support**
  - ⚠️ Classic Gazebo 11 is deprecated and will be removed in v2.0.0
- **Python**: 3.10 or higher
- **OS**: Ubuntu 22.04 or 24.04 (recommended)

### Installation

There are two ways to install: **pixi** (recommended — self-contained, no `apt`/system ROS2 needed) or a manual ROS2 + pip setup.

---

#### Option A — pixi (recommended)

[pixi](https://pixi.sh) pulls ROS2 Jazzy from [RoboStack](https://robostack.github.io/) and the Python deps from conda-forge into one reproducible, locked environment. No `/opt/ros`, no `apt`.

```bash
# Install pixi (if you don't have it)
curl -fsSL https://pixi.sh/install.sh | bash

# Clone and install
git clone https://github.com/kvgork/gazebo-mcp.git
cd gazebo-mcp
pixi install -e sim     # server + Gazebo (what run_mcp.sh uses)
# pixi install          # server only, no gz
# pixi install -e dev   # + pytest/ruff/mypy
# pixi install -e full  # everything

# Run the server
pixi run -e sim serve
```

Environments:

| Command | Includes |
|---|---|
| `pixi install` | ROS2 Jazzy (rclpy + msgs) + MCP server |
| `pixi install -e dev` | + pytest, pytest-asyncio/cov/mock/timeout, ruff, mypy |
| `pixi install -e sim` | + `ros-jazzy-ros-gz` (full Gazebo simulator + bridge) |
| `pixi install -e full` | sim + dev |

Without `gz` on `PATH` (the default environment) the modern backend cannot step,
read or start worlds and returns `GZ_CLI_NOT_FOUND`.

Tasks: `pixi run serve` (stdio server), `pixi run server` (console script), `pixi run -e dev test`, `pixi run -e dev lint`.

The package is installed editable, so `gazebo_mcp` and the `gazebo-mcp-server` entry point are immediately on PATH inside the env. Backend defaults (`GAZEBO_BACKEND=modern`, `GAZEBO_WORLD_NAME=empty`, `PYTHONUNBUFFERED=1`) are set via pixi activation — override per shell as needed.

> Modern (`gz`) Gazebo is the default backend and is fully covered by RoboStack. The classic-Gazebo `gazebo_msgs` spawn/delete paths are not packaged by RoboStack; use Option B if you need classic Gazebo.

---

#### Option B — manual ROS2 + pip

#### 1. Install ROS2 and Gazebo

```bash
# Install ROS2 Humble
sudo apt update
sudo apt install ros-humble-desktop

# Install Modern Gazebo (Recommended)
# For ROS2 Humble - Gazebo Fortress or Garden:
sudo apt install ros-humble-ros-gz

# Or for specific Gazebo version:
sudo apt install gz-harmonic  # Gazebo Harmonic
sudo apt install gz-garden    # Gazebo Garden
sudo apt install gz-fortress  # Gazebo Fortress

# Note: Classic Gazebo (gazebo-ros-pkgs) is deprecated
# Only install if you need legacy support:
# sudo apt install ros-humble-gazebo-ros-pkgs
```

#### 2. Clone and Setup

```bash
# Clone the repository
git clone https://github.com/kvgork/gazebo-mcp.git
cd gazebo-mcp

# Source ROS2
source /opt/ros/humble/setup.bash

# Install Python dependencies
pip install -r requirements.txt

# Build the package (if using ROS2 workspace)
colcon build
source install/setup.bash
```

#### 3. Run the MCP Server

```bash
# Ensure ROS2 is sourced:
source /opt/ros/humble/setup.bash
source install/setup.bash  # If using colcon build

# Run the MCP server:
python -m gazebo_mcp
```

#### 4. Configuration (Optional)

Control Gazebo backend selection via environment variables:

```bash
# Use Modern Gazebo (Default - Recommended)
export GAZEBO_BACKEND=modern

# Use Classic Gazebo (Deprecated)
export GAZEBO_BACKEND=classic

# Auto-detect based on running services
export GAZEBO_BACKEND=auto

# Set default world name (Modern only; default: empty)
export GAZEBO_WORLD_NAME=empty

# Set service call timeout (seconds)
export GAZEBO_TIMEOUT=5.0
```

**Actuation safety bounds (P5 hardening).** All actuation is clamped at a single
bridge-level chokepoint (identical across mock/modern/classic). Defaults and
overrides:

```bash
export GAZEBO_MAX_FORCE_N=1000          # force magnitude cap (N)
export GAZEBO_MAX_TORQUE_NM=500         # torque magnitude cap (N·m)
export GAZEBO_MAX_JOINT_VELOCITY=10     # vel-mode joint cap (rad/s or m/s)
export GAZEBO_MAX_JOINT_EFFORT=500      # force/effort-mode joint cap (N·m or N)
export GAZEBO_MAX_PERSISTENT_WRENCHES=8 # max simultaneous persistent wrenches
export GAZEBO_RATE_LIMIT_HZ=50          # per-entity rate cap (Hz); <=0 disables
export GAZEBO_STRICT_BOUNDS=0           # 0 = clamp (default); 1 = reject over-limit
```

By default over-limit commands are **clamped** (vectors scaled, direction
preserved); with `GAZEBO_STRICT_BOUNDS=1` they are **rejected** with
`ACTUATION_BOUNDS_EXCEEDED`. Persistent wrenches require an explicit clear before
a new one can take a slot. See [`docs/guides/p5-hardening.md`](docs/guides/p5-hardening.md)
for full details, plus the notify-then-poll sensor model, CPU-only physics,
image caps, and live-Gazebo acceptance requirements.

**Server variables:**

| Variable | Effect |
|----------|--------|
| `GAZEBO_BACKEND` | `modern` (default), `classic`, `sim_interfaces`, `auto` or `mock`. `auto` never picks mock |
| `GAZEBO_WORLD_NAME` | World used when a tool gets none and the server started none (default `empty`) |
| `GAZEBO_LEGACY_TOOLS` | `1` registers the 69 legacy tools |
| `GAZEBO_SIM_TOOLS` | `1` registers the 5 `sim_*` shims |
| `GAZEBO_MCP_ALLOW_LIFECYCLE` | `1` registers the lifecycle tools over HTTP |
| `GAZEBO_MCP_ALLOWED_HOSTS` | Extra `Host` header values accepted over HTTP, comma separated |
| `GAZEBO_MCP_PIXI_ENV` | pixi environment used by `run_mcp.sh` (default `sim`) |
| `GZ_PARTITION` | Recommended: set a unique value so the server only sees its own simulators |
| `GAZEBO_STRICT_BACKEND` | No effect; kept for compatibility |

A simulator you start yourself is only visible to the server with the same
`GZ_PARTITION`.

**Configuration Priority:**
1. Environment variables (highest)
2. Default values in code (lowest)

**Note:** Modern Gazebo is now the default backend. Classic Gazebo support is deprecated and will be removed in v2.0.0.

**For Claude Desktop Integration**, add to your `claude_desktop_config.json`:

If installed via **pixi (Option A)** — `pixi run` handles ROS2 sourcing and env activation, so no `PYTHONPATH`/sourcing needed:

```json
{
  "mcpServers": {
    "gazebo": {
      "command": "pixi",
      "args": ["run", "--manifest-path", "/path/to/gazebo-mcp/pixi.toml", "-e", "sim", "serve"]
    }
  }
}
```

If installed via **manual setup (Option B)**:

```json
{
  "mcpServers": {
    "gazebo": {
      "command": "python",
      "args": ["-m", "gazebo_mcp"],
      "cwd": "/path/to/gazebo_mcp_package",
      "env": {
        "PYTHONPATH": "/path/to/gazebo_mcp_package/src",
        "ROS_DOMAIN_ID": "0",
        "GAZEBO_BACKEND": "modern",
        "GAZEBO_WORLD_NAME": "empty",
        "GAZEBO_TIMEOUT": "5.0"
      }
    }
  }
}
```

See [`src/gazebo_mcp/server/README.md`](src/gazebo_mcp/server/README.md) for detailed MCP server documentation.

### Usage Example

Start a world, act, check, and look (pseudocode for the MCP tool calls):

```python
await call_tool("world_start", {"sdf_path": "/path/to/world.sdf", "paused": True})

await call_tool("scene_spawn", {"name": "box", "sdf": BOX_SDF, "z": 2.0})

await call_tool("world_step_observe", {
    "steps": 1000,
    "models": ["box"],
    "expect": [{"model": "box", "field": "z", "op": "lt", "value": 1.0}],
})   # data.all_passed, data.states, data.observed_at_iterations

# Needs a camera sensor in the world and the Sensors system.
await call_tool("sensor_camera_image", {"topic": "/camera", "step": 100})

await call_tool("world_stop", {})
```

**Observation rule.** Gazebo sensors publish only while sim time advances. A sensor
or contact read on a paused world returns `WORLD_PAUSED`. To read there, step:
`sensor_camera_image(step=N)` or `world_step_observe(include_contacts=true)`.

## Practical Examples

The `examples/` directory contains working examples of real-world usage:

1. **[08_phase5b_features.py](examples/08_phase5b_features.py)** - Phase-5b feature tour
2. **[09_multi_robot_fleet.py](examples/09_multi_robot_fleet.py)** - Multi-robot fleet coordination
3. **[10_collision_avoidance.py](examples/10_collision_avoidance.py)** - Collision avoidance workflow

**All examples work without ROS2/Gazebo** using the mock backend.

```bash
# Run any example (no Gazebo required)
cd examples/
python 09_multi_robot_fleet.py
```

## Available MCP Tools

### Lean tools (default)

| Group | Tools |
|-------|-------|
| world | `world_step`, `world_step_observe`, `world_run_batch`, `world_pause`, `world_resume`, `world_reset`, `world_get_stats`, `world_set_physics`, `world_seed` |
| scene | `scene_spawn`, `scene_get_state`, `scene_set_state`, `scene_remove`, `scene_list_models`, `scene_get_contacts` |
| actuate | `actuate_wrench`, `actuate_clear_wrench`, `actuate_joint`, `actuate_joint_trajectory` |
| sensor | `sensor_list`, `sensor_snapshot`, `sensor_camera_image` |
| param | `param_list`, `param_get`, `param_set` |
| lifecycle | `world_start`, `world_stop`, `world_save`, `world_validate`, `world_replay` |

The newer tools:

| Tool | Hint | What it does | Requires |
|------|------|--------------|----------|
| `world_start` | writes | Start a headless Gazebo on a world file (about 10 s) | `gz`; `ros_gz_bridge` to spawn, move and remove |
| `world_stop` | destructive | Stop the Gazebo this server started | |
| `world_save` | writes | Save the running world to a new `.sdf` or `.world` file | a running world |
| `world_validate` | read-only | Check a world file or SDF string | `gz` (without it, XML only) |
| `world_replay` | writes | Play a recording | `gz` |
| `world_pause`, `world_resume` | writes | Pause or resume | `gz` |
| `world_reset` | destructive | Full reset, keeping paused or running | `gz` |
| `world_step_observe` | writes | Step, read poses, check `expect` | `gz` |
| `world_run_batch` | destructive | Up to 50 reset, set, step, check runs | `gz`; `ros_gz_bridge` for `set_states` |
| `scene_get_contacts` | read-only | Contacts of a running world (a few seconds) | contact sensors and the Contact system |

`world_get_stats` returns `sim_time`, `real_time`, `iterations`, `paused`, `rtf`
and `step_size`; a value that cannot be read is `null`. `actuate_*` need your own
ROS bridge or controller for their topics.

### Error codes

Failed calls return `success: false` with an `error_code` and suggestions.

| Code | Meaning |
|------|---------|
| `GAZEBO_NOT_RUNNING` | No simulator answers |
| `WORLD_NOT_FOUND` | Other worlds run; see `available_worlds` |
| `MANAGED_WORLD_DIED` | The world this server started ended by itself; `world_stop` shows the log |
| `GZ_CLI_NOT_FOUND` | `gz` is not on `PATH` |
| `ROS2_NOT_CONNECTED`, `ROS_BRIDGE_UNAVAILABLE` | ROS2, or the bridge or controller, is missing |
| `GAZEBO_TIMEOUT`, `GAZEBO_SERVICE_ERROR` | Gazebo did not answer, or refused |
| `WORLD_PAUSED`, `STEP_INCOMPLETE`, `NO_FRAME_CAPTURED` | Sim time did not advance, a step did not finish, no frame arrived |
| `NO_CONTACT_SENSORS` | No contact sensor with a default topic name |
| `MODEL_NOT_FOUND`, `MODEL_SPAWN_FAILED`, `POSE_NOT_APPLIED` | The model change did not happen |
| `UNKNOWN_TOPIC`, `NOT_A_CAMERA`, `UNKNOWN_PARAM` | Wrong name |
| `UNKNOWN_JOINT`, `JOINT_LIMIT_EXCEEDED`, `ACTUATION_BOUNDS_EXCEEDED`, `ACTUATE_OP_FAILED` | Actuation refused |
| `UNMANAGED_WORLD` | A reset or batch on a world this server did not start needs `confirm_unmanaged=true` |
| `WORLD_ALREADY_RUNNING`, `WORLD_START_FAILED`, `NO_MANAGED_WORLD` | Lifecycle |
| `WORLD_FILE_NOT_FOUND`, `INVALID_SDF`, `RECORD_PATH_NOT_EMPTY`, `RECORDING_EMPTY`, `LOG_NOT_FOUND` | Files and recordings |
| `FILE_EXISTS`, `DIRECTORY_NOT_FOUND`, `WORLD_SAVE_FAILED` | Saving |
| `NOT_IMPLEMENTED` | This backend cannot do it |
| `INVALID_ARGUMENT`, `INVALID_EXPECT`, `INVALID_RUNS` | Bad input |

### Safety

- HTTP has no login. Keep it on `127.0.0.1` or put authentication in front of it.
  Only `Host` headers naming localhost are accepted unless you add others with
  `GAZEBO_MCP_ALLOWED_HOSTS`; that check is not access control.
- Lifecycle tools are off over HTTP by default.
- `scene_spawn` accepts SDF that can load plugin libraries (code) present on the
  machine, also over HTTP.
- A Gazebo you started yourself is never stopped or taken over, but tools act on
  it. `world_reset` and `world_run_batch` ask for `confirm_unmanaged=true` first.
  **`sim_reset` (`GAZEBO_SIM_TOOLS=1`) and `gazebo_reset_simulation`
  (`GAZEBO_LEGACY_TOOLS=1`) reset it without asking.**
- `world_save` never overwrites.
- A reset removes models spawned at runtime.
- A recording that contains a world reset (`world_reset`, `world_run_batch`)
  replays with an empty scene.
- Recording is set at launch (`world_start(record_path=...)`) and needs a new or
  empty directory. A replay world is named `default`.

### Legacy tools (`GAZEBO_LEGACY_TOOLS=1`)

69 `gazebo_*` tools. 46 of them are mock-only: on a real backend they return
`NOT_IMPLEMENTED` and their description starts with `MOCK-ONLY`. That covers all
Nav2, SLAM, multi-robot and advanced-sensor tools, and some world, sensor,
simulation and developer tools
([full list](CHANGELOG.md#legacy-functions-that-are-now-mock-only)). The tables
below show what the tools are named for, not what works on a real backend.

### Model Management (6 tools)

| Tool | Description |
|------|-------------|
| `gazebo_list_models` | List all models in simulation with ResultFilter support |
| `gazebo_spawn_model` | Spawn model from URDF/SDF file or XML string |
| `gazebo_delete_model` | Remove model from simulation |
| `gazebo_get_model_state` | Query model pose and velocity |
| `gazebo_set_model_state` | Set model pose and/or velocity (teleport or set velocity) |
| `gazebo_apply_force` | Apply force/torque to a model for physics testing |

### Sensor Tools (3 tools)

| Tool | Description |
|------|-------------|
| `gazebo_list_sensors` | List all sensors with optional filtering by model/type |
| `gazebo_get_sensor_data` | Get latest sensor data (camera, lidar, IMU, GPS, etc.) |
| `gazebo_subscribe_sensor_stream` | Subscribe to sensor topic and cache data |

**Supported sensor types**: camera, depth_camera, rgbd_camera, imu, lidar, ray, gps, contact, force_torque, magnetometer, altimeter, sonar

### World Tools (5 tools)

| Tool | Description |
|------|-------------|
| `gazebo_load_world` | Validate world file and provide loading instructions |
| `gazebo_save_world` | Provide instructions for saving current world |
| `gazebo_get_world_properties` | Query physics settings, gravity, scene properties |
| `gazebo_set_world_property` | Provide instructions for updating world properties |
| `gazebo_set_gravity` | Set simulation gravity vector (Earth, Moon, zero-g, custom) |

### Simulation Control (7 tools)

| Tool | Description |
|------|-------------|
| `gazebo_pause_simulation` | Pause physics simulation |
| `gazebo_unpause_simulation` | Resume physics simulation |
| `gazebo_reset_simulation` | Reset simulation to initial state |
| `gazebo_set_simulation_speed` | Provide instructions for setting simulation speed |
| `gazebo_get_simulation_time` | Query simulation time and performance metrics |
| `gazebo_get_simulation_status` | Get comprehensive simulation status |
| `gazebo_list_worlds` | List all active Gazebo worlds |

### ROS2 Tools (6 tools)

| Tool | Description |
|------|-------------|
| `gazebo_list_topics` | List all active ROS2 topics with message types |
| `gazebo_get_topic_info` | Get detailed info about a specific ROS2 topic |
| `gazebo_publish_twist` | Publish velocity commands to drive a robot |
| `gazebo_get_transform` | Look up TF transform between two coordinate frames |
| `gazebo_spawn_sdf` | Spawn a model from complete SDF/URDF XML string |
| `gazebo_get_joint_states` | Read current joint positions and velocities from a robot |

### Developer Experience & Debugging (12 tools)

| Tool | Description |
|------|-------------|
| `gazebo_add_debug_marker` | Add a visual debug marker (line, arrow, point, text, bounding_box, trajectory, force_vector) |
| `gazebo_clear_debug_markers` | Remove a specific marker or clear all markers |
| `gazebo_highlight_model` | Highlight a model with a visual effect (glow, outline, transparency, color_overlay) |
| `gazebo_launch_rviz` | Generate the RViz2 launch command and recommended panel configuration |
| `gazebo_add_rviz_visualization` | Generate RViz2 display-panel instructions for a topic (point_cloud, marker, trajectory, map, laser_scan, image) |
| `gazebo_start_recording` | Start a rosbag recording session; returns the `ros2 bag record` command |
| `gazebo_stop_recording` | Stop the active recording session and report bag info |
| `gazebo_playback_recording` | Generate the `ros2 bag play` command for a recorded bag |
| `gazebo_save_snapshot` | Save a named snapshot of model poses/velocities and world state |
| `gazebo_restore_snapshot` | Restore a previously saved simulation snapshot |
| `gazebo_profile_simulation` | Profile real-time factor, physics step time, FPS, memory, sensor rates |
| `gazebo_identify_bottlenecks` | Return a ranked list of performance bottlenecks with suggestions |

> **Note:** the marker, highlight, recording, snapshot and profiling tools are mock-only.

### Multi-Robot Coordination (6 tools)

| Tool | Description |
|------|-------------|
| `gazebo_spawn_robot_fleet` | Spawn a fleet with collision-free formation placement (line, grid, circle, random) |
| `gazebo_get_fleet_status` | Query per-robot position, velocity, battery, and task status |
| `gazebo_send_fleet_command` | Dispatch a command (move, stop, formation, sync, return_home) to the whole fleet or a subset |
| `gazebo_apply_swarm_behavior` | Apply a swarm behavior (flocking, coverage, formation_keeping, leader_follower, consensus) |
| `gazebo_visualize_robot_network` | Build comms-graph / task-allocation / formation-line / collision-zone visualization markers |
| `gazebo_enable_multi_robot_collision_avoidance` | Enable inter-robot collision avoidance (dynamic, social_force, velocity_obstacles, priority) |

### Advanced Sensors (8 tools)

| Tool | Description |
|------|-------------|
| `gazebo_fuse_sensor_data` | Fuse multiple sensors (lidar_camera, multi_lidar, imu_gps, camera_depth) |
| `gazebo_visualize_sensor_data` | Build sensor visualization markers (point_cloud, camera_frustum, imu_arrows, gps_path, contact_forces) |
| `gazebo_process_sensor_data` | Apply processing (voxel/statistical filter, image_blur, edge_detection, segmentation, imu_filter, ground_removal) |
| `gazebo_calibrate_sensor` | Calibrate a sensor (camera_intrinsics/extrinsics, lidar_offset, imu_bias, time_sync) |
| `gazebo_monitor_sensor_health` | Report data rate, latency, dropout, and quality score with alerts |
| `gazebo_record_sensor_stream` | Record sensor topics to a bag (none/lz4/zstd compression) |
| `gazebo_detect_objects_in_view` | Run object detection on a camera feed with confidence threshold |
| `gazebo_segment_camera_image` | Semantic or instance segmentation of a camera image |

### SLAM & Mapping (6 tools)

| Tool | Description |
|------|-------------|
| `gazebo_start_slam` | Start SLAM with a chosen backend (slam_toolbox, cartographer, rtabmap, orb_slam3) |
| `gazebo_save_slam_map` | Save the generated map (pgm_yaml or ros_map_server format) |
| `gazebo_load_slam_map` | Load a saved map for localization |
| `gazebo_localize_robot` | Localize in a known map (amcl, map_matching, icp) |
| `gazebo_get_localization_quality` | Report particle spread, match score, and ambiguity |
| `gazebo_detect_loop_closure` | Detect loop closures via visual bag-of-words |

### Navigation & Path Planning — Nav2 (10 tools)

| Tool | Description |
|------|-------------|
| `gazebo_initialize_nav2` | Initialize the Nav2 stack and lifecycle nodes for a robot |
| `gazebo_send_nav_goal` | Send a navigation goal (planner: DWB, TEB, RPP, MPPI) |
| `gazebo_cancel_nav_goal` | Cancel the current or a specific navigation goal |
| `gazebo_get_nav_status` | Query active goal, progress, distance remaining, obstacles |
| `gazebo_plan_path` | Plan a path without executing (A*, RRT, RRT*, DWB, TEB) |
| `gazebo_visualize_path` | Build visualization markers for a planned path |
| `gazebo_create_occupancy_map` | Generate an occupancy grid from the world |
| `gazebo_update_costmap` | Inject, clear, or inflate costmap regions |
| `gazebo_follow_waypoints` | Execute a multi-waypoint mission (sequence, loop, patrol) |
| `gazebo_plan_coverage_path` | Plan area coverage (boustrophedon, spiral, energy_efficient) |

> **Note:** multi-robot, advanced-sensor, SLAM and Nav2 tools are mock-only. They do not drive Nav2 or SLAM Toolbox.

## Project Structure

```
gazebo-mcp/
├── src/gazebo_mcp/
│   ├── __init__.py                   # package metadata (__version__)
│   ├── __main__.py                   # `python -m gazebo_mcp`
│   ├── fastmcp_server.py             # CLI entry point (stdio default, --http opt-in)
│   ├── server/                       # the unified FastMCP app
│   │   ├── app.py                    # build_app(): lean tools, resources, opt-in legacy
│   │   ├── registry.py               # curated legacy-tool registry
│   │   ├── legacy_mount.py           # mounts legacy tools as native FastMCP tools
│   │   ├── session.py                # GazeboSession / per-session lifecycle
│   │   ├── mcp_tool.py               # MCPTool descriptor
│   │   ├── adapters/                 # per-domain legacy tool adapters
│   │   └── resources/sensors.py      # gz://sensor/{name} resources
│   ├── bridge/                       # ROS2/Gazebo transport
│   │   ├── connection_manager.py     # rclpy lifecycle
│   │   ├── gazebo_bridge_node.py     # actuation bounds chokepoint
│   │   ├── detection.py              # backend detection
│   │   └── adapters/                 # modern / classic / mock / sim_interfaces
│   ├── tools/                        # tool implementations (OperationResult)
│   ├── utils/                        # validators, converters, geometry, logging, metrics
│   └── data/jetank_manifest.json     # shipped package data
├── tests/{unit,integration}/         # gazebo-marked tests need --with-gazebo
├── examples/                         # runnable examples (mock backend)
├── docs/{api,guides,implementation,tutorials,diagrams}/
├── worlds/ models/ launch/ config/   # simulation assets
├── deployment/                       # systemd unit + install.sh
├── scripts/                          # maintenance utilities
├── .claude-plugin/                   # Claude Code plugin + marketplace manifests
├── .mcp.json                         # MCP server declaration
├── server.json                       # MCP registry manifest (prepared, unpublished)
├── run_mcp.sh                        # portable stdio launcher
├── pixi.toml / pixi.lock             # reproducible ROS2 + Python environment
├── pyproject.toml                    # packaging, ruff, mypy, pytest config
├── package.xml                       # ROS2 package manifest
├── CHANGELOG.md / RELEASING.md
└── README.md
```

## Documentation

- **[API Reference](docs/api/API_REFERENCE.md)** - Per-tool API documentation
- **[Sensor Data Formats](docs/api/SENSOR_DATA_FORMATS.md)** - Payload shapes per sensor type
- **[MCP Server Guide](src/gazebo_mcp/server/README.md)** - Server internals and tool registry
- **[Installation](docs/guides/INSTALLATION.md)** · **[Quick Start](docs/guides/QUICK_START.md)** · **[MCP Integration](docs/guides/MCP_INTEGRATION.md)**
- **[TurtleBot3 Guide](docs/guides/TURTLEBOT3_GUIDE.md)** - Worked example with a real robot model
- **[Actuation Hardening](docs/guides/p5-hardening.md)** - Safety bounds and the strict-bounds gate
- **[Test Documentation](tests/README.md)** - Test suite and running tests
- **[Changelog](CHANGELOG.md)** · **[Releasing](RELEASING.md)** - Version history and release process
- **[Remaining Work](docs/implementation/REMAINING_WORK.md)** - Known gaps and backlog

Sphinx sources for the API docs live in `docs/api/*.rst` (`make -C docs/api html`).

## Key Features & Architecture

### Token Efficiency (95-99% Savings!)

The legacy list tools (`GAZEBO_LEGACY_TOOLS=1`) offer a summary format to save tokens
(`ResultFilter` below is not part of this repository):

```python
# ❌ Traditional approach - sends all 1000 models through model:
result = gazebo_list_models()  # 50,000+ tokens

# ✅ Our approach - filter locally in MCP server:
result = gazebo_list_models(response_format="summary")  # ~500 tokens (95% savings)

# Or get full data but filter client-side:
from skills.common.filters import ResultFilter
all_models = gazebo_list_models()["data"]["models"]
robots = ResultFilter.search(all_models, "robot", ["name"])
top_5 = ResultFilter.top_n_by_field(robots, "position.z", 5)
# Only 5 models sent to Claude instead of 1000! (95%+ savings)
```

### Comprehensive Testing

- Unit and integration tests in `tests/unit/` and `tests/integration/`
- The mock suite gates every push in CI
- Live tests are marked `gazebo` and skipped unless you pass `--with-gazebo`
- See [`tests/README.md`](tests/README.md) for running them

## Deployment

### Containers

Not shipped as of v0.3.0. This section previously documented a `Dockerfile`,
`docker-compose.yml`, and `--profile monitoring` workflow that are not in the
repository; the instructions could not work. Tracked in
[`docs/implementation/REMAINING_WORK.md`](docs/implementation/REMAINING_WORK.md).

For a reproducible environment without containers, use the pixi workspace
([Option A](#option-a--pixi-recommended)) — it pins ROS2 and every Python
dependency via `pixi.lock`.

Deployment assets that do exist live in [`deployment/`](deployment/): a systemd
unit and `install.sh`.

### Production Deployment (systemd)

**Installation:**

```bash
cd deployment
sudo ./install.sh
```

**Service Management:**

```bash
# Start service:
sudo systemctl start gazebo-mcp

# Check status:
sudo systemctl status gazebo-mcp

# View logs:
sudo journalctl -u gazebo-mcp -f

# Stop service:
sudo systemctl stop gazebo-mcp
```

See [Installation](docs/guides/INSTALLATION.md) for complete installation and configuration instructions.

## Development

### Running Tests

```bash
# Unit tests (no ROS2 required):
pytest tests/test_utils.py -v

# Integration tests (ROS2 required):
source /opt/ros/humble/setup.bash
pytest tests/test_integration.py -v --with-ros2

# Full integration tests (Gazebo required):
# Terminal 1:
ros2 launch gazebo_ros gazebo.launch.py

# Terminal 2:
pytest tests/test_integration.py -v --with-gazebo

# Run all tests:
pytest tests/ -v
```

See `tests/README.md` for detailed test documentation.

### Code Quality

```bash
# Type checking (recommended):
mypy src/gazebo_mcp/

# Linting:
ruff check src/ tests/

# Formatting:
black src/ tests/
```

### Contributing

1. Fork the repository
2. Create a feature branch (`git checkout -b feature/amazing-feature`)
3. Write tests for your changes
4. Ensure all tests pass
5. Commit your changes (`git commit -m 'Add amazing feature'`)
6. Push to the branch (`git push origin feature/amazing-feature`)
7. Open a Pull Request

## Troubleshooting

### ROS2 Connection Issues

```bash
# Check ROS2 environment
echo $ROS_DISTRO  # Should show "humble" or "jazzy"

# Verify Gazebo installation
gz sim --version

# Check ROS2 topics
ros2 topic list
```

### MCP Server Not Starting

```bash
# Check Python version
python --version  # Should be 3.10+

# Verify dependencies
pip install -r requirements.txt

# Check ROS2 is sourced
source /opt/ros/humble/setup.bash

# Run server with logging
python -m gazebo_mcp 2>&1 | tee server.log
```

### "No module named rclpy" Error

```bash
# Source ROS2 before running MCP server:
source /opt/ros/humble/setup.bash

# Verify rclpy is available:
python -c "import rclpy; print('rclpy OK')"
```

### Gazebo Not Available

Tools return `GAZEBO_NOT_RUNNING`. Start a world with `world_start`, or start one
yourself with the same `GZ_PARTITION`:

```bash
gz sim -s -r /path/to/world.sdf
```

Spawning, moving and removing models also needs a `ros_gz_bridge` for those
services; `world_start` starts one for you.

## Performance

**Token Efficiency:**
- Without ResultFilter: 50,000+ tokens (for 1000 models)
- With `response_format="summary"`: ~500 tokens (95% savings)
- With local filtering: ~2,000 tokens (95%+ savings)

**Response Times** on a real Gazebo: each read runs the `gz` command line.
Contact and camera reads typically take 2 to 6 seconds.

**System Requirements:**
- CPU: Minimal overhead (< 5% CPU usage)
- Memory: ~100-200 MB (ROS2 + Python)
- Network: ROS2 local communication only

### Performance Monitoring

View real-time metrics:

```bash
# Show summary:
python3 scripts/show_metrics.py

# Show detailed metrics:
python3 scripts/show_metrics.py --detailed

# Export to Prometheus:
python3 scripts/show_metrics.py --export metrics.prom --format prometheus

# Export to JSON:
python3 scripts/show_metrics.py --export metrics.json --format json
```

The metrics helpers in `gazebo_mcp.utils.metrics` and `scripts/show_metrics.py` cover:
- Automatic metrics collection
- Token efficiency tracking
- Prometheus integration
- Grafana dashboards
- Performance optimization

## Implementation Status

### ✅ Phase 1: Core Infrastructure (100% Complete)
- ROS2 Humble/Jazzy integration
- Gazebo Harmonic integration
- Connection management with auto-reconnect
- Utility functions (validators, converters, geometry)

### ✅ Phase 2: Tool Implementation (100% Complete)
- Model management (6 tools)
- Sensor tools (3 tools)
- World tools (5 tools)
- Simulation control (7 tools)
- ROS2 tools (6 tools)

### ✅ Phase 3: MCP Server & Testing (100% Complete)
- MCP server with stdio protocol
- 6 tool adapters with schemas
- 80+ tests (unit + integration)
- Comprehensive documentation

### ✅ Enhancement Area 7: Developer Experience & Debugging (100% Complete)
- Developer tools (12 tools): debug markers, model highlighting, RViz integration, rosbag record/playback, simulation snapshots, performance profiling
- 49 unit tests (mock-mode coverage), 244 unit tests passing total
- See `CAPABILITY_ENHANCEMENT_PLAN.md` Area 7 for the full capability map

### ✅ Phase 4: Production Enhancements (100% Complete)
- Complete `set_model_state()` implementation for teleporting models
- 5 working usage examples with detailed documentation
- Performance metrics and profiling system
- CI/CD pipeline (GitHub Actions)
- Production deployment guide (systemd service)
- Comprehensive deployment documentation

### 🔵 Future Enhancements
- Real-time sensor streaming improvements
- Advanced world generation tools
- Multi-robot coordination helpers
- Additional sensor types (thermal, radar)

## License

This project is licensed under the MIT License - see the [LICENSE](LICENSE) file for details.

## Acknowledgments

- [Model Context Protocol](https://github.com/anthropics/mcp) by Anthropic
- [ROS2](https://docs.ros.org/en/humble/) by Open Robotics
- [Gazebo](https://gazebosim.org/) by Open Robotics
- [TurtleBot3](https://emanual.robotis.com/docs/en/platform/turtlebot3/) by ROBOTIS

## Support

- **Issues**: [GitHub Issues](https://github.com/kvgork/gazebo-mcp/issues)
- **Discussions**: [GitHub Discussions](https://github.com/kvgork/gazebo-mcp/discussions)
- **Documentation**: [Wiki](https://github.com/kvgork/gazebo-mcp/wiki)

## Citation

If you use this project in your research, please cite:

```bibtex
@software{gazebo_mcp,
  title = {Gazebo MCP Server: ROS2 Model Context Protocol for Gazebo},
  author = {Gazebo MCP Team},
  year = {2024},
  url = {https://github.com/kvgork/gazebo-mcp}
}
```

---

**Built with ❤️ for the robotics and AI community**
