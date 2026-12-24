"""
Live: validate, start with recording, refusals, save, batch, stop and replay.

The tests run in order on one recorded world. Each call has its own client
session, so the world also outlives the session that started it. Run with the
wrapper in ``tests/README.md``.
"""

import anyio
import pytest

from gazebo_mcp.bridge import gz_process
from gazebo_mcp.tools import world as world_tools
from tests.integration import live_gz

pytestmark = pytest.mark.gazebo

live_gz.require_live()

WORLD_FILE = str(live_gz.WORLD_FILE)


@pytest.fixture(scope="module")
def recorded(tmp_path_factory):
    """One recorded world, started paused to keep the recording short."""
    directory = tmp_path_factory.mktemp("lifecycle")
    with live_gz.live_env("lifecycle"):
        record = directory / "rec"
        start = live_gz.tool(
            "world_start",
            {"sdf_path": WORLD_FILE, "record_path": str(record), "paused": True},
        )
        yield {"start": start, "record": record, "directory": directory, "pids": [start["pid"]]}
        live_gz.run(live_gz.call, "world_stop")
        live_gz.nothing_left()


def test_validate(recorded):
    valid = live_gz.tool("world_validate", {"sdf_path": WORLD_FILE})
    assert valid["valid"] is True and valid["validator"] == "gz sdf -k", valid
    broken = live_gz.tool("world_validate", {"sdf": "<sdf version='1.9'><world name='w'>"})
    assert broken["valid"] is False and broken["validator"] == "gz sdf -k", broken


def test_the_world_runs_for_a_later_session(recorded):
    assert live_gz.is_real_start(recorded["start"]), recorded["start"]
    stats = live_gz.tool("world_get_stats")
    assert live_gz.is_real_stats(stats) and stats["world"] == live_gz.WORLD, stats


def test_a_second_world_is_refused(recorded):
    live_gz.run(live_gz.refused, "world_start", "WORLD_ALREADY_RUNNING", {"sdf_path": WORLD_FILE})
    other = gz_process.GzProcessManager()
    try:
        with pytest.raises(gz_process.GzStartError) as refusal:
            other.start(WORLD_FILE)
        assert refusal.value.code == "WORLD_ALREADY_RUNNING"
        assert "not managed" in str(refusal.value)
    finally:
        other.stop()


def test_save_never_overwrites(recorded):
    path = recorded["directory"] / "saved.sdf"
    saved = live_gz.tool("world_save", {"output_path": str(path)})
    assert saved["bytes"] == path.stat().st_size > 0, saved
    assert live_gz.tool("world_validate", {"sdf_path": str(path)})["valid"] is True
    assert gz_process.world_name_from_sdf(str(path)) == live_gz.WORLD
    content = path.read_bytes()
    live_gz.run(live_gz.refused, "world_save", "FILE_EXISTS", {"output_path": str(path)})
    assert path.read_bytes() == content


def test_batch(recorded):
    if not recorded["start"]["ros_bridge"]:
        pytest.skip("no ROS bridge: parameter_bridge is not available")

    def drop(name, expect):
        return {
            "name": name,
            "steps": 100,
            "set_states": [{"name": "box", "x": 0.0, "y": 0.0, "z": 2.0}],
            "expect": [expect],
        }

    batch = live_gz.tool(
        "world_run_batch",
        {
            "runs": [
                drop("falls", {"model": "box", "field": "z", "op": "lt", "value": 2.0}),
                drop("flies", {"model": "box", "field": "z", "op": "gt", "value": 5.0}),
            ]
        },
    )
    assert batch["passed"] == 1 and batch["failed"] == 1 and batch["paused"] is True, batch
    assert len(batch["warnings"]) == 1, batch  # the world is being recorded
    for report in batch["runs"]:
        assert report["sim_time"] == pytest.approx(0.1, abs=0.001), report


def test_reset_of_an_unmanaged_world_is_refused(recorded, monkeypatch):
    monkeypatch.setattr(world_tools, "is_managed_world", lambda world: False)

    async def check(client):
        before = await live_gz.ok(client, "world_get_stats")
        await live_gz.refused(client, "world_reset", "UNMANAGED_WORLD")
        await live_gz.ok(client, "world_resume")
        with anyio.fail_after(10):
            while True:
                after = await live_gz.ok(client, "world_get_stats")
                assert after["iterations"] >= before["iterations"], (before, after)
                if after["iterations"] > before["iterations"]:
                    break
                await anyio.sleep(0.1)
        await live_gz.ok(client, "world_pause")

    live_gz.run(check)


def test_stop_keeps_the_recording(recorded):
    stopped = live_gz.tool("world_stop")
    assert stopped["stopped"] is True and stopped["forced"] is False, stopped
    assert stopped["recording"]["tlog_bytes"] > 0, stopped
    live_gz.nothing_left()


def test_a_used_record_path_is_refused(recorded):
    live_gz.run(
        live_gz.refused,
        "world_start",
        "RECORD_PATH_NOT_EMPTY",
        {"sdf_path": WORLD_FILE, "record_path": str(recorded["record"])},
    )


def test_replay_ends_paused_and_readable(recorded):
    replay = live_gz.tool("world_replay", {"log_path": str(recorded["record"])})
    recorded["pids"].append(replay["pid"])
    assert replay["world"] == "default" and replay["pid"] > 0, replay

    async def check(client):
        stats = await live_gz.ok(client, "world_get_stats")
        assert live_gz.is_real_stats(stats) and stats["world"] == "default", stats
        with anyio.fail_after(30):
            while not stats["paused"]:
                await anyio.sleep(0.5)
                stats = await live_gz.ok(client, "world_get_stats")
        await anyio.sleep(live_gz.PAUSE_SETTLE_S)
        later = await live_gz.ok(client, "world_get_stats")
        assert later["paused"] is True and later["iterations"] == stats["iterations"], later
        assert later["sim_time"] == stats["sim_time"] > 0, later

    live_gz.run(check)


def test_stop_ends_the_replay_and_nothing_is_left(recorded):
    assert live_gz.tool("world_stop")["stopped"] is True
    live_gz.run(live_gz.refused, "world_stop", "NO_MANAGED_WORLD")
    assert not [pid for pid in recorded["pids"] if live_gz.alive(pid)]
    live_gz.nothing_left()


def test_replay_shows_the_recorded_models(recorded):
    """A recording without a reset: gz replays one with a reset as an empty scene."""
    record = recorded["directory"] / "plain"
    recorded["pids"].append(
        live_gz.tool(
            "world_start",
            {"sdf_path": WORLD_FILE, "record_path": str(record), "paused": True},
        )["pid"]
    )
    live_gz.tool("world_step", {"steps": 300})
    live_gz.tool("world_stop")
    live_gz.tool("world_replay", {"log_path": str(record)})

    async def check(client):
        with anyio.fail_after(30):
            while not (await live_gz.ok(client, "world_get_stats"))["paused"]:
                await anyio.sleep(0.5)
        models = (await live_gz.ok(client, "scene_list_models"))["models"]
        assert {"ground_plane", "box", "floater", "camera"} <= set(models), models

    live_gz.run(check)
    live_gz.tool("world_stop")
    live_gz.nothing_left()
