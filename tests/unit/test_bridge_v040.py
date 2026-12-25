"""
v0.4.0 bridge layer: world resolution, the mock adapter's semantics, the bridge
node's error handling, the shared error mapper and the honest simulation tools.
"""

import asyncio
import contextvars
import inspect
from types import SimpleNamespace
from unittest.mock import Mock
from xml.etree import ElementTree

import pytest

from gazebo_mcp.bridge import GazeboBridgeNode, gz_cli, gz_process
from gazebo_mcp.bridge.adapters.mock_adapter import MockGazeboAdapter
from gazebo_mcp.bridge.config import GazeboConfig
from gazebo_mcp.bridge.gazebo_interface import EntityPose
from gazebo_mcp.server.adapters import simulation_tools_adapter
from gazebo_mcp.tools import _bridge_helper, model_management, simulation_tools
from gazebo_mcp.tools._errors import fail
from gazebo_mcp.utils.exceptions import (
    GazeboNotRunningError,
    ModelNotFoundError,
    ROS2NotConnectedError,
    RosBridgeUnavailableError,
    StepIncompleteError,
    WorldNotFoundError,
    WorldPausedError,
)


def _pose(x=0.0, y=0.0, z=0.0):
    return {"position": [x, y, z], "orientation": [0.0, 0.0, 0.0, 1.0]}


def _entity_pose(x=0.0, y=0.0, z=0.0):
    return EntityPose(position=(x, y, z), orientation=(0.0, 0.0, 0.0, 1.0))


def _run(coro):
    return asyncio.run(coro)


def _in_context(bridge, fn):
    """Run ``fn`` with ``bridge`` bound as the current per-session bridge."""

    def bound():
        token = _bridge_helper.set_current_bridge(bridge)
        try:
            return fn()
        finally:
            _bridge_helper.reset_current_bridge(token)

    return contextvars.copy_context().run(bound)


class _RaisingAdapter:
    """Adapter whose every operation raises ``error``."""

    def __init__(self, error):
        self.error = error

    def get_backend_name(self):
        return "stub"

    def __getattr__(self, name):
        async def operation(*args, **kwargs):
            raise self.error

        return operation


class _StubAdapter:
    def __init__(self, **results):
        self.results = results
        self.calls = []

    def get_backend_name(self):
        return "stub"

    def __getattr__(self, name):
        if name not in self.results:
            raise AttributeError(name)

        async def operation(*args, **kwargs):
            self.calls.append((name, args, kwargs))
            result = self.results[name]
            return dict(result) if isinstance(result, dict) else result

        return operation


@pytest.fixture
def make_bridge():
    bridges = []

    def make(adapter=None):
        bridge = GazeboBridgeNode(None, adapter=adapter or MockGazeboAdapter(), world="w")
        bridges.append(bridge)
        return bridge

    yield make
    for bridge in bridges:
        bridge.destroy()


# -- world resolution -------------------------------------------------------


def test_resolve_world_explicit_then_active_then_config(monkeypatch):
    monkeypatch.setenv("GAZEBO_WORLD_NAME", "configured")
    assert _bridge_helper.resolve_world() == "configured"
    assert _bridge_helper.resolve_world("") == "configured"

    _bridge_helper.set_active_world("active")
    assert _bridge_helper.get_bridge().active_world == "active"
    assert _bridge_helper.get_active_world() == "active"
    assert _bridge_helper.resolve_world() == "active"
    assert _bridge_helper.resolve_world("explicit") == "explicit"

    _bridge_helper.set_active_world(None)
    assert _bridge_helper.resolve_world() == "configured"


def test_session_bridges_have_independent_active_worlds(monkeypatch, make_bridge):
    monkeypatch.setenv("GAZEBO_WORLD_NAME", "configured")
    first, second = make_bridge(), make_bridge()

    _in_context(first, lambda: _bridge_helper.set_active_world("mine"))

    assert _in_context(first, _bridge_helper.resolve_world) == "mine"
    assert _in_context(second, _bridge_helper.resolve_world) == "configured"
    assert _bridge_helper.resolve_world() == "configured"


def test_real_backend_active_world_follows_the_process_manager(monkeypatch):
    monkeypatch.setenv("GAZEBO_BACKEND", "modern")
    monkeypatch.setenv("GAZEBO_WORLD_NAME", "configured")
    manager = Mock()
    manager.handle = None
    manager.died = None
    manager.is_managed.return_value = False
    monkeypatch.setattr(gz_process, "get_process_manager", lambda: manager)
    bridge = Mock(world="configured")
    monkeypatch.setattr(_bridge_helper, "_bridge_node", bridge)

    assert _bridge_helper.get_active_world() is None
    assert _bridge_helper.resolve_world() == "configured"
    assert _bridge_helper.is_managed_world("configured") is False

    manager.handle = Mock(world="launched")
    assert _bridge_helper.resolve_world() == "launched"

    _bridge_helper.set_active_world("launched")
    assert bridge.world == "launched"
    _bridge_helper.set_active_world(None)
    assert bridge.world == "configured"


def test_mock_worlds_are_always_managed():
    assert _bridge_helper.is_managed_world("anything") is True


@pytest.mark.parametrize("build", [_bridge_helper.get_bridge, _bridge_helper.build_fresh_bridge])
def test_real_bridges_get_the_configured_world(monkeypatch, build):
    monkeypatch.setenv("GAZEBO_BACKEND", "modern")
    monkeypatch.setenv("GAZEBO_WORLD_NAME", "configured")
    monkeypatch.setattr(_bridge_helper, "ConnectionManager", Mock())
    node_class = Mock()
    monkeypatch.setattr(_bridge_helper, "GazeboBridgeNode", node_class)
    monkeypatch.setattr(_bridge_helper, "_bridge_node", None)
    monkeypatch.setattr(_bridge_helper, "_connection_manager", None)

    build()

    kwargs = node_class.call_args.kwargs
    assert kwargs["world"] == "configured"
    assert isinstance(kwargs["config"], GazeboConfig)
    # The patched singleton is a Mock; drop it before the conftest teardown.
    _bridge_helper._bridge_node = None


# -- mock adapter ------------------------------------------------------------


def test_step_pauses_and_reports_iterations():
    async def scenario():
        gz = MockGazeboAdapter()
        result = await gz.step(10)
        assert result["paused"] is True
        assert result["iterations"] == 10
        stats = await gz.get_world_stats()
        assert stats == {
            "sim_time": pytest.approx(0.01),
            "real_time": None,
            "iterations": 10,
            "paused": True,
            "rtf": 1.0,
            "step_size": 0.001,
        }

    _run(scenario())


@pytest.mark.parametrize("paused", [True, False])
def test_reset_restores_loaded_entities_and_keeps_paused(paused):
    async def scenario():
        gz = MockGazeboAdapter()
        loaded = {"box": _pose(1.0, 2.0, 0.5)}
        gz.load_initial_entities("default", loaded)
        loaded["box"]["position"][0] = 99.0  # the adapter holds its own copy

        await gz.apply_wrench_topic("box", force=(10.0, 0.0, 0.0))
        await gz.step(100)
        await gz.spawn_entity("spawned", "<sdf/>", _entity_pose(5.0))
        if not paused:
            await gz.unpause_simulation()

        assert await gz.reset_simulation() is True

        states = await gz.get_entity_states()
        assert states == {"box": _pose(1.0, 2.0, 0.5)}
        stats = await gz.get_world_stats()
        assert stats["sim_time"] == 0.0
        assert stats["paused"] is paused

        # A second reset still restores the original pose.
        await gz.apply_wrench_topic("box", force=(10.0, 0.0, 0.0))
        await gz.step(100)
        await gz.reset_world()
        assert await gz.get_entity_states() == {"box": _pose(1.0, 2.0, 0.5)}
        assert (await gz.get_world_stats())["sim_time"] == pytest.approx(0.1)

    _run(scenario())


def test_contacts():
    async def scenario():
        gz = MockGazeboAdapter()
        gz.load_initial_entities(
            "default",
            {
                "ground_plane": _pose(),
                "resting": _pose(z=0.5),
                "flying": _pose(x=10.0, z=3.0),
                "left": _pose(x=20.0, z=3.0),
                "right": _pose(x=20.5, z=3.0),
            },
        )
        data = await gz.get_contacts()
        pairs = {(c["collision1"], c["collision2"]) for c in data["contacts"]}
        assert pairs == {
            ("resting::link::collision", "ground_plane::link::collision"),
            ("left::link::collision", "right::link::collision"),
        }
        assert data["topics"] == []
        assert data["mock"] is True
        assert data["approximation"] == "unit-cube AABB"
        assert data["contacts_sim_time"] == 0.0
        assert data["topics_truncated"] is False
        assert data["observed_at_iterations"] == 0

        assert (await gz.get_contacts(model="flying"))["contacts"] == []
        assert len((await gz.get_contacts(model="right"))["contacts"]) == 1

        await gz.pause_simulation()
        with pytest.raises(WorldPausedError):
            await gz.get_contacts()

        stepped = await gz.step_with_contacts(5)
        assert stepped["step"]["iterations"] == 5
        assert stepped["topics"] == ["mock"]
        assert len(stepped["contacts"]) == 2
        assert stepped["contacts_sim_time"] == pytest.approx(0.005)

    _run(scenario())


def test_camera_step_advances_the_world():
    async def scenario():
        gz = MockGazeboAdapter()
        plain = await gz.sensor_camera_image("/camera/image_raw", resolution="4x4")
        assert plain["frame_sim_time"] == 0.0
        assert (await gz.get_world_stats())["paused"] is False

        stepped = await gz.sensor_camera_image("/camera/image_raw", resolution="4x4", step=5)
        assert stepped["synthetic"] is True
        assert stepped["frame_sim_time"] == pytest.approx(0.005)
        assert (await gz.get_world_stats())["iterations"] == 5

        with pytest.raises(KeyError):
            await gz.sensor_camera_image("/nope", step=5)
        assert (await gz.get_world_stats())["iterations"] == 5

    _run(scenario())


def test_world_sdf_names_every_entity():
    async def scenario():
        gz = MockGazeboAdapter()
        gz.load_initial_entities("default", {"box": _pose(1.0, 2.0, 0.5), 'a"<b': _pose()})
        sdf = await gz.get_world_sdf()
        root = ElementTree.fromstring(sdf)
        world = root.find("world")
        assert root.get("version") == "1.9"
        assert world.get("name") == "default"
        assert [m.get("name") for m in world.findall("model")] == ["box", 'a"<b']
        assert world.find("model/pose").text == "1.0 2.0 0.5 0 0 0"

    _run(scenario())


# -- bridge node --------------------------------------------------------------


def test_bridge_async_methods_use_its_world(make_bridge):
    bridge = make_bridge()
    adapter = bridge.adapter
    adapter.load_initial_entities("w", {"box": _pose(z=0.5)})

    async def scenario():
        assert await bridge.get_entity_states() == {"box": _pose(z=0.5)}
        assert (await bridge.get_contacts())["contacts"]
        assert await bridge.pause() is True
        assert (await bridge.get_world_stats())["paused"] is True
        assert await bridge.resume() is True
        stepped = await bridge.step_with_contacts(3)
        assert stepped["step"]["iterations"] == 3
        assert stepped["topics_truncated"] is False
        assert await bridge.reset(models_only=True) is True
        assert (await bridge.get_world_stats())["sim_time"] > 0.0
        assert await bridge.reset() is True
        assert (await bridge.get_world_stats())["sim_time"] == 0.0
        assert '<world name="w">' in await bridge.get_world_sdf()
        image = await bridge.sensor_camera_image("/camera/image_raw", "4x4", step=2)
        assert image["frame_sim_time"] == pytest.approx(0.002)

    _run(scenario())


def test_bridge_camera_passes_step_only_when_non_zero(make_bridge):
    adapter = _StubAdapter(sensor_camera_image={"data": b""})
    bridge = make_bridge(adapter)

    _run(bridge.sensor_camera_image("/t"))
    _run(bridge.sensor_camera_image("/t", step=4))

    assert "step" not in adapter.calls[0][2]
    assert adapter.calls[1][2]["step"] == 4


def test_bridge_simulation_stats_are_the_adapters(make_bridge):
    bridge = make_bridge()
    _run(bridge.step(10))

    assert bridge.get_simulation_stats() == {
        "simulation_time": pytest.approx(0.01),
        "real_time": None,
        "paused": True,
        "iterations": 10,
    }


def test_bridge_simulation_stats_propagate_errors(make_bridge):
    bridge = make_bridge(_RaisingAdapter(GazeboNotRunningError()))

    with pytest.raises(GazeboNotRunningError):
        bridge.get_simulation_stats()


@pytest.mark.parametrize(
    "adapter_step, stats, expected",
    [
        # sim_interfaces: invented sim_time, no iterations, no readable clock.
        (
            {"steps": 5, "sim_time": 0.0, "paused": True},
            {"sim_time": 0.0, "iterations": None},
            (None, None),
        ),
        (
            {"steps": 5, "sim_time": 0.0, "paused": True},
            {"sim_time": 1.5, "iterations": 1500},
            (1.5, 1500),
        ),
        ({"steps": 5, "paused": True}, {"sim_time": 2.0, "iterations": 2000}, (2.0, 2000)),
        ({"steps": 5, "sim_time": 3.0, "paused": True}, {}, (3.0, None)),
    ],
)
def test_bridge_step_never_invents_time(make_bridge, adapter_step, stats, expected):
    bridge = make_bridge(_StubAdapter(step=adapter_step, get_world_stats=stats))

    result = _run(bridge.step(5))

    assert (result["sim_time"], result["iterations"]) == expected


def test_bridge_step_survives_unreadable_stats(make_bridge):
    bridge = make_bridge(_StubAdapter(step={"steps": 1, "sim_time": 0.0, "paused": True}))

    result = _run(bridge.step(1))

    assert result["sim_time"] is None
    assert result["iterations"] is None


def test_bridge_passes_extra_adapter_keys_through(make_bridge):
    extra = {"contacts_sim_time": 1.0, "last_contact_sim_time": 0.5, "topics_truncated": True}
    step = {"steps": 1, "sim_time": 1.0, "iterations": 7, "paused": True}
    bridge = make_bridge(
        _StubAdapter(
            step_with_contacts={"step": step, "contacts": [], "topics": [], **extra},
            get_contacts={"contacts": [], "topics": [], **extra},
        )
    )

    stepped = _run(bridge.step_with_contacts(1))
    read = _run(bridge.get_contacts())

    assert extra.items() <= stepped.items()
    assert extra.items() <= read.items()


_SYNC_CALLS = {
    "spawn_entity": lambda b: b.spawn_entity("m", "<sdf/>"),
    "delete_entity": lambda b: b.delete_entity("m"),
    "set_entity_state": lambda b: b.set_entity_state("m", pose={"position": {"x": 1.0}}),
    "get_model_list": lambda b: b.get_model_list(),
    "get_model_state": lambda b: b.get_model_state("m"),
    "pause_physics": lambda b: b.pause_physics(),
    "unpause_physics": lambda b: b.unpause_physics(),
    "reset_simulation": lambda b: b.reset_simulation(),
    "reset_world": lambda b: b.reset_world(),
    "apply_wrench": lambda b: b.apply_wrench("m", force=(1.0, 0.0, 0.0)),
    "get_simulation_stats": lambda b: b.get_simulation_stats(),
}


@pytest.mark.parametrize("call", _SYNC_CALLS.values(), ids=_SYNC_CALLS)
@pytest.mark.parametrize(
    "error",
    [RosBridgeUnavailableError("/world/w/create"), GazeboNotRunningError()],
    ids=["ros_bridge", "not_running"],
)
def test_sync_wrappers_keep_typed_errors(make_bridge, call, error):
    bridge = make_bridge(_RaisingAdapter(error))

    with pytest.raises(type(error)) as caught:
        call(bridge)

    assert caught.value is error


def test_model_list_keeps_typed_errors_from_the_state_read(make_bridge):
    error = GazeboNotRunningError()

    class Adapter(_RaisingAdapter):
        async def list_entities(self, world="default"):
            return ["m"]

    bridge = make_bridge(Adapter(error))

    with pytest.raises(GazeboNotRunningError):
        bridge.get_model_list()


def test_only_a_missing_model_becomes_none(make_bridge):
    bridge = make_bridge(_RaisingAdapter(ModelNotFoundError("m")))

    assert bridge.get_model_state("m") is None


@pytest.mark.parametrize(
    "call",
    [_SYNC_CALLS[n] for n in ("pause_physics", "unpause_physics", "reset_simulation", "reset_world")],
)
def test_sync_control_still_returns_false_on_other_failures(make_bridge, call):
    bridge = make_bridge(_RaisingAdapter(RuntimeError("boom")))

    assert call(bridge) is False


def test_apply_force_works_on_the_mock_backend():
    model_management.spawn_model(model_name="box", x=0.0, y=0.0, z=0.5)

    result = model_management.apply_force("box", force={"x": 10.0, "y": 0.0, "z": 0.0})
    assert result.success, result.error
    assert result.data["applied"] is True
    assert result.data["mock"] is True

    bridge = _bridge_helper.get_bridge()
    _run(bridge.step(100))
    state = _run(bridge.get_entity_states())["box"]
    assert state["position"][0] == pytest.approx(0.05)

    missing = model_management.apply_force("ghost", force={"x": 1.0, "y": 0.0, "z": 0.0})
    assert missing.success is False
    assert missing.error_code == "APPLY_WRENCH_FAILED"


# -- error mapper -------------------------------------------------------------


def test_fail_keeps_typed_codes_and_suggestions():
    error = ROS2NotConnectedError()
    result = fail(error, "DEFAULT")

    assert result.success is False
    assert result.error_code == "ROS2_NOT_CONNECTED"
    assert result.suggestions == error.suggestions
    assert result.data is None


def test_fail_attaches_data():
    worlds = fail(WorldNotFoundError("x", ["a", "b"]), "DEFAULT")
    assert worlds.error_code == "WORLD_NOT_FOUND"
    assert worlds.data == {"available_worlds": ["a", "b"]}

    step = fail(StepIncompleteError(10, 4), "DEFAULT", world="w")
    assert step.error_code == "STEP_INCOMPLETE"
    assert step.data == {"world": "w", "iterations_reached": 4}


@pytest.mark.parametrize(
    "error, code",
    [(NotImplementedError("no"), "NOT_IMPLEMENTED"), (ValueError("bad"), "DEFAULT")],
)
def test_fail_maps_other_errors(error, code):
    result = fail(error, "DEFAULT")

    assert result.error_code == code
    assert result.error == str(error)
    assert result.suggestions


# -- simulation tools ---------------------------------------------------------

# function -> how it behaves on a real backend (same classes as test_legacy_honesty).
SIMULATION_DECISIONS = {
    "pause_simulation": "unavailable",
    "unpause_simulation": "unavailable",
    "reset_simulation": "unavailable",
    "set_simulation_speed": "gated",
    "get_simulation_time": "real",
    "get_simulation_status": "real",
    "list_worlds": "real",
}


@pytest.fixture
def real_backend(monkeypatch):
    """A real backend with no ROS2 connection."""
    monkeypatch.setenv("GAZEBO_BACKEND", "modern")
    monkeypatch.setattr(
        simulation_tools, "get_bridge", Mock(side_effect=ROS2NotConnectedError())
    )


def test_simulation_decisions_cover_every_public_function():
    public = {
        name
        for name, obj in inspect.getmembers(simulation_tools, inspect.isfunction)
        if not name.startswith("_") and obj.__module__ == simulation_tools.__name__
    }
    assert set(SIMULATION_DECISIONS) == public


def test_status_is_not_connected_without_gazebo(real_backend, monkeypatch):
    monkeypatch.setattr(simulation_tools, "_simulation_paused", True)

    result = simulation_tools.get_simulation_status()

    assert result.success is True
    assert result.data["gazebo_connected"] is False
    assert result.data["running"] is False
    assert result.data["reason"] == "ROS2_NOT_CONNECTED"
    assert result.data["paused"] is None
    assert result.data["simulation_time"] is None


def test_status_reads_the_real_stats(real_backend, monkeypatch):
    bridge = Mock()
    bridge.get_simulation_stats.return_value = {
        "simulation_time": 4.0, "real_time": 5.0, "paused": True, "iterations": 4000,
    }
    monkeypatch.setattr(simulation_tools, "get_bridge", lambda: bridge)

    status = simulation_tools.get_simulation_status()
    time = simulation_tools.get_simulation_time()

    assert status.data == {
        "running": True, "gazebo_connected": True, "paused": True,
        "simulation_time": 4.0, "real_time": 5.0, "iterations": 4000,
    }
    assert time.data == {
        "paused": True, "simulation_time": 4.0, "real_time": 5.0, "iterations": 4000,
    }


def test_time_names_the_reason_without_gazebo(real_backend):
    result = simulation_tools.get_simulation_time()

    assert result.success is False
    assert result.error_code == "ROS2_NOT_CONNECTED"


def test_mock_status_and_time_follow_the_mock_world():
    simulation_tools.pause_simulation()

    status = simulation_tools.get_simulation_status()

    assert status.data["mock"] is True
    assert status.data["gazebo_connected"] is True
    assert status.data["paused"] is True
    assert simulation_tools.get_simulation_time().data["mock"] is True


@pytest.mark.parametrize(
    "name", [n for n, kind in SIMULATION_DECISIONS.items() if kind == "unavailable"]
)
def test_control_reports_gazebo_not_running(real_backend, monkeypatch, name):
    monkeypatch.setattr(simulation_tools, "use_real_gazebo", lambda: False)

    result = getattr(simulation_tools, name)()

    assert result.success is False
    assert result.error_code == "GAZEBO_NOT_RUNNING"


@pytest.mark.parametrize(
    "name", [n for n, kind in SIMULATION_DECISIONS.items() if kind == "unavailable"]
)
@pytest.mark.parametrize("bridge_up", [True, False])
def test_control_is_labelled_on_mock(monkeypatch, name, bridge_up):
    if not bridge_up:
        monkeypatch.setattr(simulation_tools, "use_real_gazebo", lambda: False)

    result = getattr(simulation_tools, name)()

    assert result.success is True
    assert result.data["mock"] is True
    assert result.data["backend"] == "mock"


def test_set_speed_is_gated(real_backend):
    result = simulation_tools.set_simulation_speed(2.0)

    assert result.success is False
    assert result.error_code == "NOT_IMPLEMENTED"


def test_list_worlds_real_backend_may_be_empty(real_backend, monkeypatch):
    monkeypatch.setattr(gz_cli, "list_worlds", lambda timeout=3.0: [])

    result = simulation_tools.list_worlds()

    assert result.success is True
    assert result.data["worlds"] == []
    assert result.data["count"] == 0
    assert "mock" not in result.data


def test_list_worlds_is_labelled_on_mock():
    result = simulation_tools.list_worlds()

    assert result.data["worlds"] == ["default"]
    assert result.data["mock"] is True


@pytest.mark.parametrize(
    "wrapper, method",
    [
        ("pause_simulation_wrapper", "pause_physics"),
        ("unpause_simulation_wrapper", "unpause_physics"),
        ("reset_simulation_wrapper", "reset_simulation"),
    ],
)
def test_adapter_wrappers_leave_the_world_unset(monkeypatch, wrapper, method):
    bridge = Mock()
    monkeypatch.setattr(simulation_tools, "get_bridge", lambda: bridge)

    getattr(simulation_tools_adapter, wrapper)()

    assert getattr(bridge, method).call_args.kwargs["world"] is None


@pytest.fixture
def real_backend_without_ros(monkeypatch):
    """GAZEBO_BACKEND=modern, a stub ROS connection and no cached bridge."""
    monkeypatch.setenv("GAZEBO_BACKEND", "modern")
    monkeypatch.setenv("GAZEBO_WORLD_NAME", "configured")
    monkeypatch.setattr(_bridge_helper, "_bridge_node", None)
    monkeypatch.setattr(_bridge_helper, "_connection_manager", None)
    monkeypatch.setattr(_bridge_helper, "ConnectionManager", Mock())


@pytest.mark.parametrize("builder", ["get_bridge", "build_fresh_bridge"])
@pytest.mark.parametrize("active, expected", [("launched", "launched"), (None, "configured")])
def test_bridge_built_after_world_start_uses_the_launched_world(
    monkeypatch, real_backend_without_ros, builder, active, expected
):
    node = Mock()
    monkeypatch.setattr(_bridge_helper, "GazeboBridgeNode", node)
    monkeypatch.setattr(_bridge_helper, "get_active_world", lambda: active)
    assert getattr(_bridge_helper, builder)().world == expected


def test_get_bridge_keeps_a_typed_error(monkeypatch, real_backend_without_ros):
    monkeypatch.setattr(
        _bridge_helper, "GazeboBridgeNode", Mock(side_effect=GazeboNotRunningError("none found"))
    )
    with pytest.raises(GazeboNotRunningError):
        _bridge_helper.get_bridge()


def test_get_bridge_wraps_an_untyped_error(monkeypatch, real_backend_without_ros):
    monkeypatch.setattr(_bridge_helper, "GazeboBridgeNode", Mock(side_effect=RuntimeError("boom")))
    with pytest.raises(ROS2NotConnectedError, match="boom"):
        _bridge_helper.get_bridge()


def test_missing_joint_values_are_null_not_zero(monkeypatch):
    """A JointState without velocities or efforts says nothing about them."""
    pytest.importorskip("sensor_msgs")

    def subscribe(msg_type, topic, callback, qos):
        callback(SimpleNamespace(name=["a", "b"], position=[0.5], velocity=[], effort=[]))
        return object()

    node = SimpleNamespace(create_subscription=subscribe, destroy_subscription=lambda s: None)
    bridge = GazeboBridgeNode(node, adapter=MockGazeboAdapter(), world="w")
    try:
        joints = bridge.get_joint_states()["joints"]
    finally:
        bridge.destroy()
    assert joints[0] == {"name": "a", "position": 0.5, "velocity": None, "effort": None}
    assert joints[1]["position"] is None


@pytest.mark.parametrize("record_path, count", [("/tmp/rec", 1), (None, 0)])
def test_resetting_a_recorded_world_warns_about_the_replay(monkeypatch, record_path, count):
    assert _bridge_helper.reset_warnings("w") == []  # mock never records
    monkeypatch.setenv("GAZEBO_BACKEND", "modern")
    manager = Mock(handle=Mock(world="w", record_path=record_path))
    monkeypatch.setattr(gz_process, "get_process_manager", lambda: manager)
    assert len(_bridge_helper.reset_warnings("w")) == count
    assert _bridge_helper.reset_warnings("another") == []
