"""
Lean world-control tools (P0-B).

Framework-agnostic async functions that wrap the GazeboBridgeNode physics/timing
control surface (``step`` / ``set_physics`` / ``seed``) and return a structured
``OperationResult``. The FastMCP app (``gazebo_mcp.server.app``) delegates its
``@mcp.tool`` world_* functions to these.

The bridge node's physics methods are ``async`` (passthrough to the adapter), so
these wrappers ``await`` them. Each function is non-throwing: any exception is
captured into ``OperationResult(success=False, ...)`` so callers (and the MCP
transport) always receive a well-formed payload.
"""

import asyncio

from gazebo_mcp.tools._bridge_helper import (
    get_bridge,
    is_managed_world,
    reset_warnings,
    resolve_world,
)
from gazebo_mcp.tools._errors import fail, too_many_steps
from gazebo_mcp.utils import OperationResult

_WORLD_OP_FAILED = "WORLD_OP_FAILED"

_STATS_KEYS = ("sim_time", "real_time", "iterations", "paused", "rtf", "step_size")

# A control request is acknowledged before the statistics show its effect.
_STATS_TRIES = 20
_STATS_DELAY_S = 0.1


def unmanaged_world(world: str) -> OperationResult:
    """Refusal to destroy state in a world this server did not start."""
    return OperationResult(
        success=False,
        error=f"world '{world}' was not started by this server; a reset would discard its state",
        error_code="UNMANAGED_WORLD",
        suggestions=["Pass confirm_unmanaged=true if discarding that state is intended"],
    )


async def _stats_when(bridge, world: str, done) -> dict:
    """Read statistics until ``done(stats)``; returns the last sample either way."""
    stats = await bridge.get_world_stats(world=world)
    for _ in range(_STATS_TRIES):
        if done(stats):
            break
        await asyncio.sleep(_STATS_DELAY_S)
        stats = await bridge.get_world_stats(world=world)
    return stats


async def reset_and_read(bridge, world: str, models_only: bool) -> tuple[bool, dict]:
    """Reset ``world``; return the pause state from before and the statistics after.

    Raises:
        RuntimeError: The bridge rejected the reset, or a full reset of a paused
            world did not rewind sim time.
    """
    before = await bridge.get_world_stats(world=world)
    if not await bridge.reset(models_only=models_only, world=world):
        raise RuntimeError(f"the bridge reported that the reset of world '{world}' failed")
    # Only a paused world with a clock shows the rewind unambiguously.
    rewinds = bool(
        not models_only
        and before.get("paused")
        and before.get("iterations") is not None
        and before.get("sim_time")
    )

    def done(stats: dict) -> bool:
        return not rewinds or stats["sim_time"] < before["sim_time"]

    after = await _stats_when(bridge, world, done)
    if not done(after):
        raise RuntimeError(f"world '{world}' accepted the reset but sim time did not rewind")
    return before.get("paused"), after




async def world_step(
    steps: int = 1, world: str | None = None, progress_cb=None
) -> OperationResult:
    """Advance the simulation by ``steps`` physics steps.

    ``progress_cb`` (P5 hardening, F5): optional async ``(done, total) ->
    None`` callback for cosmetic progress reporting, passed straight through
    to the bridge/adapter. It never changes the physics — the returned payload
    is always the adapter's native single-call result (no steps overwrite).

    Returns OperationResult(data={"sim_time": float, "steps": int, ...}).
    """
    try:
        if refusal := too_many_steps(steps):
            return refusal
        world = resolve_world(world)
        b = get_bridge()
        result = await b.step(steps=steps, world=world, progress_cb=progress_cb)
        return OperationResult(success=True, data=result)
    except Exception as e:  # noqa: BLE001 — surface as structured failure
        return fail(e, _WORLD_OP_FAILED)


async def world_set_physics(
    step_size: float | None = None,
    rtf: float | None = None,
    world: str | None = None,
) -> OperationResult:
    """Set physics step size and/or real-time factor.

    Gazebo takes both at once, so a value that is not given is read and sent
    along. ``step_size`` in the result is read back from a running world
    (``step_size_verified``); the real-time factor setting cannot be read back,
    so ``rtf`` is the value sent.
    """
    try:
        world = resolve_world(world)
        b = get_bridge()
        await b.get_world_stats(world=world)  # a stopped or wrong world gets its own code
        data = {
            "applied": False,
            "step_size": step_size,
            "rtf": rtf,
            "world": world,
            "requested_step_size": step_size,
            "requested_rtf": rtf,
        }
        if (step_size is None) != (rtf is None):
            current = await b.get_physics(world=world)
            if current is not None:
                missing = "step_size" if step_size is None else "rtf"
                if current.get(missing) is None:
                    return OperationResult(
                        success=False,
                        error=(
                            f"the current {missing} of world '{world}' cannot be read, and "
                            "setting one value alone may change the other"
                        ),
                        error_code="INVALID_ARGUMENT",
                        suggestions=["Pass both step_size and rtf; nothing was changed"],
                    )
                data[missing] = current[missing]
                if f"{missing}_source" in current:
                    data[f"{missing}_source"] = current[f"{missing}_source"]
                step_size, rtf = data["step_size"], data["rtf"]
        data["applied"] = await b.set_physics(step_size=step_size, rtf=rtf, world=world)
        if not data["applied"]:
            return fail(
                RuntimeError(f"physics settings were not applied to world '{world}'"),
                _WORLD_OP_FAILED,
                **data,
            )

        def done(stats: dict) -> bool:
            read = stats.get("step_size")
            return read is None or step_size is None or abs(read - step_size) < 1e-9

        stats = await _stats_when(b, world, done)
        read = stats.get("step_size")
        if not done(stats):
            data["step_size"] = read
            return fail(
                RuntimeError(
                    f"world '{world}' accepted the physics settings, but its step size is {read}"
                ),
                _WORLD_OP_FAILED,
                **data,
            )
        if read is not None:
            data["step_size"] = read
        data["step_size_verified"] = read is not None
        data["rtf_verified"] = False
        return OperationResult(success=True, data=data)
    except Exception as e:  # noqa: BLE001
        return fail(e, _WORLD_OP_FAILED)


async def world_seed(value: int, world: str | None = None) -> OperationResult:
    """Set the simulation random seed (best-effort)."""
    try:
        world = resolve_world(world)
        b = get_bridge()
        await b.get_world_stats(world=world)  # a stopped or wrong world gets its own code
        applied = await b.seed(value, world=world)
        data = {"applied": applied, "seed": value, "world": world}
        if not applied:
            return fail(
                RuntimeError(
                    f"the seed was not applied to world '{world}': this backend cannot "
                    "set a seed at runtime"
                ),
                _WORLD_OP_FAILED,
                **data,
            )
        return OperationResult(success=True, data=data)
    except Exception as e:  # noqa: BLE001
        return fail(e, _WORLD_OP_FAILED)


async def world_get_stats(world: str | None = None) -> OperationResult:
    """Read sim time, real time, iterations, pause state, rtf and step size.

    A value the backend cannot report is ``None``; so are ``rtf`` and
    ``step_size`` of a paused real world.
    """
    try:
        world = resolve_world(world)
        b = get_bridge()
        stats = await b.get_world_stats(world=world)
        data = {key: stats.get(key) for key in _STATS_KEYS}
        data["world"] = world
        data["backend"] = b.adapter.get_backend_name()
        return OperationResult(success=True, data=data)
    except Exception as e:  # noqa: BLE001
        return fail(e, _WORLD_OP_FAILED)


async def _set_paused(world: str | None, paused: bool) -> OperationResult:
    try:
        world = resolve_world(world)
        b = get_bridge()
        verb = "pause" if paused else "resume"
        if not await (b.pause if paused else b.resume)(world=world):
            raise RuntimeError(f"the bridge reported that {verb} of world '{world}' failed")

        # A backend without an iteration count has no trustworthy pause state.
        def done(stats: dict) -> bool:
            return stats.get("iterations") is None or stats.get("paused") == paused

        stats = await _stats_when(b, world, done)
        if not done(stats):
            raise RuntimeError(f"world '{world}' accepted the {verb} request but did not {verb}")
        return OperationResult(
            success=True,
            data={
                "paused": paused,
                "sim_time": stats.get("sim_time"),
                "iterations": stats.get("iterations"),
                "world": world,
            },
        )
    except Exception as e:  # noqa: BLE001
        return fail(e, _WORLD_OP_FAILED)


async def world_pause(world: str | None = None) -> OperationResult:
    """Pause the simulation."""
    return await _set_paused(world, True)


async def world_resume(world: str | None = None) -> OperationResult:
    """Resume the simulation."""
    return await _set_paused(world, False)


async def world_reset(
    models_only: bool = False,
    confirm_unmanaged: bool = False,
    world: str | None = None,
) -> OperationResult:
    """Reset the world, keeping its pause state; also removes models spawned at runtime.

    A full reset rewinds sim time to 0; ``models_only`` keeps the clock. A world
    this server did not start is only reset with ``confirm_unmanaged=True``.
    """
    try:
        world = resolve_world(world)
        if not confirm_unmanaged and not is_managed_world(world):
            return unmanaged_world(world)
        paused, stats = await reset_and_read(get_bridge(), world, models_only)
        return OperationResult(
            success=True,
            data={
                "reset": True,
                "models_only": models_only,
                "paused": paused,
                "sim_time": stats.get("sim_time"),
                "world": world,
                "warnings": reset_warnings(world),
            },
        )
    except Exception as e:  # noqa: BLE001
        return fail(e, _WORLD_OP_FAILED)
