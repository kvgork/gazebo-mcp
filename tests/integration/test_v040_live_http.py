"""
Live: two HTTP sessions on the real backend share the managed world.

Run with the wrapper in ``tests/README.md``.
"""

import contextlib
import os
import signal
import socket
import subprocess
import sys

import anyio
import pytest
from mcp import ClientSession
from mcp.client.streamable_http import streamablehttp_client

from tests.integration import live_gz

pytestmark = pytest.mark.gazebo

live_gz.require_live()

BALL = "<sdf version='1.9'><model name='extra'><static>true</static><link name='l'/></model></sdf>"


def _free_port() -> int:
    with socket.socket() as probe:
        probe.bind(("127.0.0.1", 0))
        return probe.getsockname()[1]


def _listening(port: int) -> bool:
    with contextlib.suppress(OSError), socket.create_connection(("127.0.0.1", port), 0.2):
        return True
    return False


@pytest.fixture
def url(tmp_path):
    port = _free_port()
    with live_gz.live_env("http"), open(tmp_path / "server.log", "w") as log:
        server = subprocess.Popen(
            [sys.executable, "-m", "gazebo_mcp", "--http", "--port", str(port)],
            stdout=log,
            stderr=log,
            start_new_session=True,
            env={**os.environ, "GAZEBO_MCP_ALLOW_LIFECYCLE": "1"},
        )
        try:
            assert live_gz.wait_until(lambda: _listening(port), 30), server.poll()
            yield f"http://127.0.0.1:{port}/mcp"
        finally:
            os.killpg(server.pid, signal.SIGINT)
            try:
                server.wait(timeout=15)
            except subprocess.TimeoutExpired:
                os.killpg(server.pid, signal.SIGKILL)
                server.wait(timeout=10)
            live_gz.nothing_left(15)


@contextlib.asynccontextmanager
async def _session(url: str):
    async with streamablehttp_client(url) as (read, write, _):
        async with ClientSession(read, write) as client:
            await client.initialize()
            yield client


def test_two_sessions(url):
    async def check():
        async with _session(url) as staying:
            async with _session(url) as leaving:
                start = await live_gz.ok(
                    leaving, "world_start", {"sdf_path": str(live_gz.WORLD_FILE)}
                )
                assert start["ros_bridge"] is True, start
                await live_gz.ok(staying, "world_get_stats")

            # The session that started the world is gone; the world is not.
            assert live_gz.is_real_stats(await live_gz.ok(staying, "world_get_stats"))
            await live_gz.ok(staying, "scene_spawn", {"name": "extra", "sdf": BALL})
            assert "extra" in (await live_gz.ok(staying, "scene_list_models"))["models"]
            await live_gz.ok(staying, "world_step", {"steps": 100})

            async with _session(url) as second:
                base = (await live_gz.ok(second, "world_get_stats"))["iterations"]
                reached = []

                async def step(client):
                    result = await live_gz.ok(client, "world_step", {"steps": 1500})
                    reached.append(result["iterations"])

                async with anyio.create_task_group() as group:
                    group.start_soon(step, staying)
                    group.start_soon(step, second)
                assert sorted(reached) == [base + 1500, base + 3000]
                after = await live_gz.ok(second, "world_get_stats")
                assert after["iterations"] == base + 3000, after

            await live_gz.ok(staying, "world_stop")

    anyio.run(check)
