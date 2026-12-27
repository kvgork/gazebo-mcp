"""
Gazebo MCP Server - ROS2 Model Context Protocol Server for Gazebo Simulation

This package provides an MCP server that enables AI assistants to control
and manipulate Gazebo simulations through ROS2 interfaces.

Features:
- Start, stop, step, pause and reset simulated worlds
- Spawn, move, remove and observe models
- Read sensors, camera images and contacts
- Apply forces and drive joints
"""

from importlib.metadata import PackageNotFoundError
from importlib.metadata import version as _pkg_version

try:
    __version__ = _pkg_version("gazebo-mcp")
except PackageNotFoundError:
    __version__ = "0.0.0+unknown"

__license__ = "MIT"
