"""
Live: each demo in ``demos/`` passes on a real Gazebo, and fails when the result
is wrong. Nothing is left running either way.

Run with the wrapper in ``tests/README.md``. The obstacle course takes several
minutes, so it has a longer timeout of its own.
"""

import os
import signal
import subprocess
import sys
from pathlib import Path

import pytest

from tests.integration import live_gz

pytestmark = pytest.mark.gazebo

live_gz.require_live()

DEMOS = Path(__file__).resolve().parents[2] / "demos"


# Every tick of the obstacle course is several gz calls; a loaded machine needs this long.
LONG = pytest.mark.timeout(900)


def run_python(*arguments: str) -> subprocess.CompletedProcess:
    with live_gz.live_env("demos") as patch:
        patch.setenv("GAZEBO_MCP_PIXI_ENV", "full")  # the environment with gz and pytest
        try:
            return subprocess.run(
                [sys.executable, *arguments], capture_output=True, text=True, timeout=840,
                env=dict(os.environ),
            )
        finally:
            live_gz.nothing_left()


PIXI = ["pixi", "run", "--frozen", "-e", "full", "python"]


@pytest.mark.parametrize(
    ("python", "signum"),
    [
        ([sys.executable], signal.SIGINT),
        ([sys.executable], signal.SIGTERM),
        ([sys.executable], signal.SIGKILL),
        (PIXI, signal.SIGINT),  # as Ctrl+C does it: to pixi and to the demo
        (PIXI, signal.SIGTERM),
    ],
)
def test_a_killed_demo_leaves_nothing_running(python, signum):
    with live_gz.live_env("demos") as patch:
        patch.setenv("GAZEBO_MCP_PIXI_ENV", "full")
        demo = subprocess.Popen(
            [*python, "-u", str(DEMOS / "obstacle_course.py")],
            stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True, env=dict(os.environ),
            cwd=DEMOS.parent, start_new_session=True,
        )
        try:
            for line in demo.stdout:
                if "tick   0" in line:
                    break
            running = " ".join(map(str, live_gz.partition_processes()))
            assert len(live_gz.partition_processes()) >= 3, running  # demo, bridge, gz
            if python is PIXI:
                os.killpg(demo.pid, signum)
            else:
                demo.send_signal(signum)
            errors = demo.communicate(timeout=60)[1]
        finally:
            demo.kill()
            live_gz.nothing_left(30)
    if python is not PIXI:  # pixi has an exit code of its own
        assert demo.returncode == (-9 if signum == signal.SIGKILL else 130), errors
    if signum != signal.SIGKILL:
        assert "Interrupted" in errors
    assert "Traceback" not in errors


@pytest.mark.parametrize(
    "name", ["first_world", "physics_check", pytest.param("obstacle_course", marks=LONG)]
)
def test_the_demo_passes(name):
    result = run_python(str(DEMOS / f"{name}.py"))

    assert result.returncode == 0, result.stdout + result.stderr
    assert result.stdout.rstrip().endswith("PASSED"), result.stdout


def check_failure(result: subprocess.CompletedProcess) -> None:
    assert result.returncode == 1, result.stdout + result.stderr
    assert "FAILED" in result.stderr and "  FAIL " in result.stdout, result.stdout + result.stderr


@pytest.mark.parametrize("name", ["first_world", "physics_check"])
def test_the_demo_fails_without_gravity(name, tmp_path):
    world = (DEMOS / "worlds" / "playground.sdf").read_text()
    (tmp_path / "worlds").mkdir()
    (tmp_path / "worlds" / "playground.sdf").write_text(
        world.replace('<world name="playground">', '<world name="playground"><gravity>0 0 0</gravity>')
    )
    code = (
        f"import sys, pathlib; sys.path.insert(0, {str(DEMOS)!r})\n"
        f"import _client, {name} as demo\n"
        f"_client.HERE = pathlib.Path({str(tmp_path)!r})\n"
        "demo.main()\n"
    )

    check_failure(run_python("-c", code))


@LONG
def test_the_obstacle_course_fails_when_the_goal_is_elsewhere():
    code = (
        f"import sys; sys.path.insert(0, {str(DEMOS)!r})\n"
        "import obstacle_course as demo\n"
        "demo.GOAL = (6.0, 3.0)\n"
        "demo.main()\n"
    )

    check_failure(run_python("-c", code))
