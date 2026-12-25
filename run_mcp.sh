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
#
# The first installation downloads about 1 GB, longer than MCP clients wait for a
# server, so it is a separate step: ./run_mcp.sh --setup
set -euo pipefail

HERE="$(cd -- "$(dirname -- "${BASH_SOURCE[0]}")" && pwd)"
PIXI_ENV="${GAZEBO_MCP_PIXI_ENV:-sim}"

export PYTHONUNBUFFERED=1
export GAZEBO_BACKEND="${GAZEBO_BACKEND:-modern}"
export GAZEBO_WORLD_NAME="${GAZEBO_WORLD_NAME:-empty}"

# Claude Code unpacks every plugin version into a new folder. The environment lives in
# the plugin's data folder instead, in a workspace that points at the current version.
WORKSPACE="$HERE"
if [ -n "${CLAUDE_PLUGIN_DATA:-}" ]; then
    WORKSPACE="$CLAUDE_PLUGIN_DATA/workspace"
fi

prepare_workspace() {
    [ "$WORKSPACE" != "$HERE" ] || return 0
    mkdir -p "$WORKSPACE"
    local name
    for name in pixi.toml pixi.lock; do
        if ! cmp -s "$HERE/$name" "$WORKSPACE/$name"; then
            cp "$HERE/$name" "$WORKSPACE/$name.$$"
            mv -f "$WORKSPACE/$name.$$" "$WORKSPACE/$name"
        fi
    done
    for name in pyproject.toml README.md LICENSE src scripts; do
        ln -sfn "$HERE/$name" "$WORKSPACE/$name"
    done
    # The editable install may still name the previous version's folder.
    export PYTHONPATH="$HERE/src${PYTHONPATH:+:$PYTHONPATH}"
}

if [ "${1:-}" = "--setup" ]; then
    if ! command -v pixi >/dev/null 2>&1; then
        echo "gazebo-mcp: pixi is not installed. See https://pixi.sh, then run this again." >&2
        exit 1
    fi
    prepare_workspace
    pixi install --frozen --manifest-path "$WORKSPACE/pixi.toml" -e "$PIXI_ENV"
    echo "gazebo-mcp: environment '$PIXI_ENV' is ready. In Claude Code, open /mcp and reconnect the gazebo server."
    exit 0
fi

# 1. Preferred: self-contained pixi workspace, no system ROS2 needed.
if command -v pixi >/dev/null 2>&1 && [ -f "$HERE/pixi.toml" ]; then
    # pixi writes this file last, so an interrupted installation does not count.
    if [ ! -f "$WORKSPACE/.pixi/envs/$PIXI_ENV/conda-meta/pixi" ]; then
        setup="$(printf '%q' "$HERE/run_mcp.sh") --setup"
        [ "$WORKSPACE" = "$HERE" ] || setup="CLAUDE_PLUGIN_DATA=$(printf '%q' "$CLAUDE_PLUGIN_DATA") $setup"
        [ "$WORKSPACE" = "$HERE" ] || setup="/gazebo-mcp:setup in Claude Code, or in a terminal: $setup"
        echo "gazebo-mcp: the '$PIXI_ENV' environment is not installed yet (about 1 GB to download). Run once, then reconnect the server: $setup" >&2
        exit 1
    fi
    prepare_workspace
    exec pixi run --frozen --manifest-path "$WORKSPACE/pixi.toml" -e "$PIXI_ENV" python -m gazebo_mcp "$@"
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
