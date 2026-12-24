"""
Negative control of the live tests: none of their predicates accepts a mock result.

Runs in the mock suite. If one of these fails, a live test could pass on made-up
data.
"""

import anyio
from mcp.shared.memory import create_connected_server_and_client_session as client_session

from gazebo_mcp.server.app import build_app
from tests.integration import live_gz


def _with_mock_world(check):
    async def _run():
        async with client_session(build_app()._mcp_server) as client:
            start = await live_gz.ok(
                client, "world_start", {"sdf_path": str(live_gz.WORLD_FILE)}
            )
            await check(client, start)

    anyio.run(_run)


def test_mock_start_is_not_real():
    async def check(client, start):
        assert start["world"] == live_gz.WORLD
        assert live_gz.is_real_start(start) is False, start

    _with_mock_world(check)


def test_mock_stats_are_not_real():
    async def check(client, start):
        stats = await live_gz.ok(client, "world_get_stats")
        assert live_gz.is_real_stats(stats) is False, stats

    _with_mock_world(check)


def test_mock_frame_is_not_real():
    async def check(client, start):
        content = await live_gz.call_content(
            client, "sensor_camera_image", {"topic": "/camera/image_raw"}
        )
        assert content[0].type == "image", content
        assert live_gz.is_real_frame(content) is False

    _with_mock_world(check)


def test_mock_contacts_are_not_real():
    async def check(client, start):
        assert (await live_gz.ok(client, "world_get_stats"))["paused"] is False
        contacts = await live_gz.ok(client, "scene_get_contacts")
        assert live_gz.is_real_contact(contacts) is False, contacts

    _with_mock_world(check)
