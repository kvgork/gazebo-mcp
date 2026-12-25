"""
Gazebo adapter factory.

Creates appropriate Gazebo adapter based on configuration.
"""

from .adapters.mock_adapter import MockGazeboAdapter
from .config import GazeboBackend, GazeboConfig
from .detection import GazeboDetector
from .gazebo_interface import GazeboInterface


class GazeboAdapterFactory:
    """
    Factory for creating appropriate Gazebo adapter.

    Encapsulates adapter creation logic and backend selection.
    """

    def __init__(self, node, config: GazeboConfig):
        """
        Initialize factory.

        Args:
            node: ROS2 node for adapter creation
            config: Gazebo configuration
        """
        self.node = node
        self.config = config
        self.detector = GazeboDetector(node)

    def _log(self, message: str) -> None:
        """Log via the ROS node if present; no-op when node is None (e.g. MOCK)."""
        if self.node is not None:
            self.node.get_logger().info(message)

    def create_adapter(self) -> GazeboInterface:
        """
        Create appropriate Gazebo adapter.

        Logic:
        1. If backend explicitly set in config, use that
        2. If AUTO, detect running Gazebo version
        3. Create corresponding adapter
        4. Return via GazeboInterface (polymorphism)

        Returns:
            GazeboInterface implementation (Classic or Modern)

        Raises:
            RuntimeError: If auto-detection fails
            NotImplementedError: If Modern selected but not implemented yet
        """
        # Determine backend
        if self.config.backend == GazeboBackend.AUTO:
            backend = self.detector.detect()
            self._log(f"Auto-detected Gazebo backend: {backend.value}")
        else:
            backend = self.config.backend
            self._log(f"Using configured backend: {backend.value}")

        # Create adapter
        if backend == GazeboBackend.CLASSIC:
            # Lazy import: needs ROS2 message packages, absent in mock-only installs.
            from .adapters.classic_adapter import ClassicGazeboAdapter

            return ClassicGazeboAdapter(
                self.node,
                timeout=self.config.timeout
            )
        elif backend == GazeboBackend.MODERN:
            from .adapters.modern_adapter import ModernGazeboAdapter

            return ModernGazeboAdapter(
                self.node,
                default_world=self.config.world_name,
                timeout=self.config.timeout
            )
        elif backend == GazeboBackend.MOCK:
            return MockGazeboAdapter(
                self.node,
                default_world=self.config.world_name,
                timeout=self.config.timeout
            )
        elif backend == GazeboBackend.SIM_INTERFACES:
            # REP-2018 simulation_interfaces client (ros_gz_sim gzserver component).
            # Lazy import: sim_interfaces_adapter imports geometry_msgs /
            # simulation_interfaces at module top, which exist only in the sim/full
            # envs. A top-level import here would break `-e dev` (mock/CI), where
            # those ROS packages are absent — so import it only on this branch.
            import os

            from .adapters.sim_interfaces_adapter import SimInterfacesAdapter
            return SimInterfacesAdapter(
                self.node,
                service_ns=os.getenv("GAZEBO_SIM_INTERFACES_NS", "/gz_server"),
                default_world=self.config.world_name,
                timeout=self.config.timeout,
            )
        else:
            raise ValueError(f"Unknown backend: {backend}")
