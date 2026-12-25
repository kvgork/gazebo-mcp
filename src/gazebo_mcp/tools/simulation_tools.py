"""
Gazebo Simulation Control Tools.

Provides functions for controlling simulation physics, time, and state:
- Pause/unpause physics
- Reset simulation
- Control simulation speed
- Get simulation time
"""

from datetime import datetime

from gazebo_mcp.bridge import gz_cli
from gazebo_mcp.tools._bridge_helper import backend_is_mock, get_bridge, use_real_gazebo
from gazebo_mcp.tools._errors import fail
from gazebo_mcp.tools._honesty import label_mock, label_on_mock, mock_only, unavailable
from gazebo_mcp.utils import OperationResult
from gazebo_mcp.utils.exceptions import GazeboMCPError
from gazebo_mcp.utils.logger import get_logger
from gazebo_mcp.utils.validators import validate_positive, validate_timeout

__all__ = [
    "pause_simulation",
    "unpause_simulation",
    "reset_simulation",
    "set_simulation_speed",
    "get_simulation_time",
    "get_simulation_status",
    "list_worlds",
]

_logger = get_logger("simulation_tools")

# Last pause state requested through these tools; only the bridge-less mock
# fallback of get_simulation_time reads it.
_simulation_paused = False

# The one world the mock backend lists.
_MOCK_WORLD = "default"


@label_on_mock
def pause_simulation(
    timeout: float = 5.0,
    world: str | None = None
) -> OperationResult:
    """
    Pause Gazebo physics simulation.

    UPDATED (Phase 1B): Added world parameter for multi-world Modern Gazebo support.

    Args:
        timeout: Service call timeout (seconds)
        world: Target world name (Modern Gazebo only, default: the configured world)

    Returns:
        OperationResult with pause status

    Example:
        >>> result = pause_simulation()
        >>> if result.success:
        ...     print("Simulation paused")
    """
    global _simulation_paused

    try:
        timeout = validate_timeout(timeout)

        if use_real_gazebo():
            bridge = get_bridge()

            # Call pause service:
            success = bridge.pause_physics(timeout=timeout, world=world)

            if success:
                _simulation_paused = True
                _logger.info("Paused simulation")
                return OperationResult(
                    success=True,
                    data={"paused": True, "timestamp": datetime.utcnow().isoformat() + "Z"},
                )
            else:
                return OperationResult(
                    success=False,
                    error="Failed to pause simulation",
                    error_code="PAUSE_FAILED",
                )
        else:
            r = unavailable("pause_simulation")
            if r is not None:
                return r
            # Mock pause:
            _simulation_paused = True
            _logger.warning("Mock pause - Gazebo not available")
            return OperationResult(
                success=True,
                data={
                    "paused": True,
                    "timestamp": datetime.utcnow().isoformat() + "Z",
                    "note": "Mock mode - Gazebo not available",
                },
            )

    except GazeboMCPError as e:
        return OperationResult(
            success=False, error=e.message, error_code=e.error_code, suggestions=e.suggestions
        )
    except Exception as e:
        _logger.exception("Unexpected error pausing simulation", error=str(e))
        return OperationResult(
            success=False, error=f"Failed to pause simulation: {e}", error_code="PAUSE_ERROR"
        )


@label_on_mock
def unpause_simulation(
    timeout: float = 5.0,
    world: str | None = None
) -> OperationResult:
    """
    Unpause Gazebo physics simulation.

    UPDATED (Phase 1B): Added world parameter for multi-world Modern Gazebo support.

    Args:
        timeout: Service call timeout (seconds)
        world: Target world name (Modern Gazebo only, default: the configured world)

    Returns:
        OperationResult with unpause status

    Example:
        >>> result = unpause_simulation()
        >>> if result.success:
        ...     print("Simulation running")
    """
    global _simulation_paused

    try:
        timeout = validate_timeout(timeout)

        if use_real_gazebo():
            bridge = get_bridge()

            # Call unpause service:
            success = bridge.unpause_physics(timeout=timeout, world=world)

            if success:
                _simulation_paused = False
                _logger.info("Unpaused simulation")
                return OperationResult(
                    success=True,
                    data={"paused": False, "timestamp": datetime.utcnow().isoformat() + "Z"},
                )
            else:
                return OperationResult(
                    success=False,
                    error="Failed to unpause simulation",
                    error_code="UNPAUSE_FAILED",
                )
        else:
            r = unavailable("unpause_simulation")
            if r is not None:
                return r
            # Mock unpause:
            _simulation_paused = False
            _logger.warning("Mock unpause - Gazebo not available")
            return OperationResult(
                success=True,
                data={
                    "paused": False,
                    "timestamp": datetime.utcnow().isoformat() + "Z",
                    "note": "Mock mode - Gazebo not available",
                },
            )

    except GazeboMCPError as e:
        return OperationResult(
            success=False, error=e.message, error_code=e.error_code, suggestions=e.suggestions
        )
    except Exception as e:
        _logger.exception("Unexpected error unpausing simulation", error=str(e))
        return OperationResult(
            success=False,
            error=f"Failed to unpause simulation: {e}",
            error_code="UNPAUSE_ERROR",
        )


@label_on_mock
def reset_simulation(
    timeout: float = 10.0,
    world: str | None = None
) -> OperationResult:
    """
    Reset Gazebo simulation to initial state.

    This resets:
    - All model poses to initial positions
    - Simulation time to 0
    - Physics state

    UPDATED (Phase 1B): Added world parameter for multi-world Modern Gazebo support.

    Args:
        timeout: Service call timeout (seconds)
        world: Target world name (Modern Gazebo only, default: the configured world)

    Returns:
        OperationResult with reset status

    Example:
        >>> result = reset_simulation()
        >>> if result.success:
        ...     print("Simulation reset")
    """
    try:
        timeout = validate_timeout(timeout)

        if use_real_gazebo():
            bridge = get_bridge()

            # Call reset service:
            success = bridge.reset_simulation(timeout=timeout, world=world)

            if success:
                _logger.info("Reset simulation")
                return OperationResult(
                    success=True,
                    data={
                        "reset": True,
                        "timestamp": datetime.utcnow().isoformat() + "Z",
                        "simulation_time": _read_sim_time(bridge),
                    },
                )
            else:
                return OperationResult(
                    success=False,
                    error="Failed to reset simulation",
                    error_code="RESET_FAILED",
                )
        else:
            r = unavailable("reset_simulation")
            if r is not None:
                return r
            _logger.warning("Mock reset - Gazebo not available")
            return OperationResult(
                success=True,
                data={
                    "reset": True,
                    "timestamp": datetime.utcnow().isoformat() + "Z",
                    "simulation_time": 0.0,
                    "note": "Mock mode - Gazebo not available",
                },
            )

    except GazeboMCPError as e:
        return OperationResult(
            success=False, error=e.message, error_code=e.error_code, suggestions=e.suggestions
        )
    except Exception as e:
        _logger.exception("Unexpected error resetting simulation", error=str(e))
        return OperationResult(
            success=False,
            error=f"Failed to reset simulation: {e}",
            error_code="RESET_ERROR",
        )


def _read_sim_time(bridge) -> float | None:
    """Sim time as the backend reports it now; ``None`` if it cannot be read."""
    try:
        return bridge.get_simulation_stats()["simulation_time"]
    except Exception as e:  # noqa: BLE001 — the reset itself succeeded
        _logger.warning("No simulation time after reset", error=str(e))
        return None


@mock_only("use world_set_physics(rtf=...)")
def set_simulation_speed(speed_factor: float) -> OperationResult:
    """
    Set simulation speed multiplier.

    Args:
        speed_factor:
            - 1.0 = real-time
            - < 1.0 = slower than real-time
            - > 1.0 = faster than real-time

    Returns:
        OperationResult with speed setting status

    Example:
        >>> # Run simulation at half speed:
        >>> result = set_simulation_speed(0.5)
        >>>
        >>> # Run simulation at 2x speed:
        >>> result = set_simulation_speed(2.0)
    """
    try:
        speed_factor = validate_positive(speed_factor, "speed_factor")

        if use_real_gazebo():
            # Real speed setting via gz_transport not yet supported — returns instructions instead
            _logger.warning("Real simulation speed setting not yet implemented")

            return OperationResult(
                success=True,
                data={
                    "speed_factor": speed_factor,
                    "set": False,
                    "note": "Simulation speed control via MCP will be implemented in a future update",
                    "instructions": """
To set simulation speed manually:

1. Edit Gazebo world file (before launch):
   <physics>
     <real_time_factor>2.0</real_time_factor>
   </physics>

2. Or use Gazebo GUI:
   - Click the physics configuration icon
   - Adjust "Real Time Factor"

Note: Speed factor may be limited by system performance.
                """.strip(),
                },
            )
        else:
            return OperationResult(
                success=True,
                data={
                    "speed_factor": speed_factor,
                    "set": False,
                    "note": "Gazebo not running - cannot set speed",
                },
            )

    except GazeboMCPError as e:
        return OperationResult(
            success=False, error=e.message, error_code=e.error_code, suggestions=e.suggestions
        )
    except Exception as e:
        _logger.exception("Unexpected error setting speed", error=str(e))
        return OperationResult(
            success=False,
            error=f"Failed to set simulation speed: {e}",
            error_code="SET_SPEED_ERROR",
        )


def get_simulation_time() -> OperationResult:
    """
    Get current simulation time.

    Returns:
        OperationResult with the world's statistics, or a failure naming why they
        cannot be read. A value the backend cannot report is None.

    Example:
        >>> result = get_simulation_time()
        >>> if result.success:
        ...     print(f"Simulation: {result.data['simulation_time']}s")
    """
    try:
        if backend_is_mock() and not use_real_gazebo():
            return label_mock(OperationResult(
                success=True,
                data={
                    "simulation_time": 0.0,
                    "real_time": 0.0,
                    "paused": _simulation_paused,
                    "iterations": 0,
                    "note": "Gazebo not running",
                },
            ))

        stats = get_bridge().get_simulation_stats()
        result = OperationResult(
            success=True,
            data={
                "simulation_time": stats["simulation_time"],
                "real_time": stats["real_time"],
                "paused": stats.get("paused"),
                "iterations": stats.get("iterations"),
            },
        )
        return label_mock(result) if backend_is_mock() else result

    except Exception as e:
        _logger.warning("Failed to get simulation time", error=str(e))
        return fail(e, "GET_TIME_ERROR")


def get_simulation_status() -> OperationResult:
    """
    Get overall simulation status.

    Returns:
        OperationResult with complete simulation status. With no reachable
        simulator it succeeds with ``running`` and ``gazebo_connected`` False and
        a ``reason``.

    Example:
        >>> result = get_simulation_status()
        >>> if result.success:
        ...     status = result.data
        ...     print(f"Running: {status['running']}")
        ...     print(f"Paused: {status['paused']}")
        ...     print(f"Time: {status['simulation_time']}s")
    """
    if not backend_is_mock():
        return _real_status()

    try:
        if use_real_gazebo():
            time_result = get_simulation_time()
            if not time_result.success:
                return time_result

            return label_mock(OperationResult(
                success=True,
                data={
                    "running": True,
                    "paused": time_result.data.get("paused", False),
                    "simulation_time": time_result.data.get("simulation_time", 0.0),
                    "real_time": time_result.data.get("real_time", 0.0),
                    "iterations": time_result.data.get("iterations", 0),
                    "gazebo_connected": True,
                },
            ))
        return label_mock(OperationResult(
            success=True,
            data={
                "running": False,
                "paused": False,
                "simulation_time": 0.0,
                "real_time": 0.0,
                "iterations": 0,
                "gazebo_connected": False,
                "note": "Gazebo not running",
            },
        ))

    except Exception as e:
        _logger.exception("Unexpected error getting status", error=str(e))
        return fail(e, "GET_STATUS_ERROR")


def _real_status() -> OperationResult:
    """Status read from the simulator; unreadable means not connected."""
    try:
        stats = get_bridge().get_simulation_stats()
    except Exception as e:
        return OperationResult(
            success=True,
            data={
                "running": False,
                "paused": None,
                "simulation_time": None,
                "real_time": None,
                "iterations": None,
                "gazebo_connected": False,
                "reason": getattr(e, "error_code", None) or str(e),
            },
        )
    return OperationResult(
        success=True,
        data={
            "running": True,
            "paused": stats.get("paused"),
            "simulation_time": stats.get("simulation_time"),
            "real_time": stats.get("real_time"),
            "iterations": stats.get("iterations"),
            "gazebo_connected": True,
        },
    )


def list_worlds() -> OperationResult:
    """
    List all active Gazebo worlds.

    Returns:
        OperationResult with list of world names; empty when none is running.
        A failure when the worlds could not be listed.

    Example:
        >>> result = list_worlds()
        >>> for world in result.data["worlds"]:
        ...     print(world)
    """
    try:
        if backend_is_mock():
            if use_real_gazebo():
                worlds = _discover_worlds()
                data = {"worlds": worlds, "count": len(worlds)}
            else:
                data = {"worlds": [_MOCK_WORLD], "count": 1, "note": "Gazebo not running"}
            return label_mock(OperationResult(success=True, data=data))

        worlds = _discover_worlds()
        if worlds is None:
            reason = (
                "the 'gz' command was not found"
                if gz_cli.gz_bin() is None
                else "'gz topic -l' failed or timed out"
            )
            return OperationResult(
                success=False,
                error=f"Worlds could not be listed: {reason}",
                error_code="LIST_WORLDS_ERROR",
                suggestions=["Check that 'gz topic -l' works in the server's environment"],
            )
        return OperationResult(success=True, data={"worlds": worlds, "count": len(worlds)})

    except Exception as e:
        _logger.exception("Unexpected error listing worlds", error=str(e))
        return fail(e, "LIST_WORLDS_ERROR")


def _discover_worlds() -> list[str] | None:
    """Running worlds according to ``gz``, ``None`` if it could not list them.

    The mock backend has its fixed one.
    """
    if backend_is_mock():
        return [_MOCK_WORLD]
    return gz_cli.list_worlds()
