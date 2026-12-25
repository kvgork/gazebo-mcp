"""
Honesty gate for the legacy tools.

Several legacy tools never talk to a simulator and return made-up data. On a real
backend they must say so; on the mock backend their results are labelled.
"""

import functools
from collections.abc import Callable

from gazebo_mcp.tools._bridge_helper import backend_is_mock
from gazebo_mcp.utils import OperationResult

# Module name -> names of the functions gated by ``mock_only``.
GATED: dict[str, list[str]] = {}


def label_mock(result: OperationResult) -> OperationResult:
    """Mark a successful dict payload as mock data.

    A tool's own ``backend`` value (``start_slam``: the SLAM package) is kept;
    ``mock`` is always set.
    """
    if result is not None and result.success and isinstance(result.data, dict):
        # New dict: some payloads are module-level caches.
        result.data = {"backend": "mock", **result.data, "mock": True}
    return result


def label_on_mock(fn: Callable[..., OperationResult]) -> Callable[..., OperationResult]:
    """Label every successful result of ``fn`` while the backend is mock.

    For tools that do real work on a real backend. It covers both of their branches:
    on the mock backend the "real" branch runs too, against the mock adapter.
    """

    @functools.wraps(fn)
    def wrapper(*args, **kwargs) -> OperationResult:
        result = fn(*args, **kwargs)
        return label_mock(result) if backend_is_mock() else result

    return wrapper


def mock_only(reason: str) -> Callable:
    """Gate a tool whose only implementation invents its result.

    On a real backend the body never runs and ``NOT_IMPLEMENTED`` is returned.
    """

    def decorator(fn: Callable[..., OperationResult]) -> Callable[..., OperationResult]:
        GATED.setdefault(fn.__module__, []).append(fn.__name__)
        labelled = label_on_mock(fn)

        @functools.wraps(fn)
        def wrapper(*args, **kwargs) -> OperationResult:
            if not backend_is_mock():
                return OperationResult(
                    success=False,
                    error=f"{fn.__name__} is not implemented for a real Gazebo backend: {reason}",
                    error_code="NOT_IMPLEMENTED",
                    suggestions=[
                        reason,
                        "Set GAZEBO_BACKEND=mock only if simulated data is what you want",
                    ],
                )
            return labelled(*args, **kwargs)

        return wrapper

    return decorator


def unavailable(fn_name: str) -> OperationResult | None:
    """Result for a "bridge unavailable" branch.

    ``None`` on the mock backend (the caller keeps its fallback); a
    ``GAZEBO_NOT_RUNNING`` failure on a real backend.
    """
    if backend_is_mock():
        return None
    return OperationResult(
        success=False,
        error=f"{fn_name}: no Gazebo connection, nothing was read or changed",
        error_code="GAZEBO_NOT_RUNNING",
        suggestions=[
            "Start Gazebo (world_start, or 'gz sim' with the ros_gz bridge)",
            "Set GAZEBO_BACKEND=mock only if simulated data is what you want",
        ],
    )
