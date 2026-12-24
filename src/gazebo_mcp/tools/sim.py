"""
Lean ``sim_*`` tools (P4, OPTIONAL / non-default).

A thin REP-2018 ``simulation_interfaces`` PORTABILITY SHIM: each ``sim_*``
function delegates to the EXISTING ``scene_*``/``world_*`` lean tools (see
``gazebo_mcp.tools.scene`` / ``gazebo_mcp.tools.world``) rather than talking to
the bridge directly, so behaviour is byte-identical to calling the underlying
tool. The point of this module is naming-surface portability (a client written
against the ``simulation_interfaces`` verb set — spawn/delete/reset/step/
get_state — can call these instead of the gz-specific ``scene_*``/``world_*``
names), NOT a new capability.

The REAL ``simulation_interfaces`` ROS adapter now EXISTS and IS wired into
backend-selection: ``bridge/adapters/sim_interfaces_adapter.py``
(``SimInterfacesAdapter``) is a REP-2018 client that drives any
``simulation_interfaces`` backend, live-verified against the ``ros_gz_sim``
gzserver component (P4-real DONE 2026-07-08; see
``tests/integration/test_p4_real_sim_interfaces.py``). Setting
``GAZEBO_BACKEND=sim_interfaces`` makes the factory build that adapter, so these
shim tools — which delegate to ``scene_*``/``world_*`` and thus to
``get_bridge().adapter`` — route THROUGH the REP-2018 adapter with no change
here (polymorphic dispatch). Under that backend the gz-specific ops
(sensor/param/joint/wrench) honestly raise ``NotImplementedError`` (REP-2018
does not define them). ``sim_get_features`` reports the live backend name via
``backend``.

Strictly optional / non-default: these functions are always importable, but the
FastMCP app (``gazebo_mcp.server.app``) only registers them as ``@mcp.tool``
wrappers when ``GAZEBO_SIM_TOOLS=1`` (see ``build_app()``), so they never
appear in the default tool surface.

Each function is non-throwing: any exception is captured into
``OperationResult(success=False, ...)``.
"""

import asyncio

from gazebo_mcp.tools import scene as _scene
from gazebo_mcp.tools import world as _world
from gazebo_mcp.tools._bridge_helper import get_bridge, resolve_world
from gazebo_mcp.tools._errors import fail
from gazebo_mcp.utils import OperationResult

_SIM_OP_FAILED = "SIM_OP_FAILED"


async def sim_spawn(
    name: str,
    sdf: str,
    x: float = 0.0,
    y: float = 0.0,
    z: float = 0.0,
    qx: float = 0.0,
    qy: float = 0.0,
    qz: float = 0.0,
    qw: float = 1.0,
    world: str | None = None,
) -> OperationResult:
    """Spawn an entity — REP-2018 ``spawn_entity`` shim over ``scene_spawn``."""
    return await _scene.scene_spawn(
        name=name, sdf=sdf, x=x, y=y, z=z, qx=qx, qy=qy, qz=qz, qw=qw, world=world
    )


async def sim_delete(name: str, world: str | None = None) -> OperationResult:
    """Delete an entity — REP-2018 ``delete_entity`` shim over ``scene_remove``."""
    return await _scene.scene_remove(name=name, world=world)


async def sim_reset(world: str | None = None) -> OperationResult:
    """Reset the world to its initial state — REP-2018 ``reset_simulation`` shim.

    Delegates to the bridge's synchronous ``reset_simulation`` (the full reset:
    Modern Gazebo ignores a models-only one) in a worker thread. A reset the
    bridge reports as failed is a failure here.
    """
    try:
        world = resolve_world(world)
        b = get_bridge()
        ok = await asyncio.to_thread(b.reset_simulation, world=world)
        data = {"reset": ok, "world": world}
        if not ok:
            return fail(RuntimeError(f"world '{world}' was not reset"), _SIM_OP_FAILED, **data)
        return OperationResult(success=True, data=data)
    except Exception as e:  # noqa: BLE001
        return fail(e, _SIM_OP_FAILED)


async def sim_step(steps: int = 1, world: str | None = None) -> OperationResult:
    """Advance the simulation — REP-2018 ``step`` shim over ``world_step``."""
    return await _world.world_step(steps=steps, world=world)


async def sim_get_features(world: str | None = None) -> OperationResult:
    """Static capability report — no bridge mutation.

    Reports the REP-2018 ``simulation_interfaces`` operations this shim
    supports (routed to existing scene_*/world_* tools) and the currently
    configured backend name (best-effort; ``"unknown"`` if unavailable). The
    real ``simulation_interfaces`` ROS-service adapter
    (``bridge/adapters/sim_interfaces_adapter.py``) now EXISTS, is
    live-verified against the ``ros_gz_sim`` gzserver component backend
    (see ``tests/integration/test_p4_real_sim_interfaces.py``), and IS wired
    into backend-selection: ``GAZEBO_BACKEND=sim_interfaces`` routes the bridge
    (and thus these shim tools) through it.

    Non-throwing and safe even with no world/backend reachable.
    """
    try:
        world = resolve_world(world)
    except Exception as e:  # noqa: BLE001
        return fail(e, _SIM_OP_FAILED)

    backend = "unknown"
    try:
        b = get_bridge()
        adapter = getattr(b, "adapter", None)
        if adapter is not None and hasattr(adapter, "get_backend_name"):
            backend = adapter.get_backend_name()
    except Exception:  # noqa: BLE001 — best-effort, never fails the report
        pass

    return OperationResult(
        success=True,
        data={
            "spec": "REP-2018 simulation_interfaces (portability shim)",
            "supported_ops": ["spawn", "delete", "reset", "step", "get_state"],
            "backend": backend,
            "real_adapter": (
                "available and selectable — set GAZEBO_BACKEND=sim_interfaces to "
                "route the bridge (and thus these shim tools) through "
                "SimInterfacesAdapter, the REP-2018 client live-verified against "
                "the ros_gz_sim gzserver component (/gz_server services). Under "
                "that backend, gz-specific ops (sensor/param/joint/wrench) "
                "honestly raise NotImplementedError (outside REP-2018 scope)."
            ),
            "world": world,
        },
    )
