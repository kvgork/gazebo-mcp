"""
World lifecycle tools: validate, start, stop, save and replay.

These start processes and write files on the user's machine: they never
overwrite a file, and a world they start is always one ``world_stop`` can stop.

Only ``world_save`` uses the bridge on a real backend; the others work on files
and on the process manager, so they need no ROS2 connection.
"""

import asyncio
import glob
import math
import os
import tempfile

from gazebo_mcp.bridge import gz_cli, gz_process
from gazebo_mcp.tools._bridge_helper import (
    backend_is_mock,
    get_active_world,
    get_bridge,
    resolve_world,
    set_active_world,
)
from gazebo_mcp.tools._errors import fail
from gazebo_mcp.utils import OperationResult
from gazebo_mcp.utils.exceptions import GazeboMCPError, GzCliNotFoundError

_START_SUGGESTIONS = {
    "WORLD_ALREADY_RUNNING": [
        "Stop it with world_stop; a world this server did not start must be stopped where "
        "it was started"
    ],
    "WORLD_START_FAILED": [
        "Read the Gazebo output in the error text",
        "Increase timeout if the world was only slow to load",
    ],
}
_WORLD_SUFFIXES = (".sdf", ".world")
MAX_TIMEOUT_S = 600.0
# Failures of world_save that keep their own code: there is no world to save from,
# or no way to reach one. Everything else is WORLD_SAVE_FAILED.
_SAVE_CODES = frozenset(
    {
        "GAZEBO_NOT_RUNNING",
        "WORLD_NOT_FOUND",
        "MANAGED_WORLD_DIED",
        "ROS2_NOT_CONNECTED",
        "GZ_CLI_NOT_FOUND",
        "NOT_IMPLEMENTED",
    }
)


def _refuse(code: str, message: str, *suggestions: str, **data) -> OperationResult:
    return fail(GazeboMCPError(message, code, list(suggestions)), code, **data)


def _absolute(path: str) -> str:
    return os.path.abspath(os.path.expanduser(path))


def _world_file_not_found(given: str, path: str) -> OperationResult:
    suggestions = ["Check the path; relative paths are resolved from the server's directory"]
    if os.path.basename(given) == given:
        prefix = os.environ.get("CONDA_PREFIX")
        installed = []
        if prefix and given:
            pattern = os.path.join(
                glob.escape(prefix), "share", "gz", "gz-sim*", "worlds", glob.escape(given)
            )
            installed = sorted(glob.glob(pattern))
        suggestions = [
            f"Pass the installed gz world {installed[-1]}"
            if installed
            else "Pass an absolute path, or one of gz's installed worlds "
            "($CONDA_PREFIX/share/gz/gz-sim*/worlds/)"
        ]
    return _refuse("WORLD_FILE_NOT_FOUND", f"World file not found: {path}", *suggestions)


def _invalid_sdf(path: str, messages: list[str]) -> OperationResult:
    return _refuse(
        "INVALID_SDF",
        f"Invalid world file {path}: " + "; ".join(messages),
        "Check the file with world_validate",
        messages=messages,
    )


def _bad_timeout(timeout: float) -> OperationResult | None:
    # A NaN or infinite deadline never expires and would block world_stop for good.
    if math.isfinite(timeout) and 0 < timeout <= MAX_TIMEOUT_S:
        return None
    return _refuse(
        "INVALID_ARGUMENT",
        f"timeout must be a positive number of at most {MAX_TIMEOUT_S:g} seconds, got {timeout}",
    )


def _start_failed(error: gz_process.GzStartError) -> OperationResult:
    if error.code == "GZ_CLI_NOT_FOUND":
        return fail(GzCliNotFoundError(), error.code)
    return _refuse(error.code, str(error), *_START_SUGGESTIONS.get(error.code, []))


async def world_validate(sdf_path: str | None = None, sdf: str | None = None) -> OperationResult:
    """Check a world file, or an SDF string, without starting anything."""
    try:
        if (sdf_path is None) == (sdf is None):
            return _refuse("INVALID_ARGUMENT", "Pass exactly one of sdf_path and sdf")
        if sdf is None:
            path = _absolute(sdf_path)
            if not os.path.isfile(path):
                return _world_file_not_found(sdf_path, path)
            return OperationResult(
                success=True, data=await asyncio.to_thread(gz_cli.validate_sdf, path)
            )

        fd, path = tempfile.mkstemp(prefix="gz_mcp_validate_", suffix=".sdf")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as file:
                file.write(sdf)
            result = await asyncio.to_thread(gz_cli.validate_sdf, path)
        finally:
            os.unlink(path)
        return OperationResult(success=True, data=result)
    except Exception as e:
        return fail(e, "WORLD_VALIDATE_FAILED")


async def world_start(
    sdf_path: str,
    paused: bool = False,
    record_path: str | None = None,
    with_ros_bridge: bool = True,
    headless_rendering: bool = True,
    timeout: float = 30.0,
) -> OperationResult:
    """Start a headless Gazebo on a world file and make it the default world.

    ``record_path`` records the run into that directory, which must be empty or
    not exist yet. One managed world at a time; end it with ``world_stop``.
    """
    try:
        path = _absolute(sdf_path)
        if not os.path.isfile(path):
            return _world_file_not_found(sdf_path, path)
        if backend_is_mock():
            return await _mock_start(path, paused, record_path)

        if (bad := _bad_timeout(timeout)) is not None:
            return bad
        record = None
        if record_path is not None:
            if not record_path:
                return _refuse("INVALID_ARGUMENT", "record_path is empty; omit it to not record")
            record = _absolute(record_path)
            # gz would silently record next to a non-empty directory, into "<dir>(1)".
            if os.path.lexists(record) and not (os.path.isdir(record) and not os.listdir(record)):
                return _refuse(
                    "RECORD_PATH_NOT_EMPTY",
                    f"record_path exists and is not an empty directory: {record}",
                    "Pass a new or empty directory",
                )
        if gz_cli.gz_bin() is None:
            return fail(GzCliNotFoundError(), "GZ_CLI_NOT_FOUND")
        checked = await asyncio.to_thread(gz_cli.validate_sdf, path)
        if checked["valid"] is False:
            return _invalid_sdf(path, checked["messages"])
        try:
            gz_process.world_name_from_sdf(path)
            missing = gz_process.missing_systems(path)
        except ValueError as e:
            return _invalid_sdf(path, [str(e)])

        manager = gz_process.get_process_manager()
        try:
            handle = await asyncio.to_thread(
                manager.start,
                path,
                paused=paused,
                record_path=record,
                with_ros_bridge=with_ros_bridge,
                headless_rendering=headless_rendering,
                ready_timeout=timeout,
            )
        except gz_process.GzStartError as e:
            return _start_failed(e)
        set_active_world(handle.world)
        return OperationResult(
            success=True,
            data={
                "world": handle.world,
                "sdf_path": path,
                "pid": handle.pid,
                "paused": handle.paused,
                "record_path": handle.record_path,
                "ros_bridge": handle.bridge_pid is not None,
                "ready_after_s": handle.ready_after_s,
                "missing_systems": missing,
                "warnings": _unchecked(checked) + list(handle.warnings),
            },
        )
    except Exception as e:
        return fail(e, "WORLD_START_FAILED")


def _unchecked(checked: dict) -> list[str]:
    """What a warning must say when the file could not be fully checked."""
    if checked["valid"] is not None:
        return []
    if unresolved := checked.get("unresolved"):
        return [
            "gz sdf -k could not check the whole file; unresolved URIs: " + ", ".join(unresolved)
        ]
    return ["gz sdf -k could not check the file: " + "; ".join(checked["messages"])]


async def _mock_start(path: str, paused: bool, record_path: str | None) -> OperationResult:
    if record_path is not None:
        raise NotImplementedError("The mock backend cannot record")
    if (running := get_active_world()) is not None:
        code = "WORLD_ALREADY_RUNNING"
        return _refuse(code, f"World '{running}' is already running", *_START_SUGGESTIONS[code])
    try:
        name = gz_process.world_name_from_sdf(path)
        models = gz_process.initial_models_from_sdf(path)
        missing = gz_process.missing_systems(path)
    except ValueError as e:
        return _invalid_sdf(path, [str(e)])
    adapter = get_bridge().adapter
    adapter.load_initial_entities(name, models)
    await adapter.reset_simulation(world=name)  # a started world begins at time 0
    await (adapter.pause_simulation if paused else adapter.unpause_simulation)(world=name)
    set_active_world(name)
    return OperationResult(
        success=True,
        data={
            "world": name,
            "sdf_path": path,
            "pid": 0,
            "paused": paused,
            "record_path": None,
            "ros_bridge": False,
            "ready_after_s": 0.0,
            "missing_systems": missing,
            "warnings": [],
            "mock": True,
        },
    )


def _no_managed_world() -> OperationResult:
    return _refuse(
        "NO_MANAGED_WORLD",
        "This server has no running world to stop",
        "world_stop only stops a world started with world_start or world_replay",
    )


async def world_stop() -> OperationResult:
    """Stop the Gazebo this server started; never any other."""
    try:
        if backend_is_mock():
            world = get_active_world()
            if world is None:
                return _no_managed_world()
            set_active_world(None)
            return OperationResult(
                success=True,
                data={
                    "stopped": True,
                    "world": world,
                    "forced": False,
                    "recording": None,
                    "mock": True,
                },
            )

        stopped = await asyncio.to_thread(gz_process.get_process_manager().stop)
        # Also when nothing ran: a world that died by itself is no longer the default.
        set_active_world(None)
        died = stopped.get("died", False)
        if not stopped["stopped"] and not died:
            return _no_managed_world()
        recording = None
        if stopped["record_path"] is not None:
            recording = {"path": stopped["record_path"], "tlog_bytes": stopped["tlog_bytes"]}
        data = {
            "stopped": True,
            "world": stopped["world"],
            "forced": stopped["forced"],
            "recording": recording,
        }
        if died:
            code, tail = stopped["exit_code"], stopped["log_tail"]
            data.update(stopped=True, exit_code=code, log_tail=tail)
            return _refuse(
                "MANAGED_WORLD_DIED",
                f"World '{data['world']}' had already ended by itself (exit code {code}). "
                "Nothing is left to stop; do not call world_stop again."
                + (f" Last log lines:\n{tail}" if tail else ""),
                "Read the log lines, then start it again with world_start",
                **data,
            )
        if stopped.get("cancelled_start"):
            data["cancelled_start"] = True
        if recording is not None and recording["tlog_bytes"] == 0:
            return _refuse(
                "RECORDING_EMPTY",
                "the world was stopped; the recording is empty, do not call world_stop again",
                "Check that GZ_TRANSPORT_LOG_SQL_PATH can be found in the gz environment",
                **data,
            )
        return OperationResult(success=True, data=data)
    except Exception as e:
        return fail(e, "WORLD_STOP_FAILED")


async def world_save(output_path: str, world: str | None = None) -> OperationResult:
    """Save the running world to a new ``.sdf`` or ``.world`` file."""
    try:
        path = _absolute(output_path)
        if not path.endswith(_WORLD_SUFFIXES):
            return _refuse("INVALID_ARGUMENT", f"output_path must end in .sdf or .world: {path}")
        if not os.path.isdir(os.path.dirname(path)):
            return _refuse(
                "DIRECTORY_NOT_FOUND",
                f"Directory not found: {os.path.dirname(path)}",
                "Create the directory first",
            )
        exists = _refuse(
            "FILE_EXISTS", f"File exists: {path}", "Pass a path that does not exist yet"
        )
        if os.path.lexists(path):
            return exists

        name = resolve_world(world)
        content = (await get_bridge().get_world_sdf(name)).encode("utf-8")
        try:
            file = open(path, "xb")
        except FileExistsError:  # created while the world was being read
            return exists
        try:
            with file:
                file.write(content)
        except BaseException:
            os.unlink(path)  # ours, and only partly written
            raise
        data = {"output_path": path, "bytes": len(content), "world": name}
        if backend_is_mock():
            data["mock"] = True
        return OperationResult(success=True, data=data)
    except Exception as e:
        return _save_failed(e)


def _save_failed(error: Exception) -> OperationResult:
    result = fail(error, "WORLD_SAVE_FAILED")
    if result.error_code not in _SAVE_CODES:
        result.error_code = "WORLD_SAVE_FAILED"
    return result


async def world_replay(
    log_path: str, paused: bool = False, timeout: float = 30.0
) -> OperationResult:
    """Play a recording back in a headless Gazebo; the replay world is ``default``."""
    try:
        if backend_is_mock():
            raise NotImplementedError("The mock backend cannot replay a recording")
        path = _absolute(log_path)
        if not os.path.isfile(os.path.join(path, "state.tlog")):
            return _refuse(
                "LOG_NOT_FOUND",
                f"Not a recording directory (no state.tlog): {path}",
                "Pass the record_path directory of an earlier world_start",
            )
        if (bad := _bad_timeout(timeout)) is not None:
            return bad
        if gz_cli.gz_bin() is None:
            return fail(GzCliNotFoundError(), "GZ_CLI_NOT_FOUND")

        manager = gz_process.get_process_manager()
        try:
            handle = await asyncio.to_thread(
                manager.start,
                None,
                playback_path=path,
                paused=paused,
                with_ros_bridge=False,
                ready_timeout=timeout,
            )
        except gz_process.GzStartError as e:
            return _start_failed(e)
        set_active_world("default")
        return OperationResult(
            success=True,
            data={
                "world": "default",
                "pid": handle.pid,
                "log_path": path,
                "paused": handle.paused,
                "ready_after_s": handle.ready_after_s,
                "warnings": list(handle.warnings),
            },
        )
    except Exception as e:
        return fail(e, "WORLD_START_FAILED")
