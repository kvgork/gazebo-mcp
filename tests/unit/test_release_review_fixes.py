"""Regression tests for the v0.4.0 release review (nothing invented, nothing over-promised)."""

import asyncio
import os
import re
import socket
import subprocess
import sys
import textwrap
import time
import urllib.error
import urllib.request
from pathlib import Path
from unittest.mock import Mock, patch

import pytest

from gazebo_mcp.bridge.adapters.classic_adapter import ClassicGazeboAdapter
from gazebo_mcp.tools import ros2_tools, simulation_tools

ROOT = Path(__file__).resolve().parents[2]


# --- sensor resource ---------------------------------------------------------


class _CountingBridge:
    def __init__(self):
        self.samples = 0

    async def sensor_snapshot(self, topic):
        self.samples += 1
        return {"topic": topic, "seq": self.samples}


def test_subscribed_sensor_read_is_not_frozen(monkeypatch):
    from gazebo_mcp.server import app
    from gazebo_mcp.server.resources import sensors

    bridge = _CountingBridge()
    sub = sensors.SensorSub(name="imu_sensor", topic="/imu", subscribed=True)
    session = Mock(bridge=bridge, subscriptions={"gz://sensor/imu_sensor": sub})

    async def fake_get_session(ctx):
        return session

    monkeypatch.setattr(app, "get_session", fake_get_session)

    first = asyncio.run(sensors._resolve_sample(None, "imu_sensor"))
    second = asyncio.run(sensors._resolve_sample(None, "imu_sensor"))

    assert (first["seq"], second["seq"]) == (1, 2)
    assert sub.latest == second


# --- simulation tools --------------------------------------------------------


@pytest.fixture
def real_backend(monkeypatch):
    bridge = Mock()
    bridge.reset_simulation.return_value = True
    monkeypatch.setenv("GAZEBO_BACKEND", "modern")
    monkeypatch.setattr(simulation_tools, "use_real_gazebo", lambda: True)
    monkeypatch.setattr(simulation_tools, "get_bridge", lambda: bridge)
    return bridge


def test_reset_reports_the_time_it_read(real_backend):
    real_backend.get_simulation_stats.return_value = {"simulation_time": 0.25}

    result = simulation_tools.reset_simulation()

    assert result.data["simulation_time"] == 0.25
    names = [call[0] for call in real_backend.method_calls]
    assert names.index("reset_simulation") < names.index("get_simulation_stats")


def test_reset_time_is_null_when_unreadable(real_backend):
    real_backend.get_simulation_stats.side_effect = RuntimeError("no stats")

    result = simulation_tools.reset_simulation()

    assert result.success is True
    assert result.data["simulation_time"] is None


@pytest.mark.parametrize("gz", ["/usr/bin/gz", None])
def test_failed_world_listing_is_an_error(real_backend, monkeypatch, gz):
    monkeypatch.setattr(simulation_tools.gz_cli, "list_worlds", lambda: None)
    monkeypatch.setattr(simulation_tools.gz_cli, "gz_bin", lambda: gz)

    result = simulation_tools.list_worlds()

    assert result.success is False
    assert result.error_code == "LIST_WORLDS_ERROR"
    assert ("not found" in result.error) is (gz is None)


def test_no_running_world_is_an_empty_list(real_backend, monkeypatch):
    monkeypatch.setattr(simulation_tools.gz_cli, "list_worlds", lambda: [])

    result = simulation_tools.list_worlds()

    assert result.success is True
    assert result.data["worlds"] == []


# --- ros2 tools --------------------------------------------------------------


@pytest.mark.parametrize(
    "rotation",
    [{}, {"x": 0.0, "y": 0.0, "z": 0.0}, {"x": "bad", "y": 0.0, "z": 0.0, "w": 1.0}],
)
def test_unconvertible_rotation_gives_null_euler(monkeypatch, rotation):
    bridge = Mock()
    bridge.get_transform.return_value = {"translation": {}, "rotation": rotation}
    monkeypatch.setattr(ros2_tools, "use_real_gazebo", lambda: True)
    monkeypatch.setattr(ros2_tools, "get_bridge", lambda: bridge)

    result = ros2_tools.get_transform("map", "base_link")

    assert result.success is True
    assert result.data["rotation_euler"] is None


class _Publisher:
    def __init__(self):
        self.sent = 0

    def publish(self, msg):
        self.sent += 1


class _Node:
    """Like rclpy: ``destroy_node`` removes the publishers from ``publishers``."""

    def __init__(self):
        self._publishers = []

    @property
    def publishers(self):
        yield from self._publishers

    def create_publisher(self, msg_type, topic, depth):
        self._publishers.append(_Publisher())
        return self._publishers[-1]

    def destroy_node(self):
        self._publishers.clear()


def test_twist_publisher_belongs_to_the_calling_node(monkeypatch):
    pytest.importorskip("geometry_msgs")
    monkeypatch.setattr(ros2_tools, "_publisher_cache", {})
    monkeypatch.setattr(ros2_tools, "use_real_gazebo", lambda: True)
    first, second = _Node(), _Node()

    def publish(node):
        with patch.object(ros2_tools, "get_bridge", return_value=Mock(node=node)):
            assert ros2_tools.publish_twist(linear_x=0.1).success

    publish(first)
    publish(first)
    assert [p.sent for p in first.publishers] == [2]

    first.destroy_node()
    publish(second)

    assert [p.sent for p in second.publishers] == [1]
    assert len(ros2_tools._publisher_cache) == 1  # the dead one was dropped


# --- classic adapter ---------------------------------------------------------


def test_classic_world_properties_do_not_invent_state():
    adapter = ClassicGazeboAdapter(Mock())

    async def entities(world="default"):
        return ["box"]

    adapter.list_entities = entities

    info = asyncio.run(adapter.get_world_properties("w"))

    assert info.paused is None
    assert info.sim_time is None


# --- HTTP allowed hosts ------------------------------------------------------


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _post_status(port, host):
    body = (
        b'{"jsonrpc":"2.0","id":1,"method":"initialize","params":{"protocolVersion":'
        b'"2025-03-26","capabilities":{},"clientInfo":{"name":"t","version":"1"}}}'
    )
    request = urllib.request.Request(
        f"http://127.0.0.1:{port}/mcp",
        data=body,
        headers={
            "Host": host,
            "Content-Type": "application/json",
            "Accept": "application/json, text/event-stream",
        },
    )
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open(
            request, timeout=10
        ) as response:
            return response.status
    except urllib.error.HTTPError as error:
        return error.code


def _serve_and_post(tmp_path, allowed, hosts):
    port = _free_port()
    env = {**os.environ, "GAZEBO_BACKEND": "mock"}
    env.pop("GAZEBO_MCP_ALLOWED_HOSTS", None)
    if allowed is not None:
        env["GAZEBO_MCP_ALLOWED_HOSTS"] = allowed
    log = tmp_path / "server.log"
    with log.open("w") as out:
        server = subprocess.Popen(
            [sys.executable, "-m", "gazebo_mcp.fastmcp_server", "--http", "--port", str(port)],
            env=env,
            stdout=out,
            stderr=subprocess.STDOUT,
        )
        try:
            deadline = time.monotonic() + 30
            while True:
                try:
                    socket.create_connection(("127.0.0.1", port), timeout=1).close()
                    break
                except OSError:
                    assert server.poll() is None, log.read_text()
                    assert time.monotonic() < deadline, log.read_text()
                    time.sleep(0.1)
            return {host: _post_status(port, host.format(port=port)) for host in hosts}
        finally:
            server.terminate()
            server.wait(timeout=10)


def test_foreign_host_is_rejected_by_default(tmp_path):
    hosts = ["127.0.0.1:{port}", "gz.example.org"]

    status = _serve_and_post(tmp_path, None, hosts)

    assert status == {"127.0.0.1:{port}": 200, "gz.example.org": 421}


def test_listed_hosts_are_accepted_and_others_still_rejected(tmp_path):
    hosts = [
        "127.0.0.1:{port}",
        "gz.example.org",
        "gz.example.org:8443",
        "exact.example.org:81",
        "exact.example.org:82",
        "evil.example.org",
    ]

    status = _serve_and_post(tmp_path, " gz.example.org, exact.example.org:81 ,", hosts)

    assert list(status.values()) == [200, 200, 200, 200, 421, 421]


# --- installer, scripts, manifests ------------------------------------------


def test_installer_never_falls_back_to_mock():
    script = (ROOT / "install_mcp_global.sh").read_text()

    assert "will run in mock mode" not in script
    assert "--mock" in script
    assert "GAZEBO_BACKEND" in script
    assert "python3.12" in script
    subprocess.run(["bash", "-n", str(ROOT / "install_mcp_global.sh")], check=True)


def test_wheel_smoke_requires_every_tool():
    script = (ROOT / "scripts" / "wheel_smoke.py").read_text()

    assert "EXPECTED_TOOLS = 30" in script
    assert "len(names) == EXPECTED_TOOLS" in script


def test_manifest_default_world_matches_the_launcher():
    import json

    server = json.loads((ROOT / "server.json").read_text())
    variables = server["packages"][0]["environmentVariables"]
    defaults = {v["name"]: v["default"] for v in variables}

    assert defaults["GAZEBO_WORLD_NAME"] == "empty"
    assert 'GAZEBO_WORLD_NAME:-empty}' in (ROOT / "run_mcp.sh").read_text()


# --- release workflow --------------------------------------------------------


def _release_steps():
    yaml = pytest.importorskip("yaml")
    workflow = yaml.safe_load((ROOT / ".github" / "workflows" / "release.yml").read_text())
    return workflow["jobs"]["release"]["steps"]


def test_release_runs_suite_and_wheel_smoke_before_drafting():
    steps = _release_steps()
    text = [f"{s.get('uses', '')} {s.get('run', '')}" for s in steps]
    draft = next(i for i, s in enumerate(text) if "action-gh-release" in s)
    before = "\n".join(text[:draft])

    assert 'pytest -q -m "not gazebo"' in before
    assert "scripts/wheel_smoke.py" in before
    assert not any(s.get("continue-on-error") for s in steps)


@pytest.mark.parametrize(
    "changelog, ok",
    [
        ("## [1.2.3] - x\n\n- fixed\n\n## [1.2.2]\n- old\n", True),
        ("## [1.2.2]\n- old\n", False),
        ("## [1.2.3] - x\n\n## [1.2.2]\n- old\n", False),
    ],
)
def test_release_needs_a_changelog_section(tmp_path, changelog, ok):
    run = next(s["run"] for s in _release_steps() if "CHANGELOG" in s.get("name", ""))
    program = textwrap.dedent(re.search(r"<<'PY'\n(.*)\n\s*PY", run, re.S).group(1))
    (tmp_path / "CHANGELOG.md").write_text(changelog)

    done = subprocess.run(
        [sys.executable, "-c", program],
        cwd=tmp_path,
        env={**os.environ, "TAG": "v1.2.3"},
        capture_output=True,
        text=True,
    )

    assert (done.returncode == 0) is ok, done.stderr
    if ok:
        assert (tmp_path / "release-notes.md").read_text() == "- fixed\n"


# --- the mock suite's gz guard ----------------------------------------------


@pytest.mark.parametrize(
    "call",
    [
        lambda: subprocess.run(["gz", "topic", "-l"]),
        lambda: subprocess.run(["ign", "topic", "-l"]),
        lambda: subprocess.Popen("gz sim -s", shell=True),
        lambda: asyncio.run(asyncio.create_subprocess_exec("gz", "sim")),
    ],
)
def test_direct_gz_calls_fail_loudly(call, gz_guard):
    with pytest.raises(BaseException, match="real Gazebo") as caught:
        call()

    assert not isinstance(caught.value, Exception)  # `except Exception` cannot hide it
    gz_guard.clear()


def test_fake_gz_children_still_run(tmp_path):
    fake = tmp_path / "gz"
    fake.write_text("#!/bin/sh\necho fake\n")
    fake.chmod(0o755)

    by_path = subprocess.run([str(fake)], capture_output=True, text=True)
    by_name = subprocess.run(
        ["gz"], env={"PATH": str(tmp_path)}, capture_output=True, text=True
    )

    assert by_path.stdout == "fake\n"
    assert by_name.returncode == 0
