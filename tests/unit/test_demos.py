"""
The demos in ``demos/`` without Gazebo: every tool call they make matches the
server's schemas, their files agree with each other, and a failed check ends in
exit code 1 with the world stopped.
"""

import ast
import contextlib
import json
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
    assert "actuate_joint" in names
    assert "scene_set_state" not in names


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


def fake_server(monkeypatch, client, backend: str) -> list[str]:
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
            pass

        async def call_tool(self, name, arguments):
            called.append(name)
            reply = {"success": True, "data": {"backend": backend}}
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
