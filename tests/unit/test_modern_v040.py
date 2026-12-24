"""
``ModernGazeboAdapter`` over the ``gz`` command line, with ``gz_cli`` faked.

Messages are the real captures in ``tests/fixtures/gz``; only their time stamps
are moved. No Gazebo and no ROS node are needed.
"""

import asyncio
import base64
import copy
import importlib.util
import struct
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import pytest

pytest.importorskip("geometry_msgs")

from gazebo_mcp.bridge import GazeboBridgeNode, gz_cli  # noqa: E402
from gazebo_mcp.bridge.adapters import modern_adapter  # noqa: E402
from gazebo_mcp.bridge.adapters.modern_adapter import ModernGazeboAdapter  # noqa: E402
from gazebo_mcp.bridge.gazebo_interface import (  # noqa: E402
    EntityPose,
    EntityTwist,
    GazeboInterface,
    WorldInfo,
)
from gazebo_mcp.utils.exceptions import (  # noqa: E402
    GazeboMCPError,
    GazeboNotRunningError,
    GazeboServiceError,
    GazeboTimeoutError,
    GzCliNotFoundError,
    ModelNotFoundError,
    ModelSpawnError,
    NoContactSensorsError,
    RosBridgeUnavailableError,
    StepIncompleteError,
    WorldNotFoundError,
    WorldPausedError,
)

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "gz"
CAMERA = "/camera"
W = "probe"


def fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


def stamped(name: str, sim_time: float) -> dict:
    """A captured message with its header stamp moved to ``sim_time``."""
    message = copy.deepcopy(gz_cli.parse_last_json_object(fixture(name)))
    sec, nsec = divmod(round(sim_time * 1e9), 1_000_000_000)
    message["header"]["stamp"] = {"sec": str(sec), "nsec": nsec}
    return message


def contact_topic(index: int) -> str:
    return f"/world/{W}/model/box{index}/link/l/sensor/cs/contact"


class FakeGz:
    """A world behind the ``gz_cli`` functions, with 1 ms steps."""

    def __init__(self):
        self.paused = True
        self.iterations = 1000
        self.pending = 0
        self.chunk = 10**9  # steps done per statistics read
        self.stop_after = None  # total steps this world will ever do
        self.run_rate = 100  # iterations per read while running
        self.topics = [CAMERA]
        self.contact = []
        self.message = None  # topic -> message; None stands for silence
        self.failed = False
        self.events = []
        self.handles = []
        self.lock = threading.Lock()

    @property
    def sim_time(self):
        return self.iterations / 1000

    def world_stats(self, world, timeout=3.0):
        with self.lock:
            done = min(self.pending, self.chunk)
            if self.stop_after is not None:
                done = min(done, self.stop_after)
                self.stop_after -= done
            self.iterations += done
            self.pending -= done
            if not self.paused:
                self.iterations += self.run_rate
            return {
                "sim_time": self.sim_time,
                "real_time": 1.0,
                "iterations": self.iterations,
                "paused": self.paused,
                "rtf": None,
                "step_size": None,
            }

    def world_control(self, world, *, pause=None, multi_step=0, reset=None, timeout=5.0):
        self.events.append(("control", pause, multi_step, reset))
        with self.lock:
            if pause is not None:
                self.paused = pause
            self.pending += multi_step
        return True

    def open_subscription(self, topic):
        self.events.append(("subscribe", topic))
        handle = SimpleNamespace(topic=topic, failed=False, closed=False)
        self.handles.append(handle)
        return handle

    def collect_subscription(self, handle, settle=0.2):
        handle.closed = True
        handle.failed = self.failed
        return None if self.message is None else self.message(handle.topic)

    def close_subscription(self, handle):
        handle.closed = True

    def install(self, monkeypatch):
        fakes = {
            "gz_bin": lambda: "gz",
            "world_stats": self.world_stats,
            "world_control": self.world_control,
            "open_subscription": self.open_subscription,
            "collect_subscription": self.collect_subscription,
            "close_subscription": self.close_subscription,
            "list_worlds": lambda timeout=3.0: [W],
            "topic_list": lambda timeout=3.0: list(self.topics),
            "contact_topics": lambda world, model=None, timeout=3.0: list(self.contact),
            "scene_model_names": lambda world, timeout=5.0: gz_cli.parse_scene_model_names(
                fixture("scene_info.txt")
            ),
            "pose_snapshot": lambda world, timeout=3.0: gz_cli.parse_pose_snapshot(
                gz_cli.parse_last_json_object(fixture("pose_info_paused.json"))
            ),
            "camera_frame": lambda topic, timeout=5.0: gz_cli.parse_last_json_object(
                fixture("camera.json")
            ),
            "generate_world_sdf": lambda world, timeout=8.0: gz_cli.decode_stringmsg(
                fixture("world_sdf_stringmsg.txt")
            ),
        }
        for name, fake in fakes.items():
            monkeypatch.setattr(gz_cli, name, fake)

    def controls(self):
        return [event[1:] for event in self.events if event[0] == "control"]

    def order(self):
        return [
            f"multi_step {e[2]}" if e[0] == "control" and e[2] else
            ("pause" if e[0] == "control" else "subscribe")
            for e in self.events
        ]


@pytest.fixture
def gz(monkeypatch):
    fake = FakeGz()
    fake.install(monkeypatch)
    return fake


@pytest.fixture
def clock(monkeypatch):
    """Sleeping advances a fake clock, so deadlines pass at once."""
    now = [0.0]
    real_sleep = asyncio.sleep

    async def sleep(seconds):
        now[0] += seconds
        await real_sleep(0)

    monkeypatch.setattr(asyncio, "sleep", sleep)
    monkeypatch.setattr(modern_adapter, "_clock", lambda: now[0])
    return now


@pytest.fixture
def adapter():
    return ModernGazeboAdapter(node=None, default_world=W)


def run(coro):
    return asyncio.run(coro)


def guarded_calls(adapter):
    return [
        lambda: adapter.get_world_stats(W),
        lambda: adapter.list_entities(W),
        lambda: adapter.get_entity_states(W),
        lambda: adapter.list_sensors(W),
        lambda: adapter.sensor_snapshot("/imu", W),
        lambda: adapter.param_list(W),
        lambda: adapter.param_get("p", W),
        lambda: adapter.param_set("p", 1, W),
        lambda: adapter.sensor_camera_image(CAMERA, world=W),
        lambda: adapter.get_contacts(world=W),
        lambda: adapter.step_with_contacts(1, W),
        lambda: adapter.step(1, W),
        lambda: adapter.pause_simulation(W),
        lambda: adapter.reset_simulation(W),
        lambda: adapter.get_world_sdf(W),
        lambda: adapter.apply_wrench_topic("box", world=W),
        lambda: adapter.clear_wrench("box", world=W),
        lambda: adapter.command_joint("m", "j", "pos", 0.0, world=W),
        lambda: adapter.command_joint_trajectory("m", [], world=W),
    ]


# World guard.


@pytest.mark.parametrize(
    "gz_bin, worlds, error",
    [
        (None, [], GzCliNotFoundError),
        ("gz", [], GazeboNotRunningError),
        ("gz", ["other"], WorldNotFoundError),
        ("gz", [W], GazeboTimeoutError),
    ],
)
def test_every_read_and_publish_needs_the_world(gz, adapter, monkeypatch, gz_bin, worlds, error):
    monkeypatch.setattr(gz_cli, "gz_bin", lambda: gz_bin)
    monkeypatch.setattr(gz_cli, "world_stats", lambda world, timeout=3.0: None)
    monkeypatch.setattr(gz_cli, "list_worlds", lambda timeout=3.0: worlds)
    for call in guarded_calls(adapter):
        with pytest.raises(error) as caught:
            run(call())
        if error is WorldNotFoundError:
            assert caught.value.available_worlds == ["other"]
    assert gz.events == []


def test_list_entities_distinguishes_silence_from_empty(gz, adapter, monkeypatch):
    monkeypatch.setattr(gz_cli, "scene_model_names", lambda world, timeout=5.0: [])
    assert run(adapter.list_entities(W)) == []
    monkeypatch.setattr(gz_cli, "scene_model_names", lambda world, timeout=5.0: None)
    for call in (adapter.list_entities, adapter.get_entity_states, adapter.get_world_properties):
        with pytest.raises(GazeboNotRunningError):
            run(call(W))


def test_entity_states_are_exactly_the_scene_models(gz, adapter):
    states = run(adapter.get_entity_states(W))
    assert set(states) == set(gz_cli.parse_scene_model_names(fixture("scene_info.txt")))
    assert not {"l", "v", "sun", "sunVisual"} & set(states)
    assert states["box"]["position"][2] == pytest.approx(0.5, abs=1e-3)
    assert run(adapter.get_entity_state("box", W))["pose"] == states["box"]
    with pytest.raises(ModelNotFoundError):
        run(adapter.get_entity_state("l", W))


def test_world_properties_report_real_time_and_pause_state(gz, adapter):
    info = run(adapter.get_world_properties(W))
    assert (info.sim_time, info.paused) == (1.0, True)
    assert "box" in info.models


# Pause and reset.


@pytest.mark.parametrize("paused", [True, False])
def test_reset_preserves_the_pause_state(gz, adapter, paused):
    gz.paused = paused
    assert run(adapter.reset_simulation(W))
    assert run(adapter.reset_world(W))
    assert gz.controls() == [(paused, 0, "all"), (paused, 0, "model_only")]


def test_pause_resume_and_refusal(gz, adapter, monkeypatch):
    run(adapter.pause_simulation(W))
    run(adapter.unpause_simulation(W))
    assert gz.controls() == [(True, 0, None), (False, 0, None)]
    monkeypatch.setattr(gz_cli, "world_control", lambda world, **kwargs: False)
    for call in (adapter.pause_simulation, adapter.reset_simulation, adapter.step):
        with pytest.raises(GazeboServiceError):
            run(call(world=W))


# Step completion.


def test_step_on_a_running_world_pauses_first(gz, clock, adapter):
    gz.paused = False
    result = run(adapter.step(100, W))
    assert gz.order() == ["pause", "multi_step 100"]
    assert result == {
        "sim_time": gz.sim_time,
        "steps": 100,
        "paused": True,
        "iterations": gz.iterations,
    }


def test_slow_but_advancing_step_completes(gz, clock, adapter):
    gz.chunk = 5  # 200 steps take 40 polls: longer than the stall limit
    result = run(adapter.step(200, W))
    assert result["iterations"] == 1200
    assert clock[0] > modern_adapter.STEP_STALL_S


def test_stalled_step_raises(gz, clock, adapter):
    gz.chunk, gz.stop_after = 101, 101
    with pytest.raises(StepIncompleteError) as caught:
        run(adapter.step(3000, W))
    assert caught.value.iterations_reached == 101
    assert "may still execute" in caught.value.message


def test_step_has_an_overall_cap(gz, clock, adapter):
    gz.chunk = 1
    with pytest.raises(StepIncompleteError) as caught:
        run(adapter.step(1000, W))
    assert 0 < caught.value.iterations_reached < 1000
    assert clock[0] >= modern_adapter.STEP_MIN_CAP_S


def test_leftover_steps_are_not_counted(gz, clock, adapter):
    gz.pending, gz.chunk = 300, 100  # an earlier step is still executing
    result = run(adapter.step(50, W))
    assert result["iterations"] == 1000 + 300 + 50


def test_world_that_will_not_pause(gz, clock, adapter, monkeypatch):
    gz.paused = False
    monkeypatch.setattr(gz_cli, "world_control", lambda world, **kwargs: True)
    with pytest.raises(GazeboServiceError, match="did not pause"):
        run(adapter.step(1, W))


def test_concurrent_steps_do_not_count_each_other(gz, clock, adapter):
    gz.chunk = 7

    async def both():
        return await asyncio.gather(adapter.step(50, W), adapter.step(50, W))

    assert [r["iterations"] for r in run(both())] == [1050, 1100]


@pytest.mark.parametrize("steps", [0, -1])
def test_step_needs_a_positive_count(gz, adapter, steps):
    for call in (adapter.step, adapter.step_with_contacts):
        with pytest.raises(ValueError):
            run(call(steps, W))
    assert gz.events == []


# Subscribe, then step.


@pytest.mark.parametrize("camera", [False, True])
def test_capture_order_on_a_running_world(gz, clock, adapter, camera):
    gz.paused = False
    gz.contact = [contact_topic(0)]
    gz.message = lambda topic: stamped(
        "camera.json" if camera else "contact.json", gz.sim_time
    )
    if camera:
        run(adapter.sensor_camera_image(CAMERA, world=W, step=100))
    else:
        run(adapter.step_with_contacts(100, W))
    assert gz.order() == ["pause", "subscribe", "multi_step 100"]
    assert all(handle.closed for handle in gz.handles)


def test_step_with_contacts_reports_contacts_and_stamp(gz, clock, adapter):
    gz.contact = [contact_topic(0)]
    gz.message = lambda topic: stamped("contact.json", gz.sim_time)
    result = run(adapter.step_with_contacts(100, W))
    assert result["step"]["iterations"] == 1100
    assert result["contacts"][0]["collision1"] == "box::l::c"
    assert result["topics"] == gz.contact
    assert result["contacts_sim_time"] == pytest.approx(1.1)
    assert result["last_contact_sim_time"] is None
    assert result["topics_truncated"] is False


def test_step_with_contacts_without_sensors_just_steps(gz, clock, adapter):
    result = run(adapter.step_with_contacts(10, W))
    assert result["step"]["iterations"] == 1010
    assert (result["contacts"], result["topics"]) == ([], [])
    assert gz.handles == []


def test_contact_that_ended_during_the_step(gz, clock, adapter):
    gz.contact = [contact_topic(0)]
    gz.message = lambda topic: stamped("contact.json", 1.05)
    result = run(adapter.step_with_contacts(300, W))
    assert result["contacts"] == []
    assert result["last_contact_sim_time"] == pytest.approx(1.05)


def test_stale_stamp_is_not_a_capture(gz, clock, adapter):
    # A new subscriber on a paused world gets the frame stamped at the baseline.
    gz.message = lambda topic: stamped("camera.json", 1.0)
    with pytest.raises(GazeboTimeoutError):
        run(adapter.sensor_camera_image(CAMERA, world=W, step=100))
    gz.iterations = 1000
    gz.contact = [contact_topic(0)]
    gz.message = lambda topic: stamped("contact.json", 1.0)
    result = run(adapter.step_with_contacts(10, W))
    assert result["contacts"] == []
    assert result["contacts_sim_time"] is None and result["last_contact_sim_time"] is None


def test_long_step_records_only_the_last_500(gz, clock, adapter):
    gz.contact = [contact_topic(0)]
    result = run(adapter.step_with_contacts(1200, W))
    assert gz.order() == ["multi_step 700", "subscribe", "multi_step 500"]
    assert result["step"]["steps"] == 1200
    assert result["step"]["iterations"] == 2200


@pytest.mark.parametrize("stop_after, reached", [(300, 300), (900, 900)])
def test_long_step_reports_the_total_reached(gz, clock, adapter, stop_after, reached):
    gz.contact = [contact_topic(0)]
    gz.stop_after = stop_after
    with pytest.raises(StepIncompleteError) as caught:
        run(adapter.step_with_contacts(1200, W))
    assert (caught.value.steps, caught.value.iterations_reached) == (1200, reached)
    assert all(handle.closed for handle in gz.handles)


def test_more_topics_than_subscriptions_is_flagged(gz, clock, adapter):
    gz.contact = [contact_topic(i) for i in range(20)]
    result = run(adapter.step_with_contacts(10, W))
    assert result["topics_truncated"] is True
    assert result["topics"] == gz.contact[:16]
    assert len(gz.handles) == 16


def test_failed_subscription_is_not_silence(gz, clock, adapter):
    gz.contact = [contact_topic(0)]
    gz.failed = True
    with pytest.raises(GazeboServiceError):
        run(adapter.step_with_contacts(10, W))


def test_cancelled_capture_reaps_its_subscriptions(gz, adapter):
    gz.contact = [contact_topic(i) for i in range(3)]

    async def cancel_while_settling():
        task = asyncio.ensure_future(adapter.step_with_contacts(10, W))
        while len(gz.handles) < 3:
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    run(cancel_while_settling())
    assert all(handle.closed for handle in gz.handles)


# Contacts on a running world.


def test_get_contacts_on_a_paused_world(gz, adapter):
    gz.contact = [contact_topic(0)]
    with pytest.raises(WorldPausedError) as caught:
        run(adapter.get_contacts(world=W))
    assert "include_contacts=true" in caught.value.suggestions[0]
    assert gz.handles == []


def test_get_contacts_without_sensors(gz, adapter):
    gz.paused = False
    with pytest.raises(NoContactSensorsError) as caught:
        run(adapter.get_contacts("box", world=W))
    assert isinstance(caught.value, LookupError)
    assert caught.value.error_code == "NO_CONTACT_SENSORS"


def running_contacts(gz, message_age):
    gz.paused = False
    gz.contact = [contact_topic(0)]
    # Collected after the end-of-window read: an ongoing contact is at or past it.
    gz.message = (
        None if message_age is None
        else lambda topic: stamped("contact.json", gz.sim_time - message_age)
    )


def test_get_contacts_parses_the_capture(gz, clock, adapter):
    running_contacts(gz, 0.0)
    result = run(adapter.get_contacts(world=W))
    assert result["contacts"][0]["collision2"] == "ground::l::c"
    assert result["topics"] == gz.contact
    assert result["observed_at_iterations"] == gz.iterations
    assert result["contacts_sim_time"] == pytest.approx(gz.sim_time)
    assert result["last_contact_sim_time"] is None


def test_get_contacts_ended_contact_is_zero_contacts(gz, clock, adapter):
    running_contacts(gz, 0.5)
    result = run(adapter.get_contacts(world=W))
    assert result["contacts"] == []
    assert result["last_contact_sim_time"] == pytest.approx(gz.sim_time - 0.5)


def test_get_contacts_silence_while_advancing_is_zero_contacts(gz, clock, adapter):
    running_contacts(gz, None)
    result = run(adapter.get_contacts(world=W))
    assert (result["contacts"], result["topics"]) == ([], gz.contact)


def test_get_contacts_needs_sim_time_to_advance(gz, clock, adapter):
    running_contacts(gz, None)
    gz.run_rate = 0
    with pytest.raises(WorldPausedError, match="did not advance"):
        run(adapter.get_contacts(world=W))


# Camera.


def png_size(data: bytes) -> tuple[int, int]:
    return struct.unpack(">II", data[16:24])


def test_camera_on_a_paused_world_needs_a_step(gz, adapter):
    with pytest.raises(WorldPausedError) as caught:
        run(adapter.sensor_camera_image(CAMERA, world=W))
    assert "step=100" in caught.value.suggestions[0]


def test_camera_frame_is_the_captured_image(gz, adapter):
    gz.paused = False
    image = run(adapter.sensor_camera_image(CAMERA, world=W))
    assert image["data"].startswith(b"\x89PNG")
    assert png_size(image["data"]) == (image["width"], image["height"]) == (64, 48)
    assert (image["format"], image["synthetic"], image["backend"]) == ("png", False, "modern")
    assert image["frame_sim_time"] == pytest.approx(0.475)
    assert image["observed_at_iterations"] == gz.iterations
    assert base64.b64encode(image["data"])

    small = run(adapter.sensor_camera_image(CAMERA, "32x24", world=W))
    assert png_size(small["data"]) == (32, 24)
    assert (small["source_width"], small["source_height"]) == (64, 48)


def test_camera_step_returns_the_frame_stamp(gz, clock, adapter):
    gz.message = lambda topic: stamped("camera.json", gz.sim_time)
    image = run(adapter.sensor_camera_image(CAMERA, world=W, step=100))
    assert image["frame_sim_time"] == pytest.approx(1.1)
    assert image["observed_at_iterations"] == 1100


def test_camera_errors(gz, clock, adapter):
    with pytest.raises(KeyError):
        run(adapter.sensor_camera_image("/nope", world=W))
    with pytest.raises(GazeboTimeoutError):
        run(adapter.sensor_camera_image(CAMERA, world=W, step=100))
    with pytest.raises(ValueError):
        run(adapter.sensor_camera_image(CAMERA, world=W, step=-1))


# Other reads.


def test_silent_sensor_on_a_paused_world(gz, adapter, monkeypatch):
    monkeypatch.setattr(adapter, "_gz_snapshot", lambda topic: None)
    with pytest.raises(WorldPausedError):
        run(adapter.sensor_snapshot("/imu", W))
    gz.paused = False
    with pytest.raises(KeyError):
        run(adapter.sensor_snapshot("/imu", W))


def test_list_sensors_from_topics(gz, adapter):
    gz.topics = [CAMERA, "/clock"]
    assert [s["topic"] for s in run(adapter.list_sensors(W))] == [CAMERA]
    gz.topics = []
    with pytest.raises(GazeboTimeoutError):
        run(adapter.list_sensors(W))


def test_world_sdf(gz, adapter, monkeypatch):
    assert "<world name='probe'>" in run(adapter.get_world_sdf(W))
    monkeypatch.setattr(gz_cli, "generate_world_sdf", lambda world, timeout=8.0: None)
    with pytest.raises(GazeboServiceError):
        run(adapter.get_world_sdf(W))


def test_missing_ros_service(adapter):
    client = SimpleNamespace(
        srv_name="/world/probe/create", wait_for_service=lambda timeout_sec: False
    )
    with pytest.raises(RosBridgeUnavailableError) as caught:
        run(adapter._call_service_async(client, None, "spawn_entity"))
    assert caught.value.service == "/world/probe/create"


def test_interface_defaults():
    class Backend:
        def get_backend_name(self):
            return "classic"

        async def get_world_properties(self, world):
            return WorldInfo(name=world, sim_time=2.5, models=["a"], paused=True)

        async def list_entities(self, world):
            return ["a"]

        async def get_entity_state(self, name, world):
            return {"pose": {"position": (1, 2, 3), "orientation": (0, 0, 0, 1)}}

    stats = run(GazeboInterface.get_world_stats(Backend(), W))
    assert (stats["sim_time"], stats["paused"], stats["iterations"]) == (2.5, True, None)
    assert run(GazeboInterface.get_entity_states(Backend(), W)) == {
        "a": {"position": [1, 2, 3], "orientation": [0, 0, 0, 1]}
    }
    for call in (
        GazeboInterface.get_contacts(Backend()),
        GazeboInterface.step_with_contacts(Backend(), 1),
        GazeboInterface.get_world_sdf(Backend()),
    ):
        with pytest.raises(NotImplementedError):
            run(call)


# The event loop stays free.


@pytest.mark.parametrize("operation", ["step", "pause_simulation", "sensor_camera_image"])
def test_blocking_gz_calls_leave_the_event_loop_free(gz, adapter, monkeypatch, operation):
    gz.paused = operation == "step"

    def slow_stats(world, timeout=3.0):
        time.sleep(0.5)
        return gz.world_stats(world)

    monkeypatch.setattr(gz_cli, "world_stats", slow_stats)
    calls = {
        "step": lambda: adapter.step(10, W),
        "pause_simulation": lambda: adapter.pause_simulation(W),
        "sensor_camera_image": lambda: adapter.sensor_camera_image(CAMERA, world=W),
    }

    async def with_heartbeat():
        ticks = 0

        async def heartbeat():
            nonlocal ticks
            while True:
                await asyncio.sleep(0.05)
                ticks += 1

        task = asyncio.ensure_future(heartbeat())
        await calls[operation]()
        task.cancel()
        return ticks

    assert run(with_heartbeat()) >= 5


def test_shutdown(adapter):
    adapter.node = SimpleNamespace(destroy_client=lambda client: None)
    adapter._spawn_clients["w"] = object()
    adapter.shutdown()
    assert not hasattr(adapter, "_control_clients")
    assert adapter._spawn_clients == {}


def test_live_camera_iterations_are_read_after_the_frame(gz, adapter, monkeypatch):
    gz.paused = False

    def slow_frame(topic, **kwargs):
        gz.iterations += 5000  # sim time passes while waiting for the frame
        return stamped("camera.json", gz.sim_time)

    monkeypatch.setattr(gz_cli, "camera_frame", slow_frame)
    image = run(adapter.sensor_camera_image(CAMERA, world=W))
    assert image["observed_at_iterations"] / 1000 >= image["frame_sim_time"]


def test_camera_with_a_failed_topic_listing_is_not_an_unknown_topic(gz, adapter):
    gz.topics = []
    with pytest.raises(GazeboTimeoutError, match="list topics"):
        run(adapter.sensor_camera_image(CAMERA, world=W))


# ---------------------------------------------------------------------------
# Gazebo answers "success" once a spawn, delete or pose request is queued, also
# when it then does nothing. The adapter checks the scene itself.


@pytest.fixture
def scene(gz, clock, adapter, monkeypatch):
    """A scene holding ``box``; ``scene.effect`` runs when a request is accepted."""
    pytest.importorskip("ros_gz_interfaces")
    state = SimpleNamespace(models=["box"], effect=lambda: None, requests=[])
    monkeypatch.setattr(gz_cli, "scene_model_names", lambda world, timeout=5.0: list(state.models))
    for name in ("_get_spawn_client", "_get_delete_client", "_get_set_pose_client"):
        monkeypatch.setattr(adapter, name, lambda world: None)

    async def accepted(client, request, operation):
        state.requests.append(operation)
        state.effect()
        return SimpleNamespace(success=True)

    monkeypatch.setattr(adapter, "_call_service_async", accepted)
    return state


POSE = EntityPose(position=(0.0, 0.0, 1.0), orientation=(0.0, 0.0, 0.0, 1.0))
BALL = "<sdf version='1.9'><model name='ball'/></sdf>"


def test_spawn_waits_until_the_model_is_there(scene, adapter):
    scene.effect = lambda: scene.models.append("ball")
    assert run(adapter.spawn_entity("ball", BALL, POSE, W))


def test_spawn_refuses_a_name_that_exists(scene, adapter):
    with pytest.raises(ModelSpawnError, match="already exists"):
        run(adapter.spawn_entity("box", BALL, POSE, W))
    assert scene.requests == []


def test_spawn_that_gazebo_dropped_is_a_failure(scene, adapter):
    with pytest.raises(ModelSpawnError, match="did not appear"):
        run(adapter.spawn_entity("ball", BALL, POSE, W))


def test_spawning_a_light_is_not_checked_as_a_model(scene, adapter):
    light = "<sdf version='1.9'><light name='lamp' type='point'/></sdf>"
    assert run(adapter.spawn_entity("lamp", light, POSE, W))


def test_delete_waits_until_the_model_is_gone(scene, adapter):
    scene.effect = scene.models.clear
    assert run(adapter.delete_entity("box", W))


def test_delete_that_gazebo_dropped_is_a_failure(scene, adapter):
    with pytest.raises(GazeboServiceError, match="still there"):
        run(adapter.delete_entity("box", W))


def test_unknown_models_are_not_deleted_or_moved(scene, adapter):
    with pytest.raises(ModelNotFoundError):
        run(adapter.delete_entity("nope", W))
    with pytest.raises(ModelNotFoundError):
        run(adapter.set_entity_state("nope", POSE, world=W))
    assert scene.requests == []
    assert run(adapter.set_entity_state("box", POSE, world=W))


def test_velocity_is_unknown_and_cannot_be_set(scene, adapter):
    assert run(adapter.get_entity_state("box", W))["twist"] is None
    twist = EntityTwist(linear=(1.0, 0.0, 0.0), angular=(0.0, 0.0, 0.0))
    with pytest.raises(GazeboMCPError) as caught:
        run(adapter.set_entity_state("box", POSE, twist, W))
    assert caught.value.error_code == "NOT_IMPLEMENTED"
    assert scene.requests == []


def test_model_list_takes_one_snapshot(gz, adapter, monkeypatch):
    calls = []
    original = gz_cli.pose_snapshot
    monkeypatch.setattr(
        gz_cli, "pose_snapshot", lambda *a, **k: calls.append(1) or original(*a, **k)
    )
    bridge = GazeboBridgeNode(None, adapter=adapter, world=W)
    models = bridge.get_model_list(world=W)
    assert len(models) > 1 and len(calls) == 1
    assert all(m.pose["position"] and m.twist is None for m in models)


# A publish that reaches nothing is an error.


class FakePublisher:
    def __init__(self, subscribers):
        self.subscribers = subscribers
        self.sent = []

    def get_subscription_count(self):
        return self.subscribers

    def publish(self, message):
        self.sent.append(message)


def actuator(monkeypatch, subscribers=1, info=None):
    """An adapter whose publishers are fakes, over a fake gz topic."""
    publishers = {}
    node = SimpleNamespace(
        create_publisher=lambda msg_type, topic, qos: publishers.setdefault(
            topic, FakePublisher(subscribers)
        )
    )
    info = info or {"publishers": True, "subscribers": True}
    monkeypatch.setattr(gz_cli, "topic_info", lambda topic, timeout=8.0: dict(info))
    return ModernGazeboAdapter(node, default_world=W), publishers


# The -e dev environment has no trajectory_msgs.
NEEDS_TRAJECTORY_MSGS = pytest.mark.skipif(
    importlib.util.find_spec("trajectory_msgs") is None, reason="needs trajectory_msgs"
)

COMMANDS = {
    "wrench": lambda a, name: a.apply_wrench_topic(name, world=W),
    "clear": lambda a, name: a.clear_wrench(name, world=W),
    "joint": lambda a, name: a.command_joint(name, "j", "pos", 0.0, world=W),
    "trajectory": lambda a, name: a.command_joint_trajectory(name, [], world=W),
}


PARAMS = [
    pytest.param(command, id=name, marks=[NEEDS_TRAJECTORY_MSGS] if name == "trajectory" else [])
    for name, command in COMMANDS.items()
]


def sent(publishers):
    return [message for p in publishers.values() for message in p.sent]


@pytest.mark.parametrize("command", PARAMS)
def test_command_is_published_when_something_listens(gz, monkeypatch, command):
    adapter, publishers = actuator(monkeypatch)
    assert run(command(adapter, "box")) is True
    assert len(sent(publishers)) == 1


@pytest.mark.parametrize("command", PARAMS)
def test_command_without_a_ros_subscriber_is_an_error(gz, clock, monkeypatch, command):
    adapter, publishers = actuator(monkeypatch, subscribers=0)
    with pytest.raises(GazeboMCPError) as caught:
        run(command(adapter, "box"))
    assert caught.value.error_code == "ROS_BRIDGE_UNAVAILABLE"
    assert sent(publishers) == []


@pytest.mark.parametrize("command", PARAMS)
def test_command_nothing_in_gazebo_listens_to_is_an_error(gz, monkeypatch, command):
    adapter, publishers = actuator(monkeypatch, info={"publishers": True, "subscribers": False})
    with pytest.raises(GazeboMCPError) as caught:
        run(command(adapter, "box"))
    assert caught.value.error_code == "ACTUATE_OP_FAILED"
    assert sent(publishers) == []


@pytest.mark.parametrize("command", PARAMS)
def test_command_to_an_unknown_model_is_an_error(gz, monkeypatch, command):
    adapter, publishers = actuator(monkeypatch)
    with pytest.raises(ModelNotFoundError):
        run(command(adapter, "nope"))
    assert sent(publishers) == []


def test_joint_consumed_by_a_ros_controller_needs_no_gazebo_listener(gz, monkeypatch):
    adapter, publishers = actuator(monkeypatch, info={"publishers": False, "subscribers": False})
    assert run(adapter.command_joint("box", "j", "pos", 0.0, world=W)) is True
    assert len(sent(publishers)) == 1


def test_persistent_wrench_uses_the_persistent_topic(gz, monkeypatch):
    adapter, publishers = actuator(monkeypatch)
    run(adapter.apply_wrench_topic("box", world=W))
    run(adapter.apply_wrench_topic("box", persistent=True, world=W))
    assert list(publishers) == [f"/world/{W}/wrench", f"/world/{W}/wrench/persistent"]


def test_param_set_of_an_undeclared_parameter_fails(gz, adapter, monkeypatch):
    # gz prints both the failure and "successfully set", and exits 0.
    output = fixture("param_set_undeclared.txt")
    monkeypatch.setattr(
        "subprocess.run",
        lambda *a, **k: SimpleNamespace(returncode=0, stdout=output, stderr=""),
    )
    assert run(adapter.param_set("nope", 1.0, W)) is False
