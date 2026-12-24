"""
Shared Gazebo bridge initialization helper.

Provides singleton ConnectionManager and GazeboBridgeNode instances
shared across all tool modules. Eliminates duplication of _get_bridge()
and _use_real_gazebo() across model_management, sensor_tools,
simulation_tools, and world_tools.
"""

import asyncio
import contextvars
import threading
import weakref

from gazebo_mcp.bridge import ConnectionManager, GazeboBridgeNode
from gazebo_mcp.bridge.config import GazeboBackend, GazeboConfig
from gazebo_mcp.utils.exceptions import GazeboMCPError, ROS2NotConnectedError
from gazebo_mcp.utils.logger import get_logger

_connection_manager: ConnectionManager | None = None
_bridge_node: GazeboBridgeNode | None = None
_logger = get_logger("bridge_helper")
_singleton_lock = threading.Lock()
# Every real bridge built here (the singleton and the HTTP sessions'), so that
# they all follow world_start and world_stop.
_real_bridges: "weakref.WeakSet" = weakref.WeakSet()
_bridges_lock = threading.Lock()  # sessions are built in worker threads

# Per-request bridge override (P3 isolation). When set (by the HTTP layer for a
# given Mcp-Session-Id) ``get_bridge()`` returns THIS bridge instead of the
# process singleton, so every unchanged tool handler (lean + legacy) transparently
# operates on the per-session world. Default ``None`` → singleton path, so stdio
# and the existing test suite are unaffected (no contextvar is ever set there).
_current_bridge: contextvars.ContextVar = contextvars.ContextVar(
    "_current_bridge", default=None
)


def set_current_bridge(bridge):
    """Bind ``bridge`` as the current per-request bridge; return the reset token.

    The token must be passed to :func:`reset_current_bridge` in a ``finally`` to
    restore the previous value (contextvars are copied per asyncio Task and per
    ``asyncio.to_thread`` worker, so this is safe under concurrency).
    """
    return _current_bridge.set(bridge)


def reset_current_bridge(token) -> None:
    """Restore the previous per-request bridge using the token from ``set``."""
    _current_bridge.reset(token)


def backend_is_mock() -> bool:
    """Return True if the configured backend is the in-memory MOCK backend."""
    return GazeboConfig.from_environment().backend == GazeboBackend.MOCK


def get_bridge() -> GazeboBridgeNode:
    """
    Get or create Gazebo bridge node (singleton).

    Two paths:
    - MOCK backend (``GAZEBO_BACKEND=mock``): build a node-less GazeboBridgeNode
      whose adapter is the deterministic MockGazeboAdapter, via the factory with
      a MOCK config and ``ros2_node=None``. No ROS2 connection / rclpy import.
    - Otherwise: the existing ConnectionManager path (connects ROS2, raises on
      failure).

    Returns:
        GazeboBridgeNode instance

    Raises:
        ROS2NotConnectedError: If a real ROS2 connection is required but fails.
        GazeboNotRunningError: If ``GAZEBO_BACKEND=auto`` finds no Gazebo.
    """
    global _connection_manager, _bridge_node

    # P3 isolation: a per-request bridge (set by the HTTP layer for an
    # Mcp-Session-Id) wins over the process singleton, so all unchanged tool
    # handlers operate on the per-session world. Unset (stdio/tests) → singleton.
    b = _current_bridge.get()
    if b is not None:
        return b

    if _bridge_node is not None:
        return _bridge_node

    # Mock-safe path: no ConnectionManager, no rclpy connection.
    if backend_is_mock():
        config = GazeboConfig.from_environment()
        # ros2_node=None: the MockGazeboAdapter (built by the factory's MOCK
        # branch) ignores the node, so no ROS graph is touched.
        _bridge_node = GazeboBridgeNode(
            None, config=config, world=config.world_name
        )
        _logger.info("Created MOCK Gazebo bridge node (no ROS2 connection)")
        return _bridge_node

    with _singleton_lock:
        if _bridge_node is None:
            try:
                if _connection_manager is None:
                    # Kept only once connected, so that a failure is retried.
                    _connection_manager = _connect()
                    _logger.info("Connected to ROS2")

                _bridge_node = _real_bridge(_connection_manager)
                _logger.info("Created Gazebo bridge node")
            except GazeboMCPError:
                raise  # e.g. GAZEBO_NOT_RUNNING from auto detection keeps its own code
            except Exception as e:
                _logger.error("Failed to create bridge", error=str(e))
                raise ROS2NotConnectedError(f"Failed to connect to ROS2/Gazebo: {e}") from e
        return _bridge_node


def _connect() -> ConnectionManager:
    """A connected ``ConnectionManager``; nothing is left behind on failure."""
    manager = ConnectionManager()
    try:
        manager.connect(timeout=10.0)
    except BaseException:
        _disconnect(manager)
        raise
    return manager


def _disconnect(manager) -> None:
    try:
        manager.disconnect()
    except Exception as e:  # noqa: BLE001 - best-effort teardown
        _logger.warning("Failed to disconnect from ROS2", error=str(e))


def _real_bridge(manager) -> GazeboBridgeNode:
    config = GazeboConfig.from_environment()
    bridge = GazeboBridgeNode(manager.get_node(), config=config, world=config.world_name)
    with _bridges_lock:
        _real_bridges.add(bridge)
    # After registering: a world_start that finishes now is not missed.
    bridge.world = get_active_world() or config.world_name
    return bridge


async def get_bridge_for_ctx(ctx) -> GazeboBridgeNode:
    """
    Resolve the bridge for the current MCP request, Context-aware.

    Two transports, two paths (verified on mcp 1.27.1):

    - **HTTP (opt-in):** when ``ctx`` belongs to a request that has a per-session
      ``GazeboSession`` (keyed by ``Mcp-Session-Id``), return *that session's*
      bridge so two distinct HTTP sessions stay isolated. Resolved via
      ``gazebo_mcp.server.app.get_session(ctx)``.
    - **stdio / back-compat:** when there is no ctx, no session, or the session's
      bridge is unavailable, fall back to the process singleton ``get_bridge()``.

    The lean tools keep calling the no-arg :func:`get_bridge` (stdio singleton);
    this helper is used by the per-session resource/HTTP layer (P3 Exec-C).

    Args:
        ctx: The FastMCP tool/resource ``Context`` (or ``None``).

    Returns:
        GazeboBridgeNode: the session's bridge if available, else the singleton.
    """
    if ctx is not None:
        try:
            # Lazy import avoids a hard cycle: app.py imports session.py which
            # imports this module; importing app here at module load would loop.
            from gazebo_mcp.server.app import get_session

            session = await get_session(ctx)
            if session.bridge is None:
                await session.ensure_bridge()
            if session.bridge is not None:
                return session.bridge
        except Exception as e:  # noqa: BLE001 — fall back to the singleton
            _logger.debug("Per-session bridge resolution failed; using singleton",
                          error=str(e))
    if _current_bridge.get() is None and _bridge_node is None:
        # Connecting blocks, so not on the event loop.
        return await asyncio.to_thread(get_bridge)
    return get_bridge()


def build_fresh_bridge() -> GazeboBridgeNode:
    """
    Build a NEW, independent bridge node — NOT the process singleton.

    Used for per-HTTP-session isolation (P3): each ``Mcp-Session-Id`` owns its
    own bridge so state (spawned models, params, wrenches) does not leak between
    sessions. In MOCK mode this is a node-less ``GazeboBridgeNode`` whose
    ``MockGazeboAdapter`` has its own ``_worlds`` dict; in real mode it connects
    its own ROS2 graph via a dedicated ``ConnectionManager``.

    The stdio default session and the lean tools keep using the shared
    :func:`get_bridge` singleton — only HTTP sessions get a fresh bridge.

    Returns:
        GazeboBridgeNode: a freshly constructed bridge node.

    Raises:
        ROS2NotConnectedError: If a real ROS2 connection is required but fails.
    """
    if backend_is_mock():
        config = GazeboConfig.from_environment()
        return GazeboBridgeNode(None, config=config, world=config.world_name)

    # Real backend: own a dedicated ConnectionManager so aclose() can tear it
    # down without touching the process singleton's connection.
    manager = _connect()
    try:
        bridge = _real_bridge(manager)
    except BaseException:
        _disconnect(manager)
        raise
    # Stash the owning manager on the bridge so the session can disconnect it.
    bridge._owning_connection_manager = manager  # type: ignore[attr-defined]
    return bridge


def dispose_bridge(bridge) -> None:
    """Release a bridge built by :func:`build_fresh_bridge` (blocks; not for the singleton)."""
    for name in ("destroy", "close", "shutdown"):
        close = getattr(bridge, name, None)
        if close is not None:
            try:
                close()
            except Exception as e:  # noqa: BLE001 - best-effort teardown
                _logger.warning("Failed to close bridge", error=str(e))
            break
    # destroy() stops the bridge's event loop but leaves its file descriptors open.
    loop = getattr(bridge, "_async_loop", None)
    if loop is not None and not loop.is_running():
        loop.close()
    if (manager := getattr(bridge, "_owning_connection_manager", None)) is not None:
        _disconnect(manager)


def get_active_world() -> str | None:
    """The world chosen by ``world_start``, or ``None``.

    Mock: kept on the current bridge, so HTTP sessions do not share it. Real: the
    world of the Gazebo this server runs. Never blocks on a start in progress.
    """
    if backend_is_mock():
        return get_bridge().active_world
    try:
        from gazebo_mcp.bridge import gz_process
    except ImportError:
        return None
    handle = gz_process.get_process_manager().handle
    return None if handle is None else handle.world


def set_active_world(name: str | None) -> None:
    """Make ``name`` the default world; ``None`` returns to the configured one."""
    if backend_is_mock():
        get_bridge().active_world = name
        return
    world = name or GazeboConfig.from_environment().world_name
    with _bridges_lock:
        bridges = [*_real_bridges, _bridge_node]
    for bridge in bridges:
        if bridge is not None:
            bridge.world = world


def resolve_world(world: str | None = None) -> str:
    """The explicit ``world``, else the active one, else the configured one.

    Raises ``MANAGED_WORLD_DIED`` instead of falling back when the world this
    server started has ended by itself: the configured one may be the user's own.
    """
    if world:
        return world
    if not backend_is_mock():
        _refuse_dead_world()
    return get_active_world() or GazeboConfig.from_environment().world_name


def _refuse_dead_world() -> None:
    try:
        from gazebo_mcp.bridge import gz_process
    except ImportError:
        return
    died = getattr(gz_process.get_process_manager(), "died", None)
    if died is not None:
        raise GazeboMCPError(
            f"World '{died['world']}', started by this server, ended by itself "
            f"(exit code {died['exit_code']})",
            "MANAGED_WORLD_DIED",
            [
                "world_stop reports its last log lines and recording",
                "world_start starts a new world; or name one with the world argument",
            ],
        )


def is_managed_world(world: str) -> bool:
    """Whether this server may change ``world`` without asking (always on mock)."""
    if backend_is_mock():
        return True
    from gazebo_mcp.bridge import gz_process

    return gz_process.get_process_manager().is_managed(world)


def reset_warnings(world: str) -> list[str]:
    """What a full reset of ``world`` spoils: gz replays a recording with a reset empty."""
    if backend_is_mock():
        return []
    from gazebo_mcp.bridge import gz_process

    handle = gz_process.get_process_manager().handle
    if handle is None or handle.world != world or handle.record_path is None:
        return []
    return [
        "This world is being recorded, and Gazebo replays a recording that contains a "
        "reset with an empty scene"
    ]


def use_real_gazebo() -> bool:
    """Whether a bridge object could be created (true for the mock backend too).

    It says nothing about a running simulator.
    """
    try:
        get_bridge()
        return True
    except Exception:
        return False
