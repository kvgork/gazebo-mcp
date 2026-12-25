"""
FastMCP application: the one MCP server, over stdio and Streamable HTTP.

Every lean tool is a thin ``@mcp.tool()`` wrapper around a function of
``gazebo_mcp.tools``. The wrapper docstrings (or ``description=``) and
annotations are all an agent sees of a tool.

Surface
-------
- ``LEAN_TOOL_NAMES``: the 30 default tools.
- ``LIFECYCLE_TOOL_NAMES``: the 5 of them that start processes or write files.
  Over HTTP, which has no authentication, they are registered only with
  ``GAZEBO_MCP_ALLOW_LIFECYCLE=1``, which leaves 25 by default.
- ``GAZEBO_LEGACY_TOOLS=1`` adds the 69 legacy tools
  (see ``gazebo_mcp.server.legacy_mount``).
- ``GAZEBO_SIM_TOOLS=1`` adds 5 ``sim_*`` shims.
"""

import asyncio
import base64
import inspect
import json
import os
from collections.abc import Awaitable, Callable
from contextlib import asynccontextmanager
from typing import Any

import anyio
from mcp.server.fastmcp import Context, FastMCP, Image
from mcp.types import TextContent, ToolAnnotations

from gazebo_mcp import __version__
from gazebo_mcp.server.legacy_mount import register_legacy_tools
from gazebo_mcp.server.resources.sensors import register_sensor_resources
from gazebo_mcp.server.session import GazeboSession
from gazebo_mcp.tools import actuate as _actuate
from gazebo_mcp.tools import batch as _batch
from gazebo_mcp.tools import lifecycle as _lifecycle
from gazebo_mcp.tools import observe as _observe
from gazebo_mcp.tools import param as _param
from gazebo_mcp.tools import scene as _scene
from gazebo_mcp.tools import sensor as _sensor
from gazebo_mcp.tools import sim as _sim
from gazebo_mcp.tools import world as _world
from gazebo_mcp.tools._bridge_helper import (
    backend_is_mock,
    get_bridge_for_ctx,
    reset_current_bridge,
    set_current_bridge,
)
from gazebo_mcp.utils.logger import get_logger

_logger = get_logger("fastmcp_app")

# world_step progress streaming (P5, FIX-F5). When a client supplies a
# progressToken (ctx present) and asks for MORE than 1 step, a progress_cb is
# passed all the way down to the adapter's SINGLE native step() call, which
# reports an evenly-spaced cosmetic ramp from INSIDE that one call — the sim is
# NEVER chunked at this layer (chunking previously made the final pose depend
# on whether a progressToken was present; see mock_adapter.step's docstring).
# steps <= 1 (or ctx is None, e.g. stdio, or no token) => progress_cb is None.

# Key under which the single shared/default session lives in the lifespan dict.
# stdio (the default transport) is a single implicit session that uses it;
# every HTTP request without an ``Mcp-Session-Id`` falls back to it too.
_DEFAULT_SESSION_KEY = "default"
_SESSIONS_KEY = "sessions"
_PENDING_KEY = "pending"  # session ids whose GazeboSession is being built
_OWNED_KEY = "owned"  # session ids served by one run of the lifespan

# Per-server cap on the live HTTP-session registry (P3 #2/#5). A session is closed
# when its lifespan ends, but a client that never ends its session keeps it open.
# This cap is the leak guard: on overflow we evict the least recently used session
# and aclose() its bridge.
MAX_HTTP_SESSIONS = 64

LIFECYCLE_TOOL_NAMES = frozenset(
    {"world_start", "world_stop", "world_save", "world_validate", "world_replay"}
)
LEAN_TOOL_NAMES = LIFECYCLE_TOOL_NAMES | frozenset(
    {
        "world_step",
        "world_step_observe",
        "world_run_batch",
        "world_pause",
        "world_resume",
        "world_reset",
        "world_get_stats",
        "world_set_physics",
        "world_seed",
        "scene_spawn",
        "scene_get_state",
        "scene_set_state",
        "scene_remove",
        "scene_list_models",
        "scene_get_contacts",
        "actuate_wrench",
        "actuate_clear_wrench",
        "actuate_joint",
        "actuate_joint_trajectory",
        "sensor_list",
        "sensor_snapshot",
        "sensor_camera_image",
        "param_list",
        "param_get",
        "param_set",
    }
)

# Metadata of a camera frame that goes to the client next to the image.
_FRAME_KEYS = (
    "width",
    "height",
    "source_width",
    "source_height",
    "frame_sim_time",
    "observed_at_iterations",
)

# The hints of the tools: reads, state changes, and changes that discard state.
_READ = ToolAnnotations(readOnlyHint=True)
_WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False)
_DESTRUCTIVE = ToolAnnotations(readOnlyHint=False, destructiveHint=True)

__all__ = [
    "LEAN_TOOL_NAMES",
    "LIFECYCLE_TOOL_NAMES",
    "GazeboSession",
    "app_lifespan",
    "build_app",
    "get_session",
]


async def _with_session_bridge(
    ctx: Context | None, coro_fn: Callable[[], Awaitable[Any]]
) -> Any:
    """Run ``coro_fn()`` with the request's per-session bridge bound (P3).

    This is the single place that makes every (unchanged-body) lean tool
    per-session over HTTP: it resolves the bridge for ``ctx`` (the per-session
    ``GazeboSession`` bridge when ctx carries an ``Mcp-Session-Id``, else the
    process singleton) and binds it into the ``_current_bridge`` contextvar, so
    the delegate's ``get_bridge()`` calls transparently hit that bridge. Over
    stdio / when ctx has no reachable session, this resolves to the singleton —
    identical to today's behaviour, so the existing suite is unaffected.

    The bind is always reset in ``finally`` (contextvars are copied per asyncio
    Task, so concurrent HTTP requests never clobber each other's binding).
    """
    try:
        bridge = await get_bridge_for_ctx(ctx)
    except Exception as e:  # noqa: BLE001 — the delegate reports it, structured
        _logger.debug("No bridge to bind for this call", error=str(e))
        return await coro_fn()
    token = set_current_bridge(bridge)
    try:
        return await coro_fn()
    finally:
        reset_current_bridge(token)


async def _lifecycle_call(
    ctx: Context | None, coro_fn: Callable[[], Awaitable[Any]]
) -> Any:
    """Run a lifecycle delegate; only the mock backend needs the session's bridge.

    Mock worlds live on that bridge. On a real backend the lifecycle tools must
    work with no bridge at all, since no Gazebo may be running yet.
    """
    if backend_is_mock():
        return await _with_session_bridge(ctx, coro_fn)
    return await coro_fn()


async def _to_dict(result_coro: Awaitable[Any]) -> dict:
    """Await a lean-tool delegate coroutine and return its ``OperationResult`` dict."""
    return (await result_coro).to_dict()


def _has_progress_token(ctx: Context | None) -> bool:
    """True iff the current request carries a ``progressToken`` (a listener).

    ``Context.report_progress`` is a no-op without a token (verified in mcp
    1.27.1: it reads ``request_context.meta.progressToken`` and returns early
    when absent). So when there is no token we gain nothing by wiring a
    ``progress_cb`` into the adapter call — skipping it there keeps the
    no-listener path byte-identical to the pre-P5 single-shot behaviour (and
    avoids paying the callback overhead for a report_progress that is a no-op
    anyway).
    """
    if ctx is None:
        return False
    try:
        meta = ctx.request_context.meta
    except Exception:  # noqa: BLE001 — no active request context (unit Context)
        return False
    return bool(meta is not None and getattr(meta, "progressToken", None) is not None)


@asynccontextmanager
async def app_lifespan(server: FastMCP):
    """Give this run access to the server's sessions; close its own on exit.

    The SDK enters this once per MCP session (``Server.run``), so the registry
    lives on ``server`` and the yielded dict, which becomes
    ``ctx.request_context.lifespan_context``, only points at it:

    - ``"sessions"``: ``dict[str(Mcp-Session-Id) -> GazeboSession]``, shared by all
      runs and populated lazily by ``get_session(ctx)``.
    - ``"default"``: the ``GazeboSession`` over the process singleton, used by
      stdio and by any HTTP request that carries no ``Mcp-Session-Id``.

    Resilient startup (P0-B): ``GazeboSession.create()`` never raises on a down
    backend, so ``tools/list`` works even when Gazebo is not yet up.

    The managed Gazebo is deliberately NOT stopped here: a closing HTTP session
    would kill the world of the others. Its supervisor stops it when the server
    process ends.
    """
    shared = vars(server).setdefault("_gazebo_sessions", {_SESSIONS_KEY: {}, _PENDING_KEY: {}})
    # The default/stdio session binds to the process singleton so the lean tools
    # (which call get_bridge() directly) and this session share one world.
    default_session = await GazeboSession.create(use_singleton=True)
    registry: dict = {**shared, _DEFAULT_SESSION_KEY: default_session, _OWNED_KEY: set()}
    try:
        yield registry
    finally:
        # A terminated session is cancelled; its bridge must be released anyway.
        with anyio.CancelScope(shield=True):
            for sid in registry[_OWNED_KEY]:
                if (task := registry[_PENDING_KEY].get(sid)) is not None:
                    await asyncio.wait([task])
                if (session := registry[_SESSIONS_KEY].pop(sid, None)) is not None:
                    await _close_session(session, sid)
            await _close_session(default_session, _DEFAULT_SESSION_KEY)


async def _close_session(session: GazeboSession, session_id: str) -> None:
    try:
        await session.aclose()
    except Exception as e:  # noqa: BLE001 — best-effort teardown
        _logger.warning("Session aclose failed", session_id=session_id, error=str(e))


def _session_id_from_ctx(ctx: Context | None) -> str | None:
    """Return the ``Mcp-Session-Id`` for this request, or ``None`` for stdio.

    Verified on mcp 1.27.1: over Streamable HTTP the Starlette request is at
    ``ctx.request_context.request`` and carries the canonical session id in the
    ``mcp-session-id`` header (it matches the client-negotiated id). Over stdio
    / in-memory there is no Starlette request (``request is None``), so there is
    no session id and the caller falls back to the default session.
    """
    if ctx is None:
        return None
    try:
        request = getattr(ctx.request_context, "request", None)
    except Exception:  # noqa: BLE001 — request_context unavailable outside a call
        return None
    if request is None:
        return None
    try:
        return request.headers.get("mcp-session-id")
    except Exception:  # noqa: BLE001 — defensive
        return None


async def get_session(ctx: Context | None) -> GazeboSession:
    """Resolve (creating + caching on first access) the request's GazeboSession.

    Resolution:
    - HTTP request with an ``Mcp-Session-Id`` → the per-session ``GazeboSession``
      stored in ``lifespan_context["sessions"][session_id]``, created on first
      access. Two distinct session ids therefore get isolated bridges +
      subscriptions.
    - stdio / no session id / no reachable lifespan registry → the single shared
      ``lifespan_context["default"]`` session (falling back to the process
      singleton bridge when even the registry is absent, e.g. a unit test that
      builds a bare ``Context``).

    Args:
        ctx: The tool/resource ``Context`` for the current request (may be
            ``None`` outside a request).

    Returns:
        The ``GazeboSession`` for this request.
    """
    registry = None
    if ctx is not None:
        try:
            lc = ctx.request_context.lifespan_context
            if isinstance(lc, dict) and _SESSIONS_KEY in lc:
                registry = lc
        except Exception:  # noqa: BLE001 — no active request context
            registry = None

    # No lifespan registry reachable (e.g. a unit-test Context, or a tool called
    # outside the server run loop) → synthesize a one-off session over the
    # process singleton so callers always get a usable bridge.
    if registry is None:
        return await GazeboSession.create(use_singleton=True)

    session_id = _session_id_from_ctx(ctx)
    if session_id is None:
        return registry[_DEFAULT_SESSION_KEY]

    sessions: dict = registry[_SESSIONS_KEY]
    pending: dict = registry.setdefault(_PENDING_KEY, {})
    registry.setdefault(_OWNED_KEY, set()).add(session_id)
    if (session := sessions.pop(session_id, None)) is not None:
        sessions[session_id] = session  # most recently used goes last
        return session

    # One task per id: concurrent first requests must not build two bridges.
    task = pending.get(session_id)
    if task is None:
        task = pending[session_id] = asyncio.create_task(_new_session(sessions, session_id))
        task.add_done_callback(lambda _: pending.pop(session_id, None))
    return await asyncio.shield(task)


async def _new_session(sessions: dict, session_id: str) -> GazeboSession:
    session = await GazeboSession.create()
    sessions[session_id] = session
    _logger.info("Created per-session GazeboSession", session_id=session_id)
    while len(sessions) > MAX_HTTP_SESSIONS:
        old_sid = next(iter(sessions))
        await _close_session(sessions.pop(old_sid), old_sid)
        _logger.info("Evicted HTTP session (cap reached)", evicted=old_sid, cap=MAX_HTTP_SESSIONS)
    return session


def _register_lifecycle_tools(mcp: FastMCP) -> None:
    """Register the tools that start processes or write files on this machine."""

    @mcp.tool(annotations=_WRITE)
    async def world_start(
        sdf_path: str,
        paused: bool = False,
        record_path: str | None = None,
        with_ros_bridge: bool = True,
        headless_rendering: bool = True,
        timeout: float = 30.0,
        ctx: Context | None = None,
    ) -> dict:
        """Start a headless Gazebo on a world file and make it the default world. Needs gz on
        PATH. One managed world at a time; end it with world_stop. record_path records into
        a new or empty directory. with_ros_bridge is needed to spawn, move and remove
        models. missing_systems lists world plugins the file lacks and what that disables.
        warnings lists what could not be checked and errors gz logged. timeout: at most 600 s.
        """
        return await _lifecycle_call(
            ctx,
            lambda: _to_dict(
                _lifecycle.world_start(
                    sdf_path=sdf_path,
                    paused=paused,
                    record_path=record_path,
                    with_ros_bridge=with_ros_bridge,
                    headless_rendering=headless_rendering,
                    timeout=timeout,
                )
            ),
        )

    @mcp.tool(annotations=_DESTRUCTIVE)
    async def world_stop(ctx: Context | None = None) -> dict:
        """Stop the Gazebo this server started (never any other), also one still starting;
        unsaved state is lost. If it had already crashed, returns MANAGED_WORLD_DIED with its
        last log lines.
        """
        return await _lifecycle_call(ctx, lambda: _to_dict(_lifecycle.world_stop()))

    @mcp.tool(annotations=_WRITE)
    async def world_save(
        output_path: str, world: str | None = None, ctx: Context | None = None
    ) -> dict:
        """Save the running world to a new .sdf or .world file; never overwrites."""
        return await _lifecycle_call(
            ctx,
            lambda: _to_dict(_lifecycle.world_save(output_path=output_path, world=world)),
        )

    @mcp.tool(annotations=_READ)
    async def world_validate(
        sdf_path: str | None = None, sdf: str | None = None, ctx: Context | None = None
    ) -> dict:
        """Check a world file or an SDF string (pass exactly one) without starting anything.
        valid is null when it cannot be decided, e.g. model:// or Fuel URIs (see unresolved).
        Without gz only the XML is checked (see validator).
        """
        return await _lifecycle_call(
            ctx, lambda: _to_dict(_lifecycle.world_validate(sdf_path=sdf_path, sdf=sdf))
        )

    @mcp.tool(annotations=_WRITE)
    async def world_replay(
        log_path: str,
        paused: bool = False,
        timeout: float = 30.0,
        ctx: Context | None = None,
    ) -> dict:
        """Play a recording (a record_path directory) in a headless Gazebo. The replay world is
        named "default". A finished replay pauses on its last state and stays readable. A
        recording that contains a world reset (world_reset, world_run_batch) replays with
        an empty scene. End it with world_stop.
        """
        return await _lifecycle_call(
            ctx,
            lambda: _to_dict(
                _lifecycle.world_replay(log_path=log_path, paused=paused, timeout=timeout)
            ),
        )


def build_app(transport: str = "stdio") -> FastMCP:
    """Build the FastMCP app for ``transport`` (``"stdio"`` or ``"http"``).

    30 lean tools; over ``"http"`` the 5 lifecycle tools are left out, unless
    ``GAZEBO_MCP_ALLOW_LIFECYCLE=1``. ``GAZEBO_SIM_TOOLS=1`` adds the 5
    ``sim_*`` shims and ``GAZEBO_LEGACY_TOOLS=1`` the 69 legacy tools.
    """
    mcp = FastMCP("gazebo-mcp", lifespan=app_lifespan)
    # FastMCP takes no version and would announce the SDK's own.
    mcp._mcp_server.version = __version__
    lifecycle_enabled = transport != "http" or os.getenv("GAZEBO_MCP_ALLOW_LIFECYCLE") == "1"

    # ------------------------------- world_* -------------------------------

    @mcp.tool(annotations=_WRITE)
    async def world_step(
        steps: int = 1, world: str | None = None, ctx: Context | None = None
    ) -> dict:
        """Advance the simulation by exactly N physics steps and leave the world paused.
        Fails with STEP_INCOMPLETE if the steps do not all run.
        """

        # Physics is always one native adapter call, never chunked: chunking made
        # the final pose depend on whether a progressToken was present. Progress
        # is reported from inside that call and never fails the tool.
        async def _run() -> dict:
            progress_cb = None
            if ctx is not None and steps > 1 and _has_progress_token(ctx):

                async def progress_cb(done, total):  # noqa: F811 - inner def
                    try:
                        await ctx.report_progress(progress=done, total=total)
                    except Exception as e:  # noqa: BLE001 — progress is advisory
                        _logger.debug(
                            "world_step progress report failed", error=str(e)
                        )

            return await _to_dict(
                _world.world_step(steps=steps, world=world, progress_cb=progress_cb)
            )

        return await _with_session_bridge(ctx, _run)

    @mcp.tool(annotations=_WRITE)
    async def world_set_physics(
        step_size: float | None = None,
        rtf: float | None = None,
        world: str | None = None,
        ctx: Context | None = None,
    ) -> dict:
        """Set physics step size and/or real-time factor; fails if the backend cannot apply it."""
        return await _with_session_bridge(
            ctx,
            lambda: _to_dict(
                _world.world_set_physics(step_size=step_size, rtf=rtf, world=world)
            ),
        )

    @mcp.tool(annotations=_WRITE)
    async def world_seed(
        value: int, world: str | None = None, ctx: Context | None = None
    ) -> dict:
        """Set the random seed. A real modern Gazebo cannot set one at runtime, so it fails there.
        """
        return await _with_session_bridge(
            ctx, lambda: _to_dict(_world.world_seed(value=value, world=world))
        )

    @mcp.tool(annotations=_READ)
    async def world_get_stats(world: str | None = None, ctx: Context | None = None) -> dict:
        """Read sim_time, real_time, iterations, paused, rtf, step_size, world and backend.
        A value the backend cannot report is null (rtf and step_size of a paused real world).
        """
        return await _with_session_bridge(
            ctx, lambda: _to_dict(_world.world_get_stats(world=world))
        )

    # ------------------------------- scene_* -------------------------------

    @mcp.tool(annotations=_WRITE)
    async def scene_spawn(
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
        ctx: Context | None = None,
    ) -> dict:
        """Spawn a model from SDF/URDF XML at a pose; fails if it does not appear in the scene.
        verified is false when that cannot be checked (e.g. lights, actors). SDF may load
        plugins (code) into the simulator.
        """
        return await _with_session_bridge(
            ctx,
            lambda: _to_dict(
                _scene.scene_spawn(
                    name=name, sdf=sdf, x=x, y=y, z=z, qx=qx, qy=qy, qz=qz, qw=qw, world=world
                )
            ),
        )

    @mcp.tool(annotations=_READ)
    async def scene_get_state(
        name: str, world: str | None = None, ctx: Context | None = None
    ) -> dict:
        """Get the pose of a model. twist is null when the velocity is unknown, as on a real
        modern Gazebo.
        """
        return await _with_session_bridge(
            ctx, lambda: _to_dict(_scene.scene_get_state(name=name, world=world))
        )

    @mcp.tool(annotations=_WRITE)
    async def scene_set_state(
        name: str,
        x: float,
        y: float,
        z: float,
        qx: float = 0.0,
        qy: float = 0.0,
        qz: float = 0.0,
        qw: float = 1.0,
        world: str | None = None,
        ctx: Context | None = None,
    ) -> dict:
        """Set the pose of an existing model (MODEL_NOT_FOUND if absent). On a paused world the
        pose is read back; verified is false when it was not, as on a running world.
        """
        return await _with_session_bridge(
            ctx,
            lambda: _to_dict(
                _scene.scene_set_state(
                    name=name, x=x, y=y, z=z, qx=qx, qy=qy, qz=qz, qw=qw, world=world
                )
            ),
        )

    @mcp.tool(annotations=_DESTRUCTIVE)
    async def scene_remove(
        name: str, world: str | None = None, ctx: Context | None = None
    ) -> dict:
        """Delete a model from the world (MODEL_NOT_FOUND if absent)."""
        return await _with_session_bridge(
            ctx, lambda: _to_dict(_scene.scene_remove(name=name, world=world))
        )

    @mcp.tool(annotations=_READ)
    async def scene_list_models(world: str | None = None, ctx: Context | None = None) -> dict:
        """List the names of the models in the world."""
        return await _with_session_bridge(
            ctx, lambda: _to_dict(_scene.scene_list_models(world=world))
        )

    # ------------------------------ actuate_* ------------------------------

    @mcp.tool(annotations=_WRITE)
    async def actuate_wrench(
        entity: str,
        fx: float = 0.0,
        fy: float = 0.0,
        fz: float = 0.0,
        tx: float = 0.0,
        ty: float = 0.0,
        tz: float = 0.0,
        duration: float = 0.0,
        persistent: bool = False,
        world: str | None = None,
        ctx: Context | None = None,
    ) -> dict:
        """Apply a force and torque to a model. Needs your own ROS bridge for the wrench
        topic and the ApplyLinkWrench world system. On a real Gazebo it acts for one
        physics step (topic /world/<world>/wrench), or with persistent=true until
        actuate_clear_wrench (.../wrench/persistent); duration is not honoured. The result has
        the values sent, after limits.
        """
        return await _with_session_bridge(
            ctx,
            lambda: _to_dict(
                _actuate.actuate_wrench(
                    entity=entity,
                    fx=fx,
                    fy=fy,
                    fz=fz,
                    tx=tx,
                    ty=ty,
                    tz=tz,
                    duration=duration,
                    persistent=persistent,
                    world=world,
                )
            ),
        )

    @mcp.tool(annotations=_WRITE)
    async def actuate_clear_wrench(
        entity: str, world: str | None = None, ctx: Context | None = None
    ) -> dict:
        """Clear the persistent wrench on a model. Needs your own ROS bridge for
        /world/<world>/wrench/clear.
        """
        return await _with_session_bridge(
            ctx, lambda: _to_dict(_actuate.actuate_clear_wrench(entity=entity, world=world))
        )

    @mcp.tool(annotations=_WRITE)
    async def actuate_joint(
        model: str,
        joint: str,
        mode: str = "pos",
        value: float = 0.0,
        world: str | None = None,
        ctx: Context | None = None,
    ) -> dict:
        """Command one joint (mode pos, vel or force), checked against the model manifest.
        Needs your own ROS bridge for the joint command topics. The result has the value
        sent, after limits.
        """
        return await _with_session_bridge(
            ctx,
            lambda: _to_dict(
                _actuate.actuate_joint(
                    model=model, joint=joint, mode=mode, value=value, world=world
                )
            ),
        )

    @mcp.tool(annotations=_WRITE)
    async def actuate_joint_trajectory(
        model: str,
        points: list,
        world: str | None = None,
        joint_names: list | None = None,
        ctx: Context | None = None,
    ) -> dict:
        """Command a joint trajectory [{positions, time_from_start}, ...]. Needs your own ROS
        bridge for the joint trajectory topic. joint_names (aligned to positions) enables
        per-waypoint limit checks; without it only shape and timing are checked. The result
        has the points sent, after limits.
        """
        return await _with_session_bridge(
            ctx,
            lambda: _to_dict(
                _actuate.actuate_joint_trajectory(
                    model=model, points=points, world=world, joint_names=joint_names
                )
            ),
        )

    # ------------------------------- sensor_* ------------------------------

    @mcp.tool(annotations=_READ)
    async def sensor_list(
        sensor_type: str | None = None,
        world: str | None = None,
        response_format: str = "detailed",
        ctx: Context | None = None,
    ) -> dict:
        """List sensors, optionally of one type. response_format "concise" keeps only name,
        topic, type and health. active is null when it cannot be determined.
        """
        return await _with_session_bridge(
            ctx,
            lambda: _to_dict(
                _sensor.sensor_list(
                    sensor_type=sensor_type, world=world, response_format=response_format
                )
            ),
        )

    @mcp.tool(annotations=_READ)
    async def sensor_snapshot(
        topic: str, world: str | None = None, ctx: Context | None = None
    ) -> dict:
        """Get one sample from a sensor topic. A real Gazebo publishes only while sim time
        advances, so a paused world returns WORLD_PAUSED.
        """
        return await _with_session_bridge(
            ctx, lambda: _to_dict(_sensor.sensor_snapshot(topic=topic, world=world))
        )

    @mcp.tool(annotations=_WRITE)
    async def sensor_camera_image(
        topic: str,
        resolution: str = "640x480",
        quality: int = 60,
        step: int = 0,
        world: str | None = None,
        ctx: Context | None = None,
    ):
        """Capture a camera image (PNG, never upscaled; quality is ignored). Cameras publish
        only while sim time advances: step=0 reads a running world, step>0 advances that
        many steps (at least sensor period / step size, e.g. 100), captures and leaves the
        world paused. Takes a few seconds on a real Gazebo.
        """
        result = await _with_session_bridge(
            ctx,
            lambda: _sensor.sensor_camera_image(
                topic=topic, resolution=resolution, quality=quality, step=step, world=world
            ),
        )
        if not result.success:
            return result.to_dict()
        data = result.data
        content: list = [Image(data=base64.b64decode(data["image_b64"]), format=data["format"])]
        if data.get("synthetic"):
            backend = data.get("backend", "mock")
            content.append(
                TextContent(type="text", text=f"synthetic mock frame (backend={backend})")
            )
        frame = {key: data[key] for key in _FRAME_KEYS if key in data}
        content.append(TextContent(type="text", text=json.dumps(frame)))
        return content

    # ------------------------------- param_* -------------------------------

    @mcp.tool(annotations=_READ)
    async def param_list(world: str | None = None, ctx: Context | None = None) -> dict:
        """List the simulation parameter names (stock Gazebo worlds declare none)."""
        return await _with_session_bridge(
            ctx, lambda: _to_dict(_param.param_list(world=world))
        )

    @mcp.tool(annotations=_READ)
    async def param_get(
        name: str, world: str | None = None, ctx: Context | None = None
    ) -> dict:
        """Get one simulation parameter's value."""
        return await _with_session_bridge(
            ctx, lambda: _to_dict(_param.param_get(name=name, world=world))
        )

    @mcp.tool(annotations=_WRITE)
    async def param_set(
        name: str, value: Any, world: str | None = None, ctx: Context | None = None
    ) -> dict:
        """Set a simulation parameter. A real Gazebo only changes ones the world already declares.
        """
        return await _with_session_bridge(
            ctx, lambda: _to_dict(_param.param_set(name=name, value=value, world=world))
        )

    # ------------------------- world control / batch -------------------------

    @mcp.tool(annotations=_WRITE)
    async def world_pause(world: str | None = None, ctx: Context | None = None) -> dict:
        """Pause the simulation."""
        return await _with_session_bridge(
            ctx, lambda: _to_dict(_world.world_pause(world=world))
        )

    @mcp.tool(annotations=_WRITE)
    async def world_resume(world: str | None = None, ctx: Context | None = None) -> dict:
        """Resume the simulation."""
        return await _with_session_bridge(
            ctx, lambda: _to_dict(_world.world_resume(world=world))
        )

    @mcp.tool(annotations=_DESTRUCTIVE)
    async def world_reset(
        models_only: bool = False,
        confirm_unmanaged: bool = False,
        world: str | None = None,
        ctx: Context | None = None,
    ) -> dict:
        """Reset the world, keeping it paused or running as it was. Removes models spawned at
        runtime. models_only keeps the sim clock; on a real Gazebo it is NOT_IMPLEMENTED. A
        real world that this server did not
        start returns UNMANAGED_WORLD unless confirm_unmanaged=true: ask the user first.
        """
        return await _with_session_bridge(
            ctx,
            lambda: _to_dict(
                _world.world_reset(
                    models_only=models_only, confirm_unmanaged=confirm_unmanaged, world=world
                )
            ),
        )

    @mcp.tool(
        annotations=_WRITE,
        description=(
            "Step the world, read the model poses once and check expectations against them, "
            "in one call. Leaves the world paused. models=null reports the first 50 by name. "
            "include_contacts=true adds the contacts of the step (a few seconds on a real "
            "Gazebo). " + _observe.EXPECT_GRAMMAR
        ),
    )
    async def world_step_observe(
        steps: int = 1,
        models: list[str] | None = None,
        expect: list[dict] | None = None,
        include_contacts: bool = False,
        world: str | None = None,
        ctx: Context | None = None,
    ) -> dict:
        return await _with_session_bridge(
            ctx,
            lambda: _to_dict(
                _observe.world_step_observe(
                    steps=steps,
                    models=models,
                    expect=expect,
                    include_contacts=include_contacts,
                    world=world,
                )
            ),
        )

    @mcp.tool(
        annotations=_DESTRUCTIVE,
        description=(
            "Run experiments one after another: reset, set poses, step, check. Leaves the "
            "world paused. reset_between resets before every run, which removes models "
            "spawned at runtime. A real world that this server did not start returns "
            "UNMANAGED_WORLD unless confirm_unmanaged=true: ask the user first. "
            + _batch.RUNS_GRAMMAR
        ),
    )
    async def world_run_batch(
        runs: list[dict],
        reset_between: bool = True,
        confirm_unmanaged: bool = False,
        world: str | None = None,
        ctx: Context | None = None,
    ) -> dict:
        return await _with_session_bridge(
            ctx,
            lambda: _to_dict(
                _batch.world_run_batch(
                    runs=runs,
                    reset_between=reset_between,
                    confirm_unmanaged=confirm_unmanaged,
                    world=world,
                )
            ),
        )

    @mcp.tool(annotations=_READ)
    async def scene_get_contacts(
        model: str | None = None, world: str | None = None, ctx: Context | None = None
    ) -> dict:
        """Read current contacts, optionally of one model. Contacts are published only while
        sim time advances, so a paused world returns WORLD_PAUSED: use
        world_step_observe(include_contacts=true) there. Needs contact sensors. Takes a few
        seconds on a real Gazebo.
        """
        return await _with_session_bridge(
            ctx, lambda: _to_dict(_scene.scene_get_contacts(model=model, world=world))
        )

    # ------------------------------- lifecycle -----------------------------
    if lifecycle_enabled:
        _register_lifecycle_tools(mcp)

    # -------------------------------- sim_* --------------------------------
    # P4 (OPTIONAL, non-default): a thin REP-2018 `simulation_interfaces`
    # portability shim routed to the scene_*/world_* tools above. Gated behind
    # GAZEBO_SIM_TOOLS so the default tool surface (list_tools count) is
    # UNCHANGED unless an operator opts in.
    sim_tools_enabled = os.getenv("GAZEBO_SIM_TOOLS", "0") == "1"
    if sim_tools_enabled:

        @mcp.tool(annotations=_WRITE)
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
            ctx: Context | None = None,
        ) -> dict:
            """Spawn an entity — REP-2018 shim over ``scene_spawn``."""
            return await _with_session_bridge(
                ctx,
                lambda: _to_dict(
                    _sim.sim_spawn(
                        name=name, sdf=sdf, x=x, y=y, z=z, qx=qx, qy=qy, qz=qz, qw=qw,
                        world=world,
                    )
                ),
            )

        @mcp.tool(annotations=_DESTRUCTIVE)
        async def sim_delete(
            name: str, world: str | None = None, ctx: Context | None = None
        ) -> dict:
            """Delete an entity — REP-2018 shim over ``scene_remove``."""
            return await _with_session_bridge(
                ctx, lambda: _to_dict(_sim.sim_delete(name=name, world=world))
            )

        @mcp.tool(annotations=_DESTRUCTIVE)
        async def sim_reset(world: str | None = None, ctx: Context | None = None) -> dict:
            """Reset the world (REP-2018 shim). Removes runtime-spawned models and, unlike
            world_reset, does not ask before resetting a world this server did not start.
            """
            return await _with_session_bridge(
                ctx, lambda: _to_dict(_sim.sim_reset(world=world))
            )

        @mcp.tool(annotations=_WRITE)
        async def sim_step(
            steps: int = 1, world: str | None = None, ctx: Context | None = None
        ) -> dict:
            """Advance the simulation — REP-2018 shim over ``world_step``."""
            return await _with_session_bridge(
                ctx, lambda: _to_dict(_sim.sim_step(steps=steps, world=world))
            )

        @mcp.tool(annotations=_READ)
        async def sim_get_features(
            world: str | None = None, ctx: Context | None = None
        ) -> dict:
            """Static REP-2018 ``simulation_interfaces`` capability report."""
            return await _with_session_bridge(
                ctx, lambda: _to_dict(_sim.sim_get_features(world=world))
            )

    # Python < 3.13 keeps the docstring indentation; the client would pay for it.
    for registered in mcp._tool_manager.list_tools():
        registered.description = inspect.cleandoc(registered.description).strip()

    # The 69 legacy tools, only with GAZEBO_LEGACY_TOOLS=1.
    legacy_count = register_legacy_tools(mcp)

    # P3 resources: expose gz://sensor/{name} (latest cached sample) + the
    # notify-then-poll subscribe/updated(bare ping)/read wiring.
    register_sensor_resources(mcp)

    lean_count = len(LEAN_TOOL_NAMES)
    if not lifecycle_enabled:
        lean_count -= len(LIFECYCLE_TOOL_NAMES)
    sim_count = 5 if sim_tools_enabled else 0
    _logger.info(
        "FastMCP app built (legacy tools need GAZEBO_LEGACY_TOOLS=1)",
        transport=transport,
        lean_count=lean_count,
        sim_count=sim_count,
        legacy_count=legacy_count,
        total=lean_count + sim_count + legacy_count,
    )
    return mcp
