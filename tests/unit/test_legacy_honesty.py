"""Legacy tools never present invented results as real ones (v0.4.0, item 5)."""

import inspect
from unittest.mock import MagicMock

import pytest

from gazebo_mcp.tools import (
    _honesty,
    advanced_sensor_tools,
    developer_tools,
    model_management,
    multi_robot_tools,
    nav2_tools,
    ros2_tools,
    sensor_tools,
    slam_tools,
    world_tools,
)
from gazebo_mcp.utils import OperationResult

MODULES = {
    m.__name__.rsplit(".", 1)[1]: m
    for m in (
        nav2_tools,
        slam_tools,
        multi_robot_tools,
        advanced_sensor_tools,
        developer_tools,
        world_tools,
        sensor_tools,
        ros2_tools,
        model_management,
    )
}


def _rows(module: str, decision: str, names: str) -> dict[tuple[str, str], str]:
    return {(module, name): decision for name in names.split()}


DECISIONS = {
    **_rows(
        "nav2_tools",
        "gated",
        "initialize_nav2 send_nav_goal cancel_nav_goal get_nav_status plan_path visualize_path "
        "create_occupancy_map update_costmap follow_waypoints plan_coverage_path",
    ),
    **_rows(
        "slam_tools",
        "gated",
        "start_slam save_slam_map load_slam_map localize_robot get_localization_quality "
        "detect_loop_closure",
    ),
    **_rows(
        "multi_robot_tools",
        "gated",
        "spawn_robot_fleet get_fleet_status send_fleet_command apply_swarm_behavior "
        "visualize_robot_network enable_multi_robot_collision_avoidance",
    ),
    **_rows(
        "advanced_sensor_tools",
        "gated",
        "fuse_sensor_data visualize_sensor_data process_sensor_data calibrate_sensor "
        "monitor_sensor_health record_sensor_stream detect_objects_in_view segment_camera_image",
    ),
    **_rows(
        "developer_tools",
        "gated",
        "add_debug_marker highlight_model start_recording stop_recording playback_recording "
        "save_snapshot restore_snapshot profile_simulation identify_bottlenecks",
    ),
    **_rows("developer_tools", "real", "clear_debug_markers"),
    **_rows("developer_tools", "instructions", "launch_rviz add_rviz_visualization"),
    **_rows(
        "world_tools",
        "gated",
        "save_world get_world_properties set_world_property set_gravity",
    ),
    **_rows("world_tools", "instructions", "load_world"),
    **_rows("sensor_tools", "gated", "list_sensors get_sensor_data"),
    **_rows("sensor_tools", "unavailable", "subscribe_sensor_stream"),
    **_rows(
        "ros2_tools",
        "unavailable",
        "list_topics get_topic_info publish_twist get_transform get_joint_states",
    ),
    **_rows(
        "model_management",
        "unavailable",
        "list_models spawn_model spawn_sdf delete_model get_model_state set_model_state "
        "apply_force",
    ),
}

GATED_ROWS = sorted(k for k, v in DECISIONS.items() if v == "gated")
UNAVAILABLE_ROWS = sorted(k for k, v in DECISIONS.items() if v == "unavailable")

VALID_ARGS = {
    "subscribe_sensor_stream": {"sensor_name": "lidar_front", "topic_name": "/scan"},
    "list_topics": {},
    "get_topic_info": {"topic_name": "/scan"},
    "publish_twist": {},
    "get_transform": {"target_frame": "map", "source_frame": "base_link"},
    "get_joint_states": {},
    "list_models": {},
    "spawn_model": {"model_name": "box_1"},
    "spawn_sdf": {"entity_name": "box_1", "sdf_xml": "<sdf/>"},
    "delete_model": {"model_name": "box_1"},
    "get_model_state": {"model_name": "box_1"},
    "set_model_state": {"model_name": "box_1", "pose": {"position": {"x": 0, "y": 0, "z": 0}}},
    "apply_force": {"model_name": "box_1", "force": {"x": 1.0}},
}


def _fail_get_bridge():
    raise AssertionError("get_bridge must not be reached")


def test_decisions_cover_every_public_function():
    public = {
        (module_name, name)
        for module_name, module in MODULES.items()
        for name, fn in inspect.getmembers(module, inspect.isfunction)
        if not name.startswith("_") and fn.__module__ == module.__name__
    }
    assert set(DECISIONS) == public
    assert len(DECISIONS) == 62


def test_gated_registry_matches_decisions():
    gated = {
        (full_name.rsplit(".", 1)[1], name)
        for full_name, names in _honesty.GATED.items()
        if full_name.rsplit(".", 1)[1] in MODULES
        for name in names
    }
    assert gated == set(GATED_ROWS)


@pytest.mark.parametrize(("module_name", "name"), GATED_ROWS)
def test_gated_returns_not_implemented_on_real_backend(monkeypatch, module_name, name):
    module = MODULES[module_name]
    monkeypatch.setenv("GAZEBO_BACKEND", "modern")
    if hasattr(module, "get_bridge"):
        monkeypatch.setattr(module, "get_bridge", _fail_get_bridge)

    result = getattr(module, name)()

    assert result.success is False
    assert result.error_code == "NOT_IMPLEMENTED"
    assert result.data is None
    assert name in result.error


@pytest.mark.parametrize(("module_name", "name"), UNAVAILABLE_ROWS)
def test_unavailable_branch(monkeypatch, module_name, name):
    module = MODULES[module_name]
    monkeypatch.setattr(module, "use_real_gazebo", lambda: False)
    fn = getattr(module, name)

    monkeypatch.setenv("GAZEBO_BACKEND", "modern")
    real = fn(**VALID_ARGS[name])
    assert real.success is False
    assert real.error_code == "GAZEBO_NOT_RUNNING"

    monkeypatch.setenv("GAZEBO_BACKEND", "mock")
    mock = fn(**VALID_ARGS[name])
    assert mock.success is True
    assert mock.data["mock"] is True
    assert mock.data["backend"] == "mock"


@pytest.mark.parametrize(
    ("module_name", "name", "kwargs"),
    [
        ("nav2_tools", "get_nav_status", {}),
        ("slam_tools", "get_localization_quality", {}),
        ("multi_robot_tools", "spawn_robot_fleet", {"robot_type": "turtlebot3", "count": 2}),
        ("advanced_sensor_tools", "monitor_sensor_health", {}),
        ("developer_tools", "identify_bottlenecks", {}),
        ("world_tools", "get_world_properties", {}),
        ("sensor_tools", "list_sensors", {}),
    ],
)
def test_gated_result_is_labelled_on_mock(module_name, name, kwargs):
    result = getattr(MODULES[module_name], name)(**kwargs)

    assert result.success is True, result.error
    assert result.data["mock"] is True
    assert result.data["backend"] == "mock"


def test_label_keeps_a_tools_own_backend_field():
    result = slam_tools.start_slam(backend="cartographer")

    assert result.data["mock"] is True
    assert result.data["backend"] == "cartographer"


def test_bridge_branch_is_labelled_on_mock():
    """On mock the "real" branch runs against the mock adapter; label that too."""
    result = model_management.list_models()

    assert result.success is True, result.error
    assert result.data["mock"] is True


def test_bridge_result_is_not_labelled_on_real_backend(monkeypatch):
    bridge = MagicMock()
    bridge.node.get_topic_names_and_types.return_value = []
    monkeypatch.setenv("GAZEBO_BACKEND", "modern")
    monkeypatch.setattr(ros2_tools, "use_real_gazebo", lambda: True)
    monkeypatch.setattr(ros2_tools, "get_bridge", lambda: bridge)

    result = ros2_tools.list_topics()

    assert result.success is True
    assert "mock" not in result.data


def test_omitted_world_is_left_to_the_bridge(monkeypatch):
    bridge = MagicMock()
    bridge.world = "warehouse"
    monkeypatch.setattr(model_management, "use_real_gazebo", lambda: True)
    monkeypatch.setattr(model_management, "get_bridge", lambda: bridge)

    model_management.delete_model("box_1")
    applied = model_management.apply_force("box_1", force={"x": 1.0})

    assert bridge.delete_entity.call_args.kwargs["world"] is None
    assert bridge.apply_wrench.call_args.kwargs["world"] is None
    assert applied.data["world"] == "warehouse"


def test_label_does_not_change_the_cached_payload():
    cached = {"type": "lidar"}
    result = _honesty.label_mock(OperationResult(success=True, data=cached))

    assert result.data["mock"] is True
    assert cached == {"type": "lidar"}


def test_registry_handler_returns_not_implemented(monkeypatch):
    from gazebo_mcp.server.registry import build_registry

    monkeypatch.setenv("GAZEBO_BACKEND", "modern")
    _, handlers = build_registry()

    assert handlers["gazebo_get_nav_status"]().error_code == "NOT_IMPLEMENTED"
