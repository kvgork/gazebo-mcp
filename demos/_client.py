"""What the three demos share: a client for the MCP server, and the exit code."""

import asyncio
import json
import os
import signal
import sys
import tempfile
from pathlib import Path

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

HERE = Path(__file__).resolve().parent
SERVER = HERE.parent / "run_mcp.sh"
CLEAN_UP_S = 30


class DemoFailed(Exception):
    """A tool refused, or the outcome was not what the demo promises."""


def check(passed: bool, what: str) -> None:
    print(f"  {'ok  ' if passed else 'FAIL'} {what}", flush=True)
    if not passed:
        raise DemoFailed(what)


class Gazebo:
    """Calls the tools of the server."""

    def __init__(self, session: ClientSession):
        self._session = session
        self.verbose = True  # print the name of every tool that is called

    async def content(self, tool: str, /, **arguments) -> list:
        """The content blocks of a result, for tools that return an image."""
        if self.verbose:
            print(f"> {tool}", flush=True)
        result = await self._session.call_tool(tool, arguments)
        if result.isError:
            raise DemoFailed(f"{tool}: {result.content}")
        # A refusal is a normal result that says success: false.
        first = result.content[0]
        if first.type == "text" and first.text.startswith("{"):
            reply = json.loads(first.text)
            if reply.get("success") is False:
                raise DemoFailed(f"{tool}: {reply.get('error_code')}: {reply.get('error')}")
        return result.content

    async def call(self, tool: str, /, **arguments) -> dict:
        """The ``data`` of a call that succeeded."""
        return json.loads((await self.content(tool, **arguments))[0].text)["data"]


def isolate() -> None:
    """
    Keep this Gazebo apart from any other one; the server inherits the environment.

    A ROS_DOMAIN_ID alone is not kept: many people set one in their shell, and two
    demos in one domain would drive each other's robots.
    """
    if "GZ_PARTITION" not in os.environ:
        os.environ["GZ_PARTITION"] = f"gazebo_mcp_demo_{os.getpid()}"
        os.environ["ROS_DOMAIN_ID"] = str(1 + os.getpid() % 100)
    os.environ.setdefault("ROS_DOMAIN_ID", str(1 + os.getpid() % 100))
    os.environ.setdefault("ROS_AUTOMATIC_DISCOVERY_RANGE", "LOCALHOST")


async def _session(demo, world: str, log) -> None:
    server = StdioServerParameters(command=str(SERVER), env=dict(os.environ))
    failure = None
    async with stdio_client(server, errlog=log) as streams, ClientSession(*streams) as session:
        # Caught here: the task groups around it would wrap the exception in a group.
        try:
            await session.initialize()
            sim = Gazebo(session)
            await sim.call("world_start", sdf_path=str(HERE / "worlds" / world), paused=True)
            try:
                sim.verbose = False
                backend = (await sim.call("world_get_stats"))["backend"]
                sim.verbose = True
                if backend != "modern":
                    raise DemoFailed(
                        f"the server uses the '{backend}' backend, not a real Gazebo: "
                        "unset GAZEBO_BACKEND"
                    )
                await demo(sim)
            except Exception as error:
                failure = error
            finally:
                await sim.call("world_stop")
        except Exception as error:
            if failure is not None:
                print(f"world_stop failed too: {error!r}", file=sys.stderr)
            failure = failure or error
    if failure is not None:
        raise failure


class Interrupted(Exception):
    """The demo got Ctrl+C or a kill."""


async def _until_interrupted(session) -> None:
    """
    Await ``session``; the first Ctrl+C or kill cancels it, so that the world is stopped.

    ``pixi run`` passes on a signal that the terminal also sends, so it comes twice.
    A second one must not interrupt the clean-up.
    """
    loop, task, signals = asyncio.get_running_loop(), asyncio.current_task(), []

    def interrupt():
        signals.append(1)
        if len(signals) == 1:
            task.cancel()
            # Should the clean-up hang: the server and the bridge stop when this ends.
            loop.call_later(CLEAN_UP_S, os._exit, 130)

    for number in (signal.SIGINT, signal.SIGTERM):
        loop.add_signal_handler(number, interrupt)
    try:
        await session
    except (Exception, asyncio.CancelledError):
        if signals:
            raise Interrupted from None
        raise


def run(demo, world: str) -> None:
    """Run ``demo(sim)`` in ``worlds/<world>``, stop the world, and exit 1 on a failure."""
    isolate()
    log = tempfile.NamedTemporaryFile(
        mode="w", prefix="gazebo_mcp_demo_", suffix=".log", delete=False
    )
    try:
        with log:
            asyncio.run(_until_interrupted(_session(demo, world, log)))
    except Interrupted:
        print(f"Interrupted. Server log: {log.name}", file=sys.stderr)
        sys.exit(130)
    except Exception as failure:
        print(f"FAILED: {str(failure) or repr(failure)}", file=sys.stderr)
        print(f"Server log: {log.name}", file=sys.stderr)
        sys.exit(1)
    os.unlink(log.name)
    print("PASSED")
