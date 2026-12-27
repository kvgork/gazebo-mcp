# Gazebo MCP Server Setup for Claude Code

This guide will help you set up the Gazebo MCP server to work with Claude Code.

## Launcher

`run_mcp.sh` runs the server in this repository's pixi `sim` environment, which
contains ROS2 Jazzy and Gazebo. With pixi installed you need nothing from the
prerequisites below. Install the environment once, before your client starts the
server:

```bash
pixi install -e sim
```

Set `GAZEBO_MCP_PIXI_ENV` to use another environment. The default environment has
no `gz` command, so the modern backend cannot step, read or start worlds there.
Without pixi, the launcher sources a system ROS2 and uses the installed package.

## 📋 Prerequisites without pixi

### 1. Install ROS2 Humble

```bash
# Add ROS2 repository
sudo apt update
sudo apt install -y software-properties-common
sudo add-apt-repository universe

# Add ROS2 GPG key
sudo apt update && sudo apt install -y curl
sudo curl -sSL https://raw.githubusercontent.com/ros/rosdistro/master/ros.key -o /usr/share/keyrings/ros-archive-keyring.gpg

# Add ROS2 repository
echo "deb [arch=$(dpkg --print-architecture) signed-by=/usr/share/keyrings/ros-archive-keyring.gpg] http://packages.ros.org/ros2/ubuntu $(. /etc/os-release && echo $UBUNTU_CODENAME) main" | sudo tee /etc/apt/sources.list.d/ros2.list > /dev/null

# Install ROS2 Humble Desktop
sudo apt update
sudo apt install -y ros-humble-desktop

# Install Gazebo packages
sudo apt install -y ros-humble-gazebo-ros-pkgs ros-humble-ros-gz-bridge ros-humble-ros-gz-interfaces

# Install Gazebo Harmonic (Modern Gazebo)
sudo apt install -y gz-harmonic
```

### 2. Source ROS2 Environment

Add to your `~/.bashrc`:

```bash
source /opt/ros/humble/setup.bash
```

Then reload:

```bash
source ~/.bashrc
```

## 🚀 Using the MCP Server with Claude Code

### Step 1: Register the MCP Server

The `.mcp.json` in the repository root is the **plugin** manifest: its command is
`${CLAUDE_PLUGIN_ROOT}/run_mcp.sh`, and that variable is only set when Claude Code
loads this repo as a plugin. Do **not** rely on project-scope auto-detection of
that file — outside the plugin path the variable is undefined.

Register it explicitly instead, with an absolute path:

```bash
claude mcp add gazebo -- /absolute/path/to/gazebo-mcp/run_mcp.sh
```

Or install it as a plugin, in which case no manual registration is needed:

```
/plugin marketplace add kvgork/gazebo-mcp
/plugin install gazebo-mcp@gazebo-mcp
/gazebo-mcp:setup
```

The setup command downloads the simulator environment once (about 1 GB) into the
plugin's data folder. Afterwards, open `/mcp` and reconnect `gazebo`.

Either way, confirm it is registered:

```bash
# List all MCP servers
claude mcp list
```

### Step 2: Check MCP Status in Claude Code

In your Claude Code conversation, type:

```
/mcp
```

This will show you the status of all MCP servers, including the Gazebo server.

### Step 3: Start Using Gazebo Tools

With a world started (`world_start`) or your own Gazebo running, you can use the tools through Claude Code:

**Example queries you can ask me:**

- "List all models in the Gazebo simulation"
- "Spawn a box at position (1, 2, 0.5)"
- "Get the current state of the robot"
- "Pause the simulation"
- "List all available sensors"

## 🛠️ Available MCP Tools

30 lean tools by default (25 over HTTP): `world_*`, `scene_*`, `sensor_*`,
`param_*` and `actuate_*`. The 69 legacy `gazebo_*` tools need
`GAZEBO_LEGACY_TOOLS=1`; 46 of them return `NOT_IMPLEMENTED` on a real backend.
See the [README](README.md#available-mcp-tools).

## ⚙️ Environment Variables

| Variable | Effect |
|----------|--------|
| `GAZEBO_BACKEND` | `modern` (default), `classic`, `sim_interfaces`, `auto` or `mock`. `auto` never picks mock |
| `GAZEBO_WORLD_NAME` | World used when a tool gets none and the server started none (default `empty`) |
| `GAZEBO_LEGACY_TOOLS` | `1` registers the 69 legacy tools |
| `GAZEBO_SIM_TOOLS` | `1` registers the 5 `sim_*` shims |
| `GAZEBO_MCP_ALLOW_LIFECYCLE` | `1` registers `world_start`, `world_stop`, `world_save`, `world_validate`, `world_replay` over HTTP |
| `GAZEBO_MCP_ALLOWED_HOSTS` | Extra `Host` header values accepted over HTTP, comma separated |
| `GAZEBO_MCP_PIXI_ENV` | pixi environment used by `run_mcp.sh` (default `sim`) |
| `GZ_PARTITION` | Recommended: set a unique value so the server only sees its own simulators |
| `GAZEBO_STRICT_BACKEND` | No effect; kept for compatibility |

HTTP (`--http`) has no login; keep it on `127.0.0.1`.

## 📥 Global installer

`./install_mcp_global.sh` registers the server with the modern backend, also when
ROS2 is missing; the simulator tools then return errors. Pass `--mock` to register
the mock backend instead.

## 🧪 Testing the Setup

### Option 1: Test with Mock Mode (No Gazebo Required)

```bash
GAZEBO_BACKEND=mock pixi run serve
```

It returns made-up data but verifies that the server works.

### Option 2: Test with Actual Gazebo

Ask for `world_start` with the path of a world file. The server starts Gazebo and
the bridge for spawning, moving and removing models.

To use a Gazebo you start yourself, give it and the server the same `GZ_PARTITION`
and set `GAZEBO_WORLD_NAME` to the world's name:

**Terminal 1: Start Gazebo**
```bash
gz sim -s -r /usr/share/gz/gz-sim8/worlds/empty.sdf
```

**Terminal 2: Start ROS Bridge**
```bash
source /opt/ros/humble/setup.bash
ros2 run ros_gz_bridge parameter_bridge \
  "/world/empty/create@ros_gz_interfaces/srv/SpawnEntity" \
  "/world/empty/remove@ros_gz_interfaces/srv/DeleteEntity" \
  "/world/empty/set_pose@ros_gz_interfaces/srv/SetEntityPose"
```

## 🐛 Troubleshooting

### MCP Server Not Showing Up

**Check 1**: Verify you're in the correct directory
```bash
cd <path_to_gazebo_mcp_package>
ls .mcp.json  # Should exist
```

**Check 2**: Restart Claude Code completely
```bash
# Exit Claude Code and restart
```

### ROS2 Import Errors

**Error**: `ModuleNotFoundError: No module named 'rclpy'`

**Solution**: Source ROS2 environment
```bash
source /opt/ros/humble/setup.bash
```

Make sure to restart Claude Code from a terminal that has ROS2 sourced.

### Gazebo Not Available

Tools return `GAZEBO_NOT_RUNNING`. Start a world with `world_start` or start
Gazebo yourself. Mock data is served only with `GAZEBO_BACKEND=mock`.

## 📚 Additional Resources

- **Demo Files**: See `demos/` directory for working examples
- **Test Results**: See `demos/TEST_RESULTS.md` for validation
- **API Documentation**: See `docs/API.md` for tool details
- **MCP Documentation**: https://code.claude.com/docs/en/mcp

## 🎯 Quick Start Checklist

- [ ] Install ROS2 Humble
- [ ] Install Gazebo Harmonic
- [ ] Source ROS2 in `~/.bashrc`
- [ ] Restart Claude Code
- [ ] Type `/mcp` in Claude Code to verify
- [ ] Start a world (`world_start`) or your own Gazebo
- [ ] Ask me to list models or spawn objects!

## 🎉 You're Ready!

After restarting Claude Code, you can control Gazebo simulations through natural language! Just ask me to perform any Gazebo operation and I'll use the MCP tools automatically.
