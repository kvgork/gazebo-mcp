# Gazebo MCP Server

Model Context Protocol (MCP) server for controlling Gazebo simulation from AI assistants.

## Overview

This MCP server exposes Gazebo control capabilities to Claude and other AI assistants, enabling:

- **Model Management**: Spawn, delete, list, and control models
- **Sensor Data**: Query and stream sensor readings (camera, lidar, IMU, GPS, etc.)
- **World Control**: Load worlds, query/set properties, manage physics
- **Simulation Control**: Pause, unpause, reset, control speed

**Key Features:**

- ✅ **Token Efficiency**: ResultFilter pattern achieves 95-99% token savings
- ✅ **Progressive Disclosure**: Summary by default, details on request
- ✅ **Agent-Friendly**: Clear errors with actionable suggestions
- ✅ **ROS2 Integration**: Full ROS2 Humble/Jazzy support
- ✅ **Explicit mock**: simulated data only with `GAZEBO_BACKEND=mock`

## Architecture

```
mcp/
├── server/
│   ├── server.py              # Main MCP server (stdio protocol)
│   ├── adapters/              # Tool adapters
│   │   ├── model_management_adapter.py
│   │   ├── sensor_tools_adapter.py
│   │   ├── world_tools_adapter.py
│   │   └── simulation_tools_adapter.py
│   └── schema/                # MCP tool schemas
└── README.md                  # This file
```

**Design Patterns:**

- **MCP Protocol**: JSON-RPC 2.0 over stdio
- **ResultFilter**: Local data filtering for token efficiency
- **Lazy Initialization**: On-demand ROS2 connection
- **Honest failures**: a structured error when Gazebo is unavailable

## Installation

### Prerequisites

1. **ROS2 Humble or Jazzy** with Gazebo Harmonic:
   ```bash
   # Source ROS2:
   source /opt/ros/humble/setup.bash  # or jazzy
   ```

2. **Python 3.10+** with dependencies:
   ```bash
   cd <path_to_gazebo_mcp_package>
   pip install -r requirements.txt
   ```

3. **Gazebo MCP package** (build if needed):
   ```bash
   cd <path_to_gazebo_mcp_package>
   colcon build
   source install/setup.bash
   ```

### Running the Server

```bash
gazebo-mcp-server            # stdio (default), what an MCP client spawns
gazebo-mcp-server --http     # Streamable HTTP on 127.0.0.1:8931, no authentication
```

Set `GAZEBO_BACKEND=mock` to run without ROS2 or Gazebo.

## Tool Surface

The server offers 30 lean tools by default over stdio (`gazebo-mcp-server`), and
25 over HTTP (`--http`).

| Transport | Default | `GAZEBO_MCP_ALLOW_LIFECYCLE=1` | plus `GAZEBO_LEGACY_TOOLS=1` | plus `GAZEBO_SIM_TOOLS=1` |
|-----------|---------|--------------------------------|------------------------------|---------------------------|
| stdio     | 30      | 30 (always has lifecycle)      | 99                           | +5                        |
| `--http`  | 25      | 30                             | 94 (99 with lifecycle)       | +5                        |

| Group    | Tools |
|----------|-------|
| world    | `world_step`, `world_step_observe`, `world_run_batch`, `world_pause`, `world_resume`, `world_reset`, `world_get_stats`, `world_set_physics`, `world_seed` |
| scene    | `scene_spawn`, `scene_get_state`, `scene_set_state`, `scene_remove`, `scene_list_models`, `scene_get_contacts` |
| actuate  | `actuate_wrench`, `actuate_clear_wrench`, `actuate_joint`, `actuate_joint_trajectory` |
| sensor   | `sensor_list`, `sensor_snapshot`, `sensor_camera_image` |
| param    | `param_list`, `param_get`, `param_set` |
| lifecycle | `world_start`, `world_stop`, `world_save`, `world_validate`, `world_replay` |

The lifecycle tools start processes and write files. The HTTP transport has no
authentication, so it leaves them out unless `GAZEBO_MCP_ALLOW_LIFECYCLE=1`.

`GAZEBO_LEGACY_TOOLS=1` adds the 69 `gazebo_*` tools. Those whose description
starts with `MOCK-ONLY` return `NOT_IMPLEMENTED` on a real backend.

`world_reset` and `world_run_batch` ask for `confirm_unmanaged=true` before they
reset a real world this server did not start.

## Usage Examples

These use the legacy tools (`GAZEBO_LEGACY_TOOLS=1`).

### Example 1: List and Spawn Models

```python
# List all models:
result = gazebo_list_models()
# Returns filtered data with filter examples

# Get summary only (token efficient):
result = gazebo_list_models(response_format="summary")
# Returns: {"total_models": 5, "model_names": ["robot1", "box1", ...]}

# Spawn a box:
result = gazebo_spawn_model(
    model_name="my_box",
    model_file="/path/to/box.sdf",
    pose={
        "position": {"x": 1.0, "y": 2.0, "z": 0.5},
        "orientation": {"roll": 0, "pitch": 0, "yaw": 0}
    }
)
```

### Example 2: Query Sensor Data

```python
# List all cameras:
result = gazebo_list_sensors(sensor_type="camera")

# Get camera image:
result = gazebo_get_sensor_data("front_camera")
# Returns: {"width": 640, "height": 480, "format": "rgb8", "image_data": "..."}

# Subscribe to lidar stream:
result = gazebo_subscribe_sensor_stream("lidar1", "/scan")
# Then get latest data:
result = gazebo_get_sensor_data("lidar1")
```

### Example 3: Control Simulation

```python
# Pause simulation:
result = gazebo_pause_simulation()

# Inspect model state:
result = gazebo_get_model_state("robot1")

# Move model:
result = gazebo_set_model_state(
    "robot1",
    pose={"position": {"x": 5, "y": 0, "z": 0}}
)

# Resume simulation:
result = gazebo_unpause_simulation()

# Check status:
result = gazebo_get_simulation_status()
```

### Example 4: ResultFilter Pattern (Token Efficiency)

```python
# When you get filtered data, you can use ResultFilter locally:
from skills.common.filters import ResultFilter

# Get all models (could be 100+ models):
result = gazebo_list_models()
all_models = result["data"]["models"]

# Filter locally (doesn't pass through model again!):
robots = ResultFilter.search(all_models, "robot", ["name", "type"])
top_5_high = ResultFilter.top_n_by_field(robots, "position.z", 5)

# 95-99% token savings!
```

## Response Format

All tools return `OperationResult` formatted as MCP response:

```json
{
  "content": [{
    "type": "text",
    "text": {
      "success": true,
      "data": { ... },
      "error": null,
      "error_code": null,
      "suggestions": null
    }
  }],
  "isError": false
}
```

**Success Response:**
```json
{
  "success": true,
  "data": {
    "model": "robot1",
    "pose": {...},
    "twist": {...}
  },
  "error": null,
  "error_code": null,
  "suggestions": null
}
```

**Error Response:**
```json
{
  "success": false,
  "data": null,
  "error": "Model 'robot1' not found",
  "error_code": "MODEL_NOT_FOUND",
  "suggestions": [
    "Check model name spelling",
    "Use list_models() to see available models",
    "Verify Gazebo is running"
  ]
}
```

## Development

### Running Tests

```bash
# Unit tests (no ROS2 required):
pytest tests/test_utils.py -v

# Integration tests (ROS2 required):
source /opt/ros/humble/setup.bash
pytest tests/test_integration.py -v --with-ros2

# Full tests (Gazebo required):
# Terminal 1:
ros2 launch gazebo_ros gazebo.launch.py

# Terminal 2:
pytest tests/test_integration.py -v --with-gazebo
```

### Adding New Tools

1. **Add function to tool module** (e.g., `src/gazebo_mcp/tools/model_management.py`)
2. **Create MCP adapter** in `mcp/server/adapters/`
3. **Update adapter's `get_tools()`** to include new tool
4. **Test the tool** with server

Example adapter:

```python
MCPTool(
    name="gazebo_my_new_tool",
    description="Tool description with examples",
    parameters={
        "properties": {
            "param1": {
                "type": "string",
                "description": "Parameter description"
            }
        },
        "required": ["param1"]
    },
    handler=my_tool_module.my_function
)
```

## Troubleshooting

### Server won't start

**Error**: `ModuleNotFoundError: No module named 'rclpy'`

**Solution**: Source ROS2:
```bash
source /opt/ros/humble/setup.bash
```

### Connection errors

**Error**: `ROS2NotConnectedError`

**Solution**: Check ROS2 daemon is running:
```bash
ros2 daemon status
# If not running:
ros2 daemon start
```

### Gazebo not available

Lean tools return a structured error (for example `GAZEBO_NOT_RUNNING` or
`ROS2_NOT_CONNECTED`). Mock data is served only with `GAZEBO_BACKEND=mock`.
Start a world with `world_start`, or start Gazebo yourself.

### Performance issues

**Problem**: Slow responses with large datasets

**Solution**: Use `response_format="summary"` or ResultFilter pattern:
```python
# Instead of:
result = gazebo_list_models()  # Returns all 1000 models

# Use:
result = gazebo_list_models(response_format="summary")  # Returns counts only

# Or filter locally:
all_models = gazebo_list_models()["data"]["models"]
filtered = ResultFilter.search(all_models, "keyword", ["name"])
```

## Performance

**Token Efficiency:**
- Without ResultFilter: 50,000+ tokens (1000 models)
- With summary format: ~500 tokens (95% savings)
- With local filtering: ~2,000 tokens (95%+ savings)

**Response Times:**
- Model operations: < 100ms
- Sensor queries: < 200ms (depends on topic frequency)
- Simulation control: < 50ms
- World queries: < 100ms

## Security

**What the server can do:**
- The lifecycle tools start Gazebo processes and write world and recording files
  with the server user's permissions; there is no path restriction
- The HTTP transport has no authentication: keep it on loopback
- ROS2 domain isolation (set `ROS_DOMAIN_ID`)

**Best Practices:**
1. Run server with minimal privileges
2. Use dedicated ROS2 domain for MCP operations
3. Review the file paths an agent asks to write
4. Monitor server logs for suspicious activity

## References

- **MCP Specification**: https://modelcontextprotocol.io/
- **Gazebo Harmonic**: https://gazebosim.org/
- **ROS2 Humble**: https://docs.ros.org/en/humble/
- **Anthropic Best Practices**: See `CLAUDE.md` in project root

## License

Same as parent project (see root LICENSE file).

## Contributing

See main project README for contribution guidelines.

## Support

For issues with:
- **MCP server**: Check this README and server logs
- **ROS2 integration**: See `tests/README.md`
- **Tool behavior**: See individual tool module documentation
- **General questions**: See main project README
