"""
Gazebo MCP Utilities.

Common utilities for Gazebo MCP server:
- OperationResult: Standardized response format
- Error codes and helpers
- Exceptions: Structured exception hierarchy
- Type definitions
"""

from .actuation_bounds import (
    BoundsConfig,
    PersistentWrenchRegistry,
    RateLimiter,
    enforce_joint,
    enforce_wrench,
)
from .exceptions import (
    ActuationBoundsExceeded,
    GazeboError,
    GazeboMCPError,
    GazeboNotRunningError,
    GazeboTimeoutError,
    InvalidParameterError,
    MissingParameterError,
    ModelAlreadyExistsError,
    ModelDeleteError,
    ModelError,
    ModelNotFoundError,
    ModelSpawnError,
    OperationTimeoutError,
    ParameterError,
    ROS2ConnectionLostError,
    ROS2Error,
    ROS2NodeError,
    ROS2NotConnectedError,
    ROS2ServiceError,
    ROS2TopicError,
    SensorDataUnavailableError,
    SensorError,
    SensorNotFoundError,
    SensorTypeInvalidError,
    SimulationError,
    WorldError,
    WorldInvalidError,
    WorldLoadError,
    WorldSaveError,
)
from .operation_result import (
    ErrorCodes,
    OperationResult,
    error_result,
    gazebo_not_running_error,
    invalid_parameter_error,
    model_not_found_error,
    operation_timeout_error,
    ros2_not_connected_error,
    success_result,
)
from .token_estimates import TokenEstimates

__all__ = [
    # TokenEstimates
    "TokenEstimates",
    # OperationResult
    "OperationResult",
    "ErrorCodes",
    "success_result",
    "error_result",
    "model_not_found_error",
    "ros2_not_connected_error",
    "gazebo_not_running_error",
    "invalid_parameter_error",
    "operation_timeout_error",
    # Actuation bounds (P5 safety-critical backstop)
    "BoundsConfig",
    "enforce_wrench",
    "enforce_joint",
    "PersistentWrenchRegistry",
    "RateLimiter",
    # Exceptions
    "GazeboMCPError",
    "ActuationBoundsExceeded",
    "ROS2Error",
    "ROS2NotConnectedError",
    "ROS2ConnectionLostError",
    "ROS2NodeError",
    "ROS2TopicError",
    "ROS2ServiceError",
    "GazeboError",
    "GazeboNotRunningError",
    "GazeboTimeoutError",
    "SimulationError",
    "ModelError",
    "ModelNotFoundError",
    "ModelSpawnError",
    "ModelDeleteError",
    "ModelAlreadyExistsError",
    "SensorError",
    "SensorNotFoundError",
    "SensorDataUnavailableError",
    "SensorTypeInvalidError",
    "WorldError",
    "WorldLoadError",
    "WorldSaveError",
    "WorldInvalidError",
    "ParameterError",
    "InvalidParameterError",
    "MissingParameterError",
    "OperationTimeoutError",
]
