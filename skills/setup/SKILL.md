---
name: setup
description: Install the Gazebo and ROS2 environment that the gazebo MCP server needs. Use when the gazebo server fails to connect right after the plugin was installed, or reports that its environment is not installed.
---

Install the environment of the gazebo MCP server. It downloads about 1 GB and takes
about 4.5 GB of disk space in the plugin's data folder. Later plugin versions reuse it.

1. Check that `pixi` is available with `pixi --version`. If it is not, point the user to
   https://pixi.sh and stop; do not install it for them.
2. Run this command in the background, because the download can take many minutes. It
   needs network access and writes outside the project folder:

   ```bash
   CLAUDE_PLUGIN_DATA="${CLAUDE_PLUGIN_DATA}" "${CLAUDE_PLUGIN_ROOT}/run_mcp.sh" --setup
   ```

3. If it fails, show the user its last lines. Running it again continues the installation.
4. When it reports that the environment is ready, ask the user to open `/mcp` and
   reconnect the gazebo server.
