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
import socket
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
_LOG_ERROR_LINES = 10
_LOG_ERROR = re.compile(r"\[Err\]|\[error\]|Error Code \d|Unable to (find|download)", re.IGNORECASE)
_ANSI = re.compile(r"\x1b\[[0-9;]*m")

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


def _exited(process: subprocess.Popen) -> bool:
    """Whether ``process`` has ended, without reaping it.

    Until it is reaped its pid, which is also its group id, cannot be given to
    another process.
    """
    if process.returncode is not None:
        return True
    try:
        return os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT) is not None
    except ChildProcessError:
        return True


def _group_alive(pgid: int) -> bool:
    """Whether a process that is not a zombie is left in the group."""
    try:
        entries = os.listdir("/proc")
    except OSError:
        return True
    for entry in entries:
        if not entry.isdigit():
            continue
        try:
            with open(f"/proc/{entry}/stat", "rb") as stat:
                # "pid (comm) state ppid pgrp ..."; comm may contain spaces.
                fields = stat.read().rsplit(b")", 1)[1].split()
        except (OSError, IndexError):
            continue
        if int(fields[2]) == pgid and fields[0] not in (b"Z", b"X"):
            return True
    return False


def _kill_group(process: subprocess.Popen) -> bool:
    """SIGKILL what is left of a supervisor's group. True if anything was there.

    Only while the supervisor is unreaped: afterwards the group id may be someone else's.
    """
    if process.returncode is not None:
        return False
    try:
        os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOHANG | os.WNOWAIT)
        if not _group_alive(process.pid):
            return False
        os.killpg(process.pid, signal.SIGKILL)
    except (ChildProcessError, ProcessLookupError, PermissionError):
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
        while not _exited(child.process) and time.monotonic() < deadline:
            time.sleep(0.02)
        forced |= _kill_group(child.process)  # before the wait below reaps it
        # -SIGKILL: the supervisor itself had to escalate to the last resort.
        forced |= child.process.wait(timeout=5) == -signal.SIGKILL
    return forced


def _log_tail(path: str) -> str:
    try:
        with open(path, encoding="utf-8", errors="replace") as log:
            return _ANSI.sub("", "".join(log.readlines()[-_LOG_TAIL_LINES:])).strip()
    except OSError:
        return ""


def _log_errors(path: str) -> list[str]:
    """The first distinct error lines Gazebo wrote."""
    found: dict[str, None] = {}
    try:
        with open(path, encoding="utf-8", errors="replace") as log:
            for line in log:
                if _LOG_ERROR.search(line):
                    found[_ANSI.sub("", line).strip()[:300]] = None
                    if len(found) == _LOG_ERROR_LINES:
                        break
    except OSError:
        pass
    return list(found)


def _tlog_bytes(record_path: str | None) -> int | None:
    if record_path is None:
        return None
    try:
        return os.path.getsize(os.path.join(record_path, "state.tlog"))
    except OSError:
        return 0


def _unlink(path: str) -> None:
    try:
        os.unlink(path)
    except OSError:
        pass


def _default_ready_probe(world: str) -> bool:
    from gazebo_mcp.bridge import gz_cli

    return gz_cli.world_stats(world) is not None


def _default_live_worlds() -> list[str] | None:
    from gazebo_mcp.bridge import gz_cli

    return gz_cli.list_worlds()


def _default_is_published(world: str) -> bool:
    """Whether a listed world exists: a mere listener puts its topic in the listing too."""
    from gazebo_mcp.bridge import gz_cli

    info = gz_cli.topic_info(f"/world/{world}/stats")
    return info is None or info["publishers"]


def _default_gz_bin() -> str | None:
    from gazebo_mcp.bridge import gz_cli

    return gz_cli.gz_bin()


def _listener_groups(host: str, port: int) -> set[int]:
    """Process groups of the local processes listening on ``host:port`` (IPv4, Linux)."""
    try:
        wanted = {socket.inet_aton(host)[::-1].hex().upper(), "00000000"}
        with open("/proc/net/tcp", encoding="ascii") as table:
            rows = [line.split() for line in table.readlines()[1:]]
    except OSError:
        return set()
    inodes = set()
    for row in rows:
        address, local_port = row[1].split(":")
        if row[3] == "0A" and int(local_port, 16) == port and address in wanted:
            inodes.add(f"socket:[{row[9]}]")
    groups: set[int] = set()
    if not inodes:
        return groups
    for directory in glob.glob("/proc/[0-9]*"):
        try:
            for fd in os.listdir(f"{directory}/fd"):
                if os.readlink(f"{directory}/fd/{fd}") in inodes:
                    groups.add(os.getpgid(int(os.path.basename(directory))))
                    break
        except OSError:  # gone, or another user's
            continue
    return groups


def _default_conflict_probe(world: str, pgid: int) -> str | None:
    """Why ``world`` is not (only) the Gazebo in group ``pgid``; ``None`` if nothing says so."""
    from gazebo_mcp.bridge import gz_cli

    result = gz_cli.run_gz(["topic", "-i", "-t", f"/world/{world}/stats"], 5.0)
    if result is None:
        return None
    publishers = result.stdout.split("Subscribers [")[0]
    endpoints = set(re.findall(r"tcp://([0-9.]+):(\d+)", publishers))
    if len(endpoints) > 1:
        return f"{len(endpoints)} servers publish world {world!r}"
    for host, port in endpoints:
        groups = _listener_groups(host, int(port))
        if groups and pgid not in groups:
            return f"world {world!r} is published by another process than the one just started"
    return None


class GzProcessManager:
    """Owns at most one running world."""

    def __init__(
        self,
        command_builder: Callable[..., list[str]] = build_gz_command,
        ready_probe: Callable[[str], bool] | None = None,
        live_worlds: Callable[[], list[str] | None] | None = None,
        gz_bin: Callable[[], str | None] | None = None,
        bridge_bin: Callable[[], str | None] = parameter_bridge_bin,
        clock: Callable[[], float] = time.monotonic,
        sleep: Callable[[float], None] = time.sleep,
        conflict_probe: Callable[[str, int], str | None] | None = None,
        is_published: Callable[[str], bool] | None = None,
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
        self._conflict_probe = conflict_probe or _default_conflict_probe
        self._is_published = is_published or _default_is_published
        self._died: dict | None = None
        # stop() counts up, so that a start() in progress knows to give up.
        self._stop_requests = 0
        self._stop_count_lock = threading.Lock()
        self._cancelled_world: str | None = None

    @property
    def handle(self) -> GzWorldHandle | None:
        self._refresh()
        return self._handle

    @property
    def died(self) -> dict | None:
        """The managed world that ended by itself, until ``stop()`` or a new ``start()``.

        Keys: world, exit_code, log_tail, record_path, tlog_bytes.
        """
        self._refresh()
        return self._died

    def _refresh(self) -> None:
        # Never block here: a start() in progress can hold the lock for a long time.
        if self._lock.acquire(blocking=False):
            try:
                self._forget_if_exited()
            finally:
                self._lock.release()

    def is_managed(self, world: str) -> bool:
        handle = self.handle
        return handle is not None and handle.world == world

    def _forget_if_exited(self) -> None:
        gz, handle = self._gz, self._handle
        if gz is None or not _exited(gz.process):
            return
        # A supervisor that was killed could not clean up its group.
        _kill_group(gz.process)
        code = gz.process.wait(timeout=5)
        self._died = {
            "world": handle.world,
            "exit_code": code if code >= 0 else 128 - code,
            "log_tail": _log_tail(gz.log_path),
            "record_path": handle.record_path,
            "tlog_bytes": _tlog_bytes(handle.record_path),
        }
        _unlink(gz.log_path)
        self._gz = self._handle = None
        if self._bridge is not None:
            # Tell its supervisor now; whoever can block reaps it later.
            self._bridge.process.stdin.close()

    def _watch(self, process: subprocess.Popen) -> None:
        """Clean up as soon as the world ends, not only when somebody asks."""
        try:
            os.waitid(os.P_PID, process.pid, os.WEXITED | os.WNOWAIT)
        except ChildProcessError:  # reaped already
            pass
        with self._lock:
            self._forget_if_exited()
            if self._gz is None:
                self._stop_bridge()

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
        ticket = self._stop_requests

        def check_cancelled() -> None:
            if self._stop_requests != ticket:
                self._cancelled_world = world
                raise GzStartError("WORLD_START_FAILED", "the start was cancelled by world_stop")

        with self._lock:
            self._cancelled_world = None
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
            live = self._live_worlds()
            if live is None:
                raise GzStartError(
                    "WORLD_START_FAILED",
                    "cannot list the running worlds (gz topic -l failed or timed out); not "
                    f"starting, as a world named {world!r} may already be running",
                )
            taken = (
                f"{world!r}: a world of this name is already running and is not managed "
                "by this server"
            )
            # The listing can miss a world, so this very world is probed too. Not at the
            # same time: the probe's own subscription would put the world in the listing.
            if (world in live and self._is_published(world)) or self._ready_probe(world):
                raise GzStartError("WORLD_ALREADY_RUNNING", taken)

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

            check_cancelled()

            began = self._clock()
            gz = _spawn(command, env)
            try:
                self._wait_ready(gz, world, ready_timeout, check_cancelled)
                ready_after = self._clock() - began
                warnings += [f"gz sim reported: {line}" for line in _log_errors(gz.log_path)]
                bridge_pid = self._start_bridge(world, env, warnings) if with_ros_bridge else None
                check_cancelled()
            except BaseException:
                self._stop_bridge()
                _shutdown([gz], 12.0)
                _unlink(gz.log_path)
                raise

            self._gz = gz
            self._died = None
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
            threading.Thread(
                target=self._watch, args=(gz.process,), name="gz-world-watch", daemon=True
            ).start()
            return self._handle

    def _wait_ready(
        self,
        gz: _Supervised,
        world: str,
        ready_timeout: float,
        check_cancelled: Callable[[], None],
    ) -> None:
        deadline = self._clock() + ready_timeout
        while True:
            check_cancelled()
            if _exited(gz.process):
                code = gz.process.wait(timeout=5)
                reason = f"Gazebo exited with code {code} before it was ready"
                break
            if self._ready_probe(world):
                # The answer may come from a Gazebo somebody else started meanwhile.
                if conflict := self._conflict_probe(world, gz.process.pid):
                    raise GzStartError("WORLD_ALREADY_RUNNING", conflict)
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
        if _exited(bridge.process):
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
        """Stop the world, interrupting a start in progress.

        ``stopped``, ``world``, ``forced``, ``record_path``, ``tlog_bytes``; also
        ``cancelled_start`` when a start was interrupted, or, when the world had
        already ended by itself, ``died``, ``exit_code`` and ``log_tail``.
        """
        with self._stop_count_lock:
            self._stop_requests += 1
        with self._lock:
            self._forget_if_exited()
            handle = self._handle
            if handle is None:
                self._stop_bridge()
                result = {
                    "stopped": False,
                    "world": None,
                    "forced": False,
                    "record_path": None,
                    "tlog_bytes": None,
                }
                died, self._died = self._died, None
                cancelled, self._cancelled_world = self._cancelled_world, None
                if died is not None:
                    result.update(died, died=True)
                elif cancelled is not None:
                    result.update(stopped=True, world=cancelled, cancelled_start=True)
                return result
            children = [c for c in (self._bridge, self._gz) if c is not None]
            forced = _shutdown(children, timeout)
            for child in children:
                _unlink(child.log_path)
            self._gz = self._bridge = self._handle = None
            return {
                "stopped": True,
                "world": handle.world,
                "forced": forced,
                "record_path": handle.record_path,
                "tlog_bytes": _tlog_bytes(handle.record_path),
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
