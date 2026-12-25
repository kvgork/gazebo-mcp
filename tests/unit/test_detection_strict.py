"""
GazeboDetector with no live Gazebo.

``auto`` never yields the mock backend: it would serve invented data behind a
real-looking API. ``GAZEBO_STRICT_BACKEND`` is accepted and ignored. No live
Gazebo is needed (a stub node reports zero services).
"""

import pytest

from gazebo_mcp.bridge.detection import GazeboDetector
from gazebo_mcp.utils.exceptions import GazeboNotRunningError


class _Logger:
    def info(self, *a, **k): ...
    def warn(self, *a, **k): ...
    def debug(self, *a, **k): ...


class _NoGazeboNode:
    """A ROS node stub that advertises no services (i.e. no live Gazebo)."""

    def get_service_names_and_types(self):
        return []

    def get_logger(self):
        return _Logger()


@pytest.fixture
def no_gazebo_detector(monkeypatch):
    """A detector whose service AND process checks all report 'no Gazebo', so the
    fallback/gate logic is exercised hermetically — independent of any real
    ``gz sim`` process that may be running on the host (e.g. a leftover from a
    live test)."""
    monkeypatch.setattr(GazeboDetector, "_check_modern_process", lambda self: False)
    monkeypatch.setattr(GazeboDetector, "_check_classic_process", lambda self: False)
    return GazeboDetector(_NoGazeboNode())


def test_no_gazebo_raises_with_variable_off(monkeypatch, no_gazebo_detector):
    monkeypatch.setenv("GAZEBO_STRICT_BACKEND", "0")
    with pytest.raises(GazeboNotRunningError):
        no_gazebo_detector.detect()


def test_no_gazebo_raises_with_variable_unset(monkeypatch, no_gazebo_detector):
    monkeypatch.delenv("GAZEBO_STRICT_BACKEND", raising=False)
    with pytest.raises(GazeboNotRunningError, match="GAZEBO_BACKEND=mock"):
        no_gazebo_detector.detect()


@pytest.mark.parametrize("val", ["1", "true", "yes"])
def test_strict_gate_hard_fails(monkeypatch, no_gazebo_detector, val):
    monkeypatch.setenv("GAZEBO_STRICT_BACKEND", val)
    with pytest.raises(GazeboNotRunningError):
        no_gazebo_detector.detect()
