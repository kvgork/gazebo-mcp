"""Gazebo backend adapters.

Names resolve lazily (PEP 562): the Classic and Modern adapters import ROS2
message packages at module top, which mock mode must not need.
"""

from importlib import import_module

__all__ = ['ClassicGazeboAdapter', 'ModernGazeboAdapter', 'MockGazeboAdapter']

_MODULES = {
    'ClassicGazeboAdapter': '.classic_adapter',
    'ModernGazeboAdapter': '.modern_adapter',
    'MockGazeboAdapter': '.mock_adapter',
}


def __getattr__(name: str):
    if name not in _MODULES:
        raise AttributeError(f"module {__name__!r} has no attribute {name!r}")
    return getattr(import_module(_MODULES[name], __name__), name)
