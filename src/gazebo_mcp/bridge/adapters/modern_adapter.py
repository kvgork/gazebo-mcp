"""
Modern Gazebo adapter using ros_gz_interfaces.

Full implementation for Modern Gazebo (Fortress/Garden/Harmonic).
Uses ros_gz_interfaces package for ROS 2 integration.
"""

import asyncio
import contextlib
import functools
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
from .. import gz_cli
from ..gazebo_interface import EntityPose, EntityTwist, GazeboInterface, WorldInfo

# How long a new subscriber gets to be discovered before anything is stepped.
SUBSCRIBE_SETTLE_S = 0.5
MAX_SUBSCRIPTIONS = 16
# A contact topic writes about 1.6 KB per step, so only the end of a long step is recorded.
MAX_CAPTURE_STEPS = 500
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
        # One lock per (event loop, world): overlapping steps would count each other's.
        self._locks: dict[tuple, asyncio.Lock] = {}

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
        if world in worlds:
            raise GazeboTimeoutError(f"read statistics of world '{world}'", 3.0)
        if worlds:
            raise WorldNotFoundError(world, worlds)
        raise GazeboNotRunningError(f"No running Gazebo world '{world}' found")

    def _world_lock(self, world: str) -> asyncio.Lock:
        return self._locks.setdefault((asyncio.get_running_loop(), world), asyncio.Lock())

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

        # Wait for service (blocking but fast, acceptable before dispatching)
        if not client.wait_for_service(timeout_sec=self.timeout):
            raise RosBridgeUnavailableError(getattr(client, "srv_name", operation_name))

        # Submit async call
        future = client.call_async(request)

        # Run the blocking spin in a thread pool so the event loop stays responsive
        loop = asyncio.get_event_loop()

        def _spin():
            rclpy.spin_until_future_complete(self.node, future, timeout_sec=self.timeout)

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
        is_model = any(tag in sdf for tag in ("<model", "<robot", "<include"))
        if is_model and not await self._scene_shows(world, name, present=True):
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
            self._cli(gz_cli.pose_snapshot, world),
            self._cli(gz_cli.scene_model_names, world),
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
        models = await self._cli(gz_cli.scene_model_names, world)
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
            if not await self._cli(gz_cli.world_control, world, pause=paused):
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

    async def reset_world(self, world: str = "default") -> bool:
        """
        Reset the models of a Modern Gazebo world; the pause state is preserved.

        Args:
            world: Target world name

        Returns:
            True if reset successful
        """
        return await self._reset(world, "model_only", "reset_world")

    async def _reset(self, world: str, kind: str, operation: str) -> bool:
        async with self._world_lock(world):
            stats = await self._require_world(world)
            # A reset unpauses unless the same request carries the pause state.
            if not await self._cli(
                gz_cli.world_control, world, pause=stats["paused"], reset=kind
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
        info = await self._cli(gz_cli.topic_info, topic, TOPIC_INFO_TIMEOUT_S)
        if info is None:
            raise GazeboTimeoutError(f"look up topic '{topic}'", TOPIC_INFO_TIMEOUT_S)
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
            ``{"sim_time", "steps", "paused": True, "iterations"}``

        Raises:
            StepIncompleteError: The iterations stopped advancing, or the overall
                cap expired, before all steps were done.
        """
        if steps < 1:
            raise ValueError("steps must be >= 1")
        async with self._world_lock(world):
            baseline = await self._settle_paused(world, await self._require_world(world))
            stats = await self._advance(world, baseline["iterations"], steps)
        return self._step_result(stats, steps)

    @staticmethod
    def _step_result(stats: dict, steps: int) -> dict[str, Any]:
        return {
            "sim_time": stats["sim_time"],
            "steps": steps,
            "paused": True,
            "iterations": stats["iterations"],
        }

    async def _settle_paused(self, world: str, stats: dict) -> dict:
        """
        Pause ``world`` and return statistics usable as a step baseline.

        Two consecutive paused reads must agree on the iterations, so that steps
        left over from an earlier request are not counted as new ones.
        """
        if not stats["paused"] and not await self._cli(gz_cli.world_control, world, pause=True):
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
            if waited >= STEP_MIN_CAP_S:
                raise GazeboServiceError(
                    "step", f"World '{world}' is still advancing from an earlier request"
                )
            await asyncio.sleep(POLL_INTERVAL_S)
            stats = await self._cli(gz_cli.world_stats, world)

    async def _advance(self, world: str, baseline: int, steps: int) -> dict:
        """Send ``multi_step`` to a paused world and wait until it is done."""
        if not await self._cli(gz_cli.world_control, world, pause=True, multi_step=steps):
            raise GazeboServiceError("step", f"World '{world}' did not accept the step request")
        progressed = _clock()
        cap = progressed + max(STEP_MIN_CAP_S, steps * STEP_CAP_PER_STEP_S)
        reached = baseline
        while True:
            stats = await self._cli(gz_cli.world_stats, world)
            now = _clock()
            if stats is not None and stats["iterations"] > reached:
                reached, progressed = stats["iterations"], now
            if stats is not None and reached >= baseline + steps:
                return stats
            if now - progressed >= STEP_STALL_S or now >= cap:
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
            for handle in handles.values():
                await self._cli(gz_cli.close_subscription, handle)

    def _discard_subscription(self, opening: asyncio.Future) -> None:
        if not opening.cancelled() and opening.exception() is None and opening.result():
            self._close_late = asyncio.ensure_future(
                self._cli(gz_cli.close_subscription, opening.result())
            )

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
        self, steps: int, topics: list[str], world: str
    ) -> tuple[dict, dict[str, dict | None]]:
        """
        Step with subscribers on ``topics``; return the step result and last messages.

        A message not stamped after the baseline is stale (a new camera
        subscriber on a paused world receives the previous frame) and counts as
        nothing received.
        """
        if steps < 1:
            raise ValueError("steps must be >= 1")
        async with self._world_lock(world):
            baseline = await self._settle_paused(world, await self._require_world(world))
            unrecorded = max(0, steps - MAX_CAPTURE_STEPS)
            if unrecorded:
                try:
                    stats = await self._advance(world, baseline["iterations"], unrecorded)
                except StepIncompleteError as e:
                    raise StepIncompleteError(steps, e.iterations_reached) from e
                baseline = await self._settle_paused(world, stats)
            async with self._subscriptions(topics) as handles:
                await asyncio.sleep(SUBSCRIBE_SETTLE_S)
                try:
                    stats = await self._advance(
                        world, baseline["iterations"], steps - unrecorded
                    )
                except StepIncompleteError as e:
                    raise StepIncompleteError(steps, unrecorded + e.iterations_reached) from e
                messages = await self._collect(handles)
        for topic, message in messages.items():
            if message is not None:
                stamp = await self._cli(gz_cli.message_stamp, message)
                if stamp is None or stamp <= baseline["sim_time"]:
                    messages[topic] = None
        return self._step_result(stats, steps), messages

    # --- Contacts and world export ---

    async def _contact_topics(self, world: str, model: str | None = None) -> list[str]:
        return await self._cli(
            gz_cli.contact_topics, world, model, timeout=TOPIC_LIST_TIMEOUT_S
        )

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
            raise NoContactSensorsError(world, model)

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
        if steps < 1:
            raise ValueError("steps must be >= 1")
        await self._require_world(world)
        topics = await self._contact_topics(world)
        if topics:
            step, messages = await self._step_capture(steps, topics, world)
        else:
            step, messages = await self.step(steps, world), {}
        return {"step": step, **await self._read_contacts(messages, topics, step["sim_time"])}

    async def get_world_sdf(self, world: str = "default") -> str:
        """SDF text of the running world."""
        await self._require_world(world)
        sdf = await self._cli(gz_cli.generate_world_sdf, world)
        if sdf is None:
            raise GazeboServiceError("generate_world_sdf", f"World '{world}' returned no SDF")
        return sdf

    async def set_physics(
        self,
        step_size: float | None = None,
        rtf: float | None = None,
        world: str = "default",
    ) -> bool:
        """
        Set physics step size and/or real-time factor at runtime.

        Applies via the NATIVE gz-transport ``/world/{world}/set_physics`` service
        (``gz.msgs.Physics`` -> ``gz.msgs.Boolean``) by shelling out to the ``gz``
        CLI (``ign`` fallback) — the same pattern as ``list_entities``.
        ``ros_gz_interfaces`` has NO ``SetPhysics`` srv (verified 2026-07-04), so
        there is no ROS-service path; we do NOT pretend success when the gz
        service is unreachable.

        Args:
            step_size: Physics step size in seconds (optional)
            rtf: Target real-time factor (optional)
            world: Target world name

        Returns:
            True iff the gz service accepted the change; False if nothing was
            requested, or the gz service was unreachable (HONEST — the tool layer
            surfaces ``applied=False`` rather than a fabricated True).
        """
        if step_size is not None and step_size <= 0:
            raise ValueError("step_size must be positive")
        if rtf is not None and rtf <= 0:
            raise ValueError("rtf must be positive")
        if step_size is None and rtf is None:
            return False  # nothing requested -> nothing applied (honest)

        fields = []
        if step_size is not None:
            fields.append(f"max_step_size: {float(step_size)}")
        if rtf is not None:
            fields.append(f"real_time_factor: {float(rtf)}")
        req = ", ".join(fields)

        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, self._gz_set_physics, world, req)

    def _gz_set_physics(self, world: str, req: str) -> bool:
        """Apply physics via the gz ``set_physics`` service. True iff accepted."""
        import subprocess

        service = f"/world/{world}/set_physics"
        for cli in ("gz", "ign"):
            try:
                result = subprocess.run(
                    [cli, "service", "-s", service,
                     "--reqtype", "gz.msgs.Physics",
                     "--reptype", "gz.msgs.Boolean",
                     "--timeout", "3000", "--req", req],
                    capture_output=True, text=True, timeout=self.timeout + 2.0,
                )
                if result.returncode != 0:
                    continue
                # gz prints "data: true" on success.
                return "true" in result.stdout.lower()
            except FileNotFoundError:
                continue  # this CLI absent — try the next
            except subprocess.TimeoutExpired:
                self.logger.warning(f"set_physics timeout via {cli} for '{world}'")
                continue
            except Exception as e:  # noqa: BLE001
                self.logger.warning(f"set_physics error via {cli}: {e}")
                continue
        self.logger.warning(f"set_physics: gz service {service} unreachable — NOT applied")
        return False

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
            t = topic.lower()
            if "scan" in t or "lidar" in t or "laser" in t:
                return "lidar"
            if "image" in t or "camera" in t:
                return "camera"
            if "imu" in t:
                return "imu"
            if "gps" in t or "navsat" in t or "/fix" in t:
                return "gps"
            return None

        # A running world always has topics, so an empty list is a failed read.
        topics = await self._cli(gz_cli.topic_list, timeout=TOPIC_LIST_TIMEOUT_S)
        if not topics:
            raise GazeboTimeoutError("list topics", TOPIC_LIST_TIMEOUT_S)

        sensors: list[dict[str, Any]] = []
        for topic in topics:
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
                    "active": True,  # present on the graph ⇒ assumed active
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
        Read the latest sample on ``topic`` via a one-shot
        ``gz topic -e -n 1 --json-output``.

        Uses ``--json-output`` (NOT the plain-text echo): the plain-text
        ``gz topic -e`` hangs / mis-decodes on BINARY messages (Imu / LaserScan /
        Image), confirmed live 2026-07-04. JSON output is text-safe and parses
        into a structured per-field dict, so ``typed`` is True (the ``sample`` is
        the message's fields, not an opaque blob). Falls back to a raw-text echo
        (``typed: False``) only if the JSON cannot be parsed. Runs off the
        event-loop thread (subprocess), matching ``get_entity_state``.

        Raises:
            KeyError: if the one-shot read yields nothing (treated as "no sensor
                publishing on this topic").
            WorldPausedError: if nothing was read because the world is paused.
        """
        paused = (await self._require_world(world))["paused"]
        loop = asyncio.get_event_loop()
        sample = await loop.run_in_executor(None, self._gz_snapshot, topic)
        if sample is None:
            if paused:
                raise WorldPausedError()
            # Nothing came back: honestly signal "unknown/no sensor on this topic".
            raise KeyError(topic)
        return sample

    def _gz_snapshot(self, topic: str) -> dict[str, Any] | None:
        """One-shot ``gz topic -e -n 1 --json-output`` read of ``topic``.

        Returns a typed ``{"topic","format":"gz-json","sample":<dict>,"typed":True}``
        on success, a raw-text fallback (``typed:False``) if JSON parsing fails,
        or ``None`` if nothing was read (topic silent / absent).
        """
        import subprocess

        for cli in ("gz", "ign"):
            try:
                result = subprocess.run(
                    [cli, "topic", "-e", "-n", "1", "--json-output", "-t", topic],
                    capture_output=True,
                    text=True,
                    timeout=self.timeout + 2.0,
                )
            except FileNotFoundError:
                continue  # this CLI absent — try the next
            except subprocess.TimeoutExpired:
                self.logger.warning(f"Timeout reading one-shot sample on '{topic}' via {cli}")
                return None
            except Exception as e:  # noqa: BLE001 - best-effort read
                self.logger.warning(f"Error reading '{topic}' via {cli}: {e}")
                continue

            if result.returncode == 0 and result.stdout.strip():
                data = self._parse_last_json_object(result.stdout)
                if data is None:  # non-JSON echo: honest raw fallback
                    return {"topic": topic, "format": "gz-text", "raw": result.stdout,
                            "typed": False}
                return {"topic": topic, "format": "gz-json", "sample": data, "typed": True}
        return None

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
        max_width, max_height = (int(part) for part in resolution.lower().split("x"))
        stats = await self._require_world(world)
        topics = await self._cli(gz_cli.topic_list, timeout=TOPIC_LIST_TIMEOUT_S)
        if not topics:  # a running world always has topics, so the listing failed
            raise GazeboTimeoutError("list topics", TOPIC_LIST_TIMEOUT_S)
        if topic not in topics:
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
            result, messages = await self._step_capture(step, [topic], world)
            message = messages[topic]
            iterations = result["iterations"]
        if message is None:
            raise GazeboTimeoutError(f"capture a camera frame from '{topic}'", 5.0)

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

    # -- gz parameter registry (P2-real): via the `gz param` CLI --------------
    # Harmonic exposes parameters on GZ-TRANSPORT, registry namespace
    # `/world/<w>` (verified live 2026-07-04: `gz param -r /world/<w> -l`; the
    # services are `/world/<w>/{list,get,set,declare}_parameter`, typed with
    # gz.msgs — NOT the previously-guessed `/world/<w>/gz_parameters` +
    # `rcl_interfaces` node, which never existed). We shell out to `gz param`
    # (ign fallback), the same pattern as list_entities/set_physics. Most stock
    # worlds DECLARE NO parameters, so param_list is honestly empty — a system/
    # plugin must declare them. Never fabricate values.

    def _param_registry(self, world: str) -> str:
        return f"/world/{world}"

    async def param_list(self, world: str = "default") -> list[str]:
        """List declared parameters via ``gz param -r /world/<w> -l``.

        Returns the parameter names (``[]`` when the world declares none, which is
        the norm for a stock world — honest empty, never fabricated). ``[]`` also
        on any CLI failure.
        """
        await self._require_world(world)
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(None, self._gz_param_list, world)

    def _gz_param_list(self, world: str) -> list[str]:
        import subprocess

        reg = self._param_registry(world)
        for cli in ("gz", "ign"):
            try:
                result = subprocess.run(
                    [cli, "param", "-r", reg, "-l"],
                    capture_output=True, text=True, timeout=self.timeout + 2.0,
                )
                if result.returncode != 0:
                    continue
                if "No parameters available" in result.stdout:
                    return []
                names: list[str] = []
                for line in result.stdout.splitlines():
                    s = line.strip()
                    # Skip blanks + the "Listing parameters, registry ..." header
                    # + any "[type]"-style annotation lines.
                    if not s or s.lower().startswith("listing parameters") or s.startswith("["):
                        continue
                    names.append(s.split()[0])
                return sorted(names)
            except FileNotFoundError:
                continue
            except subprocess.TimeoutExpired:
                self.logger.warning(f"param_list timeout via {cli} for '{world}'")
                continue
            except Exception as e:  # noqa: BLE001
                self.logger.warning(f"param_list error via {cli}: {e}")
                continue
        return []

    async def param_get(self, name: str, world: str = "default") -> dict[str, Any]:
        """Get one parameter via ``gz param -r /world/<w> -g -n <name>``.

        Raises ``KeyError`` when the parameter is not declared / the CLI reports
        no value (honest "unknown") — the common case on a stock world. On a hit,
        returns ``{"name", "type", "value"}`` parsed best-effort from the CLI
        output (found-value parsing is verified only once a param-declaring world
        is available; the not-found path IS live-verified).
        """
        await self._require_world(world)
        loop = asyncio.get_event_loop()
        result = await loop.run_in_executor(None, self._gz_param_get, name, world)
        if result is None:
            raise KeyError(name)
        return result

    def _gz_param_get(self, name: str, world: str) -> dict[str, Any] | None:
        import subprocess

        reg = self._param_registry(world)
        for cli in ("gz", "ign"):
            try:
                result = subprocess.run(
                    [cli, "param", "-r", reg, "-g", "-n", name],
                    capture_output=True, text=True, timeout=self.timeout + 2.0,
                )
                if result.returncode != 0:
                    return None  # not declared / error -> honest KeyError
                out = result.stdout
                if not out.strip() or "not found" in out.lower() or "no parameter" in out.lower():
                    return None
                # gz param -g output (verified live 2026-07-08):
                #   Parameter type [gz_msgs.Double]
                #   ------------------------------------------------
                #   data: 7.25
                #   ------------------------------------------------
                # The value is the ``data:`` line (NOT splitlines()[-1], which is
                # the trailing ``----`` separator — the old bug). Proto3 text
                # format OMITS ``data:`` for a default/false value, so its absence
                # means the type's default. Type is on the ``Parameter type [..]``
                # line.
                gz_type: str | None = None
                data_val: str | None = None
                for line in out.splitlines():
                    s = line.strip()
                    if s.startswith("Parameter type ["):
                        gz_type = s[len("Parameter type ["):].rstrip("]")
                    elif s.startswith("data:"):
                        data_val = s[len("data:"):].strip()
                if gz_type is None:
                    return None  # not a recognizable param response
                return {
                    "name": name,
                    "type": gz_type,
                    "value": self._decode_param_value(gz_type, data_val),
                }
            except FileNotFoundError:
                continue
            except subprocess.TimeoutExpired:
                self.logger.warning(f"param_get timeout via {cli} for '{name}'")
                return None
            except Exception as e:  # noqa: BLE001
                self.logger.warning(f"param_get error via {cli}: {e}")
                return None
        return None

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
        loop = asyncio.get_event_loop()
        return await loop.run_in_executor(
            None, self._gz_param_set, name, gz_type, gz_msg, world
        )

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

    def _gz_param_set(self, name: str, gz_type: str, gz_val: str, world: str) -> bool:
        import subprocess

        reg = self._param_registry(world)
        for cli in ("gz", "ign"):
            try:
                result = subprocess.run(
                    [cli, "param", "-r", reg, "-s", "-n", name, "-t", gz_type, "-m", gz_val],
                    capture_output=True, text=True, timeout=self.timeout + 2.0,
                )
                combined = (result.stdout + result.stderr).lower()
                # An undeclared parameter prints both "Failed to set parameter"
                # and "successfully set".
                if "failed to set" in combined:
                    return False
                if result.returncode != 0 or "could not" in combined or "error" in combined:
                    continue
                # Positive confirmation from the CLI ("Parameter successfully set!").
                return "successfully set" in combined
            except FileNotFoundError:
                continue
            except subprocess.TimeoutExpired:
                self.logger.warning(f"param_set timeout via {cli} for '{name}'")
                return False
            except Exception as e:  # noqa: BLE001
                self.logger.warning(f"param_set error via {cli}: {e}")
                return False
        return False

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
