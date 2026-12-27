"""
Live: each demo in ``demos/`` passes on a real Gazebo, and fails when the result
is wrong. Nothing is left running either way.

Run with the wrapper in ``tests/README.md``. The obstacle course takes several
minutes, so it has a longer timeout of its own.
"""

import os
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
        result = subprocess.run(
            [sys.executable, *arguments], capture_output=True, text=True, timeout=840,
            env=dict(os.environ),
        )
        live_gz.nothing_left()
    return result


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
