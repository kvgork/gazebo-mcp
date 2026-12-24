"""
Live: with the real backend and no Gazebo running, every tool says so.

Nothing is started here. Run with the wrapper in ``tests/README.md``.
"""

import anyio
import pytest
from mcp.shared.memory import create_connected_server_and_client_session as client_session

from gazebo_mcp.server.app import build_app
from tests.integration import live_gz

pytestmark = pytest.mark.gazebo

live_gz.require_live()

_CALLS = [
    ("world_get_stats", {}),
    ("scene_list_models", {}),
    ("scene_get_state", {"name": "box"}),
    ("sensor_list", {}),
    ("param_list", {}),
    ("sensor_camera_image", {"topic": "/camera"}),
    ("scene_get_contacts", {}),
    ("actuate_wrench", {"entity": "box", "fx": 1.0}),
]


@pytest.fixture(scope="module")
def nothing_running():
    with live_gz.live_env("honesty") as patch:
        patch.setenv("GAZEBO_WORLD_NAME", live_gz.WORLD)
        yield patch


def _session(check):
    async def _run():
        async with client_session(build_app()._mcp_server) as client:
            await check(client)

    anyio.run(_run)


@pytest.mark.parametrize("name, args", _CALLS, ids=[name for name, _ in _CALLS])
def test_tool_reports_gazebo_not_running(nothing_running, name, args):
    async def check(client):
        await live_gz.refused(client, name, "GAZEBO_NOT_RUNNING", args)

    _session(check)


def test_legacy_tools_do_not_claim_a_gazebo(nothing_running, monkeypatch):
    monkeypatch.setenv("GAZEBO_LEGACY_TOOLS", "1")

    async def check(client):
        status = await live_gz.call(client, "gazebo_get_simulation_status")
        assert status["data"]["gazebo_connected"] is False, status
        await live_gz.refused(client, "gazebo_get_nav_status", "NOT_IMPLEMENTED")

    _session(check)


def test_auto_backend_does_not_fall_back_to_mock(nothing_running, monkeypatch):
    from gazebo_mcp.tools import _bridge_helper

    monkeypatch.setenv("GAZEBO_BACKEND", "auto")
    monkeypatch.setattr(_bridge_helper, "_bridge_node", None)

    async def check(client):
        await live_gz.refused(client, "world_get_stats", "GAZEBO_NOT_RUNNING")

    _session(check)
