"""
ROS2 connections with a real rclpy: one client must not break another.

Skipped where rclpy is missing; run with ``pixi run -e full``. No Gazebo: the
conftest hides ``gz``, and no service is called.
"""

import asyncio
import subprocess
import sys
import threading

import pytest

rclpy = pytest.importorskip("rclpy")

from std_msgs.msg import String  # noqa: E402

from gazebo_mcp.bridge.connection_manager import ConnectionManager  # noqa: E402
from gazebo_mcp.server.session import GazeboSession  # noqa: E402
from gazebo_mcp.tools import _bridge_helper  # noqa: E402


def _manager(name):
    return ConnectionManager(node_name=name, health_check_interval=0)


def _usable(node):
    publisher = node.create_publisher(String, "v040_probe", 1)
    publisher.publish(String(data="x"))
    node.destroy_publisher(publisher)


def test_disconnecting_one_manager_leaves_the_others_working():
    first, second = _manager("v040_a"), _manager("v040_b")
    first.connect()
    second.connect()
    try:
        first.disconnect()
        assert rclpy.ok()
        assert second._check_health()
        _usable(second.get_node())
        third = _manager("v040_c")
        third.connect()
        _usable(third.get_node())
        third.disconnect()
    finally:
        second.disconnect()
    assert first.is_disconnected() and second.is_disconnected()


def test_managers_connect_from_worker_threads_at_once():
    managers = [_manager(f"v040_t{i}") for i in range(6)]
    errors = []

    def connect(manager):
        try:
            manager.connect()
        except Exception as e:  # noqa: BLE001 - collected for the assertion
            errors.append(e)

    threads = [threading.Thread(target=connect, args=(m,)) for m in managers]
    try:
        for thread in threads:
            thread.start()
        for thread in threads:
            thread.join(timeout=30)
        assert errors == []
    finally:
        for manager in managers:
            manager.disconnect()


async def test_closing_one_session_leaves_the_other_and_no_threads(monkeypatch):
    monkeypatch.setenv("GAZEBO_BACKEND", "modern")

    def bridge_threads():
        return sum(t.name == "gazebo-bridge-async" and t.is_alive() for t in threading.enumerate())

    before = bridge_threads()
    first, second = await asyncio.gather(GazeboSession.create(), GazeboSession.create())
    try:
        assert first.bridge is not None and second.bridge is not None
        assert first.connection_manager is not second.connection_manager
        loop = first.bridge._async_loop
        await first.aclose()
        assert loop.is_closed()
        assert second.connection_manager.is_connected()
        _usable(second.bridge.node)
    finally:
        await first.aclose()
        await second.aclose()
    assert bridge_threads() == before
    assert _bridge_helper._bridge_node is None


def test_a_process_that_disconnected_exits_cleanly():
    script = (
        "from gazebo_mcp.bridge.connection_manager import ConnectionManager\n"
        "managers = [ConnectionManager(node_name=f'v040_x{i}', health_check_interval=0)"
        " for i in range(3)]\n"
        "for m in managers: m.connect()\n"
        "for m in managers: m.disconnect()\n"
    )
    result = subprocess.run(
        [sys.executable, "-c", script], capture_output=True, text=True, timeout=60
    )
    assert result.returncode == 0, result.stderr[-2000:]
