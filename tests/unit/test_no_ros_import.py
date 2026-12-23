"""Mock mode must start and run with no ROS2 Python packages importable."""

import os
import subprocess
import sys
from pathlib import Path

SRC = Path(__file__).resolve().parents[2] / "src"

BLOCK = """
import sys
for name in (
    "rclpy", "geometry_msgs", "sensor_msgs", "std_msgs", "ros_gz_interfaces",
    "nav_msgs", "std_srvs", "tf2_ros", "tf2_msgs", "gazebo_msgs", "rosgraph_msgs",
    "trajectory_msgs", "simulation_interfaces",
):
    sys.modules[name] = None
"""


def _run_blocked(program: str) -> subprocess.CompletedProcess:
    env = {**os.environ, "GAZEBO_BACKEND": "mock"}
    env["PYTHONPATH"] = os.pathsep.join(filter(None, [str(SRC), env.get("PYTHONPATH")]))
    return subprocess.run(
        [sys.executable, "-c", BLOCK + program],
        env=env,
        capture_output=True,
        text=True,
        timeout=60,
    )


def test_server_builds_and_steps_without_ros():
    result = _run_blocked(
        """
import asyncio
from gazebo_mcp.server.app import build_app
from gazebo_mcp.tools.world import world_step

build_app()
outcome = asyncio.run(world_step(steps=1))
assert outcome.success, outcome.error
print("OK")
"""
    )
    assert result.returncode == 0, result.stderr
    assert "OK" in result.stdout


def test_mock_adapter_resolves_without_ros():
    result = _run_blocked(
        """
from gazebo_mcp.bridge.adapters import MockGazeboAdapter
print("OK", MockGazeboAdapter.__name__)
"""
    )
    assert result.returncode == 0, result.stderr
    assert "OK MockGazeboAdapter" in result.stdout
