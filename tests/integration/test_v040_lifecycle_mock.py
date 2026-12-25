"""
v0.4.0 lifecycle tools without a simulator.

Mock-backend behaviour, and the real backend's refusals and result mapping with
a fake process manager. The autouse conftest fixture hides ``gz``.
"""

import os

import pytest

from gazebo_mcp.bridge import gz_cli, gz_process
from gazebo_mcp.tools import _bridge_helper, lifecycle, observe, scene, world
from gazebo_mcp.utils.exceptions import (
    GazeboMCPError,
    GazeboNotRunningError,
    GazeboServiceError,
    GazeboTimeoutError,
    WorldNotFoundError,
)

SDF = """<?xml version="1.0" ?>
<sdf version="1.9">
  <world name="lab">
    <model name="ground_plane"><static>true</static><link name="link"/></model>
    <model name="box"><pose>1 2 0.5 0 0 0</pose><link name="link"/></model>
  </world>
</sdf>
"""
MODEL_ONLY_SDF = '<sdf version="1.9"><model name="box"><link name="link"/></model></sdf>'


@pytest.fixture
def world_file(tmp_path):
    path = tmp_path / "lab.sdf"
    path.write_text(SDF)
    return str(path)


async def _model_names():
    # The world is explicit: these tests cover lifecycle, not the scene tools' defaults.
    result = await scene.scene_list_models(world="lab")
    assert result.success, result.error
    return sorted(result.data["models"])


# -- mock backend -------------------------------------------------------------


async def test_validate_good_and_broken_strings():
    good = await lifecycle.world_validate(sdf=SDF)
    assert good.success
    assert good.data["valid"] is True and good.data["messages"] == []
    assert good.data["validator"] == "xml-only"

    broken = await lifecycle.world_validate(sdf="<sdf><world>")
    assert broken.success
    assert broken.data["valid"] is False
    assert broken.data["messages"]
    assert broken.data["validator"] == "xml-only"


async def test_validate_path(world_file, tmp_path):
    assert (await lifecycle.world_validate(sdf_path=world_file)).data["valid"] is True
    missing = await lifecycle.world_validate(sdf_path=str(tmp_path / "no.sdf"))
    assert missing.error_code == "WORLD_FILE_NOT_FOUND"


@pytest.mark.parametrize("arguments", [{}, {"sdf": SDF, "sdf_path": "lab.sdf"}])
async def test_validate_needs_exactly_one_argument(arguments):
    result = await lifecycle.world_validate(**arguments)
    assert not result.success
    assert result.error_code == "INVALID_ARGUMENT"


async def test_start_loads_models_and_reset_restores_them(world_file):
    started = await lifecycle.world_start(world_file)
    assert started.success, started.error
    assert started.data["world"] == "lab"
    assert started.data["sdf_path"] == world_file
    assert started.data["pid"] == 0
    assert started.data["ros_bridge"] is False
    assert started.data["mock"] is True
    assert started.data["paused"] is False
    assert sorted(started.data["missing_systems"]) == ["ApplyLinkWrench", "Contact", "Sensors"]
    assert _bridge_helper.resolve_world() == "lab"
    assert await _model_names() == ["box", "ground_plane"]

    assert (await scene.scene_remove("box", world="lab")).success
    assert (await scene.scene_spawn("extra", "<sdf/>", world="lab")).success
    assert await _model_names() == ["extra", "ground_plane"]

    assert await _bridge_helper.get_bridge().reset(world="lab")
    assert await _model_names() == ["box", "ground_plane"]


async def test_start_paused(world_file):
    started = await lifecycle.world_start(world_file, paused=True)
    assert started.data["paused"] is True
    stats = await _bridge_helper.get_bridge().get_world_stats("lab")
    assert stats["paused"] is True


async def test_start_refusals(world_file, tmp_path):
    missing = await lifecycle.world_start(str(tmp_path / "no.sdf"))
    assert missing.error_code == "WORLD_FILE_NOT_FOUND"

    model_only = tmp_path / "model.sdf"
    model_only.write_text(MODEL_ONLY_SDF)
    assert (await lifecycle.world_start(str(model_only))).error_code == "INVALID_SDF"

    recorded = await lifecycle.world_start(world_file, record_path=str(tmp_path / "rec"))
    assert recorded.error_code == "NOT_IMPLEMENTED"
    assert _bridge_helper.get_active_world() is None


async def test_save_writes_once_and_refuses_bad_targets(world_file, tmp_path):
    await lifecycle.world_start(world_file)
    target = tmp_path / "saved.sdf"

    saved = await lifecycle.world_save(str(target))
    assert saved.success, saved.error
    assert saved.data == {
        "output_path": str(target),
        "bytes": target.stat().st_size,
        "world": "lab",
        "mock": True,
    }
    assert 'name="box"' in target.read_text()

    target.write_text("keep me")
    again = await lifecycle.world_save(str(target))
    assert again.error_code == "FILE_EXISTS"
    assert target.read_text() == "keep me"

    text = await lifecycle.world_save(str(tmp_path / "saved.txt"))
    assert text.error_code == "INVALID_ARGUMENT"
    assert not (tmp_path / "saved.txt").exists()

    nowhere = await lifecycle.world_save(str(tmp_path / "no_dir" / "saved.world"))
    assert nowhere.error_code == "DIRECTORY_NOT_FOUND"


async def test_save_does_not_follow_a_dangling_symlink(tmp_path):
    link = tmp_path / "link.sdf"
    link.symlink_to(tmp_path / "elsewhere.sdf")
    result = await lifecycle.world_save(str(link))
    assert result.error_code == "FILE_EXISTS"
    assert not (tmp_path / "elsewhere.sdf").exists()


async def test_stop_clears_the_active_world(world_file):
    await lifecycle.world_start(world_file)
    stopped = await lifecycle.world_stop()
    assert stopped.data == {
        "stopped": True,
        "world": "lab",
        "forced": False,
        "recording": None,
        "mock": True,
    }
    assert _bridge_helper.get_active_world() is None


async def test_mock_start_and_stop_refuse_like_the_real_backend(world_file):
    assert (await lifecycle.world_stop()).error_code == "NO_MANAGED_WORLD"
    assert (await lifecycle.world_start(str(world_file))).success
    assert (await lifecycle.world_start(str(world_file))).error_code == "WORLD_ALREADY_RUNNING"
    assert (await lifecycle.world_stop()).success
    assert (await lifecycle.world_start(str(world_file))).success


async def test_replay_is_not_implemented(tmp_path):
    result = await lifecycle.world_replay(str(tmp_path))
    assert result.error_code == "NOT_IMPLEMENTED"


# -- real backend selected, no simulator --------------------------------------


def _no_bridge():
    raise AssertionError("get_bridge must not be called")


@pytest.fixture
def real_backend(monkeypatch):
    monkeypatch.setenv("GAZEBO_BACKEND", "modern")
    monkeypatch.setattr(_bridge_helper, "get_bridge", _no_bridge)
    monkeypatch.setattr(lifecycle, "get_bridge", _no_bridge)


def _handle(**changes):
    fields = {
        "world": "lab",
        "pid": 4242,
        "pgid": 4242,
        "sdf_path": None,
        "record_path": None,
        "playback_path": None,
        "bridge_pid": None,
        "paused": False,
        "ready_after_s": 1.5,
        "warnings": ["parameter_bridge not found"],
    }
    return gz_process.GzWorldHandle(**{**fields, **changes})


class FakeManager:
    def __init__(self):
        self.handle = None
        self.starts = []
        self.start_error = None
        self.stop_result = {
            "stopped": False,
            "world": None,
            "forced": False,
            "record_path": None,
            "tlog_bytes": None,
        }

    def start(self, sdf_path, **options):
        self.starts.append((sdf_path, options))
        if self.start_error:
            raise self.start_error
        return _handle(
            world="default" if sdf_path is None else "lab",
            sdf_path=sdf_path,
            record_path=options.get("record_path"),
            playback_path=options.get("playback_path"),
            paused=options["paused"],
        )

    def stop(self):
        return self.stop_result


@pytest.fixture
def manager(real_backend, monkeypatch):
    """A fake manager, with a ``gz`` that appears to exist and accepts every file."""
    fake = FakeManager()
    monkeypatch.setattr(gz_process, "get_process_manager", lambda: fake)
    monkeypatch.setattr(gz_cli, "gz_bin", lambda: "/fake/gz")
    monkeypatch.setattr(
        gz_cli,
        "validate_sdf",
        lambda path: {"valid": True, "messages": [], "validator": "gz sdf -k"},
    )
    return fake


async def test_real_start_without_gz(real_backend, world_file):
    result = await lifecycle.world_start(world_file)
    assert result.error_code == "GZ_CLI_NOT_FOUND"
    assert "GAZEBO_MCP_PIXI_ENV" in result.error


async def test_real_start_refuses_a_used_record_path(real_backend, world_file, tmp_path):
    used = tmp_path / "rec"
    used.mkdir()
    (used / "state.tlog").write_text("earlier run")
    for record_path in (used, world_file):
        result = await lifecycle.world_start(world_file, record_path=str(record_path))
        assert result.error_code == "RECORD_PATH_NOT_EMPTY"
    assert (used / "state.tlog").read_text() == "earlier run"


async def test_real_start_refuses_bad_files(manager, tmp_path):
    missing = await lifecycle.world_start("no_such_world.sdf")
    assert missing.error_code == "WORLD_FILE_NOT_FOUND"
    assert "absolute path" in missing.suggestions[0]

    model_only = tmp_path / "model.sdf"
    model_only.write_text(MODEL_ONLY_SDF)
    result = await lifecycle.world_start(str(model_only))
    assert result.error_code == "INVALID_SDF"
    assert result.data["messages"]
    assert manager.starts == []


async def test_real_start_reports_validator_messages(manager, monkeypatch, world_file):
    monkeypatch.setattr(
        gz_cli,
        "validate_sdf",
        lambda path: {"valid": False, "messages": ["Error Code 8"], "validator": "gz sdf -k"},
    )
    result = await lifecycle.world_start(world_file)
    assert result.error_code == "INVALID_SDF"
    assert "Error Code 8" in result.error
    assert manager.starts == []


@pytest.mark.parametrize("timeout", [0.0, -1.0, float("nan"), float("inf")])
async def test_real_start_refuses_a_timeout_that_never_expires(manager, world_file, timeout):
    result = await lifecycle.world_start(world_file, timeout=timeout)
    assert result.error_code == "INVALID_ARGUMENT"
    assert manager.starts == []


async def test_real_start_success(manager, world_file, tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    result = await lifecycle.world_start("lab.sdf", paused=True, record_path="rec", timeout=7.0)
    assert result.success, result.error
    assert result.data == {
        "world": "lab",
        "sdf_path": world_file,
        "pid": 4242,
        "paused": True,
        "record_path": os.path.join(str(tmp_path), "rec"),
        "ros_bridge": False,
        "ready_after_s": 1.5,
        "missing_systems": gz_process.missing_systems(world_file),
        "warnings": ["parameter_bridge not found"],
    }
    assert result.data["missing_systems"]
    assert manager.starts[0][1]["ready_timeout"] == 7.0


@pytest.mark.parametrize("code", ["WORLD_ALREADY_RUNNING", "WORLD_START_FAILED"])
async def test_real_start_error_keeps_code_and_cause(manager, world_file, code):
    manager.start_error = gz_process.GzStartError(code, "the real cause\nlast log line")
    result = await lifecycle.world_start(world_file)
    assert result.error_code == code
    assert result.error == "the real cause\nlast log line"


async def test_real_stop_with_an_empty_recording(manager, tmp_path):
    manager.stop_result = {
        "stopped": True,
        "world": "lab",
        "forced": False,
        "record_path": str(tmp_path),
        "tlog_bytes": 0,
    }
    result = await lifecycle.world_stop()
    assert result.success is False
    assert result.error_code == "RECORDING_EMPTY"
    assert "do not call world_stop again" in result.error
    assert result.data == {
        "stopped": True,
        "world": "lab",
        "forced": False,
        "recording": {"path": str(tmp_path), "tlog_bytes": 0},
    }


async def test_real_stop_without_recording(manager):
    manager.stop_result = {
        "stopped": True,
        "world": "lab",
        "forced": True,
        "record_path": None,
        "tlog_bytes": None,
    }
    result = await lifecycle.world_stop()
    assert result.success, result.error
    assert result.data == {"stopped": True, "world": "lab", "forced": True, "recording": None}


async def test_real_stop_with_nothing_running(manager):
    result = await lifecycle.world_stop()
    assert result.error_code == "NO_MANAGED_WORLD"


async def test_real_replay(manager, tmp_path):
    empty = await lifecycle.world_replay(str(tmp_path))
    assert empty.error_code == "LOG_NOT_FOUND"
    assert manager.starts == []

    (tmp_path / "state.tlog").write_bytes(b"log")
    result = await lifecycle.world_replay(str(tmp_path), paused=True)
    assert result.success, result.error
    assert result.data == {
        "world": "default",
        "pid": 4242,
        "log_path": str(tmp_path),
        "paused": True,
        "ready_after_s": 1.5,
        "warnings": ["parameter_bridge not found"],
    }
    sdf_path, options = manager.starts[0]
    assert sdf_path is None
    assert options["playback_path"] == str(tmp_path)
    assert options["with_ros_bridge"] is False


async def test_real_replay_without_gz(real_backend, tmp_path):
    (tmp_path / "state.tlog").write_bytes(b"log")
    result = await lifecycle.world_replay(str(tmp_path))
    assert result.error_code == "GZ_CLI_NOT_FOUND"
    assert "GAZEBO_MCP_PIXI_ENV" in result.error


# -- review findings ----------------------------------------------------------


def _validation(valid, **changes):
    result = {"valid": valid, "messages": [], "validator": "gz sdf -k", "unresolved": []}
    return lambda path: {**result, **changes}


async def test_real_start_with_uris_gz_cannot_resolve(manager, monkeypatch, world_file):
    monkeypatch.setattr(
        gz_cli,
        "validate_sdf",
        _validation(None, messages=["Unable to find uri"], unresolved=["model://sun"]),
    )
    result = await lifecycle.world_start(world_file)
    assert result.success, result.error
    assert any("model://sun" in warning for warning in result.data["warnings"])
    assert "parameter_bridge not found" in result.data["warnings"]


async def test_real_start_with_an_unfinished_check(manager, monkeypatch, world_file):
    monkeypatch.setattr(
        gz_cli, "validate_sdf", _validation(None, messages=["gz sdf -k timed out"])
    )
    result = await lifecycle.world_start(world_file)
    assert result.success, result.error
    assert any("timed out" in warning for warning in result.data["warnings"])


async def test_validate_passes_unknown_through(monkeypatch, world_file):
    monkeypatch.setattr(gz_cli, "validate_sdf", _validation(None, unresolved=["model://sun"]))
    result = await lifecycle.world_validate(sdf_path=world_file)
    assert result.success and result.data["valid"] is None
    assert result.data["unresolved"] == ["model://sun"]


@pytest.mark.parametrize("tool", ["start", "replay"])
async def test_real_timeout_is_capped(manager, world_file, tmp_path, tool):
    (tmp_path / "state.tlog").write_bytes(b"log")

    async def call(timeout):
        if tool == "start":
            return await lifecycle.world_start(world_file, timeout=timeout)
        return await lifecycle.world_replay(str(tmp_path), timeout=timeout)

    too_long = await call(600.5)
    assert too_long.error_code == "INVALID_ARGUMENT" and "600" in too_long.error
    assert manager.starts == []
    assert (await call(600)).success


async def test_real_stop_reports_a_crash(manager, tmp_path):
    manager.stop_result = {
        "stopped": False,
        "world": "lab",
        "forced": False,
        "record_path": str(tmp_path),
        "tlog_bytes": 7,
        "died": True,
        "exit_code": 139,
        "log_tail": "Segmentation fault",
    }
    result = await lifecycle.world_stop()
    assert result.success is False
    assert result.error_code == "MANAGED_WORLD_DIED"
    assert "139" in result.error and "Segmentation fault" in result.error
    assert result.data == {
        "stopped": True,
        "world": "lab",
        "forced": False,
        "recording": {"path": str(tmp_path), "tlog_bytes": 7},
        "exit_code": 139,
        "log_tail": "Segmentation fault",
    }


async def test_real_stop_that_cancelled_a_start(manager):
    manager.stop_result = {
        **manager.stop_result, "stopped": True, "world": "lab", "cancelled_start": True
    }
    result = await lifecycle.world_stop()
    assert result.success, result.error
    assert result.data["cancelled_start"] is True and result.data["world"] == "lab"


_DIED = {"world": "lab", "exit_code": 139, "log_tail": "", "record_path": None}


async def test_dead_world_is_not_replaced_silently(manager):
    manager.died = _DIED
    with pytest.raises(GazeboMCPError) as error:
        _bridge_helper.resolve_world()
    assert error.value.error_code == "MANAGED_WORLD_DIED"
    assert "lab" in str(error.value)
    assert _bridge_helper.resolve_world("mine") == "mine"


@pytest.mark.parametrize(
    "call",
    [
        lambda out: world.world_get_stats(),
        lambda out: world.world_step(),
        lambda out: world.world_reset(),
        lambda out: scene.scene_list_models(),
        lambda out: observe.world_step_observe(),
        lambda out: lifecycle.world_save(out),
    ],
)
async def test_tools_report_a_dead_world(manager, tmp_path, call):
    manager.died = _DIED
    result = await call(str(tmp_path / "out.sdf"))
    assert result.error_code == "MANAGED_WORLD_DIED", result.error


@pytest.mark.parametrize(
    ("error", "code"),
    [
        (GazeboServiceError("generate_world_sdf", "no SDF"), "WORLD_SAVE_FAILED"),
        (GazeboTimeoutError("read statistics", 3.0), "WORLD_SAVE_FAILED"),
        (RuntimeError("boom"), "WORLD_SAVE_FAILED"),
        (GazeboNotRunningError("nothing there"), "GAZEBO_NOT_RUNNING"),
        (WorldNotFoundError("lab", ["other"]), "WORLD_NOT_FOUND"),
    ],
)
async def test_save_error_codes(monkeypatch, tmp_path, error, code):
    class Bridge:
        async def get_world_sdf(self, name):
            raise error

    monkeypatch.setattr(lifecycle, "get_bridge", lambda: Bridge())
    monkeypatch.setattr(lifecycle, "resolve_world", lambda name: "lab")
    result = await lifecycle.world_save(str(tmp_path / "out.sdf"))
    assert result.error_code == code
    assert not (tmp_path / "out.sdf").exists()
    if code == "WORLD_NOT_FOUND":
        assert result.data["available_worlds"] == ["other"]


# -- the real backend's shared bridge, without ROS ----------------------------


@pytest.fixture
def fake_ros(monkeypatch):
    class Connection:
        attempts = 0
        fail = 0

        def connect(self, timeout=10.0):
            type(self).attempts += 1
            if type(self).attempts <= self.fail:
                raise RuntimeError("ROS2 is not up yet")

        def get_node(self):
            if type(self).attempts <= self.fail:
                raise RuntimeError("not connected")
            return object()

        def disconnect(self):
            pass

    class Bridge:
        def __init__(self, node, config=None, world="default"):
            self.world = world

        def destroy(self):
            pass

    monkeypatch.setenv("GAZEBO_BACKEND", "modern")
    monkeypatch.setenv("GAZEBO_WORLD_NAME", "configured")
    monkeypatch.setattr(_bridge_helper, "ConnectionManager", Connection)
    monkeypatch.setattr(_bridge_helper, "GazeboBridgeNode", Bridge)
    return Connection


def test_failed_first_connection_is_retried(fake_ros):
    fake_ros.fail = 1
    with pytest.raises(GazeboMCPError):
        _bridge_helper.get_bridge()
    assert _bridge_helper.get_bridge().world == "configured"
    assert fake_ros.attempts == 2


def test_failed_bridge_construction_disconnects(fake_ros, monkeypatch):
    closed = []
    monkeypatch.setattr(fake_ros, "disconnect", lambda self: closed.append(self))

    def broken(*args, **kwargs):
        raise GazeboNotRunningError("nothing there")

    monkeypatch.setattr(_bridge_helper, "GazeboBridgeNode", broken)
    with pytest.raises(GazeboNotRunningError):
        _bridge_helper.build_fresh_bridge()
    assert len(closed) == 1


def test_every_session_bridge_follows_the_active_world(fake_ros):
    shared = _bridge_helper.get_bridge()
    mine, theirs = _bridge_helper.build_fresh_bridge(), _bridge_helper.build_fresh_bridge()
    token = _bridge_helper.set_current_bridge(mine)
    try:
        _bridge_helper.set_active_world("lab")
    finally:
        _bridge_helper.reset_current_bridge(token)
    assert [b.world for b in (shared, mine, theirs)] == ["lab"] * 3
    _bridge_helper.set_active_world(None)
    assert [b.world for b in (shared, mine, theirs)] == ["configured"] * 3
