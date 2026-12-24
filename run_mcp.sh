#!/usr/bin/env bash
# Portable launcher for the unified Gazebo MCP server (stdio).
#
# Used three ways:
#   1. directly:            ./run_mcp.sh
#   2. as the Claude Code plugin command (see .mcp.json), where it is invoked as
#      "${CLAUDE_PLUGIN_ROOT}/run_mcp.sh"
#   3. manually registered: claude mcp add gazebo -- /path/to/run_mcp.sh
#
# Resolution order: the repo's own pixi environment (the documented setup, which
# brings its own RoboStack ROS2) -> a system ROS2 install plus whatever Python
# already has gazebo_mcp installed.
#
# The pixi branch uses the `sim` environment, which brings the `gz` simulator CLI.
# Set GAZEBO_MCP_PIXI_ENV=default for a lighter environment without gz (use it with GAZEBO_BACKEND=mock).
set -euo pipefail

HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"

export PYTHONUNBUFFERED=1
export GAZEBO_BACKEND="${GAZEBO_BACKEND:-modern}"
export GAZEBO_WORLD_NAME="${GAZEBO_WORLD_NAME:-empty}"

# 1. Preferred: self-contained pixi workspace, no system ROS2 needed.
if command -v pixi >/dev/null 2>&1 && [ -f "$HERE/pixi.toml" ]; then
    exec pixi run --manifest-path "$HERE/pixi.toml" -e "${GAZEBO_MCP_PIXI_ENV:-sim}" python -m gazebo_mcp "$@"
fi

# 2. Fall back to a sourced system ROS2. Their setup scripts reference unset
#    variables, so relax `nounset` across the source only.
for _setup in /opt/ros/jazzy/setup.bash /opt/ros/humble/setup.bash; do
    if [ -f "$_setup" ]; then
        set +u
        # shellcheck disable=SC1090
        . "$_setup"
        set -u
        break
    fi
done

if command -v gazebo-mcp-server >/dev/null 2>&1; then
    exec gazebo-mcp-server "$@"
fi

exec python3 -m gazebo_mcp "$@"
