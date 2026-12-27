"""
Live: stats, the sensor rules of a running and a paused world, completed steps,
step-observe and reset, on one headless world started with ``world_start``.

The tests run in order and share that world. Run with the wrapper in
``tests/README.md``.
"""

import anyio
import pytest

from gazebo_mcp.tools import scene as scene_tools
from tests.integration import live_gz

pytestmark = pytest.mark.gazebo

live_gz.require_live()

BOX = "box::link::collision"
GROUND = "ground_plane::link::collision"


def _run(check):
    return live_gz.run(check)


def _box_on_ground(contacts: list) -> bool:
    return any({c["collision1"], c["collision2"]} == {BOX, GROUND} for c in contacts)


@pytest.fixture(scope="module")
def world():
    with live_gz.live_env("loop"):
        start = live_gz.tool(
            "world_start", {"sdf_path": str(live_gz.WORLD_FILE), "with_ros_bridge": False}
        )
        yield start
        live_gz.tool("world_stop")
        live_gz.nothing_left()


def test_start_payload(world):
    assert live_gz.is_real_start(world), world
    assert world["world"] == live_gz.WORLD
    assert set(world["missing_systems"]) == {"ApplyLinkWrench"}


def test_stats(world):
    async def check(client):
        stats = await live_gz.ok(client, "world_get_stats")
        assert live_gz.is_real_stats(stats), stats
        assert stats["sim_time"] > 0 and stats["paused"] is False
        assert stats["step_size"] == 0.001 and stats["world"] == live_gz.WORLD

    _run(check)


def test_contacts_of_a_running_world(world):
    async def check(client):
        box = await live_gz.ok(client, "scene_get_contacts", {"model": "box"})
        assert live_gz.is_real_contact(box) and _box_on_ground(box["contacts"]), box
        floater = await live_gz.ok(client, "scene_get_contacts", {"model": "floater"})
        assert floater["count"] == 0 and len(floater["topics"]) == 1, floater
        await live_gz.refused(client, "scene_get_contacts", "NO_CONTACT_SENSORS", {"model": "camera"})

    _run(check)


def test_camera_of_a_running_world(world):
    async def check(client):
        for resolution, size in (("320x240", (320, 240)), ("160x120", (160, 120))):
            content = await live_gz.call_content(
                client, "sensor_camera_image", {"topic": "/camera", "resolution": resolution}
            )
            assert live_gz.is_real_frame(content), content[1:]
            assert live_gz.png_size(live_gz.png_of(content)) == size

    _run(check)


def test_cancelled_contact_read_leaves_no_listener(world):
    def listeners():
        return [
            command
            for command in live_gz.partition_processes().values()
            if "topic -e" in command and command.endswith("/contact")
        ]

    async def cancelled_read():
        async with anyio.create_task_group() as group:
            group.start_soon(scene_tools.scene_get_contacts, "box")
            with anyio.fail_after(30):
                while not listeners():
                    await anyio.sleep(0.05)
            group.cancel_scope.cancel()

    anyio.run(cancelled_read)
    live_gz.wait_until(lambda: not listeners(), 3.0)
    assert listeners() == []


def test_observations_of_a_step_belong_to_it(world):
    async def check(client):
        before = (await live_gz.ok(client, "world_get_stats"))["sim_time"]
        content = await live_gz.call_content(
            client, "sensor_camera_image", {"topic": "/camera", "step": 150}
        )
        after = (await live_gz.ok(client, "world_get_stats"))["sim_time"]
        assert live_gz.is_real_frame(content), content
        assert before < live_gz.frame_info(content)["frame_sim_time"] <= after

        await live_gz.ok(client, "world_resume")
        before = (await live_gz.ok(client, "world_get_stats"))["sim_time"]
        observed = await live_gz.ok(
            client, "world_step_observe", {"steps": 1, "include_contacts": True}
        )
        after = (await live_gz.ok(client, "world_get_stats"))["sim_time"]
        assert before < observed["contacts_sim_time"] <= after, observed
        await live_gz.ok(client, "world_resume")

    _run(check)


def test_tools_that_cannot_work_here_say_why(world):
    async def check(client):
        sdf = "<sdf version='1.9'><model name='x'><static>true</static><link name='l'/></model></sdf>"
        await live_gz.refused(
            client, "scene_spawn", "ROS_BRIDGE_UNAVAILABLE", {"name": "x", "sdf": sdf}
        )
        # No ApplyLinkWrench system here, so a wrench would reach nothing.
        await live_gz.refused(
            client, "actuate_wrench", "ACTUATE_OP_FAILED", {"entity": "box", "fz": 1.0}
        )
        await live_gz.refused(client, "world_reset", "NOT_IMPLEMENTED", {"models_only": True})
        await live_gz.refused(client, "param_get", "UNKNOWN_PARAM", {"name": "nope"})
        await live_gz.refused(client, "param_set", "PARAM_OP_FAILED", {"name": "nope", "value": 1.0})
        await live_gz.refused(client, "sensor_snapshot", "UNKNOWN_TOPIC", {"topic": "/nope"})
        await live_gz.refused(client, "world_step", "INVALID_ARGUMENT", {"steps": 1_000_001})
        models = (await live_gz.ok(client, "scene_list_models"))["models"]
        assert {"ground_plane", "box", "floater", "camera"} <= set(models), models
        sensors = (await live_gz.ok(client, "sensor_list"))["sensors"]
        assert {"camera", "contact"} <= {s["type"] for s in sensors}, sensors
        assert all(s["active"] is None for s in sensors), sensors

    _run(check)


def test_pause_and_the_sensor_rules_of_a_paused_world(world):
    async def check(client):
        assert (await live_gz.ok(client, "world_pause"))["paused"] is True
        first = await live_gz.ok(client, "world_get_stats")
        await anyio.sleep(live_gz.PAUSE_SETTLE_S)
        second = await live_gz.ok(client, "world_get_stats")
        assert first["iterations"] == second["iterations"]

        await live_gz.refused(client, "scene_get_contacts", "WORLD_PAUSED")
        await live_gz.refused(client, "sensor_camera_image", "WORLD_PAUSED", {"topic": "/camera"})
        content = await live_gz.call_content(
            client, "sensor_camera_image", {"topic": "/camera", "step": 150}
        )
        assert live_gz.is_real_frame(content), content
        after = (await live_gz.ok(client, "world_get_stats"))["iterations"]
        assert after == second["iterations"] + 150

    _run(check)


@pytest.mark.timeout(30)
def test_steps_are_complete_when_the_call_returns(world):
    async def check(client):
        await live_gz.ok(client, "world_pause")
        for steps in (100, 3000):
            before = (await live_gz.ok(client, "world_get_stats"))["iterations"]
            result = await live_gz.ok(client, "world_step", {"steps": steps})
            after = await live_gz.ok(client, "world_get_stats")
            assert after["iterations"] == before + steps, (steps, result, after)
            assert result["paused"] is True and after["paused"] is True

    _run(check)


def test_step_observe(world):
    async def check(client):
        one = await live_gz.ok(
            client,
            "world_step_observe",
            {"steps": 1, "models": ["box"], "include_contacts": True},
        )
        assert _box_on_ground(one["contacts"]), one

        expect = [
            {"model": "box", "field": "z", "op": "near", "value": 0.5, "tol": 0.05},
            {"model": "box", "field": "exists", "op": "eq", "value": True},
        ]
        observed = await live_gz.ok(
            client, "world_step_observe", {"steps": 50, "models": ["box"], "expect": expect}
        )
        stats = await live_gz.ok(client, "world_get_stats")
        assert observed["all_passed"] is True, observed
        assert observed["observed_at_iterations"] == stats["iterations"]

        wrong = await live_gz.ok(
            client,
            "world_step_observe",
            {
                "steps": 1,
                "models": ["box", "nope"],
                "expect": [{"model": "box", "field": "z", "op": "gt", "value": 5.0}],
            },
        )
        assert wrong["all_passed"] is False and "nope" in wrong["missing"], wrong

    _run(check)


def test_reset_keeps_the_pause_state(world):
    async def check(client):
        for _ in range(2):  # also right after a paused reset
            reset = await live_gz.ok(client, "world_reset")
            assert reset["paused"] is True and reset["sim_time"] == 0, reset
        await live_gz.ok(client, "world_resume")
        start = (await live_gz.ok(client, "world_get_stats"))["sim_time"]
        with anyio.fail_after(10):
            while (await live_gz.ok(client, "world_get_stats"))["sim_time"] <= start:
                await anyio.sleep(0.1)
        reset = await live_gz.ok(client, "world_reset")
        assert reset["paused"] is False, reset
        assert (await live_gz.ok(client, "world_get_stats"))["paused"] is False

    _run(check)
