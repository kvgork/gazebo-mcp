"""
v0.4.0 MCP surface: which tools a client sees, what it is told about them, and
that every new tool answers with a structured result.

The seam is the MCP tool call on ``build_app()`` through the in-memory client.
Mock backend unless a test says otherwise; no ROS2 and no Gazebo are used.
"""

import json
import threading
import time

import anyio
import pytest
from mcp.client.session import ClientSession
from mcp.client.streamable_http import streamablehttp_client
from mcp.shared.memory import create_connected_server_and_client_session as client_session
from test_p3_http import _UvicornServer

from gazebo_mcp import __version__
from gazebo_mcp.bridge import gz_process
from gazebo_mcp.bridge.detection import GazeboDetector
from gazebo_mcp.server import app as app_module
from gazebo_mcp.server.app import LEAN_TOOL_NAMES, LIFECYCLE_TOOL_NAMES, build_app
from gazebo_mcp.server.session import GazeboSession
from gazebo_mcp.tools import _bridge_helper
from gazebo_mcp.utils.exceptions import GazeboNotRunningError

MAX_DEFAULT_DUMP_CHARS = 32000

SDF = """<?xml version="1.0" ?>
<sdf version="1.9">
  <world name="wa">
    <model name="ground_plane"><static>true</static><link name="link"/></model>
    <model name="box"><pose>1 2 0.5 0 0 0</pose><link name="link"/></model>
  </world>
</sdf>
"""


@pytest.fixture
def world_file(tmp_path):
    path = tmp_path / "wa.sdf"
    path.write_text(SDF)
    return str(path)


def _list_tools(transport="stdio"):
    async def _run():
        async with client_session(build_app(transport)._mcp_server) as client:
            return (await client.list_tools()).tools

    return anyio.run(_run)


def _by_name(transport="stdio"):
    return {tool.name: tool for tool in _list_tools(transport)}


def _payload(result):
    assert not result.isError, result.content
    return json.loads(result.content[0].text)


async def _call(client, name, arguments=None):
    return _payload(await client.call_tool(name, arguments or {}))


def _calls(*calls):
    """Call each ``(name, arguments)`` in one session; return the raw results."""

    async def _run():
        async with client_session(build_app()._mcp_server) as client:
            return [await client.call_tool(name, arguments) for name, arguments in calls]

    return anyio.run(_run)


# -- which tools --------------------------------------------------------------


def test_default_stdio_surface():
    names = [tool.name for tool in _list_tools()]
    assert len(LEAN_TOOL_NAMES) == 30
    assert len(LIFECYCLE_TOOL_NAMES) == 5
    assert LIFECYCLE_TOOL_NAMES <= LEAN_TOOL_NAMES
    assert len(names) == 30
    assert set(names) == set(LEAN_TOOL_NAMES)
    assert not [name for name in names if name.startswith("gazebo_")]


def test_http_surface_has_no_lifecycle_tools():
    names = set(_by_name("http"))
    assert len(names) == 25
    assert names == set(LEAN_TOOL_NAMES - LIFECYCLE_TOOL_NAMES)


@pytest.mark.parametrize(("value", "count"), [("1", 30), ("0", 25), ("true", 25)])
def test_http_lifecycle_needs_exactly_one(monkeypatch, value, count):
    monkeypatch.setenv("GAZEBO_MCP_ALLOW_LIFECYCLE", value)
    assert len(_by_name("http")) == count


@pytest.mark.parametrize(("transport", "count"), [("stdio", 99), ("http", 94)])
def test_legacy_tools_on_request(monkeypatch, transport, count):
    monkeypatch.setenv("GAZEBO_LEGACY_TOOLS", "1")
    tools = _by_name(transport)
    assert len(tools) == count
    assert tools["gazebo_get_nav_status"].description.startswith("MOCK-ONLY")
    assert not tools["gazebo_pause_simulation"].description.startswith("MOCK-ONLY")
    gated = [t for t in tools.values() if t.description.startswith("MOCK-ONLY")]
    assert len(gated) == 46


def test_legacy_zero_mounts_none(monkeypatch):
    monkeypatch.setenv("GAZEBO_LEGACY_TOOLS", "0")
    assert len(_by_name()) == 30


def test_sim_tools_on_request(monkeypatch):
    monkeypatch.setenv("GAZEBO_SIM_TOOLS", "1")
    assert len(_by_name()) == 35


# -- what the client is told --------------------------------------------------


def test_annotations():
    tools = _by_name()
    for name in ("world_get_stats", "scene_get_contacts", "world_validate"):
        assert tools[name].annotations.readOnlyHint is True, name
    for name in ("world_reset", "world_stop", "world_run_batch", "scene_remove"):
        assert tools[name].annotations.destructiveHint is True, name
        assert tools[name].annotations.readOnlyHint is False, name
    for name in ("world_start", "world_step", "world_step_observe", "sensor_camera_image"):
        assert tools[name].annotations.destructiveHint is False, name
        assert tools[name].annotations.readOnlyHint is False, name
    assert not [name for name, tool in tools.items() if tool.annotations is None]


def test_descriptions():
    tools = _by_name()
    for tool in tools.values():
        # Line breaks are layout; the phrases below may span two lines.
        tool.description = " ".join(tool.description.split())
    observe = tools["world_step_observe"].description
    assert '"op"' in observe and "near" in observe and "Example:" in observe
    batch = tools["world_run_batch"].description
    assert "set_states" in batch and "Example:" in batch
    for name in ("world_reset", "world_run_batch"):
        assert "confirm_unmanaged" in tools[name].description
        assert "spawned at runtime" in tools[name].description
    for name in ("scene_get_contacts", "sensor_camera_image"):
        assert "sim time advances" in tools[name].description
    assert "missing_systems" in tools["world_start"].description
    assert '"default"' in tools["world_replay"].description
    assert "stays readable" in tools["world_replay"].description
    assert "velocity is unknown" in tools["scene_get_state"].description
    for name, tool in tools.items():
        if name.startswith("actuate_"):
            assert "your own ROS bridge" in tool.description, name


def test_new_parameters():
    tools = _by_name()
    assert "step" in tools["sensor_camera_image"].inputSchema["properties"]
    for name in ("world_reset", "world_run_batch"):
        assert "confirm_unmanaged" in tools[name].inputSchema["properties"]
    for name, tool in tools.items():
        world = tool.inputSchema["properties"].get("world")
        if world is not None:
            assert world["default"] is None, name


def test_default_tool_list_is_small():
    dump = json.dumps(
        [
            {"name": t.name, "description": t.description, "inputSchema": t.inputSchema}
            for t in _list_tools()
        ]
    )
    assert len(dump) < MAX_DEFAULT_DUMP_CHARS, len(dump)


# -- every new tool answers ---------------------------------------------------


def test_world_control_and_observation_tools():
    check = {"model": "box", "field": "exists", "op": "eq", "value": True}
    results = _calls(
        ("scene_spawn", {"name": "box", "sdf": "<sdf/>", "z": 1.0}),
        ("world_pause", {}),
        ("world_resume", {}),
        ("world_step_observe", {"steps": 3, "expect": [check]}),
        (
            "world_run_batch",
            {"runs": [{"name": "r", "steps": 2, "expect": [check]}], "reset_between": False},
        ),
        ("world_reset", {}),
        ("world_resume", {}),
        ("scene_get_contacts", {}),
    )
    spawn, pause, resume, observe, batch, reset, _, contacts = [_payload(r) for r in results]
    assert spawn["success"], spawn
    assert pause["success"] and pause["data"]["paused"] is True
    assert resume["success"] and resume["data"]["paused"] is False
    assert observe["success"] and observe["data"]["all_passed"] is True
    assert batch["success"] and batch["data"]["passed"] == 1, batch
    assert reset["success"] and reset["data"]["reset"] is True
    assert contacts["success"], contacts


def test_lifecycle_tools(world_file, tmp_path):
    results = _calls(
        ("world_validate", {"sdf_path": world_file}),
        ("world_start", {"sdf_path": world_file}),
        ("world_save", {"output_path": str(tmp_path / "out.sdf")}),
        ("world_replay", {"log_path": str(tmp_path)}),
        ("world_stop", {}),
    )
    validate, start, save, replay, stop = [_payload(r) for r in results]
    assert validate["success"] and validate["data"]["valid"] is True
    assert start["success"] and start["data"]["world"] == "wa"
    assert save["success"], save
    # The mock backend cannot replay, and says so.
    assert replay["success"] is False and replay["error_code"] == "NOT_IMPLEMENTED"
    assert stop["success"] and stop["data"]["world"] == "wa"


def test_camera_returns_image_and_frame_metadata():
    (result,) = _calls(("sensor_camera_image", {"topic": "/camera/image_raw", "step": 5}))
    assert not result.isError, result.content
    image, warning, frame = result.content
    assert image.type == "image" and image.mimeType == "image/png"
    assert warning.text == "synthetic mock frame (backend=mock)"
    data = json.loads(frame.text)
    assert data["observed_at_iterations"] == 5
    assert data["frame_sim_time"] > 0
    assert (data["width"], data["height"]) == (640, 480)


def test_world_defaults_to_the_configured_one(monkeypatch):
    monkeypatch.setenv("GAZEBO_WORLD_NAME", "configured_world")
    (result,) = _calls(("world_get_stats", {}))
    payload = _payload(result)
    assert payload["success"] and payload["data"]["world"] == "configured_world"


# -- structured errors --------------------------------------------------------


def _no_ros(*args, **kwargs):
    raise RuntimeError("no ROS2 here")


def test_no_ros2_is_a_structured_error(monkeypatch):
    monkeypatch.setenv("GAZEBO_BACKEND", "modern")
    monkeypatch.setattr(_bridge_helper, "ConnectionManager", _no_ros)
    stats, validate = _calls(
        ("world_get_stats", {}),
        ("world_validate", {"sdf": "<sdf version='1.9'><world name='w'/></sdf>"}),
    )
    stats = _payload(stats)
    assert stats["success"] is False
    assert stats["error_code"] == "ROS2_NOT_CONNECTED"
    assert _payload(validate)["success"] is True


class _Logger:
    def __getattr__(self, name):
        return lambda *args, **kwargs: None


class _Node:
    def get_logger(self):
        return _Logger()


class _StubConnection:
    def connect(self, timeout=10.0):
        return True

    def get_node(self):
        return _Node()


def test_auto_backend_without_gazebo_never_serves_mock_data(monkeypatch):
    monkeypatch.setenv("GAZEBO_BACKEND", "auto")
    for check in (
        "_check_modern_services",
        "_check_classic_services",
        "_check_modern_process",
        "_check_classic_process",
    ):
        monkeypatch.setattr(GazeboDetector, check, lambda self: False)
    monkeypatch.setattr(_bridge_helper, "ConnectionManager", _StubConnection)
    (result,) = _calls(("world_get_stats", {}))
    payload = _payload(result)
    assert payload["success"] is False
    assert payload["error_code"] == "GAZEBO_NOT_RUNNING"
    assert "mock" not in json.dumps(payload.get("data"))


# -- sessions -----------------------------------------------------------------


def test_http_sessions_do_not_share_the_active_world(monkeypatch, world_file):
    monkeypatch.setenv("GAZEBO_MCP_ALLOW_LIFECYCLE", "1")
    monkeypatch.setenv("GAZEBO_WORLD_NAME", "configured_world")
    mcp = build_app("http")

    async def _run():
        with _UvicornServer(mcp.streamable_http_app()) as srv:
            async with (
                streamablehttp_client(srv.url) as (ra, wa, _),
                streamablehttp_client(srv.url) as (rb, wb, _),
            ):
                async with ClientSession(ra, wa) as a, ClientSession(rb, wb) as b:
                    await a.initialize()
                    await b.initialize()
                    started = await _call(a, "world_start", {"sdf_path": world_file})
                    assert started["success"], started

                    stats_a = await _call(a, "world_get_stats")
                    stats_b = await _call(b, "world_get_stats")
                    assert stats_a["data"]["world"] == "wa"
                    assert stats_b["data"]["world"] == "configured_world"
                    assert (await _call(a, "scene_list_models"))["data"]["models"] == ["ground_plane", "box"]
                    assert (await _call(b, "scene_list_models"))["data"]["models"] == []

                    stopped = await _call(a, "world_stop")
                    assert stopped["success"], stopped
                    stats_b = await _call(b, "world_get_stats")
                    assert stats_b["data"]["world"] == "configured_world"

    anyio.run(_run)


class _Handle:
    world = "wa"


class _FakeManager:
    handle = _Handle()
    stops = 0

    def stop(self, timeout: float = 12.0):
        self.stops += 1
        return {"stopped": False}

    def is_managed(self, world):
        return world == "wa"


def test_managed_world_outlives_a_session(monkeypatch):
    manager = _FakeManager()
    monkeypatch.setenv("GAZEBO_BACKEND", "modern")
    monkeypatch.setattr(gz_process, "get_process_manager", lambda: manager)
    monkeypatch.setattr(_bridge_helper, "ConnectionManager", _no_ros)
    mcp = build_app()

    async def _run():
        for _ in range(2):
            async with client_session(mcp._mcp_server) as client:
                await client.list_tools()
            assert manager.stops == 0

    anyio.run(_run)
    assert manager.stops == 0


def test_server_announces_its_own_version():
    async def _run():
        async with client_session(build_app()._mcp_server) as client:
            return (await client.initialize()).serverInfo

    info = anyio.run(_run)
    assert (info.name, info.version) == ("gazebo-mcp", __version__)


def test_not_running_error_points_to_world_start():
    assert "world_start" in GazeboNotRunningError().suggestions[0]


# -- review findings ----------------------------------------------------------


def _bridge_threads():
    return sum(t.name == "gazebo-bridge-async" and t.is_alive() for t in threading.enumerate())


def _wait_for(predicate, timeout=10.0):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline and not predicate():
        time.sleep(0.02)
    return predicate()


def test_closing_an_http_session_stops_its_bridge():
    mcp = build_app("http")

    async def _one_session(url):
        async with streamablehttp_client(url) as (read, write, _):
            async with ClientSession(read, write) as client:
                await client.initialize()
                assert (await _call(client, "scene_list_models"))["success"]

    before = _bridge_threads()  # other tests may have left theirs
    with _UvicornServer(mcp.streamable_http_app()) as srv:
        anyio.run(_one_session, srv.url)
        # What stays is the process singleton, which the sessions share.
        assert _wait_for(lambda: _bridge_threads() <= before + 1), _bridge_threads()
        settled = _bridge_threads()
        for _ in range(3):
            anyio.run(_one_session, srv.url)
        assert _wait_for(lambda: _bridge_threads() == settled), _bridge_threads()


def test_session_cap_applies_across_sessions(monkeypatch):
    monkeypatch.setattr(app_module, "MAX_HTTP_SESSIONS", 2)
    mcp = build_app("http")

    async def _run(url):
        async with (
            streamablehttp_client(url) as (ra, wa, _),
            streamablehttp_client(url) as (rb, wb, _),
            streamablehttp_client(url) as (rc, wc, _),
        ):
            async with (
                ClientSession(ra, wa) as a,
                ClientSession(rb, wb) as b,
                ClientSession(rc, wc) as c,
            ):
                before = _bridge_threads()
                for client in (a, b, c):
                    await client.initialize()
                    assert (await _call(client, "scene_list_models"))["success"]
                # At most the singleton and two sessions; the first was evicted.
                assert _wait_for(lambda: _bridge_threads() - before <= 3), _bridge_threads()

    with _UvicornServer(mcp.streamable_http_app()) as srv:
        anyio.run(_run, srv.url)


def test_creating_a_session_does_not_block_the_event_loop(monkeypatch):
    release = threading.Event()
    loop_kept_running = []
    real_build = _bridge_helper.build_fresh_bridge

    def slow_build():
        loop_kept_running.append(release.wait(timeout=5.0))
        return real_build()

    monkeypatch.setattr(_bridge_helper, "build_fresh_bridge", slow_build)

    async def _run():
        async def unblock():
            release.set()

        async with anyio.create_task_group() as group:
            group.start_soon(GazeboSession.create)
            group.start_soon(unblock)

    anyio.run(_run)
    assert loop_kept_running == [True]


def test_descriptions_say_what_the_results_mean():
    tools = {n: " ".join(t.description.split()) for n, t in _by_name().items()}
    assert "null" in tools["world_validate"] and "unresolved" in tools["world_validate"]
    assert "NOT_IMPLEMENTED" in tools["world_reset"] and "models_only" in tools["world_reset"]
    assert "active" in tools["sensor_list"] and "null" in tools["sensor_list"]
    for name in ("scene_spawn", "scene_set_state"):
        assert "verified" in tools[name], name
    for name in ("actuate_wrench", "actuate_joint", "actuate_joint_trajectory"):
        assert "after limits" in tools[name], name
    assert "plugins" in tools["scene_spawn"]
