"""
Live: Gazebo and its bridge end with the process that started them.

A stdio server started through ``run_mcp.sh`` is disconnected or SIGKILLed, and
a process that owns a ``GzProcessManager`` is SIGKILLed. Run with the wrapper in
``tests/README.md``.
"""

import json
import os
import select
import signal
import subprocess
import sys
import textwrap
import time
from pathlib import Path

import pytest

from gazebo_mcp.bridge import gz_cli
from tests.integration import live_gz

pytestmark = pytest.mark.gazebo

live_gz.require_live()

ROOT = Path(__file__).resolve().parents[2]


@pytest.fixture(scope="module")
def env():
    with live_gz.live_env("process") as patch:
        yield patch


def _simulation() -> list[str]:
    """Command lines of the Gazebo, bridge and supervisors still alive."""
    return [
        command
        for command in live_gz.partition_processes().values()
        if "gz sim" in command or "parameter_bridge" in command or "gz_supervisor" in command
    ]


def _cleanup(process: subprocess.Popen) -> None:
    """Kill what is left of a process this test started, and of its partition."""
    if process.poll() is None:
        os.killpg(process.pid, signal.SIGKILL)
    process.wait(timeout=10)
    for pid in live_gz.partition_processes():
        try:
            os.kill(pid, signal.SIGKILL)
        except ProcessLookupError:
            pass


class Server:
    """A stdio MCP server started through ``run_mcp.sh``, spoken to line by line."""

    def __init__(self, directory: Path):
        self.tmp = directory / "tmp"
        self.tmp.mkdir()
        self.errors = open(directory / "server.log", "w")
        self.process = subprocess.Popen(
            [str(ROOT / "run_mcp.sh")],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=self.errors,
            start_new_session=True,
            env={**os.environ, "GAZEBO_MCP_PIXI_ENV": "full", "TMPDIR": str(self.tmp)},
        )
        self._buffer = b""
        self._id = 0

    def send(self, message: dict) -> None:
        self.process.stdin.write((json.dumps({"jsonrpc": "2.0", **message}) + "\n").encode())
        self.process.stdin.flush()

    def request(self, method: str, params: dict) -> dict:
        self._id += 1
        self.send({"id": self._id, "method": method, "params": params})
        deadline = time.monotonic() + 60
        while True:
            while b"\n" not in self._buffer:
                left = deadline - time.monotonic()
                assert select.select([self.process.stdout], [], [], max(left, 0))[0], "no answer"
                chunk = os.read(self.process.stdout.fileno(), 65536)
                assert chunk, "the server closed its output"
                self._buffer += chunk
            line, self._buffer = self._buffer.split(b"\n", 1)
            answer = json.loads(line)
            if answer.get("id") == self._id:
                return answer["result"]

    def start_world(self) -> None:
        self.request(
            "initialize",
            {
                "protocolVersion": "2025-06-18",
                "capabilities": {},
                "clientInfo": {"name": "live-test", "version": "0"},
            },
        )
        self.send({"method": "notifications/initialized"})
        result = self.request(
            "tools/call",
            {"name": "world_start", "arguments": {"sdf_path": str(live_gz.WORLD_FILE)}},
        )
        started = json.loads(result["content"][0]["text"])
        assert started["success"] and started["data"]["ros_bridge"], started

    def logs(self) -> list[Path]:
        return list(self.tmp.glob("gz_mcp_*"))

    def close(self) -> None:
        _cleanup(self.process)
        self.process.stdin.close()
        self.process.stdout.close()
        self.errors.close()


@pytest.fixture
def server(env, tmp_path):
    server = Server(tmp_path)
    try:
        yield server
    finally:
        server.close()


def test_disconnecting_the_client_ends_the_world(server):
    server.start_world()
    assert any("gz sim" in c for c in _simulation())
    assert any("parameter_bridge" in c for c in _simulation())

    began = time.monotonic()
    server.process.stdin.close()
    live_gz.wait_until(lambda: not _simulation(), 3.0, interval=0.05)
    assert _simulation() == []
    print(f"gazebo and bridge gone after {time.monotonic() - began:.2f} s")
    live_gz.nothing_left()


def test_killing_the_server_leaves_nothing(server):
    server.start_world()
    assert server.logs()
    servers = [
        pid
        for pid, command in live_gz.partition_processes().items()
        if "-m gazebo_mcp" in command and os.path.basename(command.split()[0]) != "pixi"
    ]
    assert len(servers) == 1, live_gz.partition_processes()

    os.kill(servers[0], signal.SIGKILL)
    live_gz.nothing_left()
    assert server.logs() == []


def test_killing_the_owner_of_a_manager_takes_the_world_down(env, tmp_path):
    driver = tmp_path / "driver.py"
    driver.write_text(textwrap.dedent("""
        import sys, time
        from gazebo_mcp.bridge.gz_process import GzProcessManager

        GzProcessManager().start(sys.argv[1], with_ros_bridge=False)
        print("started", flush=True)
        time.sleep(120)
    """))
    path = os.pathsep.join([str(ROOT / "src"), os.environ.get("PYTHONPATH", "")])
    owner = subprocess.Popen(
        [sys.executable, str(driver), str(live_gz.WORLD_FILE)],
        stdout=subprocess.PIPE,
        text=True,
        start_new_session=True,
        env={**os.environ, "PYTHONPATH": path},
    )
    try:
        assert select.select([owner.stdout], [], [], 60)[0], "the driver printed nothing"
        assert owner.stdout.readline().strip() == "started"
        assert gz_cli.list_worlds() == [live_gz.WORLD]

        owner.send_signal(signal.SIGKILL)
        owner.wait(timeout=10)
        assert live_gz.wait_until(lambda: not gz_cli.list_worlds() and not _simulation(), 15)
        live_gz.nothing_left()
    finally:
        _cleanup(owner)
        owner.stdout.close()
