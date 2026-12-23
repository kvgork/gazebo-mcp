"""
Gazebo MCP Tools.

Tool modules that implement Gazebo simulation control:
- model_management: Spawn, delete, list, and manage models
- sensor_tools: Query and stream sensor data
- simulation_tools: Pause, reset, and control physics
- world_tools: Load, save, and configure worlds
- ros2_tools: ROS2 topic discovery, velocity publishing, TF lookups
- developer_tools: Debug markers, RViz, recording, snapshots, profiling
- multi_robot_tools: Fleet spawning, swarm behaviors, multi-robot coordination
- advanced_sensor_tools: Sensor fusion, visualization, processing, calibration
- slam_tools: SLAM mapping, localization, loop closure detection
- nav2_tools: Nav2 navigation, path planning, costmaps, waypoint missions

The default MCP surface is 30 lean tools:
- world: step, set_physics, seed, get_stats, pause, resume, reset (7)
- scene: spawn, get_state, set_state, remove, list_models, get_contacts (6)
- observe: step, observe and check in one call (1)
- batch: comparable batch runs (1)
- actuate: wrench, clear_wrench, joint, joint_trajectory (4)
- sensor: list, snapshot, camera_image (3)
- param: list, get, set (3)
- lifecycle: world start, stop, save, validate, replay (5)
The modules listed above these are the legacy tools, mounted only on request.
"""

from . import (
    actuate,
    advanced_sensor_tools,
    batch,
    developer_tools,
    model_management,
    multi_robot_tools,
    nav2_tools,
    observe,
    param,
    ros2_tools,
    scene,
    sensor,
    sensor_tools,
    simulation_tools,
    slam_tools,
    world,
    world_tools,
)

__all__ = [
    "model_management",
    "sensor_tools",
    "simulation_tools",
    "world_tools",
    "ros2_tools",
    "developer_tools",
    "multi_robot_tools",
    "advanced_sensor_tools",
    "slam_tools",
    "nav2_tools",
    "world",
    "scene",
    "actuate",
    "sensor",
    "param",
    "observe",
    "batch",
]
