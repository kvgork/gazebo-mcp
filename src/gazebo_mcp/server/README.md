# Gazebo MCP Server

The MCP server of `gazebo_mcp`: one FastMCP app, over stdio or Streamable HTTP.
For installation, environment variables, error codes and safety notes, see the
[project README](../../../README.md).

## Layout

```
src/gazebo_mcp/
├── fastmcp_server.py      # command line: --stdio (default), --http, --host, --port
├── server/
│   ├── app.py             # build_app(): the lean tools and their descriptions
│   ├── legacy_mount.py    # mounts the legacy tools when GAZEBO_LEGACY_TOOLS=1
│   ├── registry.py        # list of the legacy tools
│   ├── mcp_tool.py        # MCPTool descriptor of a legacy tool
│   ├── adapters/          # legacy tool definitions, one file per domain
│   ├── session.py         # GazeboSession: one bridge per HTTP session
│   └── resources/         # gz://sensor/{name}
├── tools/                 # tool implementations, returning OperationResult
└── bridge/                # ROS2 bridge, backend adapters, gz CLI, Gazebo process
```

## Running

```bash
gazebo-mcp-server            # stdio (default), what an MCP client spawns
```

`python -m gazebo_mcp` is equivalent. Set `GAZEBO_BACKEND=mock` to run without ROS2
or Gazebo.

## HTTP Mode

```bash
gazebo-mcp-server --http     # Streamable HTTP on 127.0.0.1:8931, no authentication
```

`--host` and `--port` change the address. There is **no authentication**: keep the
server on `127.0.0.1` or put authentication in front of it. Only `Host` headers that
name localhost are accepted. Add others with `GAZEBO_MCP_ALLOWED_HOSTS`, comma
separated. A name without a port allows any port. This check is not authentication.

Each `Mcp-Session-Id` has its own bridge and sensor subscriptions. A managed Gazebo
is shared: one at a time per server.

The lifecycle tools start processes and write files, so HTTP leaves them out unless
`GAZEBO_MCP_ALLOW_LIFECYCLE=1`.

## Tool Surface

The server offers 30 lean tools over stdio and 25 over HTTP.
`GAZEBO_LEGACY_TOOLS=1` adds 69 `gazebo_*` tools and `GAZEBO_SIM_TOOLS=1` adds 5
`sim_*` tools. See the lists in the [project README](../../../README.md#tools) and
[legacy tools](../../../docs/legacy-tools.md).

`world_reset` and `world_run_batch` ask for `confirm_unmanaged=true` before they
touch a real world this server did not start. `sim_reset` and
`gazebo_reset_simulation` do not ask.

## Responses

A tool result is an `OperationResult`:

```json
{
  "success": false,
  "data": null,
  "error": "model 'box' not found in world 'empty'",
  "error_code": "MODEL_NOT_FOUND",
  "suggestions": ["List the models with scene_list_models"]
}
```

Check `success`, then `error_code`. In `data`, `null` means unknown.
`sensor_camera_image` returns an image block and the frame's metadata instead when
it succeeds.

## The Managed Gazebo

`world_start` and `world_replay` run Gazebo under a supervisor process
(`bridge/gz_supervisor.py`). The supervisor stops it when the server goes away for
any reason. One managed world runs at a time. Closing an HTTP session does not stop
it.

## How Gazebo Behaves

Things the bridge code has to work around. Items 1 to 6 and 9 were measured on
gz sim 8.10 (December 2026).

1. `reset {all: true}` also unpauses the world unless the same request has
   `pause: true`, and it removes models spawned at runtime.
2. `multi_step` returns at once; the steps then run at about real time. That is why a
   step polls until it is done.
3. Sensor topics publish only while sim time advances. A camera on a paused world
   gives an old frame or none.
4. A stats read of a paused world has no step size and no real-time factor.
5. Under pixi a recording stays 0 bytes unless `GZ_TRANSPORT_LOG_SQL_PATH` is set. A
   replayed world is named `default`.
6. `PR_SET_PDEATHSIG` set from a worker thread fires when that thread ends, and
   `atexit` does not run on SIGTERM. That is why a supervisor with a stdin pipe stops
   Gazebo.
7. Design rule, not a measurement: load plugins at world start. Adding them to a
   running world is untested here.
8. `parameter_bridge` topic arguments are `topic@ROS_type`, then `[` (Gazebo to ROS),
   `]` (ROS to Gazebo) or `@` (both), then the gz type. One malformed argument makes
   it exit and bridge nothing. It also empties the frame names of `Pose_V`, so poses
   are read with `gz`. (Noted July 2026.)
9. One `gz` call in about 200 to 1000 gets no answer although Gazebo is healthy, also
   when its traffic stays on the loopback interface. World, scene, pose and topic
   reads are asked again once; sensor samples, camera frames and `gz param` are not. A
   step is only sent again when the iterations have not moved. If the first request
   was merely late, both run, and the result normally
   reports the extra steps as `overshoot`.
10. The `sim_interfaces` backend needs `ros2 launch ros_gz_sim gz_server.launch.py
    world_sdf_file:=/path/to/world.sdf use_composition:=True create_own_container:=True`.
    While paused, it applies spawn, set and delete commands only at the next step.
    (Run live July 2026.)

## Adding a Tool

1. Write an `async` function in `tools/` that returns an `OperationResult`. Report
   failures with `tools/_errors.fail`; never invent a value.
2. Wrap it in `server/app.py` with `@mcp.tool(...)`. The docstring and annotations
   are all an agent sees.
3. Add the name to `LEAN_TOOL_NAMES` and update the surface tests in
   `tests/integration/test_v040_surface.py`.
4. Update the number of tools in `scripts/wheel_smoke.py`, in
   `tests/unit/test_release_review_fixes.py` and in `README.md`.

## Tests

See [`tests/README.md`](../../../tests/README.md).
