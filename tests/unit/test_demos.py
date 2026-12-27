"""
The demos in ``demos/`` without Gazebo: every tool call they make matches the
server's schemas, their files agree with each other, and a failed check ends in
exit code 1 with the world stopped.
"""

import ast
import contextlib
import json
import math
import os
import signal
import tempfile
import xml.etree.ElementTree as ET
from pathlib import Path
from types import SimpleNamespace

import anyio
import jsonschema
import pytest

from gazebo_mcp.server.app import LEAN_TOOL_NAMES, build_app
from gazebo_mcp.tools.batch import validate_runs
from gazebo_mcp.tools.observe import validate_expect

DEMOS = Path(__file__).resolve().parents[2] / "demos"
NAMES = ("first_world", "physics_check", "obstacle_course")


@pytest.fixture(scope="module")
def schemas() -> dict:
    tools = anyio.run(build_app().list_tools)
    return {tool.name: tool.inputSchema for tool in tools}


def tool_calls(source: str) -> list[ast.Call]:
    """Every ``sim.call(...)`` and ``sim.content(...)``."""
    return [
        node
        for node in ast.walk(ast.parse(source))
        if isinstance(node, ast.Call)
        and isinstance(node.func, ast.Attribute)
        and node.func.attr in ("call", "content")
        and isinstance(node.func.value, ast.Name)
        and node.func.value.id == "sim"
    ]


def check_calls(source: str, schemas: dict) -> list[str]:
    """The tool names a source calls; fails on a call the server would not accept."""
    names = []
    for node in tool_calls(source):
        assert node.args and isinstance(node.args[0], ast.Constant), "tool name is not a literal"
        name = node.args[0].value
        assert name in LEAN_TOOL_NAMES, f"unknown tool {name}"
        schema = schemas[name]
        arguments = {keyword.arg: keyword.value for keyword in node.keywords}
        assert None not in arguments, f"{name}: ** hides the arguments"
        unknown = set(arguments) - set(schema.get("properties", {}))
        assert not unknown, f"{name}: unknown arguments {unknown}"
        missing = set(schema.get("required", [])) - set(arguments)
        assert not missing, f"{name}: missing arguments {missing}"
        for argument, node_value in arguments.items():
            try:
                value = ast.literal_eval(node_value)
            except ValueError:
                continue  # computed while the demo runs
            property_schema = {**schema["properties"][argument], "$defs": schema.get("$defs", {})}
            jsonschema.validate(value, property_schema)
            if argument == "expect":
                validate_expect(value)
            if argument == "runs":
                validate_runs(value)
        names.append(name)
    return names


@pytest.mark.parametrize("demo", (*NAMES, "_client"))
def test_every_tool_call_matches_the_server(demo, schemas):
    names = check_calls((DEMOS / f"{demo}.py").read_text(), schemas)
    assert len(names) >= 2, names


@pytest.mark.parametrize(
    "source",
    [
        'sim.call("world_teleport")',
        'sim.call("scene_remove", name="box", force=True)',
        'sim.call("scene_remove")',
        'sim.call("world_step_observe", steps="many")',
        'sim.call("world_step_observe", expect=[{"model": "box"}])',
        "sim.call(tool_name)",
        'sim.call("scene_remove", **arguments)',
    ],
)
def test_the_checker_rejects_a_bad_call(source, schemas):
    with pytest.raises((AssertionError, ValueError, jsonschema.ValidationError)):
        check_calls(source, schemas)


def test_the_obstacle_course_never_moves_the_robot_by_hand(schemas):
    names = check_calls((DEMOS / "obstacle_course.py").read_text(), schemas)
    assert set(names) == {"world_step_observe", "actuate_joint"}


def test_every_demo_is_in_the_readme():
    readme = (DEMOS / "README.md").read_text()
    for name in NAMES:
        assert f"demos/{name}.py" in readme


@pytest.mark.parametrize("world", ["playground", "obstacle_course"])
def test_the_world_file_parses(world):
    assert ET.parse(DEMOS / "worlds" / f"{world}.sdf").find("world") is not None


def test_the_manifest_names_the_joints_of_the_robot():
    world = ET.parse(DEMOS / "worlds" / "obstacle_course.sdf")
    joints = {joint.get("name") for joint in world.findall("world/model[@name='robot']/joint")}
    manifest = json.loads((DEMOS / "worlds" / "obstacle_course_manifest.json").read_text())
    assert joints == set(manifest["robot"]["joints"]) == {"left_wheel", "right_wheel"}


def fake_server(monkeypatch, client, backend: str, refuse=(), broken=False) -> list[str]:
    """Replace the server process and session; returns the names of the tools called."""
    called = []

    class Session:
        def __init__(self, *streams):
            pass

        async def __aenter__(self):
            return self

        async def __aexit__(self, *error):
            return False

        async def initialize(self):
            if broken:
                raise ConnectionError

        async def call_tool(self, name, arguments):
            called.append(name)
            reply = {"success": True, "data": {"backend": backend}}
            if name in refuse:
                reply = {"success": False, "error_code": "REFUSED", "error": f"no {name}"}
            content = [SimpleNamespace(type="text", text=json.dumps(reply))]
            return SimpleNamespace(isError=False, content=content)

    @contextlib.asynccontextmanager
    async def stdio_client(server, errlog=None):
        yield (None, None)

    monkeypatch.setattr(client, "stdio_client", stdio_client)
    monkeypatch.setattr(client, "ClientSession", Session)
    return called


@pytest.fixture
def client(monkeypatch, tmp_path):
    monkeypatch.syspath_prepend(str(DEMOS))
    import _client

    for name in ("GZ_PARTITION", "ROS_DOMAIN_ID", "ROS_AUTOMATIC_DISCOVERY_RANGE"):
        monkeypatch.setenv(name, "1")  # so run() changes nothing that outlives the test
    monkeypatch.setattr(tempfile, "tempdir", str(tmp_path))  # where run() puts its log
    return _client


@pytest.mark.parametrize(("passed", "backend"), [(False, "modern"), (True, "mock")])
def test_a_failure_exits_1_and_stops_the_world(client, monkeypatch, capsys, passed, backend):
    called = fake_server(monkeypatch, client, backend)

    async def demo(sim):
        client.check(passed, "the outcome")

    with pytest.raises(SystemExit) as exit_info:
        client.run(demo, "playground.sdf")

    assert exit_info.value.code == 1
    assert called[-1] == "world_stop"
    output = capsys.readouterr()
    assert "FAILED" in output.err and "PASSED" not in output.out


def test_success_prints_passed(client, monkeypatch, capsys):
    called = fake_server(monkeypatch, client, "modern")

    async def demo(sim):
        client.check(True, "the outcome")

    client.run(demo, "playground.sdf")

    assert called == ["world_start", "world_get_stats", "world_stop"]
    assert "PASSED" in capsys.readouterr().out


def failed_run(client, capsys, demo) -> tuple[int, str]:
    with pytest.raises(SystemExit) as exit_info:
        client.run(demo, "playground.sdf")
    output = capsys.readouterr()
    assert "PASSED" not in output.out
    return exit_info.value.code, output.err


def test_a_refused_tool_is_a_failure(client, monkeypatch, capsys):
    called = fake_server(monkeypatch, client, "modern", refuse=("scene_remove",))

    async def demo(sim):
        await sim.call("scene_remove", name="ball")

    code, errors = failed_run(client, capsys, demo)
    assert code == 1 and "FAILED: scene_remove: REFUSED: no scene_remove" in errors
    assert called[-1] == "world_stop"


def test_a_failing_world_stop_does_not_hide_the_first_failure(client, monkeypatch, capsys):
    fake_server(monkeypatch, client, "modern", refuse=("world_stop",))

    async def bad(sim):
        client.check(False, "the outcome")

    async def good(sim):
        pass

    code, errors = failed_run(client, capsys, bad)
    assert code == 1 and "FAILED: the outcome" in errors and "world_stop failed too" in errors
    code, errors = failed_run(client, capsys, good)
    assert code == 1 and "FAILED: world_stop: REFUSED" in errors


def test_a_server_that_does_not_start_is_named(client, monkeypatch, capsys):
    fake_server(monkeypatch, client, "modern", broken=True)
    code, errors = failed_run(client, capsys, None)
    assert code == 1 and "FAILED: ConnectionError()" in errors


@pytest.mark.parametrize("signum", [signal.SIGINT, signal.SIGTERM])
def test_an_interrupt_that_comes_twice_still_stops_the_world(client, monkeypatch, capsys, signum):
    called = fake_server(monkeypatch, client, "modern")

    async def demo(sim):
        signal.raise_signal(signum)
        try:
            await anyio.sleep(5)
        finally:
            signal.raise_signal(signum)  # during the clean-up
            await anyio.sleep(0.05)

    code, errors = failed_run(client, capsys, demo)
    assert code == 130 and "Interrupted" in errors
    assert called[-1] == "world_stop"


# A path the robot could drive: around both walls, 0.25 m per tick, then two at rest.
CORNERS = [(0.0, 0.0), (2.0, -1.2), (4.0, 1.2), (6.0, 0.0)]


def course_path() -> list[tuple]:
    path = []
    for (x0, y0), (x1, y1) in zip(CORNERS, CORNERS[1:], strict=False):
        steps = math.ceil(math.dist((x0, y0), (x1, y1)) / 0.25)
        path += [
            (x0 + (x1 - x0) * i / steps, y0 + (y1 - y0) * i / steps) for i in range(1, steps + 1)
        ]
    return [*path, path[-1], path[-1]]


def drive_along(client, monkeypatch, path, touched=None) -> None:
    """Run the demo's ``drive`` on made-up observations."""
    import obstacle_course

    observations = iter(
        {"x": x, "y": y, "yaw": 0.0, "touched": (touched or {}).get(i, {"ground_plane"})}
        for i, (x, y) in enumerate(path)
    )

    async def observe(sim):
        return next(observations)

    async def call(tool, **arguments):
        return {}

    monkeypatch.setattr(obstacle_course, "observe", observe)
    anyio.run(obstacle_course.drive, SimpleNamespace(call=call, verbose=True))


def test_a_good_drive_passes(client, monkeypatch):
    drive_along(client, monkeypatch, course_path())


def test_every_check_of_the_drive_can_fail(client, monkeypatch):
    good = course_path()
    mirrored = [(x, -y) for x, y in good]
    cases = {
        "in 1 of": {"path": good, "touched": {8: {"ground_plane", "wall_a"}}},
        "touched the ground in": {"path": good, "touched": {3: set()}},
        "longest move": {"path": good[:4] + good[6:]},
        "stands still": {"path": [*good[:-1], (6.0, 0.05)]},
        "from the goal": {"path": [*good[:-2], (6.0, 0.5), (6.0, 0.5)]},
    }
    for message, case in cases.items():
        with pytest.raises(client.DemoFailed, match=message):
            drive_along(client, monkeypatch, **case)

    import obstacle_course

    for corners, message in (
        ([(2.0, 1.2), (4.0, 1.2), (6.0, 0.0)], "first wall"),
        ([(2.0, -1.2), (4.0, -1.2), (6.0, 0.0)], "second wall"),
    ):
        monkeypatch.setattr(obstacle_course, "WAYPOINTS", corners)
        path = mirrored if message == "first wall" else [
            (x, y if x < 2.5 else -abs(y)) for x, y in good
        ]
        # The path must reach this case's waypoints, or drive() would run out of data.
        if message == "first wall":
            path = [(x, y if x < 2.5 else abs(y)) for x, y in path]
        with pytest.raises(client.DemoFailed, match=message):
            drive_along(client, monkeypatch, path)


@pytest.mark.parametrize(
    ("given", "kept"),
    [
        ({}, False),
        ({"ROS_DOMAIN_ID": "142"}, False),  # from the user's shell, shared by every demo
        ({"ROS_DOMAIN_ID": "142", "GZ_PARTITION": "mine"}, True),
    ],
)
def test_a_demo_gets_its_own_ros_domain(client, monkeypatch, given, kept):
    for name in ("GZ_PARTITION", "ROS_DOMAIN_ID"):
        monkeypatch.delenv(name)
    for name, value in given.items():
        monkeypatch.setenv(name, value)
    client.isolate()
    assert (os.environ["ROS_DOMAIN_ID"] == "142") is kept
    assert (os.environ["GZ_PARTITION"] == "mine") is kept
