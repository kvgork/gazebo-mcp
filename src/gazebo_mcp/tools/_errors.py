"""
The one error mapper of the lean tools.

A typed error keeps its own code and suggestions, so callers can tell a stopped
Gazebo from a missing bridge or a wrong world name.
"""

from gazebo_mcp.bridge.gz_cli import MAX_STEPS
from gazebo_mcp.utils import OperationResult
from gazebo_mcp.utils.exceptions import (
    GazeboMCPError,
    StepIncompleteError,
    WorldNotFoundError,
)


def too_many_steps(steps: int) -> OperationResult | None:
    """The refusal of a step count above ``MAX_STEPS``, else ``None``."""
    if steps <= MAX_STEPS:
        return None
    return OperationResult(
        success=False,
        error=f"steps must be at most {MAX_STEPS}, got {steps}",
        error_code="INVALID_ARGUMENT",
        suggestions=["Step in several smaller requests; nothing was stepped"],
    )


def fail(e: Exception, default_code: str, **data) -> OperationResult:
    """Failed ``OperationResult`` for ``e``; ``data`` is attached to the payload."""
    if isinstance(e, GazeboMCPError):
        message, code, suggestions = e.message, e.error_code, list(e.suggestions)
    elif isinstance(e, NotImplementedError):
        message = str(e) or "Not implemented for this Gazebo backend"
        code, suggestions = "NOT_IMPLEMENTED", ["Use the modern Gazebo backend"]
    else:
        message = str(e) or type(e).__name__
        code, suggestions = default_code, ["Check the server log for details"]

    if isinstance(e, WorldNotFoundError):
        data["available_worlds"] = e.available_worlds
    if isinstance(e, StepIncompleteError):
        data["iterations_reached"] = e.iterations_reached

    return OperationResult(
        success=False,
        data=data or None,
        error=message,
        error_code=code,
        suggestions=suggestions,
    )
