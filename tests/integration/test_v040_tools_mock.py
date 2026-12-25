"""
The lean tool functions, called directly, on the mock backend.

The refusals and error codes of a real backend are reached with
``GAZEBO_BACKEND=modern`` and a patched or stub bridge; no Gazebo is needed.
"""

import asyncio

import pytest

from gazebo_mcp.tools import (
    _bridge_helper,
    actuate,
    batch,
    observe,
    param,
    scene,
    sensor,
    sim,
    world,
)
from gazebo_mcp.utils.exceptions import (
    GazeboMCPError,
    GazeboNotRunningError,
    GazeboTimeoutError,
    ROS2NotConnectedError,
)

SDF = "<sdf version='1.9'/>"
CAMERA = "/camera/image_raw"
JOINT = ("jetank", "arm_base_to_long_joint")


def run(coro):
    return asyncio.run(coro)


def ok(coro) -> dict:
    result = run(coro)
    assert result.success, (result.error_code, result.error)
    return result.data


def bridge():
    return _bridge_helper.get_bridge()


def load(entities: dict, name: str | None = None):
    """Load ``name -> (x, y, z)`` as the world's initial entities."""
    bridge().adapter.load_initial_entities(
        name or world.resolve_world(None),
        {
            model: {"position": list(position), "orientation": [0, 0, 0, 1]}
            for model, position in entities.items()
        },
    )


def near(model: str, z: float) -> dict:
    return {"model": model, "field": "z", "op": "near", "value": z}


# World resolution and control.


def test_world_defaults_to_the_configured_then_the_active_world(monkeypatch):
    monkeypatch.setenv("GAZEBO_WORLD_NAME", "arena")
    assert ok(world.world_get_stats())["world"] == "arena"
    assert ok(scene.scene_list_models())["world"] == "arena"
    _bridge_helper.set_active_world("lab")
    assert ok(world.world_get_stats())["world"] == "lab"
    assert ok(world.world_get_stats(world="other"))["world"] == "other"


def test_stats_payload():
    data = ok(world.world_get_stats())
    assert set(data) == {
        "sim_time",
        "real_time",
        "iterations",
        "paused",
        "rtf",
        "step_size",
        "world",
        "backend",
    }
    assert data["backend"] == "mock"
    assert (data["sim_time"], data["iterations"], data["paused"]) == (0.0, 0, False)


def test_pause_and_resume():
    paused = ok(world.world_pause())
    assert paused["paused"] is True
    assert set(paused) == {"paused", "sim_time", "iterations", "world"}
    assert ok(world.world_get_stats())["paused"] is True
    assert ok(world.world_resume())["paused"] is False
    assert ok(world.world_get_stats())["paused"] is False


def test_step_leaves_the_world_paused():
    data = ok(world.world_step(steps=7))
    assert (data["paused"], data["iterations"], data["steps"]) == (True, 7, 7)


@pytest.mark.parametrize("paused", [True, False])
def test_reset_keeps_paused_rewinds_and_restores_loaded_entities(paused):
    load({"box": (0, 0, 0.5)})
    ok(world.world_step(steps=50))
    if not paused:
        ok(world.world_resume())
    ok(scene.scene_spawn(name="extra", sdf=SDF))
    ok(scene.scene_set_state(name="box", x=3.0, y=0.0, z=0.5))

    data = ok(world.world_reset())
    assert data == {
        "reset": True,
        "models_only": False,
        "paused": paused,
        "sim_time": 0.0,
        "world": data["world"],
        "warnings": [],
    }
    assert ok(scene.scene_list_models())["models"] == ["box"]
    assert ok(scene.scene_get_state(name="box"))["pose"]["position"][0] == 0


def test_models_only_reset_keeps_the_clock():
    ok(world.world_step(steps=50))
    assert ok(world.world_reset(models_only=True))["sim_time"] == pytest.approx(0.05)


# A False from the bridge is a failure.


async def _false(*args, **kwargs):
    return False


@pytest.mark.parametrize(
    "method, call",
    [
        ("pause", lambda: world.world_pause()),
        ("resume", lambda: world.world_resume()),
        ("reset", lambda: world.world_reset()),
        ("set_physics", lambda: world.world_set_physics(step_size=0.01)),
        ("seed", lambda: world.world_seed(value=1)),
        ("param_set", lambda: param.param_set(name="p", value=1)),
        ("apply_wrench_topic", lambda: actuate.actuate_wrench(entity="box", fx=1.0)),
        ("clear_wrench", lambda: actuate.actuate_clear_wrench(entity="box")),
        ("command_joint", lambda: actuate.actuate_joint(*JOINT, value=0.0)),
        (
            "command_joint_trajectory",
            lambda: actuate.actuate_joint_trajectory(JOINT[0], [{"positions": [0.0]}]),
        ),
        ("pause", lambda: batch.world_run_batch([{"name": "a", "steps": 1}])),
    ],
)
def test_false_from_an_async_bridge_call_fails(monkeypatch, method, call):
    monkeypatch.setattr(bridge(), method, _false)
    result = run(call())
    assert result.success is False
    assert result.error_code.endswith("_FAILED")
    assert result.error


@pytest.mark.parametrize(
    "method, call",
    [
        ("spawn_entity", lambda: scene.scene_spawn(name="box", sdf=SDF)),
        ("set_entity_state", lambda: scene.scene_set_state(name="box", x=0, y=0, z=0)),
        ("delete_entity", lambda: scene.scene_remove(name="box")),
        ("reset_simulation", lambda: sim.sim_reset()),
    ],
)
def test_false_from_a_sync_bridge_call_fails(monkeypatch, method, call):
    monkeypatch.setattr(bridge(), method, lambda *args, **kwargs: False)
    result = run(call())
    assert result.success is False
    assert result.error_code.endswith("_FAILED")


def test_typed_bridge_errors_keep_their_code():
    assert run(scene.scene_remove(name="ghost")).error_code == "MODEL_NOT_FOUND"
    moved = run(scene.scene_set_state(name="ghost", x=0, y=0, z=0))
    assert moved.error_code == "MODEL_NOT_FOUND"
    assert run(scene.scene_get_state(name="ghost")).error_code == "MODEL_NOT_FOUND"


# world_step_observe.


def test_step_observe_passing_and_failing_checks():
    load({"box": (0, 0, 0.5)})
    data = ok(
        observe.world_step_observe(
            steps=10,
            expect=[
                near("box", 0.5),
                {"model": "box", "field": "z", "op": "gt", "value": 1.0},
                {"model": "box", "field": "exists", "op": "eq", "value": True},
            ],
        )
    )
    assert [c["passed"] for c in data["checks"]] == [True, False, True]
    assert data["all_passed"] is False
    assert data["checks"][1] == {
        "index": 1,
        "model": "box",
        "field": "z",
        "op": "gt",
        "value": 1.0,
        "actual": 0.5,
        "passed": False,
    }
    assert data["paused"] is True
    assert data["observed_at_iterations"] == 10
    assert data["sim_time"] == pytest.approx(0.01)
    assert data["states"]["box"]["position"] == [0, 0, 0.5]
    assert "contacts" not in data


def test_step_observe_without_expect_has_no_verdict():
    assert ok(observe.world_step_observe())["all_passed"] is None


@pytest.mark.parametrize(
    "expect",
    [
        {"model": "box"},
        ["box"],
        [{"model": "box", "field": "height", "op": "eq", "value": 1}],
        [{"model": "box", "field": "z", "op": "==", "value": 1}],
        [{"model": "box", "field": "z", "op": "eq"}],
        [{"model": "box", "field": "z", "op": "eq", "value": True}],
        [{"model": "box", "field": "exists", "op": "lt", "value": True}],
        [{"model": "box", "field": "z", "op": "near", "value": 1, "tolerance": 1}],
        [{"model": "box", "field": ["z"], "op": "eq", "value": 1}],
    ],
)
def test_invalid_expect_is_refused_before_stepping(expect):
    result = run(observe.world_step_observe(steps=10, expect=expect))
    assert result.error_code == "INVALID_EXPECT"
    assert observe.EXPECT_GRAMMAR in result.error
    assert ok(world.world_get_stats())["sim_time"] == 0.0


@pytest.mark.parametrize("kwargs", [{"steps": 0}, {"models": "box"}])
def test_invalid_observe_argument(kwargs):
    assert run(observe.world_step_observe(**kwargs)).error_code == "INVALID_ARGUMENT"


def test_step_observe_missing_model():
    data = ok(
        observe.world_step_observe(
            models=["ghost"],
            expect=[
                near("ghost", 0.0),
                {"model": "ghost", "field": "exists", "op": "eq", "value": False},
            ],
        )
    )
    assert data["missing"] == ["ghost"]
    assert data["states"] == {}
    assert [(c["actual"], c["passed"]) for c in data["checks"]] == [(None, False), (False, True)]


def test_step_observe_truncates_to_50_models():
    load({f"m{i:02d}": (2 * i, 0, 5) for i in range(60)})
    data = ok(observe.world_step_observe())
    assert data["truncated"] is True
    assert sorted(data["states"]) == [f"m{i:02d}" for i in range(50)]
    # A check still sees a model outside the reported ones.
    checked = ok(observe.world_step_observe(expect=[near("m59", 5.0)]))
    assert checked["all_passed"] is True


def test_step_observe_reads_the_poses_once(monkeypatch):
    load({f"m{i}": (2 * i, 0, 5) for i in range(10)})
    real, calls = bridge().get_entity_states, []

    async def spy(**kwargs):
        calls.append(kwargs)
        return await real(**kwargs)

    monkeypatch.setattr(bridge(), "get_entity_states", spy)
    assert len(ok(observe.world_step_observe(expect=[near("m3", 5.0)]))["states"]) == 10
    assert len(calls) == 1


def test_step_observe_with_contacts():
    load({"box": (0, 0, 0.5)})
    data = ok(observe.world_step_observe(steps=3, include_contacts=True))
    assert data["contacts"][0]["collision1"] == "box::link::collision"
    assert data["contact_topics"] == ["mock"]
    assert data["contacts_error"] is None
    assert data["contacts_sim_time"] == pytest.approx(0.003)
    assert data["topics_truncated"] is False
    assert data["mock"] is True


def test_step_observe_without_contact_topics_observed_nothing(monkeypatch):
    async def none_found(steps, world=None):
        return {"step": await bridge().step(steps, world=world), "contacts": [], "topics": []}

    monkeypatch.setattr(bridge(), "step_with_contacts", none_found)
    data = ok(observe.world_step_observe(include_contacts=True))
    assert (data["contacts"], data["contacts_error"]) == ([], "NO_CONTACT_SENSORS")


def test_step_observe_backend_without_contacts_still_steps(monkeypatch):
    async def unsupported(steps, world=None):
        raise NotImplementedError

    monkeypatch.setattr(bridge(), "step_with_contacts", unsupported)
    data = ok(observe.world_step_observe(steps=4, include_contacts=True))
    assert (data["contacts_error"], data["observed_at_iterations"]) == ("NOT_IMPLEMENTED", 4)


def test_step_observe_says_the_world_advanced_when_the_read_fails(monkeypatch):
    async def gone(**kwargs):
        raise GazeboNotRunningError()

    monkeypatch.setattr(bridge(), "get_entity_states", gone)
    result = run(observe.world_step_observe(steps=4))
    assert result.error_code == "GAZEBO_NOT_RUNNING"
    assert result.data == {"steps_completed": 4, "observed_at_iterations": 4}


# Contacts.


def test_contacts_on_a_running_world():
    load({"box": (0, 0, 0.5), "high": (5, 0, 3)})
    data = ok(scene.scene_get_contacts())
    assert (data["count"], data["truncated"], data["observed_at_iterations"]) == (1, False, 0)
    assert data["mock"] is True
    assert data["approximation"]
    assert ok(scene.scene_get_contacts(model="high"))["contacts"] == []


def test_contacts_are_capped():
    load({f"m{i}": (2 * i, 0, 0.5) for i in range(101)})
    data = ok(scene.scene_get_contacts())
    assert (len(data["contacts"]), data["count"], data["truncated"]) == (100, 100, True)
    stepped = ok(observe.world_step_observe(include_contacts=True, models=["m0"]))
    assert (len(stepped["contacts"]), stepped["truncated"]) == (100, True)


def test_contacts_on_a_paused_world():
    ok(world.world_pause())
    assert run(scene.scene_get_contacts()).error_code == "WORLD_PAUSED"


def test_contacts_without_sensors(monkeypatch):
    async def no_sensors(**kwargs):
        from gazebo_mcp.utils.exceptions import NoContactSensorsError

        raise NoContactSensorsError("default")

    monkeypatch.setattr(bridge(), "get_contacts", no_sensors)
    result = run(scene.scene_get_contacts())
    assert result.error_code == "NO_CONTACT_SENSORS"
    assert len(result.suggestions) == 2


# Camera.


def test_camera_step_advances_the_world():
    data = ok(sensor.sensor_camera_image(topic=CAMERA, resolution="32x32", step=5))
    assert data["observed_at_iterations"] == 5
    assert data["frame_sim_time"] == pytest.approx(0.005)
    assert ok(world.world_get_stats())["iterations"] == 5


def test_camera_negative_step():
    result = run(sensor.sensor_camera_image(topic=CAMERA, step=-1))
    assert result.error_code == "INVALID_ARGUMENT"


@pytest.mark.parametrize(
    "step, operation, code",
    [
        (5, "capture a camera frame from '/camera'", "NO_FRAME_CAPTURED"),
        (0, "capture a camera frame from '/camera'", "GAZEBO_TIMEOUT"),
        (5, "read statistics of world 'default'", "GAZEBO_TIMEOUT"),
    ],
)
def test_camera_timeout_codes(monkeypatch, step, operation, code):
    async def silent(*args, **kwargs):
        raise GazeboTimeoutError(operation, 5.0)

    monkeypatch.setattr(bridge(), "sensor_camera_image", silent)
    assert run(sensor.sensor_camera_image(topic=CAMERA, step=step)).error_code == code


# Batch.


def test_batch_runs_are_comparable():
    load({"box": (0, 0, 0.5)})
    ok(world.world_step(steps=999))
    data = ok(
        batch.world_run_batch(
            [
                {"name": "pass", "steps": 20, "expect": [near("box", 0.5)]},
                {
                    "name": "fail",
                    "steps": 20,
                    "set_states": [{"name": "box", "x": 0, "y": 0, "z": 2}],
                    "expect": [near("box", 0.5)],
                },
                {"name": "after", "steps": 20, "expect": [near("box", 0.5)]},
            ]
        )
    )
    assert [r["passed"] for r in data["runs"]] == [True, False, True]
    assert (data["total"], data["passed"], data["failed"]) == (3, 2, 1)
    assert (data["paused"], data["truncated"]) == (True, False)
    for report in data["runs"]:
        assert report["sim_time"] == pytest.approx(20 * 0.001)
        assert report["observed_at_iterations"] == 20
        assert report["error"] is None
    assert ok(world.world_get_stats())["paused"] is True


@pytest.mark.parametrize(
    "extra",
    [
        {"set_states": [{"name": "ghost", "x": 0, "y": 0, "z": 0}]},
        {"models": ["ghost"]},
    ],
)
def test_batch_missing_model_is_a_run_error_and_the_batch_continues(extra):
    data = ok(
        batch.world_run_batch([{"name": "bad", "steps": 1, **extra}, {"name": "ok", "steps": 1}])
    )
    bad, good = data["runs"]
    assert bad["passed"] is False
    assert "MODEL_NOT_FOUND" in bad["error"] and "ghost" in bad["error"]
    assert (good["passed"], good["error"]) == (None, None)
    assert (data["passed"], data["failed"]) == (0, 1)


def test_batch_run_error_carries_the_real_cause(monkeypatch):
    async def gone(*args, **kwargs):
        raise GazeboNotRunningError()

    monkeypatch.setattr(bridge(), "step", gone)
    data = ok(batch.world_run_batch([{"name": "a", "steps": 1}]))
    assert data["runs"][0]["error"].startswith("GAZEBO_NOT_RUNNING: ")


@pytest.mark.parametrize(
    "runs",
    [
        [],
        {"name": "a", "steps": 1},
        [{"name": "a"}],
        [{"name": "a", "steps": 1, "step": 2}],
        [{"name": "a", "steps": 1, "set_states": [{"name": "box", "x": 0}]}],
        [{"name": "a", "steps": 1}, {"name": "b", "steps": 1, "expect": [{}]}],
        [{"name": "a", "steps": 1}] * 51,
    ],
)
def test_invalid_runs_execute_nothing(runs):
    result = run(batch.world_run_batch(runs))
    assert result.error_code == "INVALID_RUNS"
    assert batch.RUNS_GRAMMAR in result.error
    stats = ok(world.world_get_stats())
    assert (stats["paused"], stats["sim_time"]) == (False, 0.0)


# Every bridge call names the resolved world.

_SPIED = (
    "step",
    "set_physics",
    "seed",
    "get_world_stats",
    "pause",
    "resume",
    "reset",
    "spawn_entity",
    "get_model_state",
    "set_entity_state",
    "delete_entity",
    "get_model_list",
    "get_contacts",
    "step_with_contacts",
    "get_entity_states",
    "apply_wrench_topic",
    "clear_wrench",
    "command_joint",
    "command_joint_trajectory",
    "list_sensors",
    "sensor_snapshot",
    "sensor_camera_image",
    "param_list",
    "param_get",
    "param_set",
    "reset_world",
    "reset_simulation",
    "get_physics",
)

_LEAN_CALLS = {
    "world_step": lambda: world.world_step(),
    "world_set_physics": lambda: world.world_set_physics(rtf=1.0),
    "world_seed": lambda: world.world_seed(value=1),
    "world_get_stats": lambda: world.world_get_stats(),
    "world_pause": lambda: world.world_pause(),
    "world_resume": lambda: world.world_resume(),
    "world_reset": lambda: world.world_reset(),
    "scene_spawn": lambda: scene.scene_spawn(name="new", sdf=SDF),
    "scene_get_state": lambda: scene.scene_get_state(name="box"),
    "scene_set_state": lambda: scene.scene_set_state(name="box", x=0, y=0, z=1),
    "scene_remove": lambda: scene.scene_remove(name="box"),
    "scene_list_models": lambda: scene.scene_list_models(),
    "scene_get_contacts": lambda: scene.scene_get_contacts(),
    "world_step_observe": lambda: observe.world_step_observe(include_contacts=True),
    "world_run_batch": lambda: batch.world_run_batch(
        [{"name": "a", "steps": 1, "set_states": [{"name": "box", "x": 0, "y": 0, "z": 1}]}]
    ),
    "actuate_wrench": lambda: actuate.actuate_wrench(entity="box", fx=1.0),
    "actuate_clear_wrench": lambda: actuate.actuate_clear_wrench(entity="box"),
    "actuate_joint": lambda: actuate.actuate_joint(*JOINT, value=0.0),
    "actuate_joint_trajectory": lambda: actuate.actuate_joint_trajectory(
        JOINT[0], [{"positions": [0.0]}]
    ),
    "sensor_list": lambda: sensor.sensor_list(),
    "sensor_snapshot": lambda: sensor.sensor_snapshot(topic=CAMERA),
    "sensor_camera_image": lambda: sensor.sensor_camera_image(topic=CAMERA, resolution="8x8"),
    "param_list": lambda: param.param_list(),
    "param_get": lambda: param.param_get(name="gravity.z"),
    "param_set": lambda: param.param_set(name="p", value=1),
    "sim_reset": lambda: sim.sim_reset(),
}


@pytest.mark.parametrize("tool", sorted(_LEAN_CALLS))
def test_every_bridge_call_passes_the_resolved_world(monkeypatch, tool):
    monkeypatch.setenv("GAZEBO_WORLD_NAME", "arena")
    load({"box": (0, 0, 0.5)})
    b, worlds = bridge(), []

    def spy(real):
        if asyncio.iscoroutinefunction(real):

            async def recorded(*args, **kwargs):
                worlds.append(kwargs.get("world"))
                return await real(*args, **kwargs)

        else:

            def recorded(*args, **kwargs):
                worlds.append(kwargs.get("world"))
                return real(*args, **kwargs)

        return recorded

    for name in _SPIED:
        monkeypatch.setattr(b, name, spy(getattr(b, name)))
    ok(_LEAN_CALLS[tool]())
    assert worlds
    assert set(worlds) == {"arena"}


# A real backend (no Gazebo needed: managed state and bridge are patched).


def test_mock_is_exempt_from_the_unmanaged_refusal():
    ok(world.world_reset(world="never_started"))
    ok(batch.world_run_batch([{"name": "a", "steps": 1}], world="never_started"))


@pytest.fixture
def modern(monkeypatch):
    monkeypatch.setenv("GAZEBO_BACKEND", "modern")


def _forbid_bridge(monkeypatch, error):
    def raiser():
        raise error

    for module in (actuate, batch, observe, param, scene, sensor, sim, world):
        monkeypatch.setattr(module, "get_bridge", raiser, raising=False)


def test_unmanaged_world_is_refused_without_touching_the_bridge(modern, monkeypatch):
    for module in (world, batch):
        monkeypatch.setattr(module, "is_managed_world", lambda name: False)
    _forbid_bridge(monkeypatch, AssertionError("bridge touched"))
    for call in (world.world_reset(), batch.world_run_batch([{"name": "a", "steps": 1}])):
        result = run(call)
        assert result.error_code == "UNMANAGED_WORLD", result.error
        assert "confirm_unmanaged=true" in result.suggestions[0]


def test_confirm_unmanaged_proceeds(modern, monkeypatch):
    from gazebo_mcp.bridge import GazeboBridgeNode
    from gazebo_mcp.bridge.adapters.mock_adapter import MockGazeboAdapter

    for module in (world, batch):
        monkeypatch.setattr(module, "is_managed_world", lambda name: False)
    stand_in = GazeboBridgeNode(None, adapter=MockGazeboAdapter())
    for module in (batch, observe, scene, world):
        monkeypatch.setattr(module, "get_bridge", lambda: stand_in)
    try:
        ok(world.world_reset(confirm_unmanaged=True))
        ok(batch.world_run_batch([{"name": "a", "steps": 1}], confirm_unmanaged=True))
    finally:
        stand_in.destroy()


_REPRESENTATIVE = (
    "world_get_stats",
    "scene_list_models",
    "sensor_list",
    "param_list",
    "actuate_wrench",
)


@pytest.mark.parametrize("tool", _REPRESENTATIVE)
def test_missing_ros_is_reported_as_such(modern, monkeypatch, tool):
    _forbid_bridge(monkeypatch, ROS2NotConnectedError())
    assert run(_LEAN_CALLS[tool]()).error_code == "ROS2_NOT_CONNECTED"


class _DeadBridge:
    """Every method raises as a bridge does when Gazebo is down."""

    def __getattr__(self, name):
        def gone(*args, **kwargs):
            raise GazeboNotRunningError()

        return gone


@pytest.mark.parametrize("tool", sorted(set(_LEAN_CALLS) - {"world_reset", "world_run_batch"}))
def test_stopped_gazebo_is_reported_as_such(modern, tool):
    token = _bridge_helper.set_current_bridge(_DeadBridge())
    try:
        result = run(_LEAN_CALLS[tool]())
    finally:
        _bridge_helper.reset_current_bridge(token)
    assert result.success is False
    assert result.error_code == "GAZEBO_NOT_RUNNING", result.error


# ---------------------------------------------------------------------------
# Review findings (v0.4.0).


def test_sim_reset_is_a_full_reset():
    load({"box": (0, 0, 1)})
    ok(world.world_step(50))
    ok(sim.sim_reset())
    assert ok(world.world_get_stats())["sim_time"] == 0


def test_models_only_reset_refusal_is_passed_through(monkeypatch):
    async def refuse(world="default"):
        raise GazeboMCPError("cannot", "NOT_IMPLEMENTED", ["use the full reset"])

    monkeypatch.setattr(bridge().adapter, "reset_world", refuse)
    result = run(world.world_reset(models_only=True))
    assert (result.success, result.error_code) == (False, "NOT_IMPLEMENTED")
    assert result.suggestions == ["use the full reset"]


def test_wrench_reports_what_was_sent():
    data = ok(actuate.actuate_wrench("box", fx=5000.0, duration=2.0))
    assert data["force"] == [1000.0, 0.0, 0.0]
    assert data["requested_force"] == [5000.0, 0.0, 0.0]
    assert data["clamped"] is True
    assert (data["duration"], data["duration_requested"]) == (None, 2.0)
    assert data["duration_honoured"] is False
    assert ok(actuate.actuate_wrench("other", fx=1.0))["clamped"] is False


def test_joint_reports_what_was_sent():
    data = ok(actuate.actuate_joint(*JOINT, mode="vel", value=100.0))
    assert (data["value"], data["requested_value"], data["clamped"]) == (10.0, 100.0, True)


def test_trajectory_reports_what_was_sent():
    points = [{"positions": [0.5], "time_from_start": 1.0}]
    data = ok(actuate.actuate_joint_trajectory("jetank", points, joint_names=[JOINT[1]]))
    assert (data["points_sent"], data["clamped"]) == (points, False)


@pytest.mark.parametrize(
    "call",
    [
        lambda: world.world_step(1_000_001),
        lambda: sim.sim_step(1_000_001),
        lambda: observe.world_step_observe(1_000_001),
        lambda: sensor.sensor_camera_image(CAMERA, step=1_000_001),
    ],
)
def test_too_many_steps(call):
    result = run(call())
    assert result.error_code == "INVALID_ARGUMENT"
    assert ok(world.world_get_stats())["sim_time"] == 0


def test_too_many_steps_in_a_batch():
    result = run(batch.world_run_batch([{"name": "a", "steps": 1_000_001}]))
    assert result.error_code == "INVALID_RUNS"


@pytest.mark.parametrize("given, sent", [({"rtf": 0.5}, (0.001, 0.5)),
                                         ({"step_size": 0.002}, (0.002, 1.0))])
def test_set_physics_always_sends_both(monkeypatch, given, sent):
    seen = []
    real = bridge().set_physics

    async def record(step_size=None, rtf=None, world=None):
        seen.append((step_size, rtf))
        return await real(step_size=step_size, rtf=rtf, world=world)

    monkeypatch.setattr(bridge(), "set_physics", record)
    data = ok(world.world_set_physics(**given))
    assert seen == [sent]
    assert (data["step_size"], data["rtf"]) == sent
    assert data["step_size_verified"] is True and data["rtf_verified"] is False


def test_set_physics_with_an_unknown_current_value(monkeypatch):
    async def nothing(world="default"):
        return {}

    monkeypatch.setattr(bridge().adapter, "get_physics", nothing)
    result = run(world.world_set_physics(rtf=0.5))
    assert (result.success, result.error_code) == (False, "INVALID_ARGUMENT")


@pytest.mark.parametrize(
    "call", [lambda: world.world_set_physics(rtf=1.0), lambda: world.world_seed(1)]
)
def test_physics_and_seed_name_a_stopped_gazebo(monkeypatch, call):
    async def stopped(world="default"):
        raise GazeboNotRunningError()

    monkeypatch.setattr(bridge().adapter, "get_world_stats", stopped)
    assert run(call()).error_code == "GAZEBO_NOT_RUNNING"


def test_set_state_is_read_back_on_a_paused_world():
    load({"box": (0, 0, 1)})
    ok(world.world_pause())
    assert ok(scene.scene_set_state("box", 1, 2, 3))["verified"] is True


def test_set_state_that_did_nothing_fails(monkeypatch):
    async def ignored(name, pose, twist=None, world="default"):
        return True

    load({"box": (0, 0, 1)})
    ok(world.world_pause())
    monkeypatch.setattr(bridge().adapter, "set_entity_state", ignored)
    monkeypatch.setattr(scene, "_READBACK_DELAY_S", 0)
    result = run(scene.scene_set_state("box", 1, 2, 3))
    assert (result.success, result.error_code) == (False, "POSE_NOT_APPLIED")


def test_set_state_is_unknown_when_the_world_ran_during_the_readback(monkeypatch):
    async def ignored(name, pose, twist=None, world="default"):
        return True

    load({"box": (0, 0, 1)})
    ok(world.world_pause())
    monkeypatch.setattr(bridge().adapter, "set_entity_state", ignored)
    monkeypatch.setattr(scene, "_READBACK_DELAY_S", 0)
    read, stepped = bridge().get_model_state, []

    def read_while_stepping(name, **kwargs):
        if not stepped:
            stepped.append(run(bridge().adapter.step(5, world=kwargs["world"])))
        return read(name, **kwargs)

    monkeypatch.setattr(bridge(), "get_model_state", read_while_stepping)
    assert ok(scene.scene_set_state("box", 1, 2, 3))["verified"] is False


def test_set_state_on_a_running_world_is_unverified():
    load({"box": (0, 0, 1)})
    assert ok(scene.scene_set_state("box", 1, 2, 3))["verified"] is False


@pytest.mark.parametrize(
    "sdf, verified",
    [
        ("<sdf version='1.9'><model name='m'/></sdf>", True),
        ("<sdf version='1.9'><light name='m' type='point'/></sdf>", False),
        ("<sdf version='1.9'><actor name='m'/></sdf>", False),
    ],
)
def test_spawn_says_whether_it_was_checked(sdf, verified):
    assert ok(scene.scene_spawn("m", sdf))["verified"] is verified


def test_step_and_batch_report_the_pause_state_read(monkeypatch):
    real = bridge().adapter.step

    async def resumed(steps=1, world="default", progress_cb=None):
        result = await real(steps, world=world)
        bridge().adapter._world(world).paused = False
        return {**result, "paused": False, "overshoot": 3}

    monkeypatch.setattr(bridge().adapter, "step", resumed)
    data = ok(observe.world_step_observe(2))
    assert (data["paused"], data["overshoot"]) == (False, 3)
    assert ok(batch.world_run_batch([{"name": "a", "steps": 1}]))["paused"] is False


def test_batch_model_named_only_in_expect_must_exist():
    load({"box": (0, 0, 1)})
    run_item = {"name": "a", "steps": 1, "expect": [near("ghost", 1.0)]}
    report = ok(batch.world_run_batch([run_item]))["runs"][0]
    assert report["passed"] is False
    assert report["error"].startswith("MODEL_NOT_FOUND") and "ghost" in report["error"]

    absent = {"model": "ghost", "field": "exists", "op": "eq", "value": False}
    report = ok(batch.world_run_batch([{**run_item, "expect": [absent]}]))["runs"][0]
    assert (report["passed"], report["error"]) == (True, None)


def test_camera_too_large_after_a_step_says_the_world_advanced(monkeypatch):
    monkeypatch.setattr(sensor, "MAX_IMAGE_B64_BYTES", 10)
    result = run(sensor.sensor_camera_image(CAMERA, step=4))
    assert result.error_code == "IMAGE_TOO_LARGE"
    assert result.data == {"steps_completed": 4, "observed_at_iterations": 4}
    assert not any("quality" in s for s in result.suggestions)


@pytest.mark.parametrize("step, hint", [(100, "larger step"), (20_000, "last 10000 steps")])
def test_no_frame_says_the_world_advanced(monkeypatch, step, hint):
    async def silent(*args, **kwargs):
        error = GazeboTimeoutError("capture a camera frame from '/c'", 5.0)
        error.steps_completed, error.observed_at_iterations = step, step
        error.recorded_steps = min(step, 10_000)
        raise error

    monkeypatch.setattr(bridge(), "sensor_camera_image", silent)
    result = run(sensor.sensor_camera_image("/c", step=step))
    assert result.error_code == "NO_FRAME_CAPTURED"
    assert result.data == {"steps_completed": step, "observed_at_iterations": step}
    assert hint in result.error


def test_ground_plane_is_listed():
    load({"ground_plane": (0, 0, 0), "box": (0, 0, 1)})
    assert set(ok(scene.scene_list_models())["models"]) == {"ground_plane", "box"}


def test_mock_paused_contacts_name_the_way_out():
    ok(world.world_pause())
    result = run(scene.scene_get_contacts())
    assert "world_step_observe(include_contacts=true)" in result.suggestions[0]
