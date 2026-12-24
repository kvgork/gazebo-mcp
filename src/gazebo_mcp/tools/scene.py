"""
Lean scene/entity tools (P0-B).

Framework-agnostic async functions that wrap the GazeboBridgeNode entity surface
(``spawn_entity`` / ``delete_entity`` / ``set_entity_state`` / ``get_model_state``
/ ``get_model_list``) and return a structured ``OperationResult``. The FastMCP app
(``gazebo_mcp.server.app``) delegates its ``@mcp.tool`` scene_* functions here.

NOTE: the bridge node's ENTITY methods are *synchronous* (they block on the
bridge's own loop), so these wrappers run them in a worker thread.

Each function is non-throwing: any exception is captured into
``OperationResult(success=False, ...)``.
"""

import asyncio
import math

from gazebo_mcp.bridge import gz_cli
from gazebo_mcp.tools._bridge_helper import get_bridge, resolve_world
from gazebo_mcp.tools._errors import fail
from gazebo_mcp.utils import OperationResult
from gazebo_mcp.utils.exceptions import NoContactSensorsError

_SCENE_OP_FAILED = "SCENE_OP_FAILED"

MAX_CONTACTS = 100

# A pose request is acknowledged before the pose snapshot shows it.
_READBACK_TRIES = 20
_READBACK_DELAY_S = 0.1
_POSE_TOL = 1e-3
# Backends whose spawn checks that the model appeared.
_SPAWN_CHECKED = ("modern", "mock")

# Result keys of a contact read that are handed on when the backend reports them.
CONTACT_DETAIL_KEYS = (
    "mock",
    "approximation",
    "contacts_sim_time",
    "last_contact_sim_time",
    "topics_truncated",
)


def _pose(x: float, y: float, z: float, qx: float, qy: float, qz: float, qw: float) -> dict:
    """Build the bridge pose dict from flat scalar args."""
    return {
        "position": {"x": x, "y": y, "z": z},
        "orientation": {"x": qx, "y": qy, "z": qz, "w": qw},
    }


def _backend(bridge) -> str | None:
    return getattr(getattr(bridge, "adapter", None), "get_backend_name", lambda: None)()


def _xyzw(values, keys: str) -> list[float]:
    """A pose part as a list, from the list or the dict form."""
    return [values[k] for k in keys] if isinstance(values, dict) else list(values)


def _pose_reached(actual: dict, target: dict) -> bool:
    position = _xyzw(actual["position"], "xyz")
    if math.dist(position, _xyzw(target["position"], "xyz")) > _POSE_TOL:
        return False
    got = _xyzw(actual["orientation"], "xyzw")
    want = _xyzw(target["orientation"], "xyzw")
    norm = math.hypot(*got) * math.hypot(*want)
    # q and -q are the same rotation.
    return norm > 0 and abs(sum(a * b for a, b in zip(got, want, strict=True))) / norm > 1 - 1e-5


async def _verify_pose(bridge, name: str, target: dict, world: str) -> bool | None:
    """Whether the model is at ``target``; ``None`` when that cannot be told.

    Only a paused world tells: in a running one the model may already have moved.
    """
    try:
        stats = await bridge.get_world_stats(world=world)
    except NotImplementedError:
        return None
    if not (stats.get("paused") and stats.get("iterations") is not None):
        return None
    for attempt in range(_READBACK_TRIES):
        if attempt:
            await asyncio.sleep(_READBACK_DELAY_S)
        state = await asyncio.to_thread(bridge.get_model_state, name, world=world)
        if state is not None and _pose_reached(state.pose, target):
            return True
    # Another call may have let the world run meanwhile, and then the model moved on.
    now = await bridge.get_world_stats(world=world)
    still = now.get("paused") and now.get("iterations") == stats["iterations"]
    return False if still else None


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
) -> OperationResult:
    """Spawn an entity from SDF/URDF content at the given pose.

    ``verified`` says whether the model was seen in the world; lights and actors
    are not listed, so for them only Gazebo's acceptance is known.
    """
    try:
        world = resolve_world(world)
        b = get_bridge()
        pose = _pose(x, y, z, qx, qy, qz, qw)
        ok = await asyncio.to_thread(b.spawn_entity, name, sdf, pose=pose, world=world)
        data = {"name": name, "spawned": ok, "pose": pose, "world": world}
        if not ok:
            return fail(RuntimeError(f"model '{name}' was not spawned"), _SCENE_OP_FAILED, **data)
        data["verified"] = gz_cli.spawns_model(sdf) and _backend(b) in _SPAWN_CHECKED
        return OperationResult(success=True, data=data)
    except Exception as e:  # noqa: BLE001
        return fail(e, _SCENE_OP_FAILED)


async def scene_get_state(name: str, world: str | None = None) -> OperationResult:
    """Get the current pose/twist of a model. MODEL_NOT_FOUND if absent."""
    try:
        world = resolve_world(world)
        b = get_bridge()
        ms = await asyncio.to_thread(b.get_model_state, name, world=world)
        if ms is None:
            return OperationResult(
                success=False,
                error=f"model '{name}' not found in world '{world}'",
                error_code="MODEL_NOT_FOUND",
                suggestions=["List the models with scene_list_models"],
            )
        return OperationResult(
            success=True, data={"name": ms.name, "pose": ms.pose, "twist": ms.twist}
        )
    except Exception as e:  # noqa: BLE001
        return fail(e, _SCENE_OP_FAILED)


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
) -> OperationResult:
    """Set the pose of an existing model.

    On a paused world the pose is read back (``verified``), and a model that did
    not move is a failure. On a running world ``verified`` is False.
    """
    try:
        world = resolve_world(world)
        b = get_bridge()
        pose = _pose(x, y, z, qx, qy, qz, qw)
        ok = await asyncio.to_thread(b.set_entity_state, name, pose=pose, world=world)
        data = {"name": name, "set": ok, "pose": pose, "world": world}
        if not ok:
            return fail(
                RuntimeError(f"the pose of model '{name}' was not set"), _SCENE_OP_FAILED, **data
            )
        reached = await _verify_pose(b, name, pose, world)
        if reached is False:
            return OperationResult(
                success=False,
                data={**data, "set": False},
                error=f"Gazebo accepted the request, but model '{name}' is not at the pose",
                error_code="POSE_NOT_APPLIED",
                suggestions=["Read the pose with scene_get_state"],
            )
        data["verified"] = reached is True
        return OperationResult(success=True, data=data)
    except Exception as e:  # noqa: BLE001
        return fail(e, _SCENE_OP_FAILED)


async def scene_remove(name: str, world: str | None = None) -> OperationResult:
    """Delete an entity from the world."""
    try:
        world = resolve_world(world)
        b = get_bridge()
        ok = await asyncio.to_thread(b.delete_entity, name, world=world)
        data = {"name": name, "removed": ok, "world": world}
        if not ok:
            return fail(RuntimeError(f"model '{name}' was not removed"), _SCENE_OP_FAILED, **data)
        return OperationResult(success=True, data=data)
    except Exception as e:  # noqa: BLE001
        return fail(e, _SCENE_OP_FAILED)


async def scene_list_models(world: str | None = None) -> OperationResult:
    """List the names of all models in the world."""
    try:
        world = resolve_world(world)
        b = get_bridge()
        found = await asyncio.to_thread(b.get_model_list, world=world)
        models = [ms.name for ms in found]
        return OperationResult(
            success=True, data={"models": models, "count": len(models), "world": world}
        )
    except Exception as e:  # noqa: BLE001
        return fail(e, _SCENE_OP_FAILED)


async def scene_get_contacts(
    model: str | None = None, world: str | None = None
) -> OperationResult:
    """Current contacts of a running world, optionally only those of ``model``.

    Contacts are only published while sim time advances: a paused world returns
    WORLD_PAUSED. At most ``MAX_CONTACTS`` are returned.
    """
    try:
        world = resolve_world(world)
        b = get_bridge()
        result = await b.get_contacts(model=model, world=world)
        contacts = result["contacts"][:MAX_CONTACTS]
        data = {
            "contacts": contacts,
            "count": len(contacts),
            "truncated": len(result["contacts"]) > MAX_CONTACTS,
            "topics": result["topics"],
            "observed_at_iterations": result.get("observed_at_iterations"),
            "world": world,
        }
        data.update({key: result[key] for key in CONTACT_DETAIL_KEYS if key in result})
        return OperationResult(success=True, data=data)
    except NoContactSensorsError as e:
        return OperationResult(
            success=False,
            error=e.message,
            error_code=e.error_code,
            suggestions=[
                "Add a contact sensor to a link of the model, without a custom <topic>",
                "Add the gz-sim-contact-system plugin to the world",
            ],
        )
    except Exception as e:  # noqa: BLE001
        return fail(e, _SCENE_OP_FAILED)
