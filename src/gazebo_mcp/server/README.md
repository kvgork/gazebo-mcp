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
gazebo-mcp-server --http     # Streamable HTTP on 127.0.0.1:8931, no authentication
```

`python -m gazebo_mcp` is equivalent. Set `GAZEBO_BACKEND=mock` to run without ROS2
or Gazebo.

Over HTTP only `Host` headers that name localhost are accepted. Add others with
`GAZEBO_MCP_ALLOWED_HOSTS`, comma separated. A name without a port allows any
port. This check is not authentication.

## Tool Surface

The server offers 30 lean tools by default over stdio (`gazebo-mcp-server`), and
25 over HTTP (`--http`).

| Transport | Default | `GAZEBO_MCP_ALLOW_LIFECYCLE=1` | plus `GAZEBO_LEGACY_TOOLS=1` | plus `GAZEBO_SIM_TOOLS=1` |
|-----------|---------|--------------------------------|------------------------------|---------------------------|
| stdio     | 30      | 30 (always has lifecycle)      | 99                           | +5                        |
| `--http`  | 25      | 30                             | 94 (99 with lifecycle)       | +5                        |

| Group     | Tools |
|-----------|-------|
| world     | `world_step`, `world_step_observe`, `world_run_batch`, `world_pause`, `world_resume`, `world_reset`, `world_get_stats`, `world_set_physics`, `world_seed` |
| scene     | `scene_spawn`, `scene_get_state`, `scene_set_state`, `scene_remove`, `scene_list_models`, `scene_get_contacts` |
| actuate   | `actuate_wrench`, `actuate_clear_wrench`, `actuate_joint`, `actuate_joint_trajectory` |
| sensor    | `sensor_list`, `sensor_snapshot`, `sensor_camera_image` |
| param     | `param_list`, `param_get`, `param_set` |
| lifecycle | `world_start`, `world_stop`, `world_save`, `world_validate`, `world_replay` |
| sim (opt-in) | `sim_spawn`, `sim_delete`, `sim_reset`, `sim_step`, `sim_get_features` |

The lifecycle tools start processes and write files. The HTTP transport has no
authentication, so it leaves them out unless `GAZEBO_MCP_ALLOW_LIFECYCLE=1`.

`GAZEBO_LEGACY_TOOLS=1` adds the 69 `gazebo_*` tools. Those whose description
starts with `MOCK-ONLY` return `NOT_IMPLEMENTED` on a real backend.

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

## Adding a Tool

1. Write an `async` function in `tools/` that returns an `OperationResult`. Report
   failures with `tools/_errors.fail`; never invent a value.
2. Wrap it in `server/app.py` with `@mcp.tool(...)`. The docstring and annotations
   are all an agent sees.
3. Add the name to `LEAN_TOOL_NAMES` and update the surface tests in
   `tests/integration/test_v040_surface.py`.

## Tests

See [`tests/README.md`](../../../tests/README.md).
