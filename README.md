# Gazebo MCP Server

An MCP server that lets AI assistants such as Claude control a
[Gazebo](https://gazebosim.org/) simulation: start worlds, spawn and move models,
step physics, check what happened, read sensors and camera images, and drive joints.

[![License: MIT](https://img.shields.io/badge/License-MIT-yellow.svg)](https://opensource.org/licenses/MIT)
[![Python 3.10+](https://img.shields.io/badge/python-3.10+-blue.svg)](https://www.python.org/downloads/)
[![ROS 2 Jazzy](https://img.shields.io/badge/ROS%202-Jazzy-blue.svg)](https://docs.ros.org/en/jazzy/)
[![Gazebo Harmonic](https://img.shields.io/badge/Gazebo-Harmonic-orange.svg)](https://gazebosim.org/)

<!-- mcp-name: io.github.kvgork/gazebo-mcp -->

**Contents:** [Requirements](#requirements) · [Connect it to Claude](#connect-it-to-claude) ·
[First run](#first-run) · [Tools](#tools) · [Environment variables](#environment-variables) ·
[Your own Gazebo](#use-a-gazebo-you-started-yourself) · [Error codes](#error-codes) ·
[Safety](#safety) · [Troubleshooting](#troubleshooting)

## Features

The server offers **30 lean tools** over stdio (25 over HTTP), plus the
`gz://sensor/{name}` resources. 69 [legacy tools](#legacy-tools) are available on
request.

- Start, stop, validate, save, record and replay worlds, headless.
- Pause, resume, reset and step, with real sim time.
- Spawn, move, remove and list models.
- Step, observe and check expectations in one call; run batches of experiments.
- Camera images, sensor samples and contacts.

A tool reports what Gazebo did or returns an error code. A value it cannot know is
`null`.

## Requirements

The server drives a real simulator, so ROS 2 and Gazebo must be on the same machine.
No plugin or Python package can provide them for you. You have two options:

- **[pixi](https://pixi.sh) (recommended), on x86-64 Linux.** The repository pins
  ROS 2 Jazzy and Gazebo in `pixi.lock`; no `apt` or `/opt/ros` is needed.
- **Your own install.** ROS 2 Jazzy, `ros_gz`, Gazebo Harmonic (the `gz` command on
  `PATH`) and Python 3.10 or newer.

Tested with Gazebo Harmonic. The `classic` backend for Gazebo Classic 11 is
deprecated, and cannot spawn or delete models under pixi, which has no `gazebo_msgs`.

## Connect it to Claude

### As a Claude Code plugin

The repository is its own marketplace. This needs [pixi](https://pixi.sh).

```
/plugin marketplace add kvgork/gazebo-mcp
/plugin install gazebo-mcp@gazebo-mcp
/gazebo-mcp:setup
```

The last command installs the Gazebo and ROS 2 environment: once, about 1 GB to
download and 4.5 GB on disk. Until then the server fails to connect. Afterwards, open
`/mcp` and reconnect `gazebo`. Plugin updates reuse the environment.

### From a clone

```bash
git clone https://github.com/kvgork/gazebo-mcp.git
cd gazebo-mcp
./run_mcp.sh --setup        # installs the pixi "sim" environment
claude mcp add gazebo -- /absolute/path/to/gazebo-mcp/run_mcp.sh
```

Register it with an absolute path. The `.mcp.json` in the repository is the plugin's
manifest and only works when Claude Code loads the repository as a plugin.

Any other MCP client can start the same script:

```json
{
  "mcpServers": {
    "gazebo": {
      "command": "/absolute/path/to/gazebo-mcp/run_mcp.sh",
      "env": { "GAZEBO_BACKEND": "modern", "GAZEBO_WORLD_NAME": "empty" }
    }
  }
}
```

`run_mcp.sh` uses the pixi `sim` environment, which contains Gazebo. Without that
environment it stops and names the setup command. Without pixi it sources a system
ROS 2 and uses the installed package.

### From PyPI, with your own ROS 2

Use the Python your ROS 2 was built for (3.12 for Jazzy):

```bash
python3 -m venv --system-site-packages gazebo-mcp-env
gazebo-mcp-env/bin/pip install gazebo-mcp
```

This installs the server only. Source your ROS 2 setup file in the shell that starts
the client, and use the full path of `gazebo-mcp-env/bin/gazebo-mcp-server` as the
command in the configuration above.

To look at the tools without any simulator, set `GAZEBO_BACKEND=mock`. It gives a
made-up world.

> **Mock data is only served when you ask for it.** With no Gazebo the tools return
> errors.

## First run

From a clone, after `./run_mcp.sh --setup`:

```bash
pixi run -e sim python demos/first_world.py
```

It starts a headless Gazebo, spawns a ball, lets it fall, checks where it landed and
saves a camera image. The
[demo guide](https://github.com/kvgork/gazebo-mcp/blob/main/demos/README.md) is also
the tutorial:

| Demo | Shows |
|------|-------|
| `demos/first_world.py` | spawn, step, check and camera images |
| `demos/physics_check.py` | free fall, contacts and batch runs |
| `demos/obstacle_course.py` | driving a two-wheeled robot around walls, with a bridge the demo starts itself |

It also has prompts to do the same with Claude.

The MCP calls look like this (pseudocode):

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

## Tools

### Lean tools (default)

| Group | Tools |
|-------|-------|
| world | `world_step`, `world_step_observe`, `world_run_batch`, `world_pause`, `world_resume`, `world_reset`, `world_get_stats`, `world_set_physics`, `world_seed` |
| scene | `scene_spawn`, `scene_get_state`, `scene_set_state`, `scene_remove`, `scene_list_models`, `scene_get_contacts` |
| actuate | `actuate_wrench`, `actuate_clear_wrench`, `actuate_joint`, `actuate_joint_trajectory` |
| sensor | `sensor_list`, `sensor_snapshot`, `sensor_camera_image` |
| param | `param_list`, `param_get`, `param_set` |
| lifecycle | `world_start`, `world_stop`, `world_save`, `world_validate`, `world_replay` |

| Tool | Hint | What it does | Requires |
|------|------|--------------|----------|
| `world_start` | writes | Start a headless Gazebo on a world file | `gz`; `ros_gz_bridge` to spawn, move and remove |
| `world_stop` | destructive | Stop the Gazebo this server started | |
| `world_save` | writes | Save the running world to a new `.sdf` or `.world` file | a running world |
| `world_validate` | read-only | Check a world file or SDF string | `gz` (without it, XML only) |
| `world_replay` | writes | Play a recording | `gz` |
| `world_pause`, `world_resume` | writes | Pause or resume | `gz` |
| `world_reset` | destructive | Full reset, keeping paused or running | `gz` |
| `world_step_observe` | writes | Step, read poses, check `expect` | `gz` |
| `world_run_batch` | destructive | Up to 50 reset, set, step, check runs | `gz`; `ros_gz_bridge` for `set_states` |
| `scene_get_contacts` | read-only | Contacts of a running world (takes a few seconds) | contact sensors and the Contact system |

`world_get_stats` returns `sim_time`, `real_time`, `iterations`, `paused`, `rtf`
and `step_size`; a value that cannot be read is `null`.

The `actuate_*` tools need your own ROS bridge or controller for their topics:
`world_start` does not bridge them. See
[Actuation and safety limits](https://github.com/kvgork/gazebo-mcp/blob/main/docs/guides/actuation-safety.md).

A successful result has `success: true` and `data`. `sensor_camera_image` returns an
image and the frame's metadata instead.

### Legacy tools

`GAZEBO_LEGACY_TOOLS=1` adds 69 `gazebo_*` tools. 46 of them are mock-only: on a real
backend they return `NOT_IMPLEMENTED`, and their description starts with
`MOCK-ONLY`. That covers all Nav2, SLAM, multi-robot and advanced-sensor tools. See
[the list and the lean replacements](https://github.com/kvgork/gazebo-mcp/blob/main/docs/legacy-tools.md).

## Environment variables

Set them in the environment of the server.

### Server

| Variable | Effect |
|----------|--------|
| `GAZEBO_BACKEND` | `modern` (default), `classic`, `sim_interfaces`, `auto` or `mock`. `auto` never picks mock |
| `GAZEBO_WORLD_NAME` | World used when a tool gets none and the server started none (default `empty`) |
| `GAZEBO_TIMEOUT` | Seconds to wait for a ROS service call or a `gz` read (default `5.0`) |
| `GAZEBO_MODEL_MANIFEST` | JSON file with the joints and limits of your models, for `actuate_joint`. See [the guide](https://github.com/kvgork/gazebo-mcp/blob/main/docs/guides/actuation-safety.md) |
| `GAZEBO_SIM_INTERFACES_NS` | Service namespace of the `sim_interfaces` backend (default `/gz_server`) |
| `GAZEBO_LEGACY_TOOLS` | `1` registers the 69 legacy tools |
| `GAZEBO_SIM_TOOLS` | `1` registers 5 `sim_*` tools: spawn, delete, reset, step and features |
| `GAZEBO_MCP_ALLOW_LIFECYCLE` | `1` registers the lifecycle tools over HTTP |
| `GAZEBO_MCP_ALLOWED_HOSTS` | Extra `Host` header values accepted over HTTP, comma separated |
| `GAZEBO_MCP_PIXI_ENV` | pixi environment used by `run_mcp.sh` (default `sim`) |
| `GZ_PARTITION`, `ROS_DOMAIN_ID` | Recommended: set unique values so the server only sees its own simulators and robots |
| `GAZEBO_STRICT_BACKEND`, `GAZEBO_OWN_WORLD`, `GAZEBO_STEP_SIZE`, `GAZEBO_RTF` | No effect; kept for compatibility. An invalid step size or real-time factor is still rejected |

The default pixi environment (`pixi install` without `-e`) has no `gz`: the modern
backend cannot step, read or start worlds there and returns `GZ_CLI_NOT_FOUND`.

### Actuation limits

| Variable | Limit (default) |
|----------|-----------------|
| `GAZEBO_MAX_FORCE_N` | Force magnitude in N (`1000`) |
| `GAZEBO_MAX_TORQUE_NM` | Torque magnitude in N·m (`500`) |
| `GAZEBO_MAX_JOINT_VELOCITY` | Joint velocity (`10`) |
| `GAZEBO_MAX_JOINT_EFFORT` | Joint force or torque (`500`) |
| `GAZEBO_MAX_PERSISTENT_WRENCHES` | Persistent wrenches at the same time (`8`) |
| `GAZEBO_RATE_LIMIT_HZ` | Wrench commands per second and model (`50`); 0 or less switches it off |
| `GAZEBO_STRICT_BOUNDS` | `0`: reduce a command to the limit. `1`: refuse it with `ACTUATION_BOUNDS_EXCEEDED` |

## Use a Gazebo you started yourself

`world_start` is the easy way. To use your own Gazebo instead, give Gazebo, the
bridge and the server the same `GZ_PARTITION` and `ROS_DOMAIN_ID`, and set
`GAZEBO_WORLD_NAME` to the name of the world (the `<world name="...">` in the file).
With pixi, run these from the clone:

```bash
# Terminal 1: Gazebo, without a window
GZ_PARTITION=mine ROS_DOMAIN_ID=42 pixi run -e sim gz sim -s -r empty.sdf

# Terminal 2: the bridge for spawning, moving and removing models
GZ_PARTITION=mine ROS_DOMAIN_ID=42 pixi run -e sim ros2 run ros_gz_bridge parameter_bridge \
  '/world/empty/create@ros_gz_interfaces/srv/SpawnEntity' \
  '/world/empty/remove@ros_gz_interfaces/srv/DeleteEntity' \
  '/world/empty/set_pose@ros_gz_interfaces/srv/SetEntityPose'
```

Then start your client with `GZ_PARTITION=mine` and `ROS_DOMAIN_ID=42` in the
server's environment.

## Error codes

Failed calls return `success: false` with an `error_code` and suggestions. A code that
ends in `_FAILED` and is not listed here means the call failed for the reason in
`error`.

| Code | Meaning |
|------|---------|
| `GAZEBO_NOT_RUNNING` | No simulator answers |
| `WORLD_NOT_FOUND` | Other worlds run; see `available_worlds` |
| `MANAGED_WORLD_DIED` | The world this server started ended by itself; `world_stop` shows the log |
| `GZ_CLI_NOT_FOUND` | `gz` is not on `PATH` |
| `ROS2_NOT_CONNECTED`, `ROS_BRIDGE_UNAVAILABLE` | ROS 2, or the bridge or controller, is missing |
| `GAZEBO_TIMEOUT`, `GAZEBO_SERVICE_ERROR` | Gazebo did not answer, or refused |
| `WORLD_PAUSED`, `STEP_INCOMPLETE`, `NO_FRAME_CAPTURED` | Sim time did not advance, a step did not finish, no frame arrived |
| `NO_CONTACT_SENSORS` | No contact sensor with a default topic name |
| `MODEL_NOT_FOUND`, `MODEL_SPAWN_FAILED`, `POSE_NOT_APPLIED` | The model change did not happen |
| `UNKNOWN_TOPIC`, `NOT_A_CAMERA`, `UNKNOWN_PARAM` | Wrong name |
| `IMAGE_TOO_LARGE` | Ask for a lower camera resolution |
| `UNKNOWN_JOINT`, `JOINT_LIMIT_EXCEEDED`, `ACTUATION_BOUNDS_EXCEEDED`, `ACTUATE_OP_FAILED` | Actuation refused |
| `INVALID_MODE`, `INVALID_TRAJECTORY` | Bad joint command |
| `UNMANAGED_WORLD` | A reset or batch on a world this server did not start needs `confirm_unmanaged=true` |
| `WORLD_ALREADY_RUNNING`, `WORLD_START_FAILED`, `NO_MANAGED_WORLD` | Lifecycle |
| `WORLD_FILE_NOT_FOUND`, `INVALID_SDF`, `RECORD_PATH_NOT_EMPTY`, `RECORDING_EMPTY`, `LOG_NOT_FOUND` | Files and recordings |
| `FILE_EXISTS`, `DIRECTORY_NOT_FOUND`, `WORLD_SAVE_FAILED` | Saving |
| `NOT_IMPLEMENTED` | This backend cannot do it |
| `INVALID_ARGUMENT`, `INVALID_EXPECT`, `INVALID_RUNS`, `INVALID_RESOLUTION`, `INVALID_PARAM_VALUE` | Bad input |

## Safety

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

## Troubleshooting

**The server does not connect.** Check `claude mcp list`, or `/mcp` in Claude Code.
If the environment is not installed, run `/gazebo-mcp:setup` (plugin) or
`./run_mcp.sh --setup` (clone). Running `./run_mcp.sh` in a terminal shows its error
message.

**`GAZEBO_NOT_RUNNING`.** Start a world with `world_start`, or
[start your own](#use-a-gazebo-you-started-yourself) with the same `GZ_PARTITION`.

**`WORLD_NOT_FOUND`.** Set `GAZEBO_WORLD_NAME` to one of `available_worlds`, or pass
`world` to the tool.

**`GZ_CLI_NOT_FOUND`.** The server runs without Gazebo. With pixi, use the `sim`
environment.

**`No module named 'rclpy'`.** ROS 2 is not sourced. Use `run_mcp.sh`, or source your
ROS 2 setup file before you start the client.

**Spawn, move or remove fails with `ROS_BRIDGE_UNAVAILABLE`.** The bridge is missing.
`world_start` starts one; for your own Gazebo see above.

**`actuate_*` fails.** See
[Actuation and safety limits](https://github.com/kvgork/gazebo-mcp/blob/main/docs/guides/actuation-safety.md).

## Documentation

- [Demos and tutorial](https://github.com/kvgork/gazebo-mcp/blob/main/demos/README.md)
- [Actuation and safety limits](https://github.com/kvgork/gazebo-mcp/blob/main/docs/guides/actuation-safety.md)
- [Legacy tools](https://github.com/kvgork/gazebo-mcp/blob/main/docs/legacy-tools.md)
- [Server: HTTP mode, internals, adding a tool](https://github.com/kvgork/gazebo-mcp/blob/main/src/gazebo_mcp/server/README.md)
- [Running the tests](https://github.com/kvgork/gazebo-mcp/blob/main/tests/README.md)
- [Changelog](https://github.com/kvgork/gazebo-mcp/blob/main/CHANGELOG.md) ·
  [Releasing](https://github.com/kvgork/gazebo-mcp/blob/main/RELEASING.md) ·
  [Remaining work](https://github.com/kvgork/gazebo-mcp/blob/main/docs/implementation/REMAINING_WORK.md)

## Development

```bash
pixi run -e dev test     # test suite; live tests are skipped
pixi run -e dev ruff check .
```

Pull requests are welcome: create a branch, add tests for your change, and make sure
both commands pass. Report problems in
[GitHub Issues](https://github.com/kvgork/gazebo-mcp/issues).

## License

MIT, see [LICENSE](https://github.com/kvgork/gazebo-mcp/blob/main/LICENSE).

## Citation

```bibtex
@software{gazebo_mcp,
  title  = {Gazebo MCP Server},
  author = {van Gorkom, Koen},
  year   = {2026},
  url    = {https://github.com/kvgork/gazebo-mcp}
}
```
