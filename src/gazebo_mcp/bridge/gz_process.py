"""Start and stop the one Gazebo this server manages.

Gazebo (and its ``parameter_bridge``) run under
:mod:`gazebo_mcp.bridge.gz_supervisor`, whose stdin pipe we hold, so they are
stopped when this process goes away for any reason.

``gz_cli`` is imported only when a default probe is actually used.
"""

from __future__ import annotations

import glob
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import xml.etree.ElementTree as ET
from collections.abc import Callable
from dataclasses import dataclass, field

READY_POLL_S = 0.25
BRIDGE_SETTLE_S = 1.0
_LOG_TAIL_LINES = 20

# Run by path: ``-m`` would import the whole bridge package first.
_SUPERVISOR_PATH = os.path.join(os.path.dirname(os.path.abspath(__file__)), "gz_supervisor.py")

# system name -> (plugin filename slug, what its absence disables)
_SYSTEMS = {
    "Physics": ("physics", "nothing moves; world_step has no effect"),
    "UserCommands": (
        "user-commands",
        "scene_spawn, scene_remove, scene_set_state, world_run_batch set_states",
    ),
    "SceneBroadcaster": (
        "scene-broadcaster",
        "scene_list_models, scene_get_state, world_step_observe states",
    ),
    "Contact": ("contact", "scene_get_contacts, include_contacts"),
    "Sensors": ("sensors", "sensor_camera_image and rendered sensors"),
    "ApplyLinkWrench": ("apply-link-wrench", "actuate_wrench"),
}
# gz adds these itself to a world that declares no plugin at all.
_DEFAULT_SYSTEMS = ("Physics", "UserCommands", "SceneBroadcaster")


@dataclass
class GzWorldHandle:
    world: str
    pid: int
    pgid: int
    sdf_path: str | None
    record_path: str | None
    playback_path: str | None
    bridge_pid: int | None
    paused: bool
    ready_after_s: float
    warnings: list[str] = field(default_factory=list)


class GzStartError(Exception):
    """Gazebo was not started. ``code`` says why."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


# -- SDF ---------------------------------------------------------------------


def _world_element(path: str) -> ET.Element:
    try:
        root = ET.parse(path).getroot()
    except ET.ParseError as exc:
        raise ValueError(f"malformed XML in {path}: {exc}") from exc
    world = root if root.tag == "world" else root.find("world")
    if world is None:
        raise ValueError(f"no <world> in {path}")
    return world


def world_name_from_sdf(path: str) -> str:
    name = _world_element(path).get("name")
    if not name:
        raise ValueError(f"no <world name=...> in {path}")
    return name


def _quaternion(roll: float, pitch: float, yaw: float) -> list[float]:
    cr, sr = math.cos(roll / 2), math.sin(roll / 2)
    cp, sp = math.cos(pitch / 2), math.sin(pitch / 2)
    cy, sy = math.cos(yaw / 2), math.sin(yaw / 2)
    return [
        sr * cp * cy - cr * sp * sy,
        cr * sp * cy + sr * cp * sy,
        cr * cp * sy - sr * sp * cy,
        cr * cp * cy + sr * sp * sy,
    ]


def _parse_pose(pose: ET.Element | None) -> dict:
    values = [float(v) for v in (pose.text or "").split()] if pose is not None else []
    if not values:
        return {"position": [0.0, 0.0, 0.0], "orientation": [0.0, 0.0, 0.0, 1.0]}
    if pose.get("rotation_format") == "quat_xyzw" and len(values) == 7:
        return {"position": values[:3], "orientation": values[3:]}
    if len(values) != 6:
        raise ValueError(f"bad <pose>: {pose.text!r}")
    angles = values[3:]
    if pose.get("degrees", "").lower() in ("true", "1"):
        angles = [math.radians(a) for a in angles]
    return {"position": values[:3], "orientation": _quaternion(*angles)}


def initial_models_from_sdf(path: str) -> dict[str, dict]:
    """Top-level ``<model>`` elements and their poses (``<include>`` is not expanded)."""
    return {
        model.get("name"): _parse_pose(model.find("pose"))
        for model in _world_element(path).findall("model")
        if model.get("name")
    }


def missing_systems(path: str) -> dict[str, str]:
    """World plugins the world lacks, mapped to what each absence disables."""
    plugins = _world_element(path).findall("plugin")
    values = [p.get(key, "") for p in plugins for key in ("filename", "name")]
    missing = {}
    for system, (slug, effect) in _SYSTEMS.items():
        if not plugins and system in _DEFAULT_SYSTEMS:
            continue
        pattern = re.compile(rf"(?:gz-sim|ignition-gazebo)\d*-{slug}-system|systems::{system}$")
        if not any(pattern.search(value) for value in values):
            missing[system] = effect
    return missing


# -- Environment and command -------------------------------------------------


def transport_log_sql_path() -> str | None:
    """Directory holding the gz-transport log schema; without it recordings are empty."""
    for prefix in (os.environ.get("CONDA_PREFIX"), sys.prefix):
        if not prefix:
            continue
        pattern = os.path.join(glob.escape(prefix), "share", "gz", "gz-transport*", "sql")
        found = sorted(p for p in glob.glob(pattern) if os.path.isdir(p))
        if found:
            return found[-1]
    return None


def parameter_bridge_bin() -> str | None:
    prefixes = [os.environ.get("CONDA_PREFIX", "")]
    prefixes += os.environ.get("AMENT_PREFIX_PATH", "").split(os.pathsep)
    for prefix in filter(None, prefixes):
        candidate = os.path.join(prefix, "lib", "ros_gz_bridge", "parameter_bridge")
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def build_gz_command(
    sdf_path: str | None,
    *,
    paused: bool,
    record_path: str | None,
    playback_path: str | None,
    headless_rendering: bool,
) -> list[str]:
    if (sdf_path is None) == (playback_path is None):
        raise ValueError("exactly one of sdf_path and playback_path is required")
    command = [shutil.which("gz") or "gz", "sim", "-s"]
    if not paused:
        command.append("-r")
    if headless_rendering:
        command += ["--headless-rendering", "--render-engine-api-backend", "egl"]
    if record_path is not None:
        command += ["--record-path", record_path]
    if playback_path is not None:
        command += ["--playback", playback_path]
    if sdf_path is not None:
        command.append(sdf_path)
    return command


def bridge_args(world: str) -> list[str]:
    return [
        f"/world/{world}/create@ros_gz_interfaces/srv/SpawnEntity",
        f"/world/{world}/remove@ros_gz_interfaces/srv/DeleteEntity",
        f"/world/{world}/set_pose@ros_gz_interfaces/srv/SetEntityPose",
    ]


# -- Process handling --------------------------------------------------------


@dataclass
class _Supervised:
    process: subprocess.Popen  # the supervisor; its pid is also the pgid
    log_path: str


def _spawn(command: list[str], env: dict[str, str]) -> _Supervised:
    fd, log_path = tempfile.mkstemp(prefix="gz_mcp_", suffix=".log")
    os.close(fd)
    try:
        # The supervisor's own errors go to the log, so a failed start has a cause.
        with open(log_path, "ab") as log:
            process = subprocess.Popen(
                [sys.executable, "-I", _SUPERVISOR_PATH, "--log", log_path, "--", *command],
                stdin=subprocess.PIPE,
                stdout=subprocess.DEVNULL,
                stderr=log,
                start_new_session=True,
                env=env,
            )
    except (FileNotFoundError, PermissionError) as exc:
        _unlink(log_path)
        raise GzStartError("WORLD_START_FAILED", f"cannot start the supervisor: {exc}") from exc
    return _Supervised(process, log_path)


def _kill_group(pgid: int) -> bool:
    """SIGKILL what is left of a supervisor's group. True if anything was there."""
    try:
        os.killpg(pgid, 0)
        os.killpg(pgid, signal.SIGKILL)
    except (ProcessLookupError, PermissionError):
        return False
    return True


def _shutdown(children: list[_Supervised], timeout: float) -> bool:
    """Close every pipe, then wait; kill what remains. True if a kill was needed."""
    for child in children:
        try:
            child.process.stdin.close()
        except OSError:
            pass
    deadline = time.monotonic() + timeout
    forced = False
    for child in children:
        try:
            child.process.wait(max(0.0, deadline - time.monotonic()))
        except subprocess.TimeoutExpired:
            pass
        forced |= _kill_group(child.process.pid)
        # -SIGKILL: the supervisor itself had to escalate to the last resort.
        forced |= child.process.wait(timeout=5) == -signal.SIGKILL
    return forced


def _log_tail(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as log:
            return "".join(log.readlines()[-_LOG_TAIL_LINES:]).strip()
    except OSError:
        return ""


def _unlink(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def _default_ready_probe(world: str) -> bool:
    from gazebo_mcp.bridge import gz_cli

    return gz_cli.world_stats(world) is not None


def _default_live_worlds() -> list[str]:
    from gazebo_mcp.bridge import gz_cli

    return gz_cli.list_worlds()


def _default_gz_bin() -> str | None:
    from gazebo_mcp.bridge import gz_cli

    return gz_cli.gz_bin()


class GzProcessManager:
    """Owns at most one running world."""

    def __init__(
        self,
        command_builder: Callable[..., list[str]] = build_gz_command,
        ready_probe: Callable[[str], bool] | None = None,
        live_worlds: Callable[[], list[str]] | None = None,
        gz_bin: Callable[[], str | None] | None = None,
        bridge_bin: Callable[[], str | None] = parameter_bridge_bin,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
    ):
        self._command_builder = command_builder
        self._ready_probe = ready_probe or _default_ready_probe
        self._live_worlds = live_worlds or _default_live_worlds
        self._gz_bin = gz_bin or _default_gz_bin
        self._bridge_bin = bridge_bin
        self._clock = clock
        self._sleep = sleep
        self._lock = threading.Lock()
        self._handle: GzWorldHandle | None = None
        self._gz: _Supervised | None = None
        self._bridge: _Supervised | None = None

    @property
    def handle(self) -> GzWorldHandle | None:
        # Never block here: a start() in progress can hold the lock for a long time.
        if self._lock.acquire(blocking=False):
            try:
                self._forget_if_exited()
            finally:
                self._lock.release()
        return self._handle

    def is_managed(self, world: str) -> bool:
        handle = self.handle
        return handle is not None and handle.world == world

    def _forget_if_exited(self) -> None:
        if self._gz is not None and self._gz.process.poll() is not None:
            # A supervisor that was killed could not clean up its group.
            _kill_group(self._gz.process.pid)
            self._gz = None
            self._handle = None

    def start(
        self,
        sdf_path: str | None,
        *,
        paused: bool = False,
        record_path: str | None = None,
        playback_path: str | None = None,
        with_ros_bridge: bool = True,
        headless_rendering: bool = True,
        ready_timeout: float = 30.0,
    ) -> GzWorldHandle:
        with self._lock:
            self._forget_if_exited()
            if self._handle is not None:
                raise GzStartError(
                    "WORLD_ALREADY_RUNNING",
                    f"this server already runs world {self._handle.world!r}; stop it first",
                )
            self._stop_bridge()
            if self._gz_bin() is None:
                raise GzStartError("GZ_CLI_NOT_FOUND", "the gz command is not on PATH")
            command = self._command_builder(
                sdf_path,
                paused=paused,
                record_path=record_path,
                playback_path=playback_path,
                headless_rendering=headless_rendering,
            )
            try:
                world = "default" if playback_path is not None else world_name_from_sdf(sdf_path)
            except (OSError, ValueError) as exc:
                raise GzStartError("WORLD_START_FAILED", str(exc)) from exc
            if world in self._live_worlds():
                raise GzStartError(
                    "WORLD_ALREADY_RUNNING",
                    f"{world!r}: a world of this name is already running and is not managed "
                    "by this server",
                )

            env = os.environ.copy()
            warnings: list[str] = []
            if record_path is not None or playback_path is not None:
                sql = transport_log_sql_path()
                if sql:
                    env["GZ_TRANSPORT_LOG_SQL_PATH"] = sql
                else:
                    warnings.append(
                        "gz-transport log schema not found; the recording may be empty or unreadable"
                    )

            began = self._clock()
            gz = _spawn(command, env)
            try:
                self._wait_ready(gz, world, ready_timeout)
                ready_after = self._clock() - began
                bridge_pid = self._start_bridge(world, env, warnings) if with_ros_bridge else None
            except BaseException:
                self._stop_bridge()
                _shutdown([gz], 12.0)
                _unlink(gz.log_path)
                raise

            self._gz = gz
            self._handle = GzWorldHandle(
                world=world,
                pid=gz.process.pid,
                pgid=gz.process.pid,
                sdf_path=sdf_path,
                record_path=record_path,
                playback_path=playback_path,
                bridge_pid=bridge_pid,
                paused=paused,
                ready_after_s=ready_after,
                warnings=warnings,
            )
            return self._handle

    def _wait_ready(self, gz: _Supervised, world: str, ready_timeout: float) -> None:
        deadline = self._clock() + ready_timeout
        while True:
            code = gz.process.poll()
            if code is not None:
                reason = f"Gazebo exited with code {code} before it was ready"
                break
            if self._ready_probe(world):
                return
            if self._clock() >= deadline:
                reason = f"world {world!r} was not ready after {ready_timeout:g} s"
                break
            self._sleep(READY_POLL_S)
        tail = _log_tail(gz.log_path)
        raise GzStartError("WORLD_START_FAILED", f"{reason}\n{tail}" if tail else reason)

    def _start_bridge(self, world: str, env: dict[str, str], warnings: list[str]) -> int | None:
        consequence = "scene_spawn, scene_remove and scene_set_state will return ROS_BRIDGE_UNAVAILABLE"
        binary = self._bridge_bin()
        if binary is None:
            warnings.append(f"parameter_bridge not found; {consequence}")
            return None
        try:
            bridge = _spawn([binary, *bridge_args(world)], env)
        except GzStartError:
            warnings.append(f"parameter_bridge could not be started; {consequence}")
            return None
        self._bridge = bridge
        self._sleep(BRIDGE_SETTLE_S)
        if bridge.process.poll() is not None:
            self._stop_bridge()
            warnings.append(f"parameter_bridge exited; {consequence}")
            return None
        return bridge.process.pid

    def _stop_bridge(self) -> None:
        if self._bridge is not None:
            _shutdown([self._bridge], 12.0)
            _unlink(self._bridge.log_path)
            self._bridge = None

    def stop(self, timeout: float = 12.0) -> dict:
        with self._lock:
            self._forget_if_exited()
            handle = self._handle
            if handle is None:
                self._stop_bridge()
                return {
                    "stopped": False,
                    "world": None,
                    "forced": False,
                    "record_path": None,
                    "tlog_bytes": None,
                }
            children = [c for c in (self._bridge, self._gz) if c is not None]
            forced = _shutdown(children, timeout)
            if not forced:
                for child in children:
                    _unlink(child.log_path)
            self._gz = self._bridge = self._handle = None

            tlog_bytes = None
            if handle.record_path is not None:
                try:
                    tlog_bytes = os.path.getsize(os.path.join(handle.record_path, "state.tlog"))
                except OSError:
                    tlog_bytes = 0
            return {
                "stopped": True,
                "world": handle.world,
                "forced": forced,
                "record_path": handle.record_path,
                "tlog_bytes": tlog_bytes,
            }


_manager: GzProcessManager | None = None
_manager_lock = threading.Lock()


def get_process_manager() -> GzProcessManager:
    global _manager
    with _manager_lock:
        if _manager is None:
            _manager = GzProcessManager()
        return _manager


def reset_process_manager() -> None:
    """Stop the managed world, if any, and drop the singleton."""
    global _manager
    with _manager_lock:
        manager, _manager = _manager, None
    if manager is not None:
        manager.stop()
