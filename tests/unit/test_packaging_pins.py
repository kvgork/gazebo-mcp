"""Text checks on the packaging and launcher files."""

import re
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]


def _read(name: str) -> str:
    return (ROOT / name).read_text()


def test_mcp_is_pinned():
    assert '"mcp>=1.27,<2"' in _read("pyproject.toml")
    assert re.search(r"^mcp>=1\.27,<2$", _read("requirements.txt"), re.M)
    assert re.search(r'^mcp = ">=1\.27,<2"$', _read("pixi.toml"), re.M)


def test_pixi_activation_env_does_not_override_caller():
    section = re.search(r"^\[activation\.env\]\n(.*?)(?=^\[|\Z)", _read("pixi.toml"), re.M | re.S)
    assert section is not None
    assert not re.search(r"^\s*GAZEBO_(BACKEND|WORLD_NAME)\s*=", section.group(1), re.M)
    assert "scripts/pixi_env_defaults.sh" in _read("pixi.toml")


def test_activation_script_sets_only_unset_values():
    script = _read("scripts/pixi_env_defaults.sh")
    assert ":-modern}" in script
    assert ":-empty}" in script


def test_launcher_uses_sim_environment_by_default():
    assert "GAZEBO_MCP_PIXI_ENV:-sim" in _read("run_mcp.sh")
