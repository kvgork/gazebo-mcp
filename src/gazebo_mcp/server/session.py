"""
Per-session Gazebo state for the unified FastMCP app (P3).

A ``GazeboSession`` bundles everything that must be *isolated per MCP session*:
its own bridge (Gazebo connection / mock adapter), an optional connection
manager, and the set of live sensor subscriptions. Two distinct
``Mcp-Session-Id`` HTTP sessions each own a separate ``GazeboSession`` (separate
bridges + subscriptions); stdio is a single implicit session that owns one
shared/default ``GazeboSession``.

Mock-safe by design: in ``GAZEBO_BACKEND=mock`` the bridge is the node-less
``MockGazeboAdapter`` (built via ``_bridge_helper``), there is no connection
manager, and ``aclose()`` is a no-op-safe teardown. This keeps the full
``-e dev`` suite runnable without Gazebo.

stdio vs HTTP bridge resolution
-------------------------------
- **stdio (default):** lean tools call the module-level ``get_bridge()`` process
  singleton. ``GazeboSession.create()`` reuses that same singleton in mock mode,
  so the default session and the lean-tool singleton are the same object.
- **HTTP (opt-in):** each ``Mcp-Session-Id`` resolves to its own
  ``GazeboSession`` via ``app.get_session(ctx)``; resources/HTTP tools that need
  the per-session bridge use ``_bridge_helper.get_bridge_for_ctx(ctx)``.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field

import anyio

from gazebo_mcp.utils.logger import get_logger

_logger = get_logger("gazebo_session")


@dataclass
class GazeboSession:
    """Lifespan/per-session context.

    Attributes:
        bridge: The ``GazeboBridgeNode`` for this session (mock in ``-e dev``).
            ``None`` only if the backend was unreachable at create time.
        connection_manager: Owning ``ConnectionManager`` when this session
            created its own ROS2 connection; ``None`` for mock / shared-singleton
            sessions (those do not own a connection to tear down).
        subscriptions: Map ``uri -> sub`` of live sensor subscriptions
            (e.g. ``gz://sensor/<name> -> SensorSub`` with a latest-sample cache
            and a handle). Populated by the P3 resource layer (Exec-C).
        real: ``True`` when backed by a real Gazebo, ``False`` for the mock.
        owns_bridge: ``False`` when ``bridge`` is the process singleton, which
            ``aclose()`` must leave alone.
    """

    bridge: object
    connection_manager: object | None = None
    subscriptions: dict[str, object] = field(default_factory=dict)
    real: bool = False
    owns_bridge: bool = True
    _bridge_lock: asyncio.Lock = field(default_factory=asyncio.Lock, repr=False, compare=False)

    @classmethod
    async def create(
        cls, config: object | None = None, *, use_singleton: bool = False
    ) -> GazeboSession:
        """Build a ``GazeboSession``, resilient to a down backend.

        Two bridge-binding modes:

        - ``use_singleton=True`` (the stdio/default session): bind to the process
          singleton via ``_bridge_helper.get_bridge()`` so the lean tools (which
          call ``get_bridge()`` directly) and this session share one world. No
          connection manager is owned (the singleton owns its own).
        - ``use_singleton=False`` (default — each per-HTTP-session session): build
          a *fresh, independent* bridge via ``_bridge_helper.build_fresh_bridge()``
          so two ``Mcp-Session-Id`` sessions get isolated state (the spec's
          "factory with node=None" path; the mock adapter's ``_worlds`` is
          instance-scoped, so a fresh node = a fresh world). In real mode the
          fresh bridge owns its own ``ConnectionManager``, recorded here so
          ``aclose()`` can disconnect it.

        Backend failures are swallowed so a session is always created (tools and
        resources retry lazily per call and return a structured error), mirroring
        the P0-B resilient-startup fix.

        ``config`` is accepted for forward-compatibility (per-session backend
        overrides) but currently unused — the helper reads the environment.

        Args:
            config: Reserved for a future per-session ``GazeboConfig`` override.
            use_singleton: Bind to the process singleton instead of a fresh
                bridge (used for the stdio/default session).

        Returns:
            A ``GazeboSession``; ``bridge`` may be ``None`` if the backend was
            unreachable at create time.
        """
        # Lazy import: keep the bridge helper out of the import path until a
        # session is actually built (avoids import cost for pure tools/list).
        from gazebo_mcp.tools._bridge_helper import backend_is_mock

        is_mock = False
        try:
            is_mock = backend_is_mock()
        except Exception as e:  # noqa: BLE001 — env probe must not abort create
            _logger.warning("Backend probe failed; assuming non-mock", error=str(e))

        # ``real`` reflects the configured backend, not whether the bridge is
        # currently up: ``real=False`` iff the MOCK backend is selected.
        session = cls(bridge=None, real=not is_mock, owns_bridge=not use_singleton)
        await session.ensure_bridge()
        return session

    async def ensure_bridge(self) -> None:
        """Bind a bridge if there is none yet; a failure is left for the next call.

        Connecting to ROS2 blocks, so it runs off the event loop.
        """
        from gazebo_mcp.tools import _bridge_helper

        async with self._bridge_lock:
            if self.bridge is not None:
                return
            build = (
                _bridge_helper.build_fresh_bridge
                if self.owns_bridge
                else _bridge_helper.get_bridge
            )
            try:
                # Shielded: a bridge built for a cancelled request would be orphaned.
                with anyio.CancelScope(shield=True):
                    self.bridge = await asyncio.to_thread(build)
            except Exception as e:  # noqa: BLE001 — a down backend must not kill the session
                _logger.warning(
                    "Bridge unavailable; will retry lazily per call", error=str(e)
                )
                return
            if self.owns_bridge:
                # A fresh real bridge owns a ConnectionManager (stashed by the helper).
                self.connection_manager = getattr(
                    self.bridge, "_owning_connection_manager", None
                )

    async def aclose(self) -> None:
        """Tear down this session: drop subscriptions, close owned resources.

        Idempotent and mock-safe: clearing an empty ``subscriptions`` dict and a
        ``None`` connection manager are no-ops. Each step is best-effort — a
        failure to close one resource never prevents closing the others.
        """
        # 1) Unsubscribe / drop all sensor subscriptions.
        for uri, sub in list(self.subscriptions.items()):
            try:
                close = getattr(sub, "aclose", None) or getattr(sub, "close", None)
                if close is not None:
                    res = close()
                    if hasattr(res, "__await__"):
                        await res
            except Exception as e:  # noqa: BLE001 — best-effort teardown
                _logger.warning("Failed to close subscription", uri=uri, error=str(e))
        self.subscriptions.clear()

        # 2) Release a bridge of our own, with its event loop thread and its ROS2
        #    connection. The process singleton is shared and stays.
        if self.owns_bridge and self.bridge is not None:
            from gazebo_mcp.tools._bridge_helper import dispose_bridge

            bridge, self.bridge = self.bridge, None
            self.connection_manager = None
            await asyncio.to_thread(dispose_bridge, bridge)

        # 3) A connection manager handed to us without a bridge of its own.
        if self.connection_manager is not None:
            manager, self.connection_manager = self.connection_manager, None
            try:
                await asyncio.to_thread(manager.disconnect)
            except Exception as e:  # noqa: BLE001 — best-effort teardown
                _logger.warning("Failed to disconnect connection manager", error=str(e))
