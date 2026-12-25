"""``run_mcp.sh`` with a fake ``pixi``: first start, setup, and plugin updates."""

import os
import shutil
import subprocess
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
FAKE_PIXI = """#!/bin/sh
echo "$@" >> "$PIXI_CALLS"
echo "PYTHONPATH=$PYTHONPATH" >> "$PIXI_CALLS"
"""


@pytest.fixture
def launch(tmp_path):
    """``launch(version, *args, data=...)`` runs that plugin version's launcher."""
    calls, bin_dir = tmp_path / "calls", tmp_path / "bin"
    calls.touch()
    bin_dir.mkdir()
    (bin_dir / "pixi").write_text(FAKE_PIXI)
    (bin_dir / "pixi").chmod(0o755)

    def run(version, *args, data=None):
        home = tmp_path / "cache dir" / version
        if not home.exists():
            home.mkdir(parents=True)
            shutil.copy(ROOT / "run_mcp.sh", home)
            for name in ("pixi.toml", "pixi.lock", "pyproject.toml", "README.md", "LICENSE"):
                (home / name).write_text(version)
            for name in ("src", "scripts"):
                (home / name).mkdir()
        env = {"PATH": f"{bin_dir}:/usr/bin:/bin", "PIXI_CALLS": str(calls)}
        if data is not None:
            env["CLAUDE_PLUGIN_DATA"] = str(data)
        calls.write_text("")
        result = subprocess.run(
            [str(home / "run_mcp.sh"), *args], env=env, capture_output=True, text=True, timeout=20
        )
        return result, calls.read_text(), home

    return run


def mark_installed(workspace, env="sim"):
    marker = workspace / ".pixi" / "envs" / env / "conda-meta" / "pixi"
    marker.parent.mkdir(parents=True)
    marker.touch()


def test_first_start_says_what_to_run_and_downloads_nothing(launch, tmp_path):
    result, calls, home = launch("1", data=tmp_path / "data dir")
    assert result.returncode == 1 and calls == ""
    assert result.stdout == ""  # stdout belongs to the MCP protocol
    assert "/gazebo-mcp:setup" in result.stderr and "--setup" in result.stderr


def test_the_printed_command_works_when_paths_have_spaces(launch, tmp_path):
    result, _, _ = launch("1", data=tmp_path / "data dir")
    command = result.stderr.split("in a terminal: ")[1].strip()
    env = {"PATH": f"{tmp_path / 'bin'}:/usr/bin:/bin", "PIXI_CALLS": str(tmp_path / "calls")}
    subprocess.run(["bash", "-c", command], env=env, check=True, timeout=20)
    assert "install --frozen" in (tmp_path / "calls").read_text()
    assert (tmp_path / "data dir" / "workspace" / "pixi.lock").read_text() == "1"


def test_an_interrupted_installation_does_not_count(launch, tmp_path):
    (tmp_path / "data/workspace/.pixi/envs/sim/conda-meta").mkdir(parents=True)
    result, calls, _ = launch("1", data=tmp_path / "data")
    assert result.returncode == 1 and calls == ""


def test_an_update_reuses_the_environment_and_runs_the_new_code(launch, tmp_path):
    workspace = tmp_path / "data" / "workspace"
    launch("1", "--setup", data=tmp_path / "data")
    mark_installed(workspace)
    launch("1", data=tmp_path / "data")
    result, calls, home = launch("2", data=tmp_path / "data")
    assert result.returncode == 0, result.stderr
    assert f"--manifest-path {workspace}/pixi.toml -e sim" in calls
    assert f"PYTHONPATH={home}/src" in calls
    assert (workspace / "pixi.lock").read_text() == "2"
    assert os.readlink(workspace / "src") == str(home / "src")


def test_a_clone_uses_its_own_environment(launch):
    result, calls, home = launch("1")
    assert result.returncode == 1 and "/gazebo-mcp:setup" not in result.stderr
    mark_installed(home)
    result, calls, _ = launch("1", "--http")
    assert result.returncode == 0
    assert f"--manifest-path {home}/pixi.toml -e sim python -m gazebo_mcp --http" in calls
