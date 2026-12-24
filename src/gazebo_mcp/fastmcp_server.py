"""
FastMCP Gazebo MCP server entry point (P0-B + P3).

Provides the ``main()`` referenced by the ``gazebo-mcp-fastmcp`` console script.
Runs the FastMCP app (``gazebo_mcp.server.app``) with its lean tools and the
``gz://sensor/{name}`` resources: 30 tools over stdio, 25 over HTTP unless
``GAZEBO_MCP_ALLOW_LIFECYCLE=1``. ``GAZEBO_LEGACY_TOOLS=1`` adds the legacy
tools.

Transports (P3)
---------------
- ``--stdio`` (DEFAULT): run over stdio — what an MCP client spawns. Unchanged
  from P0-B; this is what every existing test and launcher uses.
- ``--http``: run over Streamable HTTP (``mcp.run(transport="streamable-http")``)
  on ``--host``/``--port`` (default ``127.0.0.1:8931``). Opt-in.

Host/port are applied to FastMCP via ``mcp.settings.host`` / ``mcp.settings.port``
(the values ``run_streamable_http_async`` reads to configure uvicorn on mcp
1.27.1). ``--stdio`` ignores host/port.

The SDK's DNS-rebinding protection stays on: only requests whose ``Host`` header
names localhost are served, whatever ``--host`` binds. To serve other names (a
remote client, or a proxy that forwards its ``Host``), list them in
``GAZEBO_MCP_ALLOWED_HOSTS``, comma separated. An entry without a port allows
that name with or without any port; ``name:port`` allows exactly that. The
``Origin`` check is unchanged, so browser pages from other origins stay rejected.
"""

import argparse
import os

from gazebo_mcp.utils.logger import get_logger

_logger = get_logger("fastmcp_server")

# Default Streamable-HTTP bind (P3): localhost:8931. Bind to loopback by default
# (#4/#14) — the server has NO authentication, so it must not be reachable beyond
# localhost unless an operator deliberately fronts it with a proxy/auth.
DEFAULT_HTTP_HOST = "127.0.0.1"
DEFAULT_HTTP_PORT = 8931


def _build_parser() -> argparse.ArgumentParser:
    """Build the CLI parser. ``--stdio`` is the default transport."""
    parser = argparse.ArgumentParser(
        prog="gazebo-mcp-server",
        description="FastMCP Gazebo MCP server.",
    )
    transport = parser.add_mutually_exclusive_group()
    transport.add_argument(
        "--stdio",
        dest="transport",
        action="store_const",
        const="stdio",
        help="Run over stdio (DEFAULT).",
    )
    transport.add_argument(
        "--http",
        dest="transport",
        action="store_const",
        const="http",
        help="Run over Streamable HTTP (opt-in).",
    )
    parser.set_defaults(transport="stdio")  # stdio is the DEFAULT transport.
    parser.add_argument(
        "--host",
        default=DEFAULT_HTTP_HOST,
        help=f"Host to bind for --http (default {DEFAULT_HTTP_HOST}).",
    )
    parser.add_argument(
        "--port",
        type=int,
        default=DEFAULT_HTTP_PORT,
        help=f"Port to bind for --http (default {DEFAULT_HTTP_PORT}).",
    )
    return parser


def _extra_allowed_hosts() -> list[str]:
    """``Host`` header values named in ``GAZEBO_MCP_ALLOWED_HOSTS``."""
    hosts = []
    for entry in os.getenv("GAZEBO_MCP_ALLOWED_HOSTS", "").split(","):
        entry = entry.strip()
        if not entry:
            continue
        hosts.append(entry)
        # No port given ("name", "[::1]"): the SDK needs ":*" to accept any port.
        if ":" not in entry or entry.endswith("]"):
            hosts.append(f"{entry}:*")
    return hosts


def main(argv=None):
    """Run the unified FastMCP Gazebo MCP server (stdio by default)."""
    args = _build_parser().parse_args(argv)

    # Imported lazily so ``--help`` does not pay for building the tool registry.
    # ``gazebo_mcp.server`` ships inside this package, so no path fixup is needed.
    from gazebo_mcp.server.app import build_app

    mcp = build_app(transport=args.transport)

    if args.transport == "http":
        # Apply host/port to FastMCP settings (read by run_streamable_http_async
        # to configure uvicorn on mcp 1.27.1), then run Streamable HTTP.
        mcp.settings.host = args.host
        mcp.settings.port = args.port

        extra_hosts = _extra_allowed_hosts()
        security = mcp.settings.transport_security
        if extra_hosts and security is not None:
            security.allowed_hosts = [*security.allowed_hosts, *extra_hosts]
        accepted = ", ".join(security.allowed_hosts) if security is not None else "any"

        # HTTP auth/bind safety (#4/#14): the Streamable-HTTP transport serves
        # every tool (incl. actuation: wrenches, joint commands, trajectories)
        # with NO authentication. Warn loudly at startup; warn LOUDER if bound to
        # a non-loopback interface (0.0.0.0 / any external host).
        tool_count = len(mcp._tool_manager._tools)
        bind = f"{args.host}:{args.port}"
        base_warning = (
            f"Streamable-HTTP serves {tool_count} tools (incl. actuation) with NO "
            f"authentication; bound to {bind}. Do not expose beyond localhost "
            f"without a proxy/auth. Lifecycle tools (start/stop/save/replay a world) "
            f"are off unless GAZEBO_MCP_ALLOW_LIFECYCLE=1. Accepted Host headers: "
            f"{accepted}; add others with GAZEBO_MCP_ALLOWED_HOSTS."
        )
        if args.host not in ("127.0.0.1", "localhost", "::1"):
            _logger.warning(
                f"!!! INSECURE BIND !!! {base_warning} Host {args.host!r} is "
                f"NON-LOOPBACK: OTHER machines can connect to this port with ZERO "
                f"authentication. The Host header check is not access control (a "
                f"client can send any accepted value), so they can actuate the "
                f"simulation. Put it behind a reverse proxy with auth, or bind "
                f"--host 127.0.0.1."
            )
        else:
            _logger.warning(base_warning)

        mcp.run(transport="streamable-http")
    else:
        # DEFAULT path: stdio, unchanged from P0-B.
        mcp.run("stdio")


if __name__ == "__main__":
    main()
