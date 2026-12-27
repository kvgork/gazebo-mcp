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
import subprocess
import threading
import time
from pathlib import Path
from types import SimpleNamespace

import anyio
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
# Taken before any test fakes them.
REAL_SUBSCRIPTIONS = {
    name: getattr(gz_cli, name)
    for name in ("open_subscription", "collect_subscription", "close_subscription")
}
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
    monkeypatch.setattr(modern_adapter, "_PHYSICS_SET", {}, raising=False)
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
    assert gz.controls() == [(paused, 0, "all")]


def test_models_only_reset_is_not_implemented(gz, adapter):
    """gz Harmonic answers success to a model_only reset and does nothing."""
    with pytest.raises(GazeboMCPError) as caught:
        run(adapter.reset_world(W))
    assert caught.value.error_code == "NOT_IMPLEMENTED"
    assert "full reset" in caught.value.suggestions[0]
    assert gz.events == []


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


def test_snapshot_of_a_paused_world_is_not_a_stale_sample(gz, adapter, monkeypatch):
    gz.topics = ["/imu"]
    monkeypatch.setattr(adapter, "_gz_snapshot", lambda topic: {"stale": True})
    with pytest.raises(WorldPausedError):
        run(adapter.sensor_snapshot("/imu", W))


@pytest.mark.parametrize("paused", [True, False])
def test_snapshot_of_an_unknown_topic(gz, adapter, paused):
    gz.paused = paused
    with pytest.raises(KeyError):
        run(adapter.sensor_snapshot("/nope", W))


def test_silent_topic_on_a_running_world_is_not_unknown(gz, adapter, monkeypatch):
    gz.paused, gz.topics = False, ["/imu"]
    monkeypatch.setattr(adapter, "_gz_snapshot", lambda topic: None)
    with pytest.raises(GazeboTimeoutError, match="/imu"):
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


# ---------------------------------------------------------------------------
# Review findings (v0.4.0).


@pytest.mark.parametrize("call", [
    lambda a: a.sensor_snapshot("/imu", W),
    lambda a: a.sensor_camera_image(CAMERA, world=W),
    lambda a: a.list_sensors(W),
])
def test_failed_topic_listing_is_a_timeout(gz, adapter, monkeypatch, call):
    monkeypatch.setattr(gz_cli, "topic_list", lambda timeout=8.0: None)
    with pytest.raises(GazeboTimeoutError, match="list topics"):
        run(call(adapter))


@pytest.mark.parametrize("call", [
    lambda a: a.step_with_contacts(10, W),
    lambda a: a.get_contacts(world=W),
])
def test_failed_contact_listing_is_not_no_sensors(gz, adapter, monkeypatch, call):
    gz.paused = False
    monkeypatch.setattr(gz_cli, "contact_topics", lambda world, model=None, timeout=8.0: None)
    with pytest.raises(GazeboTimeoutError, match="list topics"):
        run(call(adapter))
    assert gz.events == []


def test_failed_world_listing_is_a_timeout(gz, adapter, monkeypatch):
    monkeypatch.setattr(gz_cli, "world_stats", lambda world, timeout=3.0: None)
    monkeypatch.setattr(gz_cli, "list_worlds", lambda timeout=8.0: None)
    with pytest.raises(GazeboTimeoutError):
        run(adapter.get_world_stats(W))


def test_missing_contact_sensors_names_the_limit_of_the_search(gz, adapter):
    gz.paused = False
    with pytest.raises(NoContactSensorsError, match="default topic names"):
        run(adapter.get_contacts(world=W))


def test_sensor_list_is_limited_to_the_world_and_claims_no_activity(gz, adapter):
    mine = contact_topic(0)
    gz.topics = [CAMERA, mine, mine.replace(f"/world/{W}/", "/world/other/"),
                 f"/world/{W}/model/m/link/l/sensor/imu/imu", "/clock"]
    sensors = run(adapter.list_sensors(W))
    assert {s["topic"]: s["type"] for s in sensors} == {
        CAMERA: "camera", mine: "contact", gz.topics[3]: "imu"
    }
    assert [s["active"] for s in sensors] == [None] * 3


# Cancellation as the MCP SDK does it: an anyio cancel scope cancels every await again.


@pytest.mark.parametrize("opened, settle", [(3, 30.0), (3, 0.0)])
def test_anyio_cancellation_kills_the_listeners(gz, adapter, monkeypatch, tmp_path, opened, settle):
    script = tmp_path / "gz"
    script.write_text("#!/bin/sh\nexec sleep 30\n")
    script.chmod(0o755)
    for name, real in REAL_SUBSCRIPTIONS.items():
        monkeypatch.setattr(gz_cli, name, real)
    handles = []

    def opening(topic):
        handles.append(REAL_SUBSCRIPTIONS["open_subscription"](topic))
        return handles[-1]

    monkeypatch.setattr(gz_cli, "gz_bin", lambda: str(script))
    monkeypatch.setattr(gz_cli, "open_subscription", opening)
    monkeypatch.setattr(modern_adapter, "SUBSCRIBE_SETTLE_S", settle)
    gz.contact = [contact_topic(i) for i in range(opened)]
    if settle == 0.0:  # cancel while the world steps
        gz.chunk = 0

    async def cancel():
        with anyio.CancelScope() as scope:
            async with anyio.create_task_group() as group:
                group.start_soon(adapter.step_with_contacts, 10, W)
                while len(handles) < opened:
                    await asyncio.sleep(0.01)
                await asyncio.sleep(0.1)
                scope.cancel()

    try:
        run(cancel())
        assert [h.proc.returncode is not None for h in handles] == [True] * opened
    finally:
        for handle in handles:
            handle.proc.kill()
            handle.proc.wait()


def test_long_camera_step_records_every_step(gz, clock, adapter):
    """A camera with a period beyond 500 steps must be reachable with a larger step."""
    gz.message = lambda topic: stamped("camera.json", gz.sim_time)
    run(adapter.sensor_camera_image(CAMERA, world=W, step=3000))
    assert gz.order() == ["subscribe", "multi_step 3000"]


@pytest.mark.parametrize("message, error", [
    (None, GazeboTimeoutError),
    ({"header": {"stamp": {"sec": "9"}}, "pixelFormatType": "NOPE"}, ValueError),
])
def test_failed_stepped_capture_says_the_world_advanced(gz, clock, adapter, message, error):
    gz.message = lambda topic: message
    with pytest.raises(error) as caught:
        run(adapter.sensor_camera_image(CAMERA, world=W, step=100))
    assert caught.value.steps_completed == 100
    assert caught.value.observed_at_iterations == 1100


def test_step_reports_the_pause_state_and_overshoot_it_read(gz, clock, adapter, monkeypatch):
    def resumed_by_someone(world, timeout=3.0):
        stats = FakeGz.world_stats(gz, world)
        if any(c[1] for c in gz.controls()):  # after the step was requested
            stats.update(paused=False, iterations=stats["iterations"] + 7)
        return stats

    monkeypatch.setattr(gz_cli, "world_stats", resumed_by_someone)
    result = run(adapter.step(10, W))
    assert (result["paused"], result["overshoot"]) == (False, 7)


def test_two_sessions_do_not_step_inside_each_other(gz):
    """Each HTTP session has its own adapter and event loop."""
    gz.chunk = 2
    real = gz.world_stats

    def slow(world, timeout=3.0):
        time.sleep(0.005)
        return real(world)

    gz_cli.world_stats = slow  # restored by the gz fixture's monkeypatch
    results = []
    threads = [
        threading.Thread(
            target=lambda: results.append(run(ModernGazeboAdapter(None, W).step(50, W)))
        )
        for _ in range(2)
    ]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join()
    assert sorted(r["iterations"] for r in results) == [1050, 1100]


@pytest.mark.parametrize("call", ["step", "step_with_contacts"])
def test_step_count_is_limited(gz, adapter, call):
    with pytest.raises(GazeboMCPError) as caught:
        run(getattr(adapter, call)(1_000_001, W))
    assert caught.value.error_code == "INVALID_ARGUMENT"
    assert gz.events == []


def test_one_deadline_covers_the_whole_capture(gz, clock, adapter):
    gz.contact = [contact_topic(0)]
    gz.chunk = 1  # too slow for either half alone to hit its own cap
    with pytest.raises(StepIncompleteError):
        run(adapter.step_with_contacts(1400, W))
    assert clock[0] <= 1400 * modern_adapter.STEP_CAP_PER_STEP_S + 5


def test_waiting_for_a_service_leaves_the_loop_free(adapter):
    def wait(timeout_sec):
        time.sleep(0.4)
        return False

    client = SimpleNamespace(srv_name="/s", wait_for_service=wait)

    async def heartbeat():
        ticks = 0

        async def beat():
            nonlocal ticks
            while True:
                await asyncio.sleep(0.05)
                ticks += 1

        task = asyncio.ensure_future(beat())
        with pytest.raises(RosBridgeUnavailableError):
            await adapter._call_service_async(client, None, "x")
        task.cancel()
        return ticks

    assert run(heartbeat()) >= 4


def test_service_calls_do_not_spin_the_global_executor_at_once(monkeypatch):
    rclpy = pytest.importorskip("rclpy")
    active, overlaps = [], []

    def spin(node, future, timeout_sec=None):
        active.append(1)
        overlaps.append(len(active))
        time.sleep(0.05)
        active.pop()
        future.set_result("done")

    class Future:
        value = None

        def set_result(self, value):
            self.value = value

        def done(self):
            return self.value is not None

        def exception(self):
            return None

        def result(self):
            return self.value

    client = SimpleNamespace(wait_for_service=lambda timeout_sec: True,
                             call_async=lambda request: Future())
    monkeypatch.setattr(rclpy, "spin_until_future_complete", spin)

    async def both():
        a, b = ModernGazeboAdapter(None, W), ModernGazeboAdapter(None, W)
        return await asyncio.gather(
            a._call_service_async(client, None, "x"), b._call_service_async(client, None, "y")
        )

    assert run(both()) == ["done", "done"]
    assert max(overlaps) == 1


# gz calls go through gz_cli, and their failures are not absences.


GZ_CALLS = {
    "param_list": lambda a: a.param_list(W),
    "param_get": lambda a: a.param_get("p", W),
    "param_set": lambda a: a.param_set("p", 1.0, W),
    "set_physics": lambda a: a.set_physics(0.001, 1.0, W),
}


@pytest.mark.parametrize("name", GZ_CALLS)
def test_gz_command_that_times_out(gz, adapter, monkeypatch, name):
    monkeypatch.setattr(gz_cli, "run_gz", lambda args, timeout: None)
    with pytest.raises(GazeboTimeoutError):
        run(GZ_CALLS[name](adapter))


def answering(monkeypatch, stdout="", stderr=""):
    calls = []

    def run_gz(args, timeout):
        calls.append(args)
        return subprocess.CompletedProcess(args, 0, stdout, stderr)

    monkeypatch.setattr(gz_cli, "run_gz", run_gz)
    return calls


_HEADER = "\nListing parameters, registry namespace [/world/probe]...\n\n"


def test_param_list(gz, adapter, monkeypatch):
    calls = answering(monkeypatch, _HEADER + "No parameters available\n")
    assert run(adapter.param_list(W)) == []
    assert calls == [["param", "-r", f"/world/{W}", "-l"]]


@pytest.mark.parametrize("output", [
    {"stdout": _HEADER, "stderr": "Error listing parameters: request timed out\n"},
    {"stdout": ""},
])
def test_failed_param_list_is_not_empty(gz, adapter, monkeypatch, output):
    answering(monkeypatch, **output)
    with pytest.raises(GazeboMCPError):
        run(adapter.param_list(W))


@pytest.mark.parametrize("stderr, error", [
    ("Failed to get parameter: parameter not declared\n", KeyError),
    ("Failed to get parameter: parameter client timed out\n", GazeboTimeoutError),
    ("Failed to get parameter: parameter operation unexpected error\n", GazeboServiceError),
])
def test_param_get_failures(gz, adapter, monkeypatch, stderr, error):
    answering(monkeypatch, "Getting parameter [p]\n", stderr)
    with pytest.raises(error):
        run(adapter.param_get("p", W))


# Physics: a setting that is not given must not change.


def test_get_physics_of_a_running_world(gz, adapter, monkeypatch):
    real = gz.world_stats
    monkeypatch.setattr(
        gz_cli, "world_stats", lambda world, timeout=3.0: {**real(world), "step_size": 0.002}
    )
    current = run(adapter.get_physics(W))
    assert (current["step_size"], current["rtf"]) == (0.002, 1.0)
    assert current["rtf_source"] == "world SDF"


def test_get_physics_remembers_what_was_set(gz, adapter, monkeypatch):
    answering(monkeypatch, "data: true\n")
    assert run(adapter.set_physics(0.004, 0.5, W)) is True
    current = run(ModernGazeboAdapter(None, W).get_physics(W))
    assert (current["step_size"], current["rtf"]) == (0.004, 0.5)
    assert current["rtf_source"] == "last set by this server"


def test_param_get_of_an_undeclared_parameter_on_gz_8(gz, adapter, monkeypatch):
    """gz 8.10 answers "unexpected error"; captured from a live world."""

    async def gz_param(world, operation, *args):
        if operation == "param_list":
            return SimpleNamespace(returncode=0, stderr="", stdout=_HEADER + "No parameters available\n")
        text = "Failed to get parameter: parameter operation unexpected error, parameter name [p]\n"
        return SimpleNamespace(returncode=0, stderr="", stdout=text)

    monkeypatch.setattr(adapter, "_gz_param", gz_param)
    with pytest.raises(KeyError):
        run(adapter.param_get("p", W))


def test_a_listener_that_opens_after_the_cancellation_is_closed(gz, adapter, monkeypatch):
    opening, release = threading.Event(), threading.Event()
    real = gz.open_subscription

    def slow(topic):
        opening.set()
        release.wait(5)
        return real(topic)

    monkeypatch.setattr(gz_cli, "open_subscription", slow)
    gz.contact = [contact_topic(0)]

    async def cancel():
        task = asyncio.create_task(adapter.step_with_contacts(10, W))
        assert await asyncio.to_thread(opening.wait, 5)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        release.set()
        for _ in range(200):
            if gz.handles and gz.handles[0].closed:
                break
            await asyncio.sleep(0.01)

    run(cancel())
    assert [handle.closed for handle in gz.handles] == [True]


def test_a_call_reported_as_timed_out_is_not_carried_out_later():
    """A reset waiting behind a long step must not happen after its caller gave up."""
    node = GazeboBridgeNode.__new__(GazeboBridgeNode)
    node._async_loop = asyncio.new_event_loop()
    thread = threading.Thread(target=node._async_loop.run_forever)
    thread.start()
    done = []

    async def reset():
        await asyncio.sleep(0.2)
        done.append("reset")

    try:
        with pytest.raises(GazeboTimeoutError):
            node._run_async(reset(), timeout=0.05)
        time.sleep(0.4)
        assert done == []
    finally:
        node._async_loop.call_soon_threadsafe(node._async_loop.stop)
        thread.join()
        node._async_loop.close()


def test_physics_of_a_restarted_foreign_world_is_forgotten(gz, adapter, monkeypatch):
    done = SimpleNamespace(returncode=0, stdout="data: true", stderr="")
    monkeypatch.setattr(gz_cli, "run_gz", lambda args, timeout: done)
    monkeypatch.setattr(gz_cli, "generate_world_sdf", lambda *args, **kwargs: None)
    assert run(adapter.set_physics(rtf=0.1, world=W))
    assert run(adapter.get_physics(W))["rtf"] == 0.1
    gz.iterations = 5
    assert "rtf" not in run(adapter.get_physics(W))


# One lost gz call: about 1 in 1000 gets no answer from a healthy Gazebo.


def lose_call(monkeypatch, name, nth=1, count=1, before=lambda *args, **kwargs: None):
    """Calls ``nth`` .. ``nth + count - 1`` of ``gz_cli.name`` get no answer."""
    real, calls = getattr(gz_cli, name), []

    def flaky(*args, **kwargs):
        calls.append(kwargs)
        if nth <= len(calls) < nth + count:
            before(*args, **kwargs)
            return False if name == "world_control" else None
        return real(*args, **kwargs)

    monkeypatch.setattr(gz_cli, name, flaky)
    return calls


@pytest.mark.parametrize(
    ("name", "call"),
    [
        ("world_stats", lambda adapter: adapter.get_world_stats(W)),
        ("scene_model_names", lambda adapter: adapter.list_entities(W)),
        ("scene_model_names", lambda adapter: adapter.get_entity_states(W)),
        ("pose_snapshot", lambda adapter: adapter.get_entity_states(W)),
        ("contact_topics", lambda adapter: adapter._contact_topics(W)),
        ("world_control", lambda adapter: adapter.pause_simulation(W)),
        ("world_control", lambda adapter: adapter.reset_simulation(W)),
    ],
)
def test_one_lost_call_is_asked_again(gz, clock, adapter, monkeypatch, name, call):
    gz.contact = [contact_topic(0)]
    expected = run(call(adapter))
    calls = lose_call(monkeypatch, name)
    gz.paused = False  # so that a pause has something to do
    answer = run(call(adapter))
    assert answer == expected or name == "world_stats"  # a running world moves on
    assert len(calls) == 2
    # Two in a row are a failure, not a reason to go on asking.
    calls = lose_call(monkeypatch, name, count=99)
    gz.paused = False
    with pytest.raises(GazeboMCPError):
        run(call(adapter))
    assert len(calls) == 2


@pytest.mark.parametrize("nth", [1, 2, 3, 4])
def test_a_step_survives_any_lost_statistics_read(gz, clock, adapter, monkeypatch, nth):
    def wait_for_nothing(*args, **kwargs):
        clock[0] += 3.0  # as long as a real read waits

    lose_call(monkeypatch, "world_stats", nth, before=wait_for_nothing)
    assert run(adapter.step(100, W))["iterations"] == 1100


def test_a_lost_step_request_is_sent_again(gz, clock, adapter, monkeypatch):
    calls = lose_call(monkeypatch, "world_control")
    result = run(adapter.step(100, W))
    assert len(calls) == 2
    assert result["iterations"] == 1100 and "overshoot" not in result


def test_a_step_whose_reply_was_lost_is_not_done_twice(gz, clock, adapter, monkeypatch):
    calls = lose_call(monkeypatch, "world_control", before=gz.world_control)
    result = run(adapter.step(100, W))
    assert len(calls) == 1
    assert result["iterations"] == 1100 and "overshoot" not in result


def test_a_step_is_not_repeated_when_its_effect_is_unknown(gz, clock, adapter, monkeypatch):
    silent = lambda *args, **kwargs: monkeypatch.setattr(  # noqa: E731
        gz_cli, "world_stats", lambda world, timeout=3.0: None
    )
    calls = lose_call(monkeypatch, "world_control", count=99, before=silent)
    with pytest.raises(GazeboServiceError):
        run(adapter.step(100, W))
    assert len(calls) == 1


def test_the_message_of_the_last_step_can_still_say_running(gz, clock, adapter, monkeypatch):
    real, last = gz_cli.world_stats, []

    def world_stats(world, timeout=3.0):
        stats = real(world, timeout)
        if stats["iterations"] == 1100 and not last:
            last.append(stats)
            return {**stats, "paused": False}
        return stats

    monkeypatch.setattr(gz_cli, "world_stats", world_stats)
    result = run(adapter.step(100, W))
    assert last and result["paused"] is True and result["iterations"] == 1100


def test_a_late_first_step_request_is_reported_as_overshoot(gz, clock, adapter, monkeypatch):
    """The world runs the first request only after the second one was sent."""
    real, sent = gz.world_control, []

    def world_control(world, **request):
        sent.append(request)
        if len(sent) == 1:
            return False
        gz.chunk = 100
        real(world, **sent[0])
        return real(world, **request)

    monkeypatch.setattr(gz_cli, "world_control", world_control)
    result = run(adapter.step(100, W))
    assert result["iterations"] == 1200 and result["overshoot"] == 100
