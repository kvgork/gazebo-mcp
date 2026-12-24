"""
Contract between ``GazeboBridgeNode`` and the two adapters the lean tools use.

A real bridge over ``ModernGazeboAdapter(node=None)`` with ``gz_cli`` answering
from the captures in ``tests/fixtures/gz``, compared with the mock adapter.
"""

import asyncio
import copy
import inspect
from pathlib import Path
from types import SimpleNamespace

import pytest

from gazebo_mcp.utils.exceptions import GazeboMCPError

pytest.importorskip("geometry_msgs")

from gazebo_mcp.bridge import GazeboBridgeNode, gz_cli  # noqa: E402
from gazebo_mcp.bridge.adapters.mock_adapter import MockGazeboAdapter  # noqa: E402
from gazebo_mcp.bridge.adapters.modern_adapter import ModernGazeboAdapter  # noqa: E402

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "gz"
CAMERA = "/camera"
CONTACT = "/world/probe/model/box/link/l/sensor/cs/contact"
W = "probe"

STATS_KEYS = {"sim_time", "real_time", "iterations", "paused", "rtf", "step_size"}
STEP_KEYS = {"sim_time", "steps", "paused", "iterations"}
CAMERA_KEYS = {"data", "format", "width", "height", "frame_sim_time", "observed_at_iterations"}


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


def message(name: str) -> dict:
    return gz_cli.parse_last_json_object(fixture(name))


class FakeGz:
    """A world with 1 ms steps behind the ``gz_cli`` functions."""

    def __init__(self):
        self.paused = True
        self.iterations = 1000

    def world_stats(self, world, timeout=3.0):
        if not self.paused:
            self.iterations += 100
        return {
            "sim_time": self.iterations / 1000,
            "real_time": 1.0,
            "iterations": self.iterations,
            "paused": self.paused,
            "rtf": None,
            "step_size": None,
        }

    def world_control(self, world, *, pause=None, multi_step=0, reset=None, timeout=5.0):
        if pause is not None:
            self.paused = pause
        if reset in ("all", "time_only"):
            self.iterations = 0
        self.iterations += multi_step
        return True

    def collect_subscription(self, handle, settle=0.2):
        name = "camera.json" if handle.topic == CAMERA else "contact.json"
        captured = copy.deepcopy(message(name))
        sec, nsec = divmod(self.iterations * 1_000_000, 1_000_000_000)
        captured["header"]["stamp"] = {"sec": str(sec), "nsec": nsec}
        return captured

    def install(self, monkeypatch):
        fakes = {
            "gz_bin": lambda: "gz",
            "world_stats": self.world_stats,
            "world_control": self.world_control,
            "list_worlds": lambda timeout=3.0: [W],
            "topic_list": lambda timeout=3.0: [CAMERA, CONTACT],
            "contact_topics": lambda world, model=None, timeout=3.0: [CONTACT],
            "open_subscription": lambda topic: SimpleNamespace(topic=topic, failed=False),
            "collect_subscription": self.collect_subscription,
            "close_subscription": lambda handle: None,
            "scene_model_names": lambda world, timeout=5.0: gz_cli.parse_scene_model_names(
                fixture("scene_info.txt")
            ),
            "pose_snapshot": lambda world, timeout=3.0: gz_cli.parse_pose_snapshot(
                message("pose_info_paused.json")
            ),
            "generate_world_sdf": lambda world, timeout=8.0: gz_cli.decode_stringmsg(
                fixture("world_sdf_stringmsg.txt")
            ),
        }
        for name, fake in fakes.items():
            monkeypatch.setattr(gz_cli, name, fake)


@pytest.fixture
def modern(monkeypatch):
    fake = FakeGz()
    fake.install(monkeypatch)
    bridge = GazeboBridgeNode(None, adapter=ModernGazeboAdapter(node=None), world=W)
    yield bridge, fake
    bridge.destroy()


@pytest.fixture
def mock():
    bridge = GazeboBridgeNode(None, adapter=MockGazeboAdapter(), world=W)
    yield bridge
    bridge.destroy()


def check_common_payloads(bridge, camera_topic: str, set_running, models_only: bool):
    async def run():
        assert set(await bridge.get_world_stats(world=W)) == STATS_KEYS
        assert await bridge.pause(world=W) is True
        assert (await bridge.get_world_stats(world=W))["paused"] is True
        for pose in (await bridge.get_entity_states(world=W)).values():
            assert set(pose) == {"position", "orientation"}

        result = await bridge.step_with_contacts(5, world=W)
        assert {"step", "contacts", "topics"} <= set(result)
        assert set(result["step"]) == STEP_KEYS
        assert result["step"]["paused"] is True

        image = await bridge.sensor_camera_image(camera_topic, "64x64", world=W, step=5)
        assert CAMERA_KEYS <= set(image)
        assert image["observed_at_iterations"] is not None

        assert isinstance(await bridge.get_world_sdf(world=W), str)
        assert await bridge.resume(world=W) is True
        set_running()
        contacts = await bridge.get_contacts(world=W)
        assert {"contacts", "topics", "observed_at_iterations"} <= set(contacts)
        assert await bridge.reset(world=W) is True
        if models_only:
            assert await bridge.reset(models_only=True, world=W) is True
        else:  # gz Harmonic ignores a model_only reset, so it is refused
            with pytest.raises(GazeboMCPError):
                await bridge.reset(models_only=True, world=W)

    asyncio.run(run())


def test_modern_bridge_payloads(modern):
    bridge, fake = modern
    check_common_payloads(bridge, CAMERA, lambda: None, models_only=False)
    assert fake.paused is False  # the reset kept the pause state


def test_mock_bridge_payloads(mock):
    mock.adapter.load_initial_entities(
        W, {"box": {"position": [0, 0, 0.5], "orientation": [0, 0, 0, 1]}}
    )
    check_common_payloads(mock, "/camera/image_raw", lambda: None, models_only=True)


def _parameters(cls, name):
    return [
        (p.name, p.kind, p.default)
        for p in inspect.signature(getattr(cls, name)).parameters.values()
        if p.name != "self"
    ]


def test_shared_adapter_methods_have_the_same_parameters():
    def public(cls):
        return {
            name
            for name, _ in inspect.getmembers(cls, inspect.isfunction)
            if not name.startswith("_")
        }

    shared = public(MockGazeboAdapter) & public(ModernGazeboAdapter)
    assert {"step", "step_with_contacts", "sensor_camera_image", "reset_world"} <= shared
    different = {
        name: (_parameters(MockGazeboAdapter, name), _parameters(ModernGazeboAdapter, name))
        for name in sorted(shared)
        if _parameters(MockGazeboAdapter, name) != _parameters(ModernGazeboAdapter, name)
    }
    assert different == {}
