"""
Live: a world that dies, a world somebody else started, a start that is stopped,
and a world with a ``model://`` include.

Run with the wrapper in ``tests/README.md``.
"""

import os
import signal
import subprocess

import anyio
import pytest

from gazebo_mcp.bridge import gz_cli
from tests.integration import live_gz

pytestmark = pytest.mark.gazebo

live_gz.require_live()

WORLD_FILE = str(live_gz.WORLD_FILE)


@pytest.fixture(scope="module")
def env():
    with live_gz.live_env("recovery") as patch:
        yield patch
        live_gz.run(live_gz.call, "world_stop")
        live_gz.nothing_left()


def _processes(fragment: str) -> list[int]:
    return [pid for pid, cmd in live_gz.partition_processes().items() if fragment in cmd]


def _simulators() -> list[int]:
    return [
        pid
        for pid, command in live_gz.partition_processes().items()
        if "gz sim" in command and "gz_supervisor" not in command
    ]


def test_a_killed_gazebo_is_reported_and_leaves_no_bridge(env):
    start = live_gz.tool("world_start", {"sdf_path": WORLD_FILE})
    assert start["ros_bridge"] is True, start
    assert _processes("parameter_bridge") and _simulators()

    for pid in _simulators():
        os.kill(pid, signal.SIGKILL)
    live_gz.nothing_left()

    async def check(client):
        await live_gz.refused(client, "world_get_stats", "MANAGED_WORLD_DIED")
        await live_gz.refused(client, "scene_list_models", "MANAGED_WORLD_DIED")
        stopped = await live_gz.refused(client, "world_stop", "MANAGED_WORLD_DIED")
        data = stopped["data"]
        assert data["exit_code"] != 0 and "log_tail" in data, stopped
        await live_gz.refused(client, "world_stop", "NO_MANAGED_WORLD")

    live_gz.run(check)


def test_a_world_started_by_somebody_else_is_left_alone(env):
    other = subprocess.Popen(
        ["gz", "sim", "-s", "-r", WORLD_FILE],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        start_new_session=True,
    )
    try:
        assert live_gz.wait_until(lambda: gz_cli.world_stats(live_gz.WORLD), 30)
        live_gz.run(
            live_gz.refused, "world_start", "WORLD_ALREADY_RUNNING", {"sdf_path": WORLD_FILE}
        )
        live_gz.run(live_gz.refused, "world_stop", "NO_MANAGED_WORLD")
        assert other.poll() is None
        assert gz_cli.world_stats(live_gz.WORLD)
        assert not _processes("gz_supervisor")
    finally:
        os.killpg(other.pid, signal.SIGKILL)
        other.wait(timeout=10)
    live_gz.nothing_left()


def test_stop_cancels_a_start_in_progress(env):
    async def check(client):
        results = {}

        async def start():
            results["start"] = await live_gz.call(client, "world_start", {"sdf_path": WORLD_FILE})

        async with anyio.create_task_group() as group:
            group.start_soon(start)
            with anyio.fail_after(30):
                while not _processes("gz_supervisor"):
                    await anyio.sleep(0.02)
            results["stop"] = await live_gz.call(client, "world_stop")

        stop, started = results["stop"], results["start"]
        assert stop["success"] is True and stop["data"]["cancelled_start"] is True, stop
        assert started["success"] is False and "cancelled" in started["error"], started

    live_gz.run(check)
    live_gz.nothing_left()


def test_a_model_include_starts_with_a_warning(env, tmp_path):
    model = tmp_path / "models" / "shelf"
    model.mkdir(parents=True)
    (model / "model.config").write_text(
        "<?xml version='1.0'?><model><name>shelf</name><sdf version='1.9'>model.sdf</sdf></model>"
    )
    (model / "model.sdf").write_text(
        "<sdf version='1.9'><model name='shelf'><static>true</static><link name='link'>"
        "<collision name='c'><geometry><box><size>1 1 1</size></box></geometry></collision>"
        "</link></model></sdf>"
    )
    world = tmp_path / "include.sdf"
    world.write_text(
        "<sdf version='1.9'><world name='inc'>"
        "<include><uri>model://shelf</uri><pose>0 0 0.5 0 0 0</pose></include>"
        "</world></sdf>"
    )
    env.setenv("GZ_SIM_RESOURCE_PATH", str(model.parent))

    start = live_gz.tool("world_start", {"sdf_path": str(world), "with_ros_bridge": False})
    assert any("model://shelf" in warning for warning in start["warnings"]), start
    assert "shelf" in live_gz.tool("scene_list_models")["models"]
    live_gz.tool("world_stop")
    live_gz.nothing_left()
