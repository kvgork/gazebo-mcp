# Releasing

Checklist for cutting a `gazebo-mcp` release and for the two distribution
channels a Claude user can install from.

## 1. Cut the release

Versions live in the files below and CI fails if the manifests disagree with
`pyproject.toml`:

| File | Field |
|------|-------|
| `pyproject.toml` | `project.version` |
| `pixi.toml` | `workspace.version` |
| `package.xml` | `<version>` |
| `.claude-plugin/plugin.json` | `version` |
| `.claude-plugin/marketplace.json` | `plugins[0].version` |
| `server.json` | `version` **and** `packages[0].version` |

`src/gazebo_mcp/__init__.py` reads `__version__` from installed package
metadata, so it needs no edit.

```bash
# 1. bump the versions above, then add the CHANGELOG entry
# 2. verify locally — all must pass
pixi run -e dev ruff check src tests
pixi run -e dev pytest -q -m "not gazebo"
pixi run -e full pytest -q -m "not gazebo"   # run the mock suite once in -e full
# live tests: each tests/integration/test_v040_live_*.py alone, see tests/README.md
rm -rf build dist && pixi run -e dev python -m build   # stale build/ can resurrect deleted modules

# 3. prove the wheel actually runs without the repo or ROS2 on the path
python -m venv /tmp/smoke && /tmp/smoke/bin/pip install dist/*.whl
(cd /tmp && /tmp/smoke/bin/gazebo-mcp-server --help && /tmp/smoke/bin/python -m gazebo_mcp --help)
REPO=$PWD; (cd /tmp && GAZEBO_BACKEND=mock /tmp/smoke/bin/python "$REPO/scripts/wheel_smoke.py")

# 4. tag and push — the release workflow builds and attaches the artifacts
git tag -a v0.4.0 -m "gazebo-mcp v0.4.0"
git push origin v0.4.0
```

The `release` workflow runs the mock suite and the wheel smoke test, drafts the
GitHub Release from the tag, attaches the sdist and wheel, and uses the matching `CHANGELOG.md` section as the body. Review the
draft, then publish it.

## 2. Claude Code plugin marketplace

The repository is its own marketplace — nothing is submitted anywhere, users just
point Claude Code at the repo:

```
/plugin marketplace add kvgork/gazebo-mcp
/plugin install gazebo-mcp@gazebo-mcp
```

The plugin declares one stdio MCP server in `.mcp.json`, launched through
`${CLAUDE_PLUGIN_ROOT}/run_mcp.sh`. That script prefers the repo's pixi
environment (which brings its own RoboStack ROS2) and otherwise falls back to a
sourced system ROS2 plus an installed `gazebo-mcp-server`.

**Prerequisite, unavoidable:** this server drives a real simulator, so the user
needs Gazebo locally, and either `pixi` or a ROS2 install. A plugin install alone
cannot provide those. Say so in the listing rather than letting people discover
it at first tool call.

Validate before pushing a change to the manifests:

```bash
claude plugin validate .          # if the CLI is available
python -c "import json; [json.load(open(p)) for p in ('.claude-plugin/plugin.json','.claude-plugin/marketplace.json','.mcp.json','server.json')]"
```

To additionally list in Anthropic's community marketplace, submit the repo at
<https://platform.claude.com/plugins/submit> (requires a Team/Enterprise org).

## 3. MCP registry — prepared, not yet submitted

`server.json` is written and version-locked to `pyproject.toml`, but **it has not
been published**, because it declares a `pypi` package (`gazebo-mcp`) that does
not exist on PyPI yet. Publishing the registry entry before the package exists
would list a server nobody can install.

> **Claim the PyPI name before advertising it.** `gazebo-mcp` is currently
> unregistered on PyPI. Anyone can register it and own the name that this repo's
> `server.json` points at, and `pip install gazebo-mcp` would then execute their
> code inside a ROS workspace. Do not link or publish an install instruction that
> uses the PyPI name until step 1 below has actually run — and if publishing
> keeps getting deferred, upload a placeholder to hold the name.

Order of operations when you decide to publish:

```bash
# 1. publish to PyPI first (this is the gate)
pixi run -e dev python -m build
pixi run -e dev python -m twine upload dist/*

# 2. confirm the ownership marker is present in README.md
grep -F '<!-- mcp-name: io.github.kvgork/gazebo-mcp -->' README.md

# 3. publish the registry entry
mcp-publisher login github         # OAuth; the io.github.kvgork/* namespace
mcp-publisher publish

# 4. verify
curl "https://registry.modelcontextprotocol.io/v0.1/servers?search=io.github.kvgork/gazebo-mcp"
```

If you would rather not publish to PyPI, the alternative is an `mcpb` bundle
attached to a GitHub Release and referenced from `server.json` with its SHA256 —
more work, and a worse install story for a package that needs local ROS2 anyway.

Note that `Development Status :: 3 - Alpha` in `pyproject.toml` is deliberate. Do
not claim `Production/Stable` in the same release that first ships an installable
wheel; promote it once the known limitations in `CHANGELOG.md` are closed.
