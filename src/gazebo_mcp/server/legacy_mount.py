"""
Mount the 69 legacy tools as *native* FastMCP tools, on request only.

Nothing is mounted unless ``GAZEBO_LEGACY_TOOLS=1``; the default surface is the
lean tools of ``gazebo_mcp.server.app``. A tool that is gated by
``gazebo_mcp.tools._honesty.mock_only`` says so at the start of its description.

Why the synthesized signature
-----------------------------
FastMCP infers a tool's argument model from the Python function's typed
signature and validates ``tools/call`` arguments against it. A ``**kwargs``
closure with an overridden JSON schema lists correctly but rejects the real
arguments. This module therefore synthesizes, for each legacy tool, a closure
whose ``__signature__`` mirrors the curated JSON schema (typed, named, defaulted
params), so the tool both lists with the right schema and can be called. The
closure body delegates to the original adapter handler.
"""

from __future__ import annotations

import asyncio
import inspect
import os
import time
from collections.abc import Callable
from typing import Any, Literal

from mcp.server.fastmcp import Context

from gazebo_mcp.server import registry as _registry
from gazebo_mcp.tools import _honesty
from gazebo_mcp.tools._bridge_helper import (
    get_bridge_for_ctx,
    reset_current_bridge,
    set_current_bridge,
)
from gazebo_mcp.utils import OperationResult
from gazebo_mcp.utils.logger import get_logger
from gazebo_mcp.utils.metrics import get_metrics_collector

_logger = get_logger("legacy_mount")

# JSON-schema primitive types -> Python type hints. ``array``/``object`` map to
# the bare containers (the curated schemas carry no item/property typing), and
# anything not listed here (or a missing/list ``type``) falls through to ``Any``.
_JSON_TO_HINT: dict[str, Any] = {
    "string": str,
    "integer": int,
    "number": float,
    "boolean": bool,
    "array": list,
    "object": dict,
}

_MOCK_ONLY_PREFIX = "MOCK-ONLY: returns NOT_IMPLEMENTED on a real backend. "


def _hint_for(pschema: dict[str, Any]) -> Any:
    """Map a single JSON-schema property to a Python type hint.

    Edge cases handled:
    - ``enum`` -> ``typing.Literal[...vals]`` (takes precedence over ``type`` so
      an enumerated ``string`` becomes a ``Literal`` of its allowed values).
    - ``array`` WITH ``items`` -> ``list[<item hint>]`` (recursive). FastMCP then
      infers an ``items`` schema, so the advertised ``tools/list`` schema matches
      the curated one (P3 #1 fidelity). ``array`` without ``items`` -> bare
      ``list``. NOTE: giving arrays an item type also tightens ``tools/call``
      validation to that item type — this is an accepted trade-off: FastMCP 1.27.1
      derives BOTH the advertised schema AND the pre-handler validation from the
      same inferred ``arg_model``, so schema fidelity and lenient
      handler-produced errors cannot both be had for a native tool (see the
      module note). We favour fidelity (better LLM tool-calling) + standard
      JSON-RPC validation errors over the legacy rich-OperationResult-on-bad-type.
    - ``object`` -> bare ``dict`` (kept intentionally loose: synthesizing a typed
      model per object param would over-constrain free-form dicts like ``origin``
      for marginal list-schema gain; object ``properties`` fidelity is the
      documented residual of P3 #1).
    - other ``string``/``integer``/``number``/``boolean`` -> mapped primitive.
    - missing ``type`` (e.g. a free-form ``value`` param) or an unrecognized /
      list-valued ``type`` -> ``typing.Any``.
    """
    enum = pschema.get("enum")
    if enum:
        return Literal[tuple(enum)]
    jt = pschema.get("type")
    if jt == "array":
        items = pschema.get("items")
        if isinstance(items, dict):
            # Recursive: items:{type:string} -> list[str]; items:{type:object}
            # -> list[dict]; items with no/opaque type -> list[Any] (bare array).
            return list[_hint_for(items)]
        return list
    if isinstance(jt, str):
        return _JSON_TO_HINT.get(jt, Any)
    return Any


def _legacy_payload(result: OperationResult) -> dict[str, Any]:
    """Replicate ``sdk_app``'s success payload shape EXACTLY."""
    return {
        "success": result.success,
        "data": result.data,
        "error": result.error,
        "error_code": result.error_code,
        "suggestions": result.suggestions,
    }


def _internal_error_payload(exc: Exception) -> dict[str, Any]:
    """Replicate ``sdk_app``'s INTERNAL_ERROR catch-all payload EXACTLY."""
    return {
        "success": False,
        "data": None,
        "error": str(exc),
        "error_code": "INTERNAL_ERROR",
        "suggestions": [
            "Check tool arguments",
            "Verify Gazebo is running",
            "Check server logs",
        ],
    }


def _make_legacy_closure(
    name: str, params_schema: dict[str, Any], handler: Callable
) -> Callable[..., Any]:
    """Build an ASYNC closure whose ``__signature__`` mirrors the curated schema.

    The closure is an ``async def _tool(**kwargs)`` with ``__signature__`` and
    ``__annotations__`` set so ``func_metadata`` / ``inspect.signature`` see real
    typed, named parameters and infer a matching ``arg_model``. The body invokes
    the original (synchronous) adapter ``handler`` and returns the legacy payload
    dict (or the INTERNAL_ERROR payload on the same exception path ``sdk_app``
    uses).

    Per-session isolation + non-blocking (P3, findings #1/#6/#7/#16)
    ---------------------------------------------------------------
    A ``ctx: Optional[Context] = None`` param is appended to the synthesized
    signature. FastMCP detects it by type annotation (``find_context_parameter``
    uses ``typing.get_type_hints``) and EXCLUDES it from the tool's input schema
    (verified on mcp 1.27.1), then INJECTS the request ``Context`` into it at call
    time. At entry the closure resolves the request's per-session bridge from
    ``ctx`` and binds it into the ``_current_bridge`` contextvar, so the sync
    handler's internal ``get_bridge()`` transparently hits the per-session world
    (over HTTP two ``Mcp-Session-Id`` clients stay isolated; over stdio / no ctx
    it stays the singleton — unchanged behaviour).

    The sync handler is run via ``asyncio.to_thread`` so it never blocks the
    event loop (#6). ``asyncio.to_thread`` runs the call inside a copy of the
    CURRENT context (``contextvars.copy_context``), so the contextvar binding set
    here is visible to the handler's ``get_bridge()`` in the worker thread.

    Required params -> no default. Optional params -> ``Optional[T]`` with the
    schema ``default`` if present, else ``None``.
    """
    props: dict[str, Any] = params_schema.get("properties", {}) or {}
    required = set(params_schema.get("required", []) or [])

    sig_params: list[inspect.Parameter] = []
    annotations: dict[str, Any] = {}
    for pname, pschema in props.items():
        hint = _hint_for(pschema)
        if pname in required:
            default: Any = inspect.Parameter.empty
        else:
            default = pschema.get("default", None)
            hint = hint | None
        annotations[pname] = hint
        sig_params.append(
            inspect.Parameter(
                pname,
                inspect.Parameter.KEYWORD_ONLY,
                default=default,
                annotation=hint,
            )
        )
    # Append the Context param LAST. FastMCP excludes it from the input schema and
    # injects the request Context into it; the curated data params are unaffected.
    sig_params.append(
        inspect.Parameter(
            "ctx",
            inspect.Parameter.KEYWORD_ONLY,
            default=None,
            annotation=Context | None,
        )
    )
    annotations["ctx"] = Context | None
    annotations["return"] = dict

    metrics = get_metrics_collector()

    async def _tool(ctx: Context | None = None, **kwargs: Any) -> dict[str, Any]:
        start = time.time()
        # Bind the per-session bridge for the duration of this call so the sync
        # handler's get_bridge() sees the right world. No ctx (stdio / unit test)
        # -> no bind -> singleton, unchanged.
        token = None
        if ctx is not None:
            try:
                bridge = await get_bridge_for_ctx(ctx)
                token = set_current_bridge(bridge)
            except Exception as e:  # noqa: BLE001 — fall back to the singleton
                _logger.debug(
                    "Per-session bridge bind failed; using singleton",
                    tool=name,
                    error=str(e),
                )
                token = None
        try:
            # Run the SYNC handler off the event loop. asyncio.to_thread copies
            # the current context (incl. _current_bridge) into the worker thread,
            # so handler -> get_bridge() resolves the per-session bridge.
            result: OperationResult = await asyncio.to_thread(handler, **kwargs)
            metrics.record_tool_call(
                tool_name=name, duration=time.time() - start, success=result.success
            )
            return _legacy_payload(result)
        except Exception as e:  # noqa: BLE001 — mirror sdk_app's catch-all
            metrics.record_tool_call(
                tool_name=name, duration=time.time() - start, success=False
            )
            metrics.record_error(error_type=type(e).__name__, error_message=str(e))
            _logger.exception("Error calling legacy tool", tool=name)
            return _internal_error_payload(e)
        finally:
            if token is not None:
                reset_current_bridge(token)

    _tool.__name__ = name
    _tool.__qualname__ = name
    _tool.__doc__ = None  # description is supplied explicitly to add_tool
    _tool.__signature__ = inspect.Signature(  # type: ignore[attr-defined]
        sig_params, return_annotation=dict
    )
    _tool.__annotations__ = annotations
    return _tool


def _is_mock_only(handler: Callable) -> bool:
    return handler.__name__ in _honesty.GATED.get(handler.__module__, ())


def register_legacy_tools(mcp) -> int:
    """Mount the legacy tools onto ``mcp`` if ``GAZEBO_LEGACY_TOOLS=1``.

    The curated registry is the source of truth: each ``(types.Tool, handler)``
    becomes a typed-signature closure added with ``mcp.add_tool``. A name that
    a lean tool already has is skipped (lean wins).

    Args:
        mcp: The ``FastMCP`` app (lean tools already registered).

    Returns:
        The number of legacy tools mounted (0 without the opt-in).
    """
    if os.getenv("GAZEBO_LEGACY_TOOLS") != "1":
        return 0

    tools, handlers = _registry.build_registry()

    # Names already registered (the lean tools) — lean wins on collision.
    existing = set(mcp._tool_manager._tools.keys())

    mounted = 0
    skipped_collision = 0
    for mcp_tool in tools:
        name = mcp_tool.name

        if name in existing:
            _logger.debug(
                "Skipping legacy tool that collides with a lean tool", tool=name
            )
            skipped_collision += 1
            continue

        params_schema = {
            "properties": mcp_tool.inputSchema.get("properties", {}),
            "required": mcp_tool.inputSchema.get("required", []),
        }
        handler = handlers[name]
        description = mcp_tool.description
        if _is_mock_only(handler):
            description = _MOCK_ONLY_PREFIX + description
        fn = _make_legacy_closure(name, params_schema, handler)
        mcp.add_tool(fn, name=name, description=description)
        existing.add(name)
        mounted += 1

    _logger.info(
        "Legacy tools mounted",
        mounted=mounted,
        skipped_collision=skipped_collision,
    )
    return mounted
