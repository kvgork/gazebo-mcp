"""
Helpers of the live v0.4.0 tests (no tests here).

The ``is_real_*`` predicates are what the live tests accept as proof that a
result came from Gazebo. ``test_v040_negative_control.py`` requires each of them
to be False on the mock backend's result, so they must not be weakened.
"""

import base64
import contextlib
import json
import os
import shutil
import struct
import time
import zlib
from pathlib import Path

import pytest

# The one fixed sleep: long enough to see a world that is not really paused advance.
PAUSE_SETTLE_S = 0.5

WORLD_FILE = Path(__file__).resolve().parents[2] / "worlds" / "v040_test.sdf"
WORLD = "v040"


def require_live() -> None:
    """Skip the module unless ``gz`` and ``rclpy`` are there."""
    if shutil.which("gz") is None:
        pytest.skip("gz is not on PATH (need -e full)", allow_module_level=True)
    try:
        import rclpy  # noqa: F401
    except ImportError:
        pytest.skip("rclpy does not import (need -e full)", allow_module_level=True)


def _drop_bridge() -> None:
    from gazebo_mcp.tools import _bridge_helper

    bridge, _bridge_helper._bridge_node = _bridge_helper._bridge_node, None
    manager, _bridge_helper._connection_manager = _bridge_helper._connection_manager, None
    try:
        if bridge is not None:
            bridge.destroy()
    finally:
        if manager is not None:
            manager.disconnect()


@contextlib.contextmanager
def live_env(tag: str):
    """
    An isolated modern-backend environment; yields the ``MonkeyPatch``.

    A ``GZ_PARTITION`` or ``ROS_DOMAIN_ID`` set on the command line is kept. On
    exit the managed Gazebo is stopped and the bridge is destroyed.
    """
    from gazebo_mcp.bridge import gz_process

    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("GAZEBO_BACKEND", "modern")
        patch.setenv("GZ_PARTITION", os.environ.get("GZ_PARTITION") or f"v040_{tag}_{os.getpid()}")
        patch.setenv(
            "ROS_DOMAIN_ID", os.environ.get("ROS_DOMAIN_ID") or str(1 + os.getpid() % 100)
        )
        patch.setenv("ROS_AUTOMATIC_DISCOVERY_RANGE", "LOCALHOST")
        for name in (
            "GAZEBO_LEGACY_TOOLS",
            "GAZEBO_SIM_TOOLS",
            "GAZEBO_MCP_ALLOW_LIFECYCLE",
            "GAZEBO_WORLD_NAME",
        ):
            patch.delenv(name, raising=False)
        _drop_bridge()
        try:
            yield patch
        finally:
            try:
                gz_process.reset_process_manager()
            finally:
                _drop_bridge()


def wait_until(predicate, timeout: float, interval: float = 0.2):
    """The first truthy ``predicate()`` within ``timeout`` seconds, else its last value."""
    deadline = time.monotonic() + timeout
    while True:
        value = predicate()
        if value or time.monotonic() >= deadline:
            return value
        time.sleep(interval)


async def call_content(client, name: str, args: dict | None = None) -> list:
    result = await client.call_tool(name, args or {})
    assert not result.isError, result.content
    return result.content


def payload(content: list) -> dict:
    """The result dict of a tool call that returned no image."""
    assert content and content[0].type == "text", content
    return json.loads(content[0].text)


async def call(client, name: str, args: dict | None = None) -> dict:
    return payload(await call_content(client, name, args))


async def ok(client, name: str, args: dict | None = None) -> dict:
    """The ``data`` of a call that must succeed."""
    result = await call(client, name, args)
    assert result["success"] is True, (name, result)
    return result["data"]


async def refused(client, name: str, code: str, args: dict | None = None) -> dict:
    """The result of a call that must fail with ``code``."""
    result = await call(client, name, args)
    assert result["success"] is False and result["error_code"] == code, (name, code, result)
    return result


# -- images ------------------------------------------------------------------


def png_of(content: list) -> bytes:
    images = [block for block in content if block.type == "image"]
    assert images, content
    return base64.b64decode(images[0].data)


def frame_info(content: list) -> dict:
    """The metadata that follows a camera image."""
    return json.loads(content[-1].text)


def png_size(png: bytes) -> tuple[int, int]:
    """Width and height from the IHDR chunk."""
    assert png[:8] == b"\x89PNG\r\n\x1a\n" and png[12:16] == b"IHDR"
    return struct.unpack(">II", png[16:24])


def png_colours(png: bytes) -> set[bytes]:
    """Distinct pixels of an unfiltered 8-bit RGB PNG (what this server encodes)."""
    width, height = png_size(png)
    offset, data = 8, b""
    while offset < len(png):
        length = struct.unpack(">I", png[offset:offset + 4])[0]
        if png[offset + 4:offset + 8] == b"IDAT":
            data += png[offset + 8:offset + 8 + length]
        offset += 12 + length
    raw = zlib.decompress(data)
    stride = 1 + width * 3
    assert len(raw) == stride * height and set(raw[::stride]) == {0}, "filtered PNG"
    return {
        raw[start:start + 3]
        for row in range(height)
        for start in range(row * stride + 1, (row + 1) * stride, 3)
    }


# -- predicates --------------------------------------------------------------


def is_real_stats(data: dict) -> bool:
    return (
        data.get("backend") == "modern"
        and "mock" not in data
        and data.get("real_time") is not None
    )


def is_real_frame(content: list) -> bool:
    images = [block for block in content if block.type == "image"]
    if not images or images[0].mimeType != "image/png":
        return False
    if any(block.type == "text" and "synthetic" in block.text for block in content):
        return False
    return len(png_colours(png_of(content))) > 1


def is_real_contact(data: dict) -> bool:
    topics = data.get("topics")
    return (
        "mock" not in data
        and bool(topics)
        and all(topic.startswith("/world/") for topic in topics)
    )


def is_real_start(data: dict) -> bool:
    return data.get("pid", 0) > 0 and "mock" not in data


# -- sessions and processes --------------------------------------------------


def run(check, *args):
    """Run ``check(client, *args)`` in a fresh in-memory client session; return its value."""
    import anyio
    from mcp.shared.memory import create_connected_server_and_client_session

    from gazebo_mcp.server.app import build_app

    async def _run():
        async with create_connected_server_and_client_session(build_app()._mcp_server) as client:
            return await check(client, *args)

    return anyio.run(_run)


def tool(name: str, args: dict | None = None) -> dict:
    """The ``data`` of one call, in a session of its own, that must succeed."""
    return run(ok, name, args)


def _stat_fields(pid: int) -> list[bytes]:
    with open(f"/proc/{pid}/stat", "rb") as stat:
        return stat.read().rsplit(b")", 1)[1].split()


def alive(pid: int) -> bool:
    try:
        return _stat_fields(pid)[0] not in (b"Z", b"X")
    except OSError:
        return False


def partition_processes() -> dict[int, str]:
    """
    Command lines of the live processes in this ``GZ_PARTITION``, orphans included.

    This test process and its ancestors are left out.
    """
    wanted = f"GZ_PARTITION={os.environ['GZ_PARTITION']}".encode()
    own, pid = set(), os.getpid()
    while pid > 1:
        own.add(pid)
        pid = int(_stat_fields(pid)[1])
    found = {}
    for entry in os.listdir("/proc"):
        if not entry.isdigit() or int(entry) in own:
            continue
        try:
            environ = Path(f"/proc/{entry}/environ").read_bytes().split(b"\0")
            if wanted not in environ or not alive(int(entry)):
                continue
            command = Path(f"/proc/{entry}/cmdline").read_bytes()
        except OSError:  # gone, or another user's
            continue
        found[int(entry)] = command.replace(b"\0", b" ").decode(errors="replace").strip()
    return found


def nothing_left(timeout: float = 10.0) -> None:
    """Assert that no process of this partition is left."""
    wait_until(lambda: not partition_processes(), timeout)
    assert not partition_processes()
