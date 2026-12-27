"""
Modern Gazebo adapter using ros_gz_interfaces.

Full implementation for Modern Gazebo (Fortress/Garden/Harmonic).
Uses ros_gz_interfaces package for ROS 2 integration.
"""

import asyncio
import contextlib
import functools
import threading
import time
from typing import Any

from geometry_msgs.msg import Point, Pose, Quaternion, Vector3

from ...utils import png
from ...utils.exceptions import (
    GazeboError,
    GazeboMCPError,
    GazeboNotRunningError,
    GazeboServiceError,
    GazeboTimeoutError,
    GzCliNotFoundError,
    ModelNotFoundError,
    ModelSpawnError,
    NoContactSensorsError,
    RosBridgeUnavailableError,
    StepIncompleteError,
    WorldNotFoundError,
    WorldPausedError,
)
from ...utils.logger import get_logger
from .. import gz_cli, gz_process
from ..gazebo_interface import EntityPose, EntityTwist, GazeboInterface, WorldInfo
from ._spin import SPIN_LOCK

# How long a new subscriber gets to be discovered before anything is stepped.
SUBSCRIBE_SETTLE_S = 0.5
MAX_SUBSCRIPTIONS = 16
# A contact topic writes about 1.6 KB per step, so only the end of a long step is recorded.
MAX_CAPTURE_STEPS = 500
# A camera writes a frame per sensor period (about 1.2 MB at 640x480), not per step,
# so far more steps are recorded: enough for a period of 10 s at 1 ms steps.
MAX_CAMERA_CAPTURE_STEPS = 10_000
# How long a running world is watched for contacts.
CONTACT_WINDOW_S = 1.0
# A contact last reported longer (sim time) before the end of a window has ended.
CONTACT_STALE_S = 0.1
POLL_INTERVAL_S = 0.1
PAUSE_TIMEOUT_S = 2.0
# How long a queued spawn or delete may take to show in the scene.
SCENE_CHANGE_TIMEOUT_S = 3.0
# A step fails when iterations stand still this long ...
STEP_STALL_S = 3.0
# ... or when it exceeds max(STEP_MIN_CAP_S, steps * STEP_CAP_PER_STEP_S) overall.
STEP_MIN_CAP_S = 30.0
STEP_CAP_PER_STEP_S = 0.02
# `gz topic -l` takes about 2 s; a timeout would read as "no such topic".
TOPIC_LIST_TIMEOUT_S = 8.0
TOPIC_INFO_TIMEOUT_S = 8.0
# How long a new ROS publisher gets to discover its subscribers.
SUBSCRIBER_TIMEOUT_S = 3.0

_clock = time.monotonic
# Not ``asyncio.sleep``: waiting for another session must not run faster than real time.
_lock_wait = asyncio.sleep

# Process wide: every HTTP session has its own adapter and event loop.
_WORLD_LOCKS: dict[str, threading.Lock] = {}
# Physics settings this server sent, which Gazebo cannot report back.
_PHYSICS_SET: dict[tuple, dict[str, float]] = {}


def _physics_key(world: str) -> tuple:
    """A restarted managed world has a new process, so old settings do not carry over."""
    handle = gz_process.get_process_manager().handle
    return (world, handle.pid if handle is not None and handle.world == world else None)


def _remembered_physics(world: str, iterations: int) -> dict[str, float]:
    """
    What this server last set, if that still holds.

    A world somebody else started has no process to recognise a restart by; there,
    iterations that went back mean a restart (or a reset, after which the world's
    SDF is the safer guess).
    """
    key = _physics_key(world)
    known = _PHYSICS_SET.get(key)
    if known is None:
        return {}
    if key[1] is None and iterations < known["iterations"]:
        del _PHYSICS_SET[key]
        return {}
    known["iterations"] = iterations
    return known


def _require_step_count(steps: int) -> None:
    if steps < 1:
        raise ValueError("steps must be >= 1")
    if steps > gz_cli.MAX_STEPS:
        raise GazeboMCPError(
            f"steps must be at most {gz_cli.MAX_STEPS}, got {steps}",
            "INVALID_ARGUMENT",
            ["Step in several smaller requests"],
        )


def _step_deadline(steps: int) -> float:
    return _clock() + max(STEP_MIN_CAP_S, steps * STEP_CAP_PER_STEP_S)


def _mark_advanced(error: Exception, steps_completed: int, iterations: int) -> None:
    """Record on ``error`` that the world moved before the operation failed."""
    error.steps_completed = steps_completed
    error.observed_at_iterations = iterations


def _no_contact_sensors(world: str, model: str | None) -> NoContactSensorsError:
    error = NoContactSensorsError(world, model)
    error.message += (
        " (only default topic names, .../sensor/S/contact, are searched; "
        "a sensor with a custom <topic> is not found)"
    )
    error.args = (error.message,)
    return error


class ModernGazeboAdapter(GazeboInterface):
    """
    Adapter for Modern Gazebo (Fortress/Garden/Harmonic via ros_gz).

    Modern Gazebo differences from Classic:
    - Package: ros_gz_interfaces (not gazebo_msgs)
    - Service paths: /world/{world_name}/* (not /gazebo/*)
    - Field names: .sdf (not .xml), .pose (not .initial_pose)
    - World parameter required (supports multiple worlds)
    - Uses Entity message with name/id/type fields
    """

    def __init__(self, node, default_world: str = "default", timeout: float = 5.0):
        """
        Initialize Modern Gazebo adapter.

        Args:
            node: ROS2 node for creating service clients
            default_world: Default world name for operations
            timeout: Default service call timeout
        """
        self.node = node
        self.default_world = default_world
        self.timeout = timeout
        self.logger = get_logger("modern_adapter")

        # Lazy-initialized service clients (per-world)
        self._spawn_clients: dict[str, Any] = {}
        self._delete_clients: dict[str, Any] = {}
        self._set_pose_clients: dict[str, Any] = {}
        # Pose readback (P0-B-real): read the NAME-CARRYING gz-transport Pose_V
        # directly (see get_entity_states). The earlier
        # ros_gz TFMessage-bridge + child_frame_id cache is gone — that bridge
        # emits empty frame names in the installed ros_gz version.

        # Actuation publishers (P1), cached per fully-qualified topic name.
        # Keys are topic strings (e.g. "/world/default/wrench",
        # "/model/jetank/joint/arm_base_to_long_joint/cmd_pos").
        self._publishers: dict[str, Any] = {}

        self.logger.info(f"Initialized Modern Gazebo adapter for world '{default_world}'")

    def get_backend_name(self) -> str:
        """Return backend identifier."""
        return "modern"

    # Helper methods for service clients

    def _get_spawn_client(self, world: str):
        """Get or create spawn_entity service client for world."""
        if world not in self._spawn_clients:
            from ros_gz_interfaces.srv import SpawnEntity
            service_name = f'/world/{world}/create'
            self._spawn_clients[world] = self.node.create_client(
                SpawnEntity,
                service_name
            )
            self.logger.debug(f"Created spawn client for world '{world}': {service_name}")
        return self._spawn_clients[world]

    def _get_delete_client(self, world: str):
        """Get or create delete_entity service client for world."""
        if world not in self._delete_clients:
            from ros_gz_interfaces.srv import DeleteEntity
            service_name = f'/world/{world}/remove'
            self._delete_clients[world] = self.node.create_client(
                DeleteEntity,
                service_name
            )
            self.logger.debug(f"Created delete client for world '{world}': {service_name}")
        return self._delete_clients[world]

    def _get_set_pose_client(self, world: str):
        """Get or create set_entity_pose service client for world."""
        if world not in self._set_pose_clients:
            from ros_gz_interfaces.srv import SetEntityPose
            service_name = f'/world/{world}/set_pose'
            self._set_pose_clients[world] = self.node.create_client(
                SetEntityPose,
                service_name
            )
            self.logger.debug(f"Created set_pose client for world '{world}': {service_name}")
        return self._set_pose_clients[world]

    # gz command line

    async def _cli(self, fn, *args, **kwargs):
        """Run a blocking ``gz_cli`` (or image) function off the event loop."""
        loop = asyncio.get_running_loop()
        return await loop.run_in_executor(None, functools.partial(fn, *args, **kwargs))

    async def _read(self, fn, *args, **kwargs):
        """
        A ``gz_cli`` read that is asked again once when no answer came.

        About one ``gz`` call in a thousand gets no answer from a healthy Gazebo.
        """
        answer = await self._cli(fn, *args, **kwargs)
        return await self._cli(fn, *args, **kwargs) if answer is None else answer

    async def _control(self, world: str, happened, **request) -> int:
        """
        A world control request that survives one lost request or reply.

        It is only sent again when ``happened(stats)`` is false: the first request had
        no effect so far. Returns how often it was sent, or 0 when it failed.
        """
        for sent in (1, 2):
            if await self._cli(gz_cli.world_control, world, **request):
                return sent
            stats = await self._read(gz_cli.world_stats, world)
            if stats is None:
                return 0
            if happened(stats):
                return sent
        return 0

    def _require_gz(self) -> None:
        if gz_cli.gz_bin() is None:
            raise GzCliNotFoundError()

    async def _require_world(self, world: str) -> dict:
        """Statistics of ``world``; raises instead of letting a read look empty."""
        self._require_gz()
        stats = await self._cli(gz_cli.world_stats, world)
        if stats is not None:
            return stats
        worlds = await self._cli(gz_cli.list_worlds)
        # A failed listing says nothing about whether Gazebo runs.
        if worlds is None or world in worlds:
            stats = await self._cli(gz_cli.world_stats, world)
            if stats is not None:
                return stats
            raise GazeboTimeoutError(f"read statistics of world '{world}'", 2 * 3.0)
        if worlds:
            raise WorldNotFoundError(world, worlds)
        raise GazeboNotRunningError(f"No running Gazebo world '{world}' found")

    @contextlib.asynccontextmanager
    async def _world_lock(self, world: str):
        """Overlapping steps would count each other's, also across sessions."""
        lock = _WORLD_LOCKS.setdefault(world, threading.Lock())
        # Polled, so that no event loop blocks and a cancelled waiter holds nothing.
        while not lock.acquire(blocking=False):
            await _lock_wait(0.02)
        try:
            yield
        finally:
            lock.release()

    async def _topics(self) -> list[str]:
        """All gz topics; a running world always has some, so none means a failed read."""
        topics = await self._read(gz_cli.topic_list, timeout=TOPIC_LIST_TIMEOUT_S)
        if not topics:
            raise GazeboTimeoutError("list topics", 2 * TOPIC_LIST_TIMEOUT_S)
        return topics

    # Helper conversion methods

    def _entity_pose_to_pose_msg(self, entity_pose: EntityPose) -> Pose:
        """Convert EntityPose to geometry_msgs/Pose."""
        pose = Pose()
        pose.position = Point(
            x=float(entity_pose.position[0]),
            y=float(entity_pose.position[1]),
            z=float(entity_pose.position[2])
        )
        pose.orientation = Quaternion(
            x=float(entity_pose.orientation[0]),
            y=float(entity_pose.orientation[1]),
            z=float(entity_pose.orientation[2]),
            w=float(entity_pose.orientation[3])
        )
        return pose

    async def _call_service_async(self, client, request, operation_name: str):
        """
        Call ROS2 service asynchronously with timeout.

        The blocking rclpy.spin_until_future_complete() runs in a thread-pool
        executor so it does not block the shared event loop thread.

        Args:
            client: Service client
            request: Service request
            operation_name: Name for logging/errors

        Returns:
            Service response

        Raises:
            RosBridgeUnavailableError: If service not available
            GazeboTimeoutError: If call times out
            GazeboServiceError: If call fails
        """
        import rclpy

        loop = asyncio.get_running_loop()
        wait = functools.partial(client.wait_for_service, timeout_sec=self.timeout)
        if not await loop.run_in_executor(None, wait):
            raise RosBridgeUnavailableError(getattr(client, "srv_name", operation_name))

        # Submit async call
        future = client.call_async(request)

        # Run the blocking spin in a thread pool so the event loop stays responsive
        def _spin():
            with SPIN_LOCK:
                if not future.done():
                    rclpy.spin_until_future_complete(
                        self.node, future, timeout_sec=self.timeout
                    )

        await loop.run_in_executor(None, _spin)

        if not future.done():
            raise GazeboTimeoutError(operation_name, self.timeout)

        exception = future.exception()
        if exception is not None:
            raise GazeboServiceError(operation_name, str(exception)) from exception

        return future.result()

    # GazeboInterface implementation

    async def spawn_entity(
        self,
        name: str,
        sdf: str,
        pose: EntityPose,
        world: str = "default"
    ) -> bool:
        """
        Spawn entity using Modern Gazebo API.

        Args:
            name: Entity name (must be unique)
            sdf: SDF content (Modern Gazebo uses SDF, not XML)
            pose: Spawn pose
            world: Target world name

        Returns:
            True if spawn successful

        Raises:
            GazeboNotRunningError: If Gazebo not running
            GazeboTimeoutError: If call times out
            ModelSpawnError: The name is taken, or Gazebo dropped the request.
            GazeboServiceError: If spawn fails
        """
        if name in await self.list_entities(world):
            raise ModelSpawnError(name, f"a model of that name already exists in '{world}'")
        client = self._get_spawn_client(world)

        # Create Modern Gazebo request
        from ros_gz_interfaces.msg import EntityFactory
        from ros_gz_interfaces.srv import SpawnEntity

        request = SpawnEntity.Request()
        request.entity_factory = EntityFactory()
        request.entity_factory.name = name
        request.entity_factory.sdf = sdf  # Modern uses 'sdf' field
        request.entity_factory.pose = self._entity_pose_to_pose_msg(pose)
        request.entity_factory.relative_to = "world"
        request.entity_factory.allow_renaming = False

        # Call service
        try:
            response = await self._call_service_async(client, request, f"spawn_entity (world={world})")

            if not response.success:
                raise GazeboServiceError(
                    "spawn_entity",
                    f"Failed to spawn '{name}' in world '{world}'"
                )
        except Exception as e:
            if isinstance(e, GazeboError):
                raise
            raise GazeboServiceError("spawn_entity", str(e)) from e

        # Lights and actors are not listed as models, so they cannot be checked.
        if gz_cli.spawns_model(sdf) and not await self._scene_shows(world, name, present=True):
            raise ModelSpawnError(
                name, "Gazebo accepted the request, but the model did not appear in the scene"
            )
        self.logger.info(f"Spawned entity '{name}' in world '{world}'")
        return True

    async def _scene_shows(self, world: str, name: str, *, present: bool) -> bool:
        """
        Whether model ``name`` becomes present (or absent) in time.

        Gazebo answers "success" once a request is queued, even if it then drops it.
        """
        deadline = time.monotonic() + SCENE_CHANGE_TIMEOUT_S
        while (name in await self._scene_models(world)) is not present:
            if time.monotonic() >= deadline:
                return False
            await asyncio.sleep(POLL_INTERVAL_S)
        return True

    async def delete_entity(
        self,
        name: str,
        world: str = "default"
    ) -> bool:
        """
        Delete entity using Modern Gazebo API.

        Args:
            name: Entity name
            world: Target world name

        Returns:
            True if deletion successful

        Raises:
            ModelNotFoundError: If there is no model of that name.
            GazeboServiceError: If the model is still there afterwards.
        """
        if name not in await self.list_entities(world):
            raise ModelNotFoundError(name)
        client = self._get_delete_client(world)

        from ros_gz_interfaces.msg import Entity
        from ros_gz_interfaces.srv import DeleteEntity

        request = DeleteEntity.Request()
        request.entity = Entity()
        request.entity.name = name
        request.entity.type = Entity.MODEL  # Assume MODEL type

        try:
            response = await self._call_service_async(client, request, f"delete_entity (world={world})")

            if not response.success:
                raise GazeboServiceError(
                    "delete_entity",
                    f"Failed to delete '{name}' from world '{world}'"
                )
        except Exception as e:
            if isinstance(e, GazeboError):
                raise
            raise GazeboServiceError("delete_entity", str(e)) from e

        if not await self._scene_shows(world, name, present=False):
            raise GazeboServiceError(
                "delete_entity", f"Gazebo accepted the request, but '{name}' is still there"
            )
        self.logger.info(f"Deleted entity '{name}' from world '{world}'")
        return True

    async def get_entity_state(
        self,
        name: str,
        world: str = "default"
    ) -> dict[str, Any]:
        """
        Get entity state (pose) from Modern Gazebo.

        Twist is not published on the pose-info topic, so it is ``None`` (unknown).

        Args:
            name: Model name
            world: Target world name

        Returns:
            Dictionary with entity state (name, pose, twist)

        Raises:
            ModelNotFoundError: If there is no model of that name.
        """
        states = await self.get_entity_states(world)
        if name not in states:
            raise ModelNotFoundError(name)
        return {
            "name": name,
            "pose": states[name],
            "twist": None,
        }

    # get_entity_states covers every model in one read; a state per model costs ~0.4 s.
    has_state_snapshot = True

    async def get_entity_states(self, world: str = "default") -> dict[str, dict]:
        """
        Poses of all models from one ``Pose_V`` snapshot.

        The snapshot also carries links, visuals and lights; only names that
        the scene lists as models are kept.
        """
        await self._require_world(world)
        poses, models = await asyncio.gather(
            self._read(gz_cli.pose_snapshot, world),
            self._read(gz_cli.scene_model_names, world),
        )
        if poses is None or models is None:
            raise GazeboNotRunningError(f"World '{world}' did not answer the pose or scene query")
        return {name: poses[name] for name in models if name in poses}

    async def set_entity_state(
        self,
        name: str,
        pose: EntityPose,
        twist: EntityTwist | None = None,
        world: str = "default"
    ) -> bool:
        """
        Set entity pose using Modern Gazebo API.

        Note: Modern Gazebo's SetEntityPose service only sets pose, not twist.
        Twist control would require publishing to velocity topics.

        Args:
            name: Entity name
            pose: Target pose
            twist: Must be None; SetEntityPose cannot set a velocity
            world: Target world name

        Returns:
            True if pose set successfully

        Raises:
            GazeboMCPError: NOT_IMPLEMENTED when ``twist`` is given.
            ModelNotFoundError: If there is no model of that name.
        """
        if twist is not None:
            raise GazeboMCPError(
                "Modern Gazebo cannot set a model's velocity directly",
                "NOT_IMPLEMENTED",
                ["Set only the pose", "Drive the model with a velocity topic or actuate_wrench"],
            )
        if name not in await self.list_entities(world):
            raise ModelNotFoundError(name)

        client = self._get_set_pose_client(world)

        from ros_gz_interfaces.msg import Entity
        from ros_gz_interfaces.srv import SetEntityPose

        request = SetEntityPose.Request()
        request.entity = Entity()
        request.entity.name = name
        request.entity.type = Entity.MODEL
        request.pose = self._entity_pose_to_pose_msg(pose)

        try:
            response = await self._call_service_async(client, request, f"set_entity_pose (world={world})")

            if response.success:
                self.logger.debug(f"Set pose for entity '{name}' in world '{world}'")
                return True
            else:
                raise GazeboServiceError(
                    "set_entity_state",
                    f"Failed to set pose for '{name}'"
                )
        except Exception as e:
            if isinstance(e, GazeboError):
                raise
            raise GazeboServiceError("set_entity_state", str(e)) from e

    async def list_entities(
        self,
        world: str = "default"
    ) -> list[str]:
        """
        List all models in a Modern Gazebo world.

        Args:
            world: Target world name

        Returns:
            List of top-level model names (empty only if the world has none)
        """
        await self._require_world(world)
        return await self._scene_models(world)

    async def _scene_models(self, world: str) -> list[str]:
        models = await self._read(gz_cli.scene_model_names, world)
        if models is None:
            raise GazeboNotRunningError(f"World '{world}' did not answer the scene query")
        return models

    async def get_world_stats(self, world: str = "default") -> dict[str, Any]:
        """One statistics sample; ``step_size`` and ``rtf`` are ``None`` while paused."""
        return await self._require_world(world)

    async def get_world_properties(
        self,
        world: str = "default"
    ) -> WorldInfo:
        """
        Get world properties for Modern Gazebo.

        Args:
            world: Target world name

        Returns:
            WorldInfo with the current sim time, pause state and models
        """
        stats = await self._require_world(world)
        return WorldInfo(
            name=world,
            sim_time=stats["sim_time"],
            models=await self._scene_models(world),
            paused=stats["paused"],
        )

    async def pause_simulation(self, world: str = "default") -> bool:
        """
        Pause physics simulation in Modern Gazebo.

        Args:
            world: Target world name

        Returns:
            True if pause successful
        """
        return await self._set_paused(world, True)

    async def unpause_simulation(self, world: str = "default") -> bool:
        """
        Unpause physics simulation in Modern Gazebo.

        Args:
            world: Target world name

        Returns:
            True if unpause successful
        """
        return await self._set_paused(world, False)

    async def _set_paused(self, world: str, paused: bool) -> bool:
        async with self._world_lock(world):
            await self._require_world(world)
            if not await self._control(
                world, lambda stats: stats["paused"] == paused, pause=paused
            ):
                operation = "pause_simulation" if paused else "unpause_simulation"
                raise GazeboServiceError(operation, f"World '{world}' did not accept the request")
        return True

    async def reset_simulation(self, world: str = "default") -> bool:
        """
        Reset simulation to initial state in Modern Gazebo.

        Models spawned at runtime are removed. The pause state is preserved.

        Args:
            world: Target world name

        Returns:
            True if reset successful
        """
        return await self._reset(world, "all", "reset_simulation")

    async def reset_world(
        self,
        world: str = "default"
    ) -> bool:
        """
        Models-only reset: not available on Modern Gazebo.

        gz Harmonic answers success to a ``model_only`` reset and changes nothing.

        Raises:
            GazeboMCPError: NOT_IMPLEMENTED, always.
        """
        raise GazeboMCPError(
            "Modern Gazebo cannot reset only the models: it accepts the request and does nothing",
            "NOT_IMPLEMENTED",
            ["Use the full reset (world_reset with models_only=false), which also rewinds time"],
        )

    async def _reset(self, world: str, kind: str, operation: str) -> bool:
        async with self._world_lock(world):
            stats = await self._require_world(world)
            # A reset unpauses unless the same request carries the pause state.
            before = stats["iterations"]
            if not await self._control(
                world,
                lambda now: now["iterations"] < before,
                pause=stats["paused"],
                reset=kind,
            ):
                raise GazeboServiceError(operation, f"World '{world}' did not accept the reset")
        return True

    # --- Actuation: wrench topic + joint commanding (P1) ---
    # All ros_gz_interfaces / std_msgs / trajectory_msgs imports below are LAZY
    # (function-level) so importing this module never pulls them — required for
    # the -e dev environment which has the message packages but no live bridge.
    # These methods are WRITE-ONLY this slice (verified against live gz later).

    def _get_publisher(self, topic: str, msg_type, qos: int = 10):
        """Get or create (and cache) a publisher for ``topic``."""
        if topic not in self._publishers:
            self._publishers[topic] = self.node.create_publisher(msg_type, topic, qos)
            self.logger.debug(f"Created publisher for topic '{topic}'")
        return self._publishers[topic]

    # A publish is fire-and-forget: without these checks a command that reaches
    # nothing would be reported as applied.

    async def _require_model(self, world: str, name: str) -> None:
        if name not in await self.list_entities(world):
            raise ModelNotFoundError(name)

    async def _gz_topic_info(self, topic: str) -> dict[str, bool]:
        info = await self._read(gz_cli.topic_info, topic, TOPIC_INFO_TIMEOUT_S)
        if info is None:
            raise GazeboTimeoutError(f"look up topic '{topic}'", 2 * TOPIC_INFO_TIMEOUT_S)
        return info

    async def _connected_publisher(self, topic: str, msg_type):
        """A publisher for ``topic`` that has a ROS subscriber (a bridge or a controller)."""
        publisher = self._get_publisher(topic, msg_type)
        deadline = _clock() + SUBSCRIBER_TIMEOUT_S
        while publisher.get_subscription_count() == 0:
            if _clock() >= deadline:
                raise GazeboMCPError(
                    f"Nothing subscribes to the ROS topic '{topic}', so nothing was sent",
                    "ROS_BRIDGE_UNAVAILABLE",
                    [
                        "Start your own ros_gz bridge (or controller) for this topic; "
                        "world_start bridges only spawn, remove and set_pose"
                    ],
                )
            await asyncio.sleep(POLL_INTERVAL_S)
        return publisher

    async def _wrench_publisher(self, world: str, entity: str, topic: str, msg_type):
        await self._require_model(world, entity)
        if not (await self._gz_topic_info(topic))["subscribers"]:
            raise GazeboMCPError(
                f"World '{world}' does not listen for wrenches, so nothing was sent",
                "ACTUATE_OP_FAILED",
                ["Add the gz-sim-apply-link-wrench-system plugin to the world"],
            )
        return await self._connected_publisher(topic, msg_type)

    async def _joint_publisher(self, world: str, model: str, topic: str, msg_type):
        await self._require_model(world, model)
        publisher = await self._connected_publisher(topic, msg_type)
        info = await self._gz_topic_info(topic)
        # A gz publisher is a bridge forwarding into Gazebo; without one the
        # consumer is a ROS controller, which the subscriber check covered.
        if info["publishers"] and not info["subscribers"]:
            raise GazeboMCPError(
                f"'{topic}' is bridged to Gazebo, but nothing there listens to it",
                "ACTUATE_OP_FAILED",
                [f"Add a joint controller plugin for this topic to model '{model}'"],
            )
        return publisher

    async def apply_wrench_topic(
        self,
        entity: str,
        link: str = "",
        force: tuple = (0.0, 0.0, 0.0),
        torque: tuple = (0.0, 0.0, 0.0),
        duration: float = 0.0,
        persistent: bool = False,
        world: str = "default",
    ) -> bool:
        """
        Apply a wrench by publishing ``ros_gz_interfaces/msg/EntityWrench``.

        The ApplyLinkWrench system applies a message on ``/world/<world>/wrench``
        for one physics step, and one on ``/world/<world>/wrench/persistent``
        every step until ``clear_wrench``. It has no timed wrench.

        Args:
            entity: Entity name (set on ``entity.name``)
            link: Link name within the entity ("" = base/canonical link)
            force: (fx, fy, fz) in Newtons (world frame)
            torque: (tx, ty, tz) in Newton-metres (world frame)
            duration: Not honoured by Gazebo's topics
            persistent: Keep applying until cleared
            world: Target world name

        Returns:
            True if the message was sent to a world that listens for it.

        Raises:
            ModelNotFoundError: If there is no model of that name.
            GazeboMCPError: Nothing would receive the message.
        """
        await self._require_world(world)

        from geometry_msgs.msg import Wrench
        from ros_gz_interfaces.msg import Entity, EntityWrench

        topic = f"/world/{world}/wrench/persistent" if persistent else f"/world/{world}/wrench"
        pub = await self._wrench_publisher(world, entity, topic, EntityWrench)

        msg = EntityWrench()
        msg.entity = Entity()
        msg.entity.name = entity
        msg.entity.type = Entity.LINK if link else Entity.MODEL
        msg.wrench = Wrench(
            force=Vector3(x=float(force[0]), y=float(force[1]), z=float(force[2])),
            torque=Vector3(x=float(torque[0]), y=float(torque[1]), z=float(torque[2])),
        )
        pub.publish(msg)
        self.logger.debug(
            f"Published EntityWrench to '{topic}' for entity '{entity}' "
            f"(persistent={persistent}, duration={duration})"
        )
        return True

    async def clear_wrench(self, entity: str, world: str = "default") -> bool:
        """
        Clear a persistent wrench by publishing ``ros_gz_interfaces/msg/Entity``
        to ``/world/<world>/wrench/clear``.

        Args:
            entity: Entity name to clear
            world: Target world name

        Returns:
            True if the message was published.
        """
        await self._require_world(world)

        from ros_gz_interfaces.msg import Entity

        topic = f"/world/{world}/wrench/clear"
        pub = await self._wrench_publisher(world, entity, topic, Entity)

        msg = Entity()
        msg.name = entity
        msg.type = Entity.MODEL
        pub.publish(msg)
        self.logger.debug(f"Published clear-wrench Entity to '{topic}' for '{entity}'")
        return True

    async def command_joint(
        self,
        model: str,
        joint: str,
        mode: str,
        value: float,
        world: str = "default",
    ) -> bool:
        """
        Command a single joint by publishing ``std_msgs/Float64`` to
        ``/model/<model>/joint/<joint>/cmd_{pos|vel|force}``.

        Args:
            model: Model name owning the joint
            joint: Joint name
            mode: One of {"pos", "vel", "force"}
            value: Target value
            world: Target world name (unused for the model-scoped joint topics;
                accepted for interface parity)

        Returns:
            True if the message was published.

        Raises:
            ValueError: If ``mode`` is not one of {"pos", "vel", "force"}.
        """
        suffix_by_mode = {"pos": "cmd_pos", "vel": "cmd_vel", "force": "cmd_force"}
        if mode not in suffix_by_mode:
            raise ValueError(
                f"Invalid joint command mode '{mode}'; expected one of "
                f"{sorted(suffix_by_mode)}"
            )

        await self._require_world(world)

        from std_msgs.msg import Float64

        topic = f"/model/{model}/joint/{joint}/{suffix_by_mode[mode]}"
        pub = await self._joint_publisher(world, model, topic, Float64)

        msg = Float64()
        msg.data = float(value)
        pub.publish(msg)
        self.logger.debug(
            f"Published Float64({value}) to '{topic}' (model='{model}', joint='{joint}')"
        )
        return True

    async def command_joint_trajectory(
        self,
        model: str,
        points: list,
        world: str = "default",
        joint_names: list[str] | None = None,
    ) -> bool:
        """
        Command a joint trajectory by publishing
        ``trajectory_msgs/JointTrajectory`` to ``/model/<model>/joint_trajectory``.

        Args:
            model: Model name
            points: List of {"positions": [...], "time_from_start": float} dicts
            world: Target world name (accepted for interface parity)
            joint_names: Joint names index-aligned to each waypoint's positions.
                Populates ``JointTrajectory.joint_names`` so ros2_control maps
                each position to the NAMED joint (not by positional default
                order). Falls back to a per-point ``"joints"`` key, then empty.

        Returns:
            True if the message was published.
        """
        await self._require_world(world)

        from trajectory_msgs.msg import JointTrajectory, JointTrajectoryPoint

        topic = f"/model/{model}/joint_trajectory"
        pub = await self._joint_publisher(world, model, topic, JointTrajectory)

        msg = JointTrajectory()
        # Prefer the explicit joint_names (the tool-validated mapping); else fall
        # back to a parallel "joints" key on the first point; else leave empty
        # (positions are then applied by the controller's default order).
        if joint_names:
            msg.joint_names = list(joint_names)
        elif points and isinstance(points[0], dict) and points[0].get("joints"):
            msg.joint_names = list(points[0]["joints"])

        for p in points:
            jp = JointTrajectoryPoint()
            jp.positions = [float(x) for x in p.get("positions", [])]
            tfs = float(p.get("time_from_start", 0.0))
            jp.time_from_start.sec = int(tfs)
            jp.time_from_start.nanosec = int((tfs % 1) * 1_000_000_000)
            msg.points.append(jp)

        pub.publish(msg)
        self.logger.debug(
            f"Published JointTrajectory ({len(msg.points)} points) to '{topic}'"
        )
        return True

    async def apply_wrench(
        self,
        name: str,
        force: tuple = (0.0, 0.0, 0.0),
        torque: tuple = (0.0, 0.0, 0.0),
        duration: float = 0.1,
        world: str = "default",
    ) -> bool:
        """
        Apply wrench (force + torque) to a model link.

        DEPRECATED (P1): superseded by ``apply_wrench_topic`` which publishes an
        ``EntityWrench`` to ``/world/<w>/wrench``. Kept intact for back-compat
        with existing callers/tests; do not use in new code.

        Uses the /world/{world}/apply_link_wrench service from ros_gz_interfaces.

        Args:
            name: Model name (wrench applied to base link)
            force: (fx, fy, fz) in Newtons (world frame)
            torque: (tx, ty, tz) in Newton-metres (world frame)
            duration: Duration in seconds
            world: Target world name

        Returns:
            True if wrench applied successfully
        """
        try:
            from geometry_msgs.msg import Vector3, Wrench
            from ros_gz_interfaces.srv import ApplyLinkWrench

            service_name = f"/world/{world}/apply_link_wrench"
            if not hasattr(self, "_wrench_clients"):
                self._wrench_clients: dict[str, Any] = {}

            if world not in self._wrench_clients:
                self._wrench_clients[world] = self.node.create_client(
                    ApplyLinkWrench, service_name
                )
                self.logger.debug(f"Created wrench client for world '{world}'")

            client = self._wrench_clients[world]

            request = ApplyLinkWrench.Request()
            request.entity_name = name
            request.link_name = ""  # empty = base link
            request.wrench = Wrench(
                force=Vector3(x=float(force[0]), y=float(force[1]), z=float(force[2])),
                torque=Vector3(x=float(torque[0]), y=float(torque[1]), z=float(torque[2])),
            )
            request.duration.sec = int(duration)
            request.duration.nanosec = int((duration % 1) * 1_000_000_000)

            response = await self._call_service_async(client, request, "apply_link_wrench")
            return getattr(response, "success", True)

        except ImportError:
            self.logger.warning(
                "ros_gz_interfaces not available — cannot apply wrench. "
                "Install: sudo apt install ros-$ROS_DISTRO-ros-gz-interfaces"
            )
            return False
        except Exception as e:
            self.logger.warning(f"apply_wrench failed: {e}")
            return False

    # --- Simulation timing / physics control (P0-B) ---

    async def step(
        self, steps: int = 1, world: str = "default", progress_cb=None
    ) -> dict[str, Any]:
        """
        Advance the simulation by exactly ``steps`` physics steps and leave it paused.

        ``multi_step`` is asynchronous, so the world statistics are polled until
        the steps are done.

        Args:
            steps: Number of physics steps to advance (>= 1)
            world: Target world name
            progress_cb: Accepted for interface parity with the mock adapter; ignored.

        Returns:
            ``{"sim_time", "steps", "paused", "iterations"}``, plus ``overshoot``
            when the world ran further than asked.

        Raises:
            StepIncompleteError: The iterations stopped advancing, or the overall
                cap expired, before all steps were done.
        """
        _require_step_count(steps)
        async with self._world_lock(world):
            deadline = _step_deadline(steps)
            baseline = await self._settle_paused(
                world, await self._require_world(world), deadline
            )
            stats = await self._advance(world, baseline["iterations"], steps, deadline)
        return self._step_result(stats, steps, baseline["iterations"])

    @staticmethod
    def _step_result(stats: dict, steps: int, baseline: int) -> dict[str, Any]:
        result = {
            "sim_time": stats["sim_time"],
            "steps": steps,
            "paused": stats["paused"],
            "iterations": stats["iterations"],
        }
        overshoot = stats["iterations"] - baseline - steps
        if overshoot > 0:
            result["overshoot"] = overshoot
        return result

    async def _settle_paused(self, world: str, stats: dict, deadline: float) -> dict:
        """
        Pause ``world`` and return statistics usable as a step baseline.

        Two consecutive paused reads must agree on the iterations, so that steps
        left over from an earlier request are not counted as new ones.
        """
        if not stats["paused"] and not await self._control(
            world, lambda now: now["paused"], pause=True
        ):
            raise GazeboServiceError("step", f"World '{world}' did not accept the pause")
        start = _clock()
        previous = None
        seen_paused = False
        while True:
            if stats is not None and stats["paused"]:
                if previous == stats["iterations"]:
                    return stats
                previous = stats["iterations"]
                seen_paused = True
            else:
                previous = None
            waited = _clock() - start
            if not seen_paused and waited >= PAUSE_TIMEOUT_S:
                raise GazeboServiceError("step", f"World '{world}' did not pause")
            if waited >= STEP_MIN_CAP_S or _clock() >= deadline:
                raise GazeboServiceError(
                    "step", f"World '{world}' is still advancing from an earlier request"
                )
            await asyncio.sleep(POLL_INTERVAL_S)
            stats = await self._read(gz_cli.world_stats, world)

    async def _advance(self, world: str, baseline: int, steps: int, deadline: float) -> dict:
        """Send ``multi_step`` to a paused world and wait until it is done."""
        sent = await self._control(
            world, lambda now: now["iterations"] > baseline, pause=True, multi_step=steps
        )
        if not sent:
            raise GazeboServiceError(
                "step",
                f"World '{world}' did not confirm the step request; it may still execute it",
            )
        progressed = _clock()
        reached = baseline
        while True:
            stats = await self._read(gz_cli.world_stats, world)
            now = _clock()
            if stats is not None and stats["iterations"] > reached:
                reached, progressed = stats["iterations"], now
            if stats is not None and reached >= baseline + steps:
                if not stats["paused"]:
                    # The message of the last step can still say that the world runs.
                    await asyncio.sleep(POLL_INTERVAL_S)
                    stats = await self._read(gz_cli.world_stats, world) or stats
                if sent > 1:
                    # Had the first request only been late, both run: count all steps.
                    stats = await self._settle_paused(world, stats, deadline)
                return stats
            if now - progressed >= STEP_STALL_S or now >= deadline:
                raise StepIncompleteError(steps, reached - baseline)
            await asyncio.sleep(POLL_INTERVAL_S)

    @contextlib.asynccontextmanager
    async def _subscriptions(self, topics: list[str]):
        """``{topic: handle}`` for at most ``MAX_SUBSCRIPTIONS`` topics, always reaped."""
        handles: dict = {}
        try:
            for topic in topics[:MAX_SUBSCRIPTIONS]:
                opening = asyncio.ensure_future(self._cli(gz_cli.open_subscription, topic))
                try:
                    handle = await asyncio.shield(opening)
                except asyncio.CancelledError:
                    # The child streams until stopped: reap it once it exists.
                    opening.add_done_callback(self._discard_subscription)
                    raise
                if handle is None:
                    raise GazeboServiceError("subscribe", f"Could not subscribe to '{topic}'")
                handles[topic] = handle
            yield handles
        finally:
            # Synchronous: an anyio cancel scope cancels every await here again,
            # which would leave listeners running. Kill and reap take milliseconds.
            for handle in handles.values():
                gz_cli.close_subscription(handle)

    def _discard_subscription(self, opening: asyncio.Future) -> None:
        if not opening.cancelled() and opening.exception() is None and opening.result():
            gz_cli.close_subscription(opening.result())

    async def _collect(self, handles: dict) -> dict[str, dict | None]:
        """The last message of each subscription (``None``: nothing arrived)."""
        messages = await asyncio.gather(
            *(self._cli(gz_cli.collect_subscription, handle) for handle in handles.values())
        )
        for topic, handle in handles.items():
            if handle.failed:
                raise GazeboServiceError("subscribe", f"The subscription to '{topic}' failed")
        return dict(zip(handles, messages, strict=True))

    async def _step_capture(
        self, steps: int, topics: list[str], world: str, record_last: int
    ) -> tuple[dict, dict[str, dict | None]]:
        """
        Step with subscribers on ``topics``; return the step result and last messages.

        Only the last ``record_last`` steps are recorded. A message not stamped
        after the baseline is stale (a new camera subscriber on a paused world
        receives the previous frame) and counts as nothing received. An error
        raised after stepping began says how far the world moved.
        """
        _require_step_count(steps)
        async with self._world_lock(world):
            deadline = _step_deadline(steps)
            baseline = await self._settle_paused(
                world, await self._require_world(world), deadline
            )
            first = baseline["iterations"]
            unrecorded = max(0, steps - record_last)
            if unrecorded:
                try:
                    stats = await self._advance(world, first, unrecorded, deadline)
                except StepIncompleteError as e:
                    error = StepIncompleteError(steps, e.iterations_reached)
                    _mark_advanced(error, e.iterations_reached, first + e.iterations_reached)
                    raise error from e
                baseline = await self._settle_paused(world, stats, deadline)
            async with self._subscriptions(topics) as handles:
                await asyncio.sleep(SUBSCRIBE_SETTLE_S)
                try:
                    stats = await self._advance(
                        world, baseline["iterations"], steps - unrecorded, deadline
                    )
                except StepIncompleteError as e:
                    reached = unrecorded + e.iterations_reached
                    error = StepIncompleteError(steps, reached)
                    _mark_advanced(error, reached, first + reached)
                    raise error from e
                try:
                    messages = await self._collect(handles)
                except Exception as e:
                    _mark_advanced(e, steps, stats["iterations"])
                    raise
        try:
            for topic, message in messages.items():
                if message is not None:
                    stamp = await self._cli(gz_cli.message_stamp, message)
                    if stamp is None or stamp <= baseline["sim_time"]:
                        messages[topic] = None
        except Exception as e:
            _mark_advanced(e, steps, stats["iterations"])
            raise
        return self._step_result(stats, steps, first), messages

    # --- Contacts and world export ---

    async def _contact_topics(self, world: str, model: str | None = None) -> list[str]:
        topics = await self._read(
            gz_cli.contact_topics, world, model, timeout=TOPIC_LIST_TIMEOUT_S
        )
        if topics is None:
            raise GazeboTimeoutError("list topics", 2 * TOPIC_LIST_TIMEOUT_S)
        return topics

    async def _read_contacts(
        self, messages: dict[str, dict | None], topics: list[str], window_end: float
    ) -> dict[str, Any]:
        """
        Contacts still present at sim time ``window_end``.

        ``topics`` is every matching topic; ``messages`` covers the observed ones.
        """
        contacts: list[dict] = []
        current, ended = [], []
        for message in messages.values():
            if message is None:
                continue
            stamp = await self._cli(gz_cli.message_stamp, message)
            if stamp is None:
                raise GazeboServiceError("contacts", "A contact message carries no time stamp")
            if window_end - stamp > CONTACT_STALE_S:
                ended.append(stamp)
                continue
            current.append(stamp)
            contacts.extend(await self._cli(gz_cli.parse_contacts, message))
        return {
            "contacts": contacts,
            "topics": list(messages),
            "topics_truncated": len(topics) > MAX_SUBSCRIPTIONS,
            "contacts_sim_time": max(current, default=None),
            "last_contact_sim_time": max(ended, default=None),
        }

    async def get_contacts(
        self, model: str | None = None, world: str = "default"
    ) -> dict[str, Any]:
        """
        Contacts of a running world, watched for ``CONTACT_WINDOW_S`` seconds.

        Raises:
            WorldPausedError: Sim time did not advance, so nothing can be observed.
            NoContactSensorsError: No contact sensor topic matches.
        """
        paused_hint = "Use world_step_observe(include_contacts=true)"
        if (await self._require_world(world))["paused"]:
            raise WorldPausedError(suggestion=paused_hint)
        topics = await self._contact_topics(world, model)
        if not topics:
            raise _no_contact_sensors(world, model)

        async with self._subscriptions(topics) as handles:
            await asyncio.sleep(SUBSCRIBE_SETTLE_S)
            start = await self._require_world(world)
            await asyncio.sleep(CONTACT_WINDOW_S)
            # Read while still subscribed: an ongoing contact is then reported at
            # or after this sim time.
            end = await self._require_world(world)
            messages = await self._collect(handles)
        if end["iterations"] <= start["iterations"]:
            raise WorldPausedError(
                "Sim time did not advance while watching for contacts", suggestion=paused_hint
            )

        result = await self._read_contacts(messages, topics, end["sim_time"])
        result["observed_at_iterations"] = end["iterations"]
        return result

    async def step_with_contacts(self, steps: int, world: str = "default") -> dict[str, Any]:
        """
        Step the world and report the contacts present at the end of the step.

        ``topics`` is empty when there is no contact sensor: nothing was observed.
        """
        _require_step_count(steps)
        await self._require_world(world)
        topics = await self._contact_topics(world)
        if topics:
            step, messages = await self._step_capture(steps, topics, world, MAX_CAPTURE_STEPS)
        else:
            step, messages = await self.step(steps, world), {}
        return {"step": step, **await self._read_contacts(messages, topics, step["sim_time"])}

    async def get_world_sdf(self, world: str = "default") -> str:
        """SDF text of the running world."""
        await self._require_world(world)
        sdf = await self._read(gz_cli.generate_world_sdf, world)
        if sdf is None:
            raise GazeboServiceError("generate_world_sdf", f"World '{world}' returned no SDF")
        return sdf

    async def get_physics(self, world: str = "default") -> dict[str, Any]:
        """
        Current ``step_size`` and ``rtf`` settings, each with its ``*_source``.

        A running world reports its step size; Gazebo never reports the real-time
        factor setting (only the measured one), so that comes from what this
        server last set, else from the world's SDF. An unknown one is absent.
        """
        stats = await self._require_world(world)
        current: dict[str, Any] = {}

        def take(values: dict, source: str) -> None:
            for key in ("step_size", "rtf"):
                if key not in current and values.get(key) is not None:
                    current[key], current[f"{key}_source"] = values[key], source

        take({"step_size": stats["step_size"]}, "world statistics")
        take(_remembered_physics(world, stats["iterations"]), "last set by this server")
        if "step_size" not in current or "rtf" not in current:
            sdf = await self._read(gz_cli.generate_world_sdf, world)
            if sdf is not None:
                take(gz_cli.parse_physics(sdf), "world SDF")
        return current

    async def set_physics(
        self,
        step_size: float | None = None,
        rtf: float | None = None,
        world: str = "default",
    ) -> bool:
        """
        Set physics step size and/or real-time factor at runtime.

        Applies via the gz-transport ``/world/{world}/set_physics`` service
        (``ros_gz_interfaces`` has no ``SetPhysics`` srv). Gazebo treats a field
        that is left out as unset, so callers should pass both (``get_physics``).

        Args:
            step_size: Physics step size in seconds (optional)
            rtf: Target real-time factor (optional)
            world: Target world name

        Returns:
            True iff the gz service accepted the change; False if nothing was
            requested or it refused.

        Raises:
            GazeboTimeoutError: The service call got no answer.
        """
        if step_size is not None and step_size <= 0:
            raise ValueError("step_size must be positive")
        if rtf is not None and rtf <= 0:
            raise ValueError("rtf must be positive")
        if step_size is None and rtf is None:
            return False  # nothing requested -> nothing applied
        iterations = (await self._require_world(world))["iterations"]
        _remembered_physics(world, iterations)  # drops what a restart made stale

        sent = {"iterations": iterations}
        fields = []
        if step_size is not None:
            sent["step_size"] = float(step_size)
            fields.append(f"max_step_size: {float(step_size)}")
        if rtf is not None:
            sent["rtf"] = float(rtf)
            fields.append(f"real_time_factor: {float(rtf)}")
        result = await self._cli(
            gz_cli.run_gz,
            [
                "service", "-s", f"/world/{world}/set_physics",
                "--reqtype", "gz.msgs.Physics",
                "--reptype", "gz.msgs.Boolean",
                "--timeout", "3000", "--req", ", ".join(fields),
            ],
            self.timeout + 2.0,
        )
        if result is None:
            raise GazeboTimeoutError(f"set the physics of world '{world}'", self.timeout + 2.0)
        if "data: true" not in result.stdout:
            return False
        _PHYSICS_SET.setdefault(_physics_key(world), {}).update(sent)
        return True

    async def seed(self, value: int, world: str = "default") -> bool:
        """
        Set the simulation random seed (best-effort / no-op-with-log).

        Modern Gazebo (Harmonic) has no standard runtime "set seed" service
        (verified 2026-07-04 — only server/playback/world control services
        exist); the seed is fixed at world-launch time. We log the request and
        return False — HONEST: nothing was applied at runtime. A real seed
        wire-up belongs at provision time (pass it into the world SDF/launch).

        Args:
            value: Seed value
            world: Target world name

        Returns:
            False — runtime seed is not applied (no gz runtime seed service).
        """
        self.logger.warning(
            f"seed({value}) requested for world '{world}': Modern Gazebo has no "
            "runtime seed service; seed must be set at world-launch time. "
            "Returning applied=False (no runtime effect)."
        )
        return False

    # --- Sensors + parameters (P2) ---
    # WRITE-ONLY this slice: written against the real graph but NOT live-run in
    # CI (no ros_gz bridge / live camera / gz parameter services in -e dev). All
    # ros_gz / sensor_msgs / rcl_interfaces / gz-CLI usage below is LAZY
    # (function-level) so importing this module never pulls them — required for
    # the -e dev environment which has the message packages but no live bridge.
    # Where a real mechanism isn't wired we return an honest best-effort result
    # or raise — we never fabricate success.

    async def list_sensors(self, world: str = "default") -> list[dict[str, Any]]:
        """
        Discover sensors in the world (best-effort, DEFERRED/write-only).

        Modern Gazebo has no single "list sensors" service. The honest discovery
        path is to enumerate published topics via ``gz topic -l`` and classify the sensor-shaped ones
        by topic name. Building rich descriptors (model/frame_id/specs) requires
        cross-referencing scene info per sensor, which is not wired here.

        This returns a best-effort descriptor list built from topic names; topics
        that cannot be classified are skipped. Returns ``[]`` only when the graph
        has no sensor-shaped topic.

        # TODO(P2-real): enrich descriptors via /world/<w>/scene/info and verify
        #   against a live Harmonic graph; add per-sensor "health" from topic Hz.
        """
        import re

        await self._require_world(world)

        # Map a topic to a coarse sensor type by conventional naming.
        def _classify(topic: str) -> str | None:
            # The world's own name says nothing about the sensor.
            t = topic.removeprefix(f"/world/{world}").lower()
            if "/sensor/" in t and t.endswith("/contact"):
                return "contact"
            if "scan" in t or "lidar" in t or "laser" in t:
                return "lidar"
            if "image" in t or "camera" in t:
                return "camera"
            if "imu" in t:
                return "imu"
            if "gps" in t or "navsat" in t or "/fix" in t:
                return "gps"
            return None

        sensors: list[dict[str, Any]] = []
        for topic in await self._topics():
            if topic.startswith("/world/") and not topic.startswith(f"/world/{world}/"):
                continue
            stype = _classify(topic)
            if stype is None:
                continue
            sensors.append(
                {
                    "name": re.sub(r"[^a-zA-Z0-9_]", "_", topic.strip("/")) or "sensor",
                    "type": stype,
                    "model": "",  # not resolvable from topic name alone
                    "topic": topic,
                    "frame_id": "",  # would come from scene info
                    "active": None,  # a topic does not show whether data flows
                    "specs": {},
                    "health": "unknown",  # best-effort: no live Hz check wired
                }
            )

        if not sensors:
            self.logger.warning(
                f"list_sensors: no sensor topics discovered for world '{world}'"
            )
        return sensors

    async def sensor_snapshot(self, topic: str, world: str = "default") -> dict[str, Any]:
        """
        Read the next sample on ``topic`` via a one-shot
        ``gz topic -e -n 1 --json-output``.

        JSON output is used because the plain-text echo hangs on binary messages
        (Imu / LaserScan / Image). Output that is not JSON is returned raw with
        ``typed: False``.

        Raises:
            KeyError: ``topic`` does not exist.
            WorldPausedError: The world is paused, so a sample could only be stale.
            GazeboTimeoutError: Nothing arrived, or the topics could not be listed.
        """
        paused = (await self._require_world(world))["paused"]
        if topic not in await self._topics():
            raise KeyError(topic)
        if paused:
            raise WorldPausedError()
        sample = await self._cli(self._gz_snapshot, topic)
        if sample is None:
            raise GazeboTimeoutError(f"read a sample from '{topic}'", self.timeout + 2.0)
        return sample

    def _gz_snapshot(self, topic: str) -> dict[str, Any] | None:
        """One-shot read of ``topic``; ``None`` when nothing was read."""
        result = gz_cli.run_gz(
            ["topic", "-e", "-n", "1", "--json-output", "-t", topic], self.timeout + 2.0
        )
        if result is None or result.returncode != 0 or not result.stdout.strip():
            return None
        data = self._parse_last_json_object(result.stdout)
        if data is None:  # non-JSON echo: honest raw fallback
            return {"topic": topic, "format": "gz-text", "raw": result.stdout, "typed": False}
        return {"topic": topic, "format": "gz-json", "sample": data, "typed": True}

    @staticmethod
    def _parse_last_json_object(text: str) -> dict[str, Any] | None:
        """Return the LAST complete top-level JSON object in ``text``.

        ``gz topic -e -n 1 --json-output`` normally prints exactly one object, but
        under load / timing it can flush several buffered messages (concatenated,
        newline-joined) before the one-shot subscription closes — verified live
        over the HTTP per-session path 2026-07-10. A single ``json.loads`` of the
        whole blob then fails, which previously dropped a perfectly good typed
        sample to the ``gz-text`` raw fallback. Parse the stream object-by-object
        and keep the most recent (``-n 1`` semantics = latest sample). Returns
        ``None`` if nothing parses (a genuine non-JSON echo).
        """
        return gz_cli.parse_last_json_object(text)

    async def sensor_camera_image(
        self,
        topic: str,
        resolution: str = "640x480",
        quality: int = 60,
        world: str = "default",
        step: int = 0,
    ) -> dict[str, Any]:
        """
        One camera frame from ``topic`` as PNG.

        Args:
            topic: gz image topic
            resolution: Maximum size as "WxH"; frames are never upscaled
            quality: Ignored (PNG only)
            world: Target world name
            step: 0 reads the running world; > 0 advances that many steps and
                captures the last frame, leaving the world paused

        Returns:
            ``{"data", "format": "png", "width", "height", "source_width",
            "source_height", "synthetic": False, "backend", "frame_sim_time",
            "observed_at_iterations"}``

        Raises:
            KeyError: ``topic`` does not exist.
            WorldPausedError: ``step`` is 0 and the world is paused.
            GazeboTimeoutError: No new frame arrived.
        """
        if step < 0:
            raise ValueError("step must be >= 0")
        if step:
            _require_step_count(step)
        max_width, max_height = (int(part) for part in resolution.lower().split("x"))
        stats = await self._require_world(world)
        if topic not in await self._topics():
            raise KeyError(topic)

        if step == 0:
            if stats["paused"]:
                raise WorldPausedError(
                    suggestion="Pass step=100 (at least sensor period / step size) to advance"
                )
            message = await self._cli(gz_cli.camera_frame, topic)
            # Read after the frame, which can take seconds of sim time to arrive.
            iterations = (await self._require_world(world))["iterations"]
        else:
            result, messages = await self._step_capture(
                step, [topic], world, MAX_CAMERA_CAPTURE_STEPS
            )
            message = messages[topic]
            iterations = result["iterations"]
        try:
            if message is None:
                error = GazeboTimeoutError(f"capture a camera frame from '{topic}'", 5.0)
                error.recorded_steps = min(step, MAX_CAMERA_CAPTURE_STEPS)
                raise error
            frame = await self._cli(gz_cli.decode_image, message)
            width, height, rgb = await self._cli(
                png.downsample_rgb,
                frame["width"], frame["height"], frame["rgb"], max_width, max_height,
            )
            return {
                "data": await self._cli(png.encode_rgb_png, width, height, rgb),
                "format": "png",
                "width": width,
                "height": height,
                "source_width": frame["width"],
                "source_height": frame["height"],
                "synthetic": False,
                "backend": "modern",
                "frame_sim_time": await self._cli(gz_cli.message_stamp, message),
                "observed_at_iterations": iterations,
            }
        except Exception as e:
            if step:
                _mark_advanced(e, step, iterations)
            raise

    # -- gz parameter registry (P2-real): via the `gz param` CLI --------------
    # Harmonic exposes parameters on GZ-TRANSPORT, registry namespace
    # `/world/<w>` (verified live 2026-07-04: `gz param -r /world/<w> -l`). Most
    # stock worlds declare no parameters, so an empty list is the norm.

    def _param_registry(self, world: str) -> str:
        return f"/world/{world}"

    async def _gz_param(self, world: str, operation: str, *args: str):
        """``gz param`` on the registry of ``world``; its exit code proves nothing."""
        result = await self._cli(
            gz_cli.run_gz,
            ["param", "-r", self._param_registry(world), *args],
            self.timeout + 2.0,
        )
        if result is None:
            raise GazeboTimeoutError(operation, self.timeout + 2.0)
        return result

    def _param_failure(self, operation: str, output: str) -> GazeboError:
        if "timed out" in output:
            return GazeboTimeoutError(operation, self.timeout + 2.0)
        return GazeboServiceError(operation, output.strip() or "no answer")

    async def param_list(self, world: str = "default") -> list[str]:
        """Declared parameter names (``[]`` when the world declares none, the norm).

        Raises:
            GazeboTimeoutError, GazeboServiceError: The list could not be read.
        """
        await self._require_world(world)
        result = await self._gz_param(world, "param_list", "-l")
        output = result.stdout + result.stderr
        if (
            result.returncode != 0
            or "Error listing parameters" in output
            or ("Listing parameters" not in output and "No parameters available" not in output)
        ):
            raise self._param_failure("param_list", output)
        if "No parameters available" in output:
            return []
        names = []
        for line in result.stdout.splitlines():
            s = line.strip()
            # Skip blanks, the header and "[type]" annotation lines.
            if s and not s.lower().startswith("listing parameters") and not s.startswith("["):
                names.append(s.split()[0])
        return sorted(names)

    async def param_get(self, name: str, world: str = "default") -> dict[str, Any]:
        """``{"name", "type", "value"}`` of one parameter.

        Raises:
            KeyError: The parameter is not declared.
            GazeboTimeoutError, GazeboServiceError: It could not be read.
        """
        await self._require_world(world)
        result = await self._gz_param(world, "param_get", "-g", "-n", name)
        # gz param -g output (verified live 2026-07-08):
        #   Parameter type [gz_msgs.Double]
        #   ------------------------------------------------
        #   data: 7.25
        #   ------------------------------------------------
        # Proto3 text format omits ``data:`` for a default value.
        gz_type: str | None = None
        data_val: str | None = None
        for line in result.stdout.splitlines():
            s = line.strip()
            if s.startswith("Parameter type ["):
                gz_type = s[len("Parameter type ["):].rstrip("]")
            elif s.startswith("data:"):
                data_val = s[len("data:"):].strip()
        if gz_type is None:
            output = result.stdout + result.stderr
            # gz 8 answers "unexpected error" for an undeclared parameter, so ask the list.
            if "parameter not declared" in output or (
                "Failed to get parameter" in output and name not in await self.param_list(world)
            ):
                raise KeyError(name)
            raise self._param_failure("param_get", output)
        return {
            "name": name,
            "type": gz_type,
            "value": self._decode_param_value(gz_type, data_val),
        }

    async def param_set(self, name: str, value: Any, world: str = "default") -> bool:
        """Set one parameter via ``gz param -r /world/<w> -s -n <name> -t <type> -m <msg>``.

        ``gz param -s`` (verified live 2026-07-08) takes ``-t`` = the gz MESSAGE
        TYPE (``gz.msgs.Double`` / ``Int32`` / ``Boolean`` / ``StringMsg``) and
        ``-m`` = a PROTO TEXT-FORMAT body (``data: <val>``) — NOT a bare value.
        The previous ``-t double -m 7.25`` form was rejected by the CLI
        (``Could not create a message of type [double]`` / ``Expected identifier,
        got: 7.25``), so set never actually worked on a live registry. Type is
        inferred from the Python value. Returns True iff the CLI reports success;
        False otherwise (never fabricated). gz ``-s`` requires the parameter to
        already be declared (by a world/system), so on a stock world this
        honestly returns False.
        """
        await self._require_world(world)
        gz_type, gz_msg = self._param_set_encoding(value)
        result = await self._gz_param(
            world, "param_set", "-s", "-n", name, "-t", gz_type, "-m", gz_msg
        )
        combined = (result.stdout + result.stderr).lower()
        if "timed out" in combined:
            raise GazeboTimeoutError("param_set", self.timeout + 2.0)
        # An undeclared parameter prints both "Failed to set parameter"
        # and "successfully set".
        if result.returncode != 0 or "failed to set" in combined or "could not" in combined:
            return False
        return "successfully set" in combined

    @staticmethod
    def _param_set_encoding(value: Any) -> tuple:
        """Map a Python value to ``(gz message type, proto-text body)`` for
        ``gz param -s -t <type> -m <body>``. The proto3 field is ``data``."""
        if isinstance(value, bool):
            return "gz.msgs.Boolean", f"data: {'true' if value else 'false'}"
        if isinstance(value, int):
            return "gz.msgs.Int32", f"data: {value}"
        if isinstance(value, float):
            return "gz.msgs.Double", f"data: {value!r}"
        s = str(value).replace("\\", "\\\\").replace('"', '\\"')
        return "gz.msgs.StringMsg", f'data: "{s}"'

    @staticmethod
    def _decode_param_value(gz_type: str, data_val: str | None) -> Any:
        """Decode a ``gz param -g`` ``data:`` value into a typed Python value by
        the reported gz message type. ``data_val is None`` means proto3 omitted
        the field (a default / false value) -> return the type's zero value."""
        base = (gz_type or "").replace("gz_msgs.", "").replace("gz.msgs.", "")
        if base == "Boolean":
            return (data_val or "false").strip().lower() == "true"
        if base in ("Int32", "Int64", "UInt32", "UInt64"):
            try:
                return int(data_val) if data_val else 0
            except ValueError:
                return data_val
        if base in ("Double", "Float"):
            try:
                return float(data_val) if data_val else 0.0
            except ValueError:
                return data_val
        # StringMsg / unknown -> string; strip surrounding quotes + unescape.
        if data_val is None:
            return ""
        v = data_val
        if len(v) >= 2 and v[0] == '"' and v[-1] == '"':
            v = v[1:-1]
        return v.replace('\\"', '"').replace("\\\\", "\\")

    def shutdown(self) -> None:
        """
        Shutdown adapter and cleanup resources.

        Explicitly destroys all service clients before node destruction
        to prevent resource leaks.
        """
        self.logger.info("Shutting down Modern Gazebo adapter...")

        # Destroy all service clients explicitly
        for world, client in list(self._spawn_clients.items()):
            try:
                self.node.destroy_client(client)
                self.logger.debug(f"Destroyed spawn client for world '{world}'")
            except Exception as e:
                self.logger.warning(f"Error destroying spawn client for '{world}': {e}")

        for world, client in list(self._delete_clients.items()):
            try:
                self.node.destroy_client(client)
                self.logger.debug(f"Destroyed delete client for world '{world}'")
            except Exception as e:
                self.logger.warning(f"Error destroying delete client for '{world}': {e}")

        for world, client in list(self._set_pose_clients.items()):
            try:
                self.node.destroy_client(client)
                self.logger.debug(f"Destroyed set_pose client for world '{world}'")
            except Exception as e:
                self.logger.warning(f"Error destroying set_pose client for '{world}': {e}")

        # Clear dictionaries
        self._spawn_clients.clear()
        self._delete_clients.clear()
        self._set_pose_clients.clear()

        self.logger.info("Modern Gazebo adapter shutdown complete")
