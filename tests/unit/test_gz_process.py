"""Supervisor and process manager, with real dummy child processes (no Gazebo)."""

import math
import os
import select
import signal
import subprocess
import sys
import tempfile
import textwrap
import threading
import time
from pathlib import Path

import pytest

from gazebo_mcp.bridge import gz_process
from gazebo_mcp.bridge.gz_process import GzProcessManager, GzStartError

SRC = Path(__file__).resolve().parents[2] / "src"

# Writes its pid to argv[1], then sleeps.
SLEEPER = textwrap.dedent("""
    import os, sys, time
    with open(sys.argv[1] + ".tmp", "w") as f:
        f.write(str(os.getpid()))
    os.replace(sys.argv[1] + ".tmp", sys.argv[1])
    time.sleep(60)
""")
# Survives SIGINT and SIGTERM, noting each in argv[1] + ".signals".
STUBBORN = textwrap.dedent("""
    import signal, sys

    def note(signum, frame):
        with open(sys.argv[1] + ".signals", "a") as f:
            f.write(signal.Signals(signum).name + chr(10))

    signal.signal(signal.SIGINT, note)
    signal.signal(signal.SIGTERM, note)
""") + SLEEPER
# Leaves a sleeping grandchild behind and exits.
ORPHANER = textwrap.dedent("""
    import subprocess, sys, time, os
    subprocess.Popen([sys.executable, "-c", sys.argv[2], sys.argv[1]])
    deadline = time.monotonic() + 10
    while not os.path.exists(sys.argv[1]) and time.monotonic() < deadline:
        time.sleep(0.02)
    sys.exit(3)
""")

ALL_PLUGINS = "".join(
    f'<plugin filename="gz-sim-{slug}-system" name="gz::sim::systems::{name}"/>'
    for slug, name in (
        ("physics", "Physics"),
        ("user-commands", "UserCommands"),
        ("scene-broadcaster", "SceneBroadcaster"),
        ("contact", "Contact"),
        ("sensors", "Sensors"),
        ("apply-link-wrench", "ApplyLinkWrench"),
    )
)


def write_world(tmp_path, body="", name="dummy"):
    path = tmp_path / "world.sdf"
    path.write_text(f'<?xml version="1.0"?><sdf version="1.9"><world name="{name}">{body}</world></sdf>')
    return str(path)


def wait_for(predicate, timeout):
    deadline = time.monotonic() + timeout
    while time.monotonic() < deadline:
        if predicate():
            return True
        time.sleep(0.05)
    return bool(predicate())


def gone(pid):
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return True
    return False


def group_gone(pgid):
    try:
        os.killpg(pgid, 0)
    except ProcessLookupError:
        return True
    return False


def read_pid(path):
    assert wait_for(path.exists, 10), "child never started"
    return int(path.read_text())


# -- builders and SDF helpers ------------------------------------------------


@pytest.mark.parametrize(
    ("paused", "headless", "record", "playback"),
    [
        (False, False, None, None),
        (True, False, None, None),
        (False, True, "/rec", None),
        (False, True, None, "/play"),
    ],
)
def test_build_gz_command(paused, headless, record, playback):
    sdf = None if playback else "/w.sdf"
    command = gz_process.build_gz_command(
        sdf, paused=paused, record_path=record, playback_path=playback, headless_rendering=headless
    )
    expected = ["sim", "-s"]
    if not paused:
        expected.append("-r")
    if headless:
        expected += ["--headless-rendering", "--render-engine-api-backend", "egl"]
    if record:
        expected += ["--record-path", record]
    expected += ["--playback", playback] if playback else [sdf]
    assert os.path.basename(command[0]) == "gz"
    assert command[1:] == expected


@pytest.mark.parametrize(("sdf", "playback"), [(None, None), ("/w.sdf", "/play")])
def test_build_gz_command_needs_exactly_one_source(sdf, playback):
    with pytest.raises(ValueError):
        gz_process.build_gz_command(
            sdf, paused=False, record_path=None, playback_path=playback, headless_rendering=False
        )


def test_world_name_from_sdf(tmp_path):
    assert gz_process.world_name_from_sdf(write_world(tmp_path, name="lab")) == "lab"


@pytest.mark.parametrize("text", ["<sdf><world name='x'>", "<sdf/>", "<sdf><world/></sdf>"])
def test_world_name_from_bad_sdf(tmp_path, text):
    path = tmp_path / "bad.sdf"
    path.write_text(text)
    with pytest.raises(ValueError):
        gz_process.world_name_from_sdf(str(path))


def test_initial_models_from_sdf(tmp_path):
    body = (
        f'<model name="a"><pose>1 2 3 0 0 {math.pi / 2}</pose></model>'
        '<model name="b"><link name="l"/><model name="nested"/></model>'
        '<model name="c"><pose degrees="true">0 0 0 180 0 0</pose></model>'
    )
    models = gz_process.initial_models_from_sdf(write_world(tmp_path, body))
    assert set(models) == {"a", "b", "c"}
    assert models["a"]["position"] == [1.0, 2.0, 3.0]
    assert models["a"]["orientation"] == pytest.approx([0, 0, math.sqrt(0.5), math.sqrt(0.5)])
    assert models["b"] == {"position": [0.0, 0.0, 0.0], "orientation": [0.0, 0.0, 0.0, 1.0]}
    assert models["c"]["orientation"] == pytest.approx([1, 0, 0, 0])


def test_missing_systems_all_present(tmp_path):
    assert gz_process.missing_systems(write_world(tmp_path, ALL_PLUGINS)) == {}


def test_missing_systems_no_plugins_keeps_gz_defaults(tmp_path):
    missing = gz_process.missing_systems(write_world(tmp_path))
    assert set(missing) == {"Contact", "Sensors", "ApplyLinkWrench"}
    assert missing["ApplyLinkWrench"] == "actuate_wrench"


def test_missing_systems_only_physics(tmp_path):
    body = '<plugin filename="gz-sim-physics-system" name="gz::sim::systems::Physics"/>'
    missing = gz_process.missing_systems(write_world(tmp_path, body))
    assert set(missing) == {
        "UserCommands", "SceneBroadcaster", "Contact", "Sensors", "ApplyLinkWrench"
    }


def test_transport_log_sql_path(tmp_path, monkeypatch):
    conda, prefix = tmp_path / "conda", tmp_path / "prefix"
    monkeypatch.setenv("CONDA_PREFIX", str(conda))
    monkeypatch.setattr(sys, "prefix", str(prefix))
    assert gz_process.transport_log_sql_path() is None
    in_prefix = prefix / "share" / "gz" / "gz-transport13" / "sql"
    in_prefix.mkdir(parents=True)
    assert gz_process.transport_log_sql_path() == str(in_prefix)
    in_conda = conda / "share" / "gz" / "gz-transport13" / "sql"
    in_conda.mkdir(parents=True)
    assert gz_process.transport_log_sql_path() == str(in_conda)


def test_bridge_args():
    args = gz_process.bridge_args("lab")
    assert [a.split("@")[0] for a in args] == [
        "/world/lab/create", "/world/lab/remove", "/world/lab/set_pose"
    ]


def test_default_probes_use_gz_cli(monkeypatch):
    import types

    import gazebo_mcp.bridge

    fake = types.ModuleType("gazebo_mcp.bridge.gz_cli")
    fake.world_stats = lambda world: {"iterations": 1} if world == "up" else None
    fake.list_worlds = lambda: ["up"]
    fake.gz_bin = lambda: "/fake/gz"
    monkeypatch.setitem(sys.modules, fake.__name__, fake)
    monkeypatch.setattr(gazebo_mcp.bridge, "gz_cli", fake, raising=False)
    manager = GzProcessManager()
    assert manager._ready_probe("up") and not manager._ready_probe("down")
    assert manager._live_worlds() == ["up"]
    assert manager._gz_bin() == "/fake/gz"


# -- supervisor alone --------------------------------------------------------


@pytest.fixture
def supervise(tmp_path):
    started = []

    def start(*command):
        process = subprocess.Popen(
            [sys.executable, "-I", gz_process._SUPERVISOR_PATH,
             "--log", str(tmp_path / "sup.log"), "--", *command],
            stdin=subprocess.PIPE,
            start_new_session=True,
        )
        started.append(process)
        return process

    yield start
    for process in started:
        if not group_gone(process.pid):
            os.killpg(process.pid, signal.SIGKILL)
        process.stdin.close()
        process.wait(timeout=10)


@pytest.mark.parametrize("how", ["stdin_eof", "sigterm"])
def test_supervisor_stops_child(tmp_path, supervise, how):
    pidfile = tmp_path / "child.pid"
    supervisor = supervise(sys.executable, "-c", SLEEPER, str(pidfile))
    child = read_pid(pidfile)
    began = time.monotonic()
    if how == "stdin_eof":
        supervisor.stdin.close()
    else:
        supervisor.terminate()
    supervisor.wait(timeout=8)
    assert wait_for(lambda: gone(child), 8 - (time.monotonic() - began))
    assert group_gone(supervisor.pid)


def test_supervisor_exits_with_child_code(supervise):
    supervisor = supervise(sys.executable, "-c", "raise SystemExit(7)")
    assert supervisor.wait(timeout=10) == 7


def test_supervisor_logs_a_missing_command(tmp_path, supervise):
    assert supervise(str(tmp_path / "no-such-binary")).wait(timeout=10) == 127
    assert "cannot start" in (tmp_path / "sup.log").read_text()


def test_supervisor_cleans_up_what_the_child_left(tmp_path, supervise):
    pidfile = tmp_path / "grandchild.pid"
    supervisor = supervise(sys.executable, "-c", ORPHANER, str(pidfile), SLEEPER)
    grandchild = read_pid(pidfile)
    assert supervisor.wait(timeout=10) == 3
    assert wait_for(lambda: gone(grandchild), 8)


def test_default_grace_periods():
    from gazebo_mcp.bridge import gz_supervisor

    assert (gz_supervisor.SIGINT_WAIT_S, gz_supervisor.SIGTERM_WAIT_S) == (5.0, 3.0)


# -- manager -----------------------------------------------------------------


@pytest.fixture
def make_manager(tmp_path):
    managers = []

    def make(script=SLEEPER, **kwargs):
        pidfile = tmp_path / f"gz{len(managers)}.pid"
        calls = []

        def probe(world):
            calls.append(world)
            return len(calls) >= 3 and pidfile.exists()

        options = {
            "command_builder": lambda sdf, **_: [sys.executable, "-c", script, str(pidfile)],
            "ready_probe": probe,
            "live_worlds": lambda: [],
            "gz_bin": lambda: "gz",
            "bridge_bin": lambda: None,
        }
        options.update(kwargs)
        manager = GzProcessManager(**options)
        manager.pidfile, manager.probe_calls = pidfile, calls
        managers.append(manager)
        return manager

    yield make
    for manager in managers:
        manager.stop()


def test_start_and_stop(tmp_path, make_manager):
    manager = make_manager()
    handle = manager.start(write_world(tmp_path), with_ros_bridge=False, ready_timeout=15)
    child = read_pid(manager.pidfile)
    assert handle.world == "dummy"
    assert handle.pid == handle.pgid != os.getpgrp()
    assert handle.bridge_pid is None and handle.warnings == []
    assert len(manager.probe_calls) >= 3
    assert manager.is_managed("dummy") and not manager.is_managed("other")

    result = manager.stop()
    assert result == {
        "stopped": True, "world": "dummy", "forced": False,
        "record_path": None, "tlog_bytes": None,
    }
    assert group_gone(handle.pgid) and gone(child)
    assert manager.handle is None
    assert not manager.is_managed("dummy")
    assert manager.stop()["stopped"] is False


def test_second_start_is_refused(tmp_path, make_manager):
    manager = make_manager()
    world = write_world(tmp_path)
    manager.start(world, ready_timeout=15)
    with pytest.raises(GzStartError) as error:
        manager.start(world)
    assert error.value.code == "WORLD_ALREADY_RUNNING"


@pytest.mark.parametrize(
    ("kwargs", "code"),
    [
        ({"live_worlds": lambda: ["dummy"]}, "WORLD_ALREADY_RUNNING"),
        ({"gz_bin": lambda: None}, "GZ_CLI_NOT_FOUND"),
    ],
)
def test_start_refusals_spawn_nothing(tmp_path, make_manager, kwargs, code):
    manager = make_manager(**kwargs)
    with pytest.raises(GzStartError) as error:
        manager.start(write_world(tmp_path))
    assert error.value.code == code
    assert manager.handle is None and not manager.pidfile.exists()


def test_never_ready_leaves_no_child(tmp_path, make_manager):
    script = "print('boom from the child', flush=True)\n" + SLEEPER
    manager = make_manager(script=script, ready_probe=lambda world: False)
    with pytest.raises(GzStartError) as error:
        manager.start(write_world(tmp_path), ready_timeout=1.0)
    assert error.value.code == "WORLD_START_FAILED"
    assert "boom from the child" in str(error.value)
    child = read_pid(manager.pidfile)
    assert wait_for(lambda: gone(child), 8)
    assert manager.handle is None


def test_child_exiting_early_fails_the_start(tmp_path, make_manager):
    manager = make_manager(script="raise SystemExit('no display')")
    with pytest.raises(GzStartError) as error:
        manager.start(write_world(tmp_path), ready_timeout=15)
    assert error.value.code == "WORLD_START_FAILED"
    assert "no display" in str(error.value)


def test_concurrent_starts_give_one_world(tmp_path, make_manager):
    manager = make_manager()
    world = write_world(tmp_path)
    outcomes = []

    def run():
        try:
            outcomes.append(manager.start(world, ready_timeout=15).world)
        except GzStartError as exc:
            outcomes.append(exc.code)

    threads = [threading.Thread(target=run) for _ in range(2)]
    for thread in threads:
        thread.start()
    for thread in threads:
        thread.join(timeout=30)
    assert sorted(outcomes) == ["WORLD_ALREADY_RUNNING", "dummy"]


def test_empty_recording_reports_zero_bytes(tmp_path, make_manager):
    record = tmp_path / "rec"
    record.mkdir()
    (record / "state.tlog").write_bytes(b"")
    manager = make_manager()
    manager.start(write_world(tmp_path), record_path=str(record), ready_timeout=15)
    result = manager.stop()
    assert result["record_path"] == str(record)
    assert result["tlog_bytes"] == 0


def _replace_supervisor(tmp_path, monkeypatch, body):
    path = tmp_path / "supervisor.py"
    path.write_text(body)
    monkeypatch.setattr(gz_process, "_SUPERVISOR_PATH", str(path))


def test_stubborn_child_is_killed_and_reported(tmp_path, monkeypatch, make_manager):
    # The real supervisor with shorter grace periods: only the order matters here.
    _replace_supervisor(tmp_path, monkeypatch, textwrap.dedent(f"""
        import importlib.util, sys
        spec = importlib.util.spec_from_file_location("sup", {gz_process._SUPERVISOR_PATH!r})
        sup = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(sup)
        sup.SIGINT_WAIT_S = sup.SIGTERM_WAIT_S = 0.3
        sys.exit(sup.main(sys.argv[1:]))
    """))
    manager = make_manager(script=STUBBORN)
    handle = manager.start(write_world(tmp_path), ready_timeout=15)
    child = read_pid(manager.pidfile)
    assert manager.stop()["forced"] is True
    assert wait_for(lambda: gone(child) and group_gone(handle.pgid), 8)
    signals = Path(f"{manager.pidfile}.signals").read_text().split()
    assert signals == ["SIGINT", "SIGTERM"]


def test_supervisor_that_cannot_start_says_why(tmp_path, monkeypatch, make_manager):
    _replace_supervisor(tmp_path, monkeypatch, "raise RuntimeError('supervisor broke here')\n")
    manager = make_manager()
    with pytest.raises(GzStartError) as error:
        manager.start(write_world(tmp_path), ready_timeout=15)
    assert error.value.code == "WORLD_START_FAILED"
    assert "supervisor broke here" in str(error.value)


def test_supervisor_start_imports_nothing_from_the_package(tmp_path, monkeypatch, make_manager):
    launches = []
    real_popen = subprocess.Popen

    def record(argv, **kwargs):
        launches.append(argv)
        return real_popen(argv, **kwargs)

    monkeypatch.setattr(subprocess, "Popen", record)
    manager = make_manager()
    manager.start(write_world(tmp_path), ready_timeout=15)
    manager.stop()
    monkeypatch.setattr(subprocess, "Popen", real_popen)

    # The manager's own launch line, with a command that ends at once.
    head = launches[0][: launches[0].index("--log")]
    imports = tmp_path / "importtime.txt"
    with open(imports, "w") as stderr:
        supervisor = subprocess.Popen(
            [head[0], "-X", "importtime", *head[1:],
             "--log", str(tmp_path / "s.log"), "--", sys.executable, "-c", "pass"],
            stdin=subprocess.PIPE,  # held open, or the supervisor stops the command
            stderr=stderr,
            start_new_session=True,
        )
        try:
            assert supervisor.wait(timeout=30) == 0
        finally:
            supervisor.stdin.close()
            supervisor.wait(timeout=10)
    report = imports.read_text()
    assert "import time:" in report and "subprocess" in report
    assert "gazebo_mcp" not in report
    assert "rclpy" not in report


def test_killed_supervisor_clears_the_handle_and_its_group(tmp_path, make_manager):
    manager = make_manager()
    handle = manager.start(write_world(tmp_path), ready_timeout=15)
    child = read_pid(manager.pidfile)
    os.kill(handle.pid, signal.SIGKILL)
    assert wait_for(lambda: manager.handle is None, 8)
    assert wait_for(lambda: gone(child), 8)


def _fake_bridge(tmp_path, body):
    path = tmp_path / "parameter_bridge"
    path.write_text(f"#!{sys.executable}\n{body}\n")
    path.chmod(0o755)
    return str(path)


def test_bridge_runs_and_stops_with_the_world(tmp_path, monkeypatch, make_manager):
    monkeypatch.setattr(gz_process, "BRIDGE_SETTLE_S", 0.1)  # this bridge stays up
    binary = _fake_bridge(tmp_path, "import time; time.sleep(60)")
    manager = make_manager(bridge_bin=lambda: binary)
    handle = manager.start(write_world(tmp_path), ready_timeout=15)
    assert handle.bridge_pid and not gone(handle.bridge_pid)
    assert manager.stop()["forced"] is False
    assert wait_for(lambda: group_gone(handle.bridge_pid), 8)


@pytest.mark.parametrize("exists", [True, False])
def test_unusable_bridge_is_a_warning(tmp_path, make_manager, exists):
    binary = _fake_bridge(tmp_path, "raise SystemExit(1)") if exists else None
    manager = make_manager(bridge_bin=lambda: binary)
    handle = manager.start(write_world(tmp_path), ready_timeout=15)
    assert handle.bridge_pid is None
    assert len(handle.warnings) == 1 and "ROS_BRIDGE_UNAVAILABLE" in handle.warnings[0]


def test_reset_process_manager_stops_the_world(tmp_path, monkeypatch, make_manager):
    manager = make_manager()
    monkeypatch.setattr(gz_process, "_manager", manager)
    handle = gz_process.get_process_manager().start(write_world(tmp_path), ready_timeout=15)
    gz_process.reset_process_manager()
    assert gz_process._manager is None
    assert group_gone(handle.pgid)


# -- parent death ------------------------------------------------------------


def test_parent_death_takes_the_world_down(tmp_path):
    """SIGKILL the process owning the manager: supervisor and child must die."""
    pidfile = tmp_path / "child.pid"
    driver = tmp_path / "driver.py"
    driver.write_text(textwrap.dedent("""
        import os, sys, threading, time
        from gazebo_mcp.bridge.gz_process import GzProcessManager

        world, pidfile, sleeper = sys.argv[1:]
        manager = GzProcessManager(
            command_builder=lambda sdf, **_: [sys.executable, "-c", sleeper, pidfile],
            ready_probe=lambda name: os.path.exists(pidfile),
            live_worlds=lambda: [],
            gz_bin=lambda: "gz",
            bridge_bin=lambda: None,
            conflict_probe=lambda name, pgid: None,
        )
        # Start from a thread that ends, as asyncio.to_thread would.
        thread = threading.Thread(target=manager.start, args=(world,))
        thread.start()
        thread.join()
        print(manager.handle.pid, open(pidfile).read(), flush=True)
        time.sleep(60)
    """))
    path = os.pathsep.join([str(SRC), os.environ.get("PYTHONPATH", "")])
    parent = subprocess.Popen(
        [sys.executable, str(driver), write_world(tmp_path), str(pidfile), SLEEPER],
        stdout=subprocess.PIPE,
        text=True,
        env={**os.environ, "PYTHONPATH": path},
    )
    pids = []
    try:
        assert select.select([parent.stdout], [], [], 30)[0], "driver printed nothing"
        pids = [int(p) for p in parent.stdout.readline().split()]
        assert len(pids) == 2
        time.sleep(1.5)
        assert not any(gone(pid) for pid in pids), "died while the parent was alive"

        parent.send_signal(signal.SIGKILL)
        parent.wait(timeout=10)
        assert wait_for(lambda: all(gone(pid) for pid in pids), 10), "left running"
    finally:
        parent.kill()
        parent.wait(timeout=10)
        parent.stdout.close()
        if pids and not group_gone(pids[0]):
            os.killpg(pids[0], signal.SIGKILL)


# -- review findings ---------------------------------------------------------


@pytest.fixture
def private_tmp(tmp_path, monkeypatch):
    """Send this test's gz_mcp_*.log files to a directory it can inspect."""
    path = tmp_path / "logs"
    path.mkdir()
    monkeypatch.setattr(tempfile, "tempdir", str(path))
    return path


def logs(directory):
    return sorted(directory.glob("gz_mcp_*.log"))


def zombie_or_gone(pid):
    try:
        with open(f"/proc/{pid}/stat", "rb") as stat:
            return stat.read().rsplit(b")", 1)[1].split()[0] in (b"Z", b"X")
    except OSError:
        return True


def test_unlistable_worlds_refuse_the_start(tmp_path, make_manager):
    manager = make_manager(live_worlds=lambda: None)
    with pytest.raises(GzStartError) as error:
        manager.start(write_world(tmp_path), ready_timeout=15)
    assert error.value.code == "WORLD_START_FAILED"
    assert "list" in str(error.value)
    assert not manager.pidfile.exists()


def test_world_answering_before_the_spawn_refuses_the_start(tmp_path, make_manager):
    manager = make_manager(ready_probe=lambda world: True)
    with pytest.raises(GzStartError) as error:
        manager.start(write_world(tmp_path), ready_timeout=15)
    assert error.value.code == "WORLD_ALREADY_RUNNING"
    assert not manager.pidfile.exists()


def test_world_of_someone_else_is_not_adopted(tmp_path, make_manager, private_tmp):
    seen = []

    def conflict(world, pgid):
        seen.append((world, pgid))
        return "another process publishes this world"

    manager = make_manager(conflict_probe=conflict)
    with pytest.raises(GzStartError) as error:
        manager.start(write_world(tmp_path), ready_timeout=15)
    assert error.value.code == "WORLD_ALREADY_RUNNING"
    assert seen and seen[0][0] == "dummy"
    assert manager.handle is None and group_gone(seen[0][1])
    assert logs(private_tmp) == []


LISTENER = textwrap.dedent("""
    import socket, sys, time
    sock = socket.socket()
    sock.bind(("127.0.0.1", 0))
    sock.listen()
    print(sock.getsockname()[1], flush=True)
    time.sleep(60)
""")


def _topic_info(*ports):
    publishers = "".join(f"  tcp://127.0.0.1:{port}, gz.msgs.WorldStatistics\n" for port in ports)
    return f"Publishers [Address, Message Type]:\n{publishers}No subscribers on topic\n"


def test_conflict_probe_tells_our_publisher_from_another(monkeypatch):
    from gazebo_mcp.bridge import gz_cli

    listener = subprocess.Popen(
        [sys.executable, "-c", LISTENER], stdout=subprocess.PIPE, text=True,
        start_new_session=True,
    )
    try:
        port = int(listener.stdout.readline())
        output = [_topic_info(port)]
        monkeypatch.setattr(
            gz_cli, "run_gz",
            lambda args, timeout: subprocess.CompletedProcess(args, 0, output[0], ""),
        )
        probe = gz_process._default_conflict_probe
        assert probe("dummy", listener.pid) is None
        assert "another process" in probe("dummy", os.getpgrp())
        output[0] = _topic_info(port, port + 1)
        assert "2 servers" in probe("dummy", listener.pid)
        # Nothing to go by is not a conflict.
        monkeypatch.setattr(gz_cli, "run_gz", lambda args, timeout: None)
        assert probe("dummy", os.getpgrp()) is None
    finally:
        listener.kill()
        listener.wait(timeout=10)
        listener.stdout.close()


def test_errors_logged_by_a_running_gazebo_become_warnings(tmp_path, make_manager):
    script = (
        "print('[Msg] loading', flush=True)\n"
        "print('[Err] [SystemLoader.cc:1] Failed to load system plugin', flush=True)\n"
    ) + SLEEPER
    manager = make_manager(script=script)
    handle = manager.start(write_world(tmp_path), with_ros_bridge=False, ready_timeout=15)
    assert len(handle.warnings) == 1
    assert "Failed to load system plugin" in handle.warnings[0]
    assert "loading" not in handle.warnings[0]


def test_crashed_world_keeps_its_evidence(tmp_path, make_manager, private_tmp, monkeypatch):
    monkeypatch.setattr(gz_process, "BRIDGE_SETTLE_S", 0.1)
    binary = _fake_bridge(tmp_path, "import time; time.sleep(60)")
    record = tmp_path / "rec"
    record.mkdir()
    (record / "state.tlog").write_bytes(b"12345")
    script = "print('segfault soon', flush=True)\n" + SLEEPER
    manager = make_manager(script=script, bridge_bin=lambda: binary)
    handle = manager.start(write_world(tmp_path), record_path=str(record), ready_timeout=15)
    assert manager.died is None

    os.kill(read_pid(manager.pidfile), signal.SIGKILL)
    # Nobody asks: the manager notices by itself and takes the bridge down.
    assert wait_for(lambda: zombie_or_gone(handle.bridge_pid), 10), "bridge left running"
    assert wait_for(lambda: logs(private_tmp) == [], 10), "logs left behind"
    assert manager.handle is None
    assert manager.died["world"] == "dummy"

    result = manager.stop()
    assert result["stopped"] is False and result["died"] is True
    assert result["world"] == "dummy"
    assert result["exit_code"] == 128 + signal.SIGKILL
    assert "segfault soon" in result["log_tail"]
    assert (result["record_path"], result["tlog_bytes"]) == (str(record), 5)
    assert manager.died is None
    assert "died" not in manager.stop()


def test_a_new_start_clears_the_death(tmp_path, make_manager):
    manager = make_manager()
    world = write_world(tmp_path)
    manager.start(world, ready_timeout=15)
    os.kill(read_pid(manager.pidfile), signal.SIGKILL)
    assert wait_for(lambda: manager.died is not None, 10)
    manager.pidfile.unlink()
    manager.probe_calls.clear()
    manager.start(world, ready_timeout=15)
    assert manager.died is None


def test_stop_interrupts_a_start(tmp_path, make_manager, private_tmp):
    manager = make_manager(ready_probe=lambda world: False)
    outcomes = []

    def run():
        try:
            manager.start(write_world(tmp_path), ready_timeout=60)
        except GzStartError as exc:
            outcomes.append(exc)

    thread = threading.Thread(target=run, daemon=True)
    thread.start()
    child = read_pid(manager.pidfile)
    began = time.monotonic()
    result = manager.stop()
    assert time.monotonic() - began < 10
    thread.join(timeout=10)
    assert result["stopped"] is True and result["cancelled_start"] is True
    assert result["world"] == "dummy"
    assert outcomes[0].code == "WORLD_START_FAILED" and "world_stop" in str(outcomes[0])
    assert wait_for(lambda: gone(child), 8)
    assert logs(private_tmp) == []
    assert manager.stop()["stopped"] is False


def test_a_reaped_child_is_never_signalled(monkeypatch):
    process = subprocess.Popen([sys.executable, "-c", "pass"], start_new_session=True)
    process.wait(timeout=10)
    sent = []
    monkeypatch.setattr(os, "killpg", lambda *args: sent.append(args))
    assert gz_process._kill_group(process) is False
    assert sent == []


def test_killed_supervisor_takes_gazebo_along(tmp_path, supervise):
    """Nobody is left to clean up: the supervisor is SIGKILLed and no one kills its group."""
    pidfile = tmp_path / "child.pid"
    supervisor = supervise(sys.executable, "-c", SLEEPER, str(pidfile))
    child = read_pid(pidfile)
    supervisor.kill()
    supervisor.wait(timeout=10)
    assert wait_for(lambda: zombie_or_gone(child), 8), "Gazebo survived its supervisor"


@pytest.mark.parametrize(("how", "kept"), [("stdin_eof", False), ("sigterm", True)])
def test_supervisor_removes_the_log_nobody_will_read(tmp_path, supervise, how, kept):
    pidfile = tmp_path / "child.pid"
    supervisor = supervise(sys.executable, "-c", SLEEPER, str(pidfile))
    read_pid(pidfile)
    supervisor.stdin.close() if how == "stdin_eof" else supervisor.terminate()
    supervisor.wait(timeout=8)
    assert (tmp_path / "sup.log").exists() is kept


def test_a_listed_topic_that_nobody_publishes_is_not_a_world(tmp_path, make_manager):
    """`gz topic -l` also lists a topic that only has a listener."""
    name = gz_process.world_name_from_sdf(write_world(tmp_path))
    manager = make_manager(live_worlds=lambda: [name], is_published=lambda world: False)
    assert manager.start(write_world(tmp_path), ready_timeout=15).world == name

    taken = make_manager(live_worlds=lambda: [name], is_published=lambda world: True)
    with pytest.raises(GzStartError) as error:
        taken.start(write_world(tmp_path), ready_timeout=15)
    assert error.value.code == "WORLD_ALREADY_RUNNING"


def test_log_tail_has_no_colour_codes(tmp_path):
    log = tmp_path / "gz.log"
    log.write_text("\x1b[1;31m[Err]\x1b[0m broken\n")
    assert gz_process._log_tail(str(log)) == "[Err] broken"
