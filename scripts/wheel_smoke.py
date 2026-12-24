"""Start the installed server over stdio (mock backend) and call one tool.

Run with the interpreter that has the wheel installed, from outside the repo.
Exits non-zero on any failure. Must run on Python 3.10.
"""

import asyncio
import json
import os
import sys

from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

TIMEOUT_S = 60.0
EXTRA_TOOL_FLAGS = ("GAZEBO_LEGACY_TOOLS", "GAZEBO_SIM_TOOLS")
# The default stdio surface. Written out, not imported from the package under test.
EXPECTED_TOOLS = 30


def check(condition: bool, message: str) -> None:
    if not condition:
        raise RuntimeError(message)


async def smoke() -> int:
    params = StdioServerParameters(
        command=sys.executable,
        args=["-m", "gazebo_mcp"],
        env={
            **{k: v for k, v in os.environ.items() if k not in EXTRA_TOOL_FLAGS},
            "GAZEBO_BACKEND": "mock",
        },
    )
    async with stdio_client(params) as (read, write):
        async with ClientSession(read, write) as session:
            await session.initialize()
            names = [tool.name for tool in (await session.list_tools()).tools]
            check("world_step" in names, f"world_step missing from {names}")
            check(
                len(names) == EXPECTED_TOOLS,
                f"{len(names)} tools, expected {EXPECTED_TOOLS}: {sorted(names)}",
            )
            result = await session.call_tool("world_step", {"steps": 5})
            check(not result.isError, f"world_step errored: {result.content}")
            payload = result.structuredContent or json.loads(result.content[0].text)
            payload = payload.get("result", payload)
            check(payload.get("success") is True, f"world_step failed: {payload}")
            check(payload["data"]["sim_time"] > 0, f"sim_time did not advance: {payload}")
            return len(names)


def main() -> int:
    try:
        count = asyncio.run(asyncio.wait_for(smoke(), TIMEOUT_S))
    except BaseException as exc:  # report any failure, including task groups
        print(f"WHEEL SMOKE FAILED: {exc!r}", file=sys.stderr)
        return 1
    print(f"WHEEL SMOKE OK tools={count}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
