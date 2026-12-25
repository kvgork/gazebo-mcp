"""
Live: entity errors on a bridged world, and wrench and joint commands that move a
body through a ``parameter_bridge`` this test starts.

The tests run in order and share one world. Run with the wrapper in
``tests/README.md``.
"""

import math
import subprocess

import pytest

from gazebo_mcp.bridge import gz_process
from tests.integration import live_gz

pytestmark = pytest.mark.gazebo

live_gz.require_live()

WORLD = "act"
JOINT = "arm_base_to_long_joint"  # in the packaged manifest, limits -1..1
JOINT_TOPIC = f"/model/jetank/joint/{JOINT}"
STATIC_BOX = (
    "<sdf version='1.9'><model name='extra'><static>true</static><link name='l'/></model></sdf>"
)

WORLD_SDF = f"""<?xml version="1.0"?>
<sdf version="1.9"><world name="{WORLD}">
  <plugin filename="gz-sim-physics-system" name="gz::sim::systems::Physics"/>
  <plugin filename="gz-sim-user-commands-system" name="gz::sim::systems::UserCommands"/>
  <plugin filename="gz-sim-scene-broadcaster-system" name="gz::sim::systems::SceneBroadcaster"/>
  <plugin filename="gz-sim-apply-link-wrench-system" name="gz::sim::systems::ApplyLinkWrench"/>
  <model name="ground_plane"><static>true</static><link name="link">
    <collision name="collision"><geometry><plane><normal>0 0 1</normal><size>100 100</size></plane></geometry></collision>
  </link></model>
  <model name="box"><pose>0 0 0.5 0 0 0</pose><link name="link">
    <inertial><mass>1.0</mass><inertia><ixx>0.166</ixx><iyy>0.166</iyy><izz>0.166</izz></inertia></inertial>
    <collision name="collision"><geometry><box><size>1 1 1</size></box></geometry></collision>
  </link></model>
  <model name="jetank"><pose>5 0 1 0 0 0</pose>
    <link name="arm">
      <inertial><mass>0.5</mass><inertia><ixx>0.01</ixx><iyy>0.01</iyy><izz>0.01</izz></inertia></inertial>
    </link>
    <joint name="{JOINT}" type="revolute"><parent>world</parent><child>arm</child>
      <axis><xyz>0 0 1</xyz><limit><lower>-1</lower><upper>1</upper></limit></axis>
    </joint>
    <plugin filename="gz-sim-joint-position-controller-system" name="gz::sim::systems::JointPositionController">
      <joint_name>{JOINT}</joint_name>
      <topic>{JOINT_TOPIC}/cmd_pos</topic>
      <use_velocity_commands>true</use_velocity_commands>
      <cmd_max>2.0</cmd_max>
    </plugin>
  </model>
</world></sdf>
"""

# cmd_vel is bridged although nothing in the world listens to it.
BRIDGED = [
    f"/world/{WORLD}/wrench@ros_gz_interfaces/msg/EntityWrench]gz.msgs.EntityWrench",
    f"/world/{WORLD}/wrench/persistent@ros_gz_interfaces/msg/EntityWrench]gz.msgs.EntityWrench",
    f"/world/{WORLD}/wrench/clear@ros_gz_interfaces/msg/Entity]gz.msgs.Entity",
    f"{JOINT_TOPIC}/cmd_pos@std_msgs/msg/Float64]gz.msgs.Double",
    f"{JOINT_TOPIC}/cmd_vel@std_msgs/msg/Float64]gz.msgs.Double",
]


@pytest.fixture(scope="module")
def world(tmp_path_factory):
    path = tmp_path_factory.mktemp("actuate") / "act.sdf"
    path.write_text(WORLD_SDF)
    with live_gz.live_env("actuate"):
        start = live_gz.tool("world_start", {"sdf_path": str(path), "paused": True})
        assert start["ros_bridge"] is True, start
        yield start
        live_gz.tool("world_stop")
        live_gz.nothing_left()


@pytest.fixture(scope="module")
def topic_bridge(world):
    process = subprocess.Popen(
        [gz_process.parameter_bridge_bin(), *BRIDGED],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    try:
        yield process
    finally:
        process.terminate()
        try:
            process.wait(timeout=10)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()


async def _observe(client, steps: int, model: str) -> dict:
    observed = await live_gz.ok(client, "world_step_observe", {"steps": steps, "models": [model]})
    return observed["states"][model]


def test_entity_errors_and_verified_changes(world):
    async def check(client):
        await live_gz.refused(
            client, "scene_spawn", "MODEL_SPAWN_FAILED", {"name": "box", "sdf": STATIC_BOX}
        )
        await live_gz.refused(
            client, "scene_spawn", "MODEL_SPAWN_FAILED",
            {"name": "bad", "sdf": "<sdf version='1.9'><model name='bad'><link></model></sdf>"},
        )
        await live_gz.refused(client, "scene_remove", "MODEL_NOT_FOUND", {"name": "nope"})
        await live_gz.refused(
            client, "scene_set_state", "MODEL_NOT_FOUND", {"name": "nope", "x": 0, "y": 0, "z": 1}
        )
        assert (await live_gz.ok(client, "scene_get_state", {"name": "box"}))["twist"] is None

        spawned = await live_gz.ok(client, "scene_spawn", {"name": "extra", "sdf": STATIC_BOX})
        assert spawned["verified"] is True, spawned
        moved = await live_gz.ok(
            client, "scene_set_state", {"name": "extra", "x": 3.0, "y": 3.0, "z": 1.0}
        )
        assert moved["verified"] is True, moved
        pose = (await live_gz.ok(client, "scene_get_state", {"name": "extra"}))["pose"]
        assert pose["position"] == pytest.approx([3.0, 3.0, 1.0]), pose
        await live_gz.ok(client, "scene_remove", {"name": "extra"})
        assert "extra" not in (await live_gz.ok(client, "scene_list_models"))["models"]

    live_gz.run(check)


def test_commands_without_a_bridge_are_refused(world):
    async def check(client):
        for name, args in (
            ("actuate_wrench", {"entity": "box", "fz": 30.0}),
            ("actuate_wrench", {"entity": "box", "fz": 30.0, "persistent": True}),
            ("actuate_clear_wrench", {"entity": "box"}),
            ("actuate_joint", {"model": "jetank", "joint": JOINT, "value": 0.5}),
            (
                "actuate_joint_trajectory",
                {"model": "jetank", "points": [{"positions": [0.5], "time_from_start": 1.0}]},
            ),
        ):
            await live_gz.refused(client, name, "ROS_BRIDGE_UNAVAILABLE", args)
        box = await _observe(client, 300, "box")
        assert box["position"][2] == pytest.approx(0.5, abs=0.01), box

    live_gz.run(check)


def test_a_wrench_acts_for_one_step(world, topic_bridge):
    async def check(client):
        await live_gz.ok(client, "actuate_wrench", {"entity": "box", "fz": 1000.0})
        # 1000 N for 1 ms on 1 kg is 1 m/s: up about 5 cm, not away.
        box = await _observe(client, 100, "box")
        assert 0.52 < box["position"][2] < 0.6, box
        await live_gz.ok(client, "world_reset")

    live_gz.run(check)


def test_a_persistent_wrench_moves_the_body_until_cleared(world, topic_bridge):
    async def check(client):
        applied = await live_gz.ok(
            client, "actuate_wrench", {"entity": "box", "fz": 30.0, "persistent": True}
        )
        assert applied["clamped"] is False, applied
        first = (await _observe(client, 500, "box"))["position"][2]
        second = (await _observe(client, 500, "box"))["position"][2]
        assert first > 1.5 and second > first + 4, (first, second)

        await live_gz.ok(client, "actuate_clear_wrench", {"entity": "box"})
        high = (await _observe(client, 2000, "box"))["position"][2]
        lower = (await _observe(client, 500, "box"))["position"][2]
        assert lower < high, (high, lower)
        await live_gz.ok(client, "world_reset")

    live_gz.run(check)


def test_a_wrench_above_the_limit_is_clamped(world, topic_bridge):
    async def check(client):
        applied = await live_gz.ok(
            client, "actuate_wrench", {"entity": "box", "fz": 5000.0, "persistent": True}
        )
        assert applied["clamped"] is True and applied["force"] == [0.0, 0.0, 1000.0], applied
        assert applied["requested_force"] == [0.0, 0.0, 5000.0], applied
        # 1000 N lifts the box about 5 m in 0.1 s; 5000 N would lift it about 25 m.
        box = await _observe(client, 100, "box")
        assert 4.0 < box["position"][2] < 7.0, box
        await live_gz.ok(client, "actuate_clear_wrench", {"entity": "box"})
        await live_gz.ok(client, "world_reset")

    live_gz.run(check)


def test_a_joint_command_turns_the_joint(world, topic_bridge):
    def yaw(state):
        _, _, z, w = state["orientation"]
        return 2 * math.atan2(z, w)

    async def check(client):
        assert yaw(await _observe(client, 1, "jetank")) == pytest.approx(0.0, abs=0.01)
        sent = await live_gz.ok(
            client, "actuate_joint", {"model": "jetank", "joint": JOINT, "value": 0.8}
        )
        assert sent["value"] == 0.8 and sent["clamped"] is False, sent
        turned = await _observe(client, 2000, "jetank")
        assert yaw(turned) == pytest.approx(0.8, abs=0.05), turned
        await live_gz.refused(
            client, "actuate_joint", "ACTUATE_OP_FAILED",
            {"model": "jetank", "joint": JOINT, "mode": "vel", "value": 1.0},
        )

    live_gz.run(check)
