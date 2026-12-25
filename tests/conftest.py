"""
Pytest configuration and fixtures for Gazebo MCP tests.

Provides common fixtures for testing with/without Gazebo and ROS2.
"""

import importlib
import importlib.util
import os
import shlex
import shutil
import subprocess
import tempfile
from pathlib import Path

import pytest


def pytest_addoption(parser):
    """Add custom command-line options."""
    parser.addoption(
        "--with-gazebo",
        action="store_true",
        default=False,
        help="Run tests that require Gazebo to be running",
    )
    parser.addoption(
        "--with-ros2",
        action="store_true",
        default=False,
        help="Run tests that require ROS2 to be sourced",
    )


def pytest_configure(config):
    """Configure pytest."""
    config.addinivalue_line("markers", "gazebo: mark test as requiring Gazebo")
    config.addinivalue_line("markers", "ros2: mark test as requiring ROS2")
    config.addinivalue_line("markers", "slow: mark test as slow")


def pytest_collection_modifyitems(config, items):
    """Skip tests based on markers."""
    skip_gazebo = pytest.mark.skip(reason="need --with-gazebo option to run")
    skip_ros2 = pytest.mark.skip(reason="need --with-ros2 option to run")

    for item in items:
        if "gazebo" in item.keywords and not config.getoption("--with-gazebo"):
            item.add_marker(skip_gazebo)
        if "ros2" in item.keywords and not config.getoption("--with-ros2"):
            item.add_marker(skip_ros2)


@pytest.fixture
def gazebo_available():
    """True only if a LIVE Gazebo with the ros_gz bridge is reachable — i.e. the
    ``/world/default/create`` ROS service is present.

    ``import rclpy`` alone is NOT sufficient (it is importable in ``-e full``
    with no simulator running): the legacy tests using this fixture drive the
    bridge against an EXTERNALLY-launched gz + ros_gz bridge on world 'default',
    so they must SKIP (not fail) when none is up. The newer self-bring-up
    ``@pytest.mark.gazebo`` tests (test_p0b_real / test_p2_real_* /
    test_p4_real_*) manage their own gz and do NOT use this fixture."""
    try:
        import rclpy  # noqa: F401
    except (ImportError, ModuleNotFoundError):
        return False
    import shutil
    import subprocess

    if shutil.which("ros2") is None:
        return False
    try:
        r = subprocess.run(
            ["ros2", "service", "list"], capture_output=True, text=True, timeout=10
        )
    except Exception:  # noqa: BLE001 - discovery failure -> treat as unavailable
        return False
    return "/world/default/create" in r.stdout


@pytest.fixture
def ros2_available():
    """Check if ROS2 is available (without importing rclpy at module level)."""
    return importlib.util.find_spec("rclpy") is not None


_REAL_BRIDGE_TEST = "test_get_bridge_connection_failure"


def _optional_module(name):
    """Import ``name`` if it exists, else None."""
    if importlib.util.find_spec(name) is None:
        return None
    return importlib.import_module(name)


def _real_gz(args, kwargs) -> str | None:
    """The command line if it would run a real ``gz``/``ign``, else ``None``.

    A program under the temp directory is a test's fake child and may run.
    """
    command = kwargs.get("args", args[0] if args else None)
    if command is None:
        return None
    if isinstance(command, (str, bytes, os.PathLike)):
        line = os.fsdecode(command)
        argv = shlex.split(line) if kwargs.get("shell") else [line]
    else:
        argv = [os.fsdecode(part) for part in command]
    program = os.fsdecode(kwargs.get("executable") or (argv[0] if argv else ""))
    if os.path.basename(program) not in ("gz", "ign"):
        return None
    if os.path.dirname(program) and not os.path.exists(program):
        return None  # nothing there to run
    env = kwargs.get("env") or os.environ
    found = shutil.which(program, path=env.get("PATH"))
    temp = Path(tempfile.gettempdir()).resolve()
    if found and Path(found).resolve().is_relative_to(temp):
        return None
    return " ".join(argv)


@pytest.fixture
def gz_guard(monkeypatch):
    """Fail on a direct ``gz``/``ign`` subprocess; yields the blocked commands.

    ``subprocess.run`` and asyncio's subprocesses all go through ``Popen``.
    """
    blocked: list[str] = []
    original = subprocess.Popen.__init__

    def guarded(self, *args, **kwargs):
        line = _real_gz(args, kwargs)
        if line is not None:
            blocked.append(line)
            # Not an ``Exception``, so the code under test cannot swallow it.
            pytest.fail(f"mock test tried to run a real Gazebo command: {line}")
        original(self, *args, **kwargs)

    monkeypatch.setattr(subprocess.Popen, "__init__", guarded)
    yield blocked
    # Also catches a call made where the failure could not reach the test.
    if blocked:
        pytest.fail(f"mock test tried to run real Gazebo commands: {blocked}")


@pytest.fixture(autouse=True)
def _force_mock_backend(request, monkeypatch):
    """Keep every non-gazebo test on the mock backend, away from any real gz."""
    if request.node.get_closest_marker("gazebo") or request.node.name == _REAL_BRIDGE_TEST:
        yield
        return

    from gazebo_mcp.tools import _bridge_helper

    request.getfixturevalue("gz_guard")
    monkeypatch.setenv("GAZEBO_BACKEND", "mock")
    for name in ("GAZEBO_LEGACY_TOOLS", "GAZEBO_SIM_TOOLS", "GAZEBO_MCP_ALLOW_LIFECYCLE"):
        monkeypatch.delenv(name, raising=False)

    saved_bridge = _bridge_helper._bridge_node
    saved_manager = _bridge_helper._connection_manager
    _bridge_helper._bridge_node = None
    _bridge_helper._connection_manager = None

    gz_cli = _optional_module("gazebo_mcp.bridge.gz_cli")
    if gz_cli is not None:
        monkeypatch.setattr(gz_cli, "gz_bin", lambda: None)

    try:
        yield
    finally:
        created = _bridge_helper._bridge_node
        try:
            if created is not None:
                created.destroy()
            gz_process = _optional_module("gazebo_mcp.bridge.gz_process")
            if gz_process is not None:
                gz_process.reset_process_manager()
        finally:
            _bridge_helper._bridge_node = saved_bridge
            _bridge_helper._connection_manager = saved_manager
