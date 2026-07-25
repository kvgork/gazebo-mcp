"""Allow ``python -m gazebo_mcp`` as an alias for the ``gazebo-mcp-server`` script.

MCP clients that cannot resolve a console script on PATH (or that prefer to pin
an interpreter) can spawn ``python -m gazebo_mcp`` instead. Both forms run the
same unified FastMCP app over stdio by default.
"""

from gazebo_mcp.fastmcp_server import main

if __name__ == "__main__":
    main()
