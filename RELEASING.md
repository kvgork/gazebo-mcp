# Releasing

How to release `gazebo-mcp`. A release reaches users through the Claude Code plugin
marketplace (this repository), PyPI and the MCP registry.

## 1. Cut the release

The version is written in the files below. CI fails if one of them disagrees with
`pyproject.toml`:

| File | Field |
|------|-------|
| `pyproject.toml` | `project.version` |
| `pixi.toml` | `workspace.version` |
| `.claude-plugin/plugin.json` | `version` |
| `.claude-plugin/marketplace.json` | `plugins[0].version` |
| `server.json` | `version` **and** `packages[0].version` |

`src/gazebo_mcp/__init__.py` reads `__version__` from the installed package
metadata, so it needs no edit.

1. Bump the versions, and add a `## [X.Y.Z]` section to `CHANGELOG.md`. The release
   workflow fails without it.
2. Check locally. All of these must pass:

   ```bash
   pixi run -e dev ruff check .
   pixi run -e dev python scripts/check_docs.py
   pixi run -e dev pytest -q -m "not gazebo"
   pixi run -e full pytest -q -m "not gazebo"   # the same suite in the full environment
   # live tests: run each test_v040_live_*.py file and test_demos_live.py on its
   # own, as tests/README.md describes

   python -m venv /tmp/build && /tmp/build/bin/pip install build twine trove-classifiers
   rm -rf build dist                            # a stale build/ can bring back deleted modules
   /tmp/build/bin/python -m build
   /tmp/build/bin/twine check --strict dist/*
   /tmp/build/bin/python scripts/check_classifiers.py dist/*.whl

   # the wheel must run without the repo or ROS2
   python -m venv /tmp/smoke && /tmp/smoke/bin/pip install dist/*.whl
   (cd /tmp && /tmp/smoke/bin/gazebo-mcp-server --help && /tmp/smoke/bin/python -m gazebo_mcp --help)
   REPO=$PWD; (cd /tmp && GAZEBO_BACKEND=mock /tmp/smoke/bin/python "$REPO/scripts/wheel_smoke.py")
   ```

3. Merge to `main`, then tag that commit and push the tag:

   ```bash
   git tag -a vX.Y.Z -m "gazebo-mcp vX.Y.Z"
   git push origin vX.Y.Z
   ```

4. The `release` workflow builds the sdist and wheel, checks that the tag matches the
   version, runs the mock suite and the wheel smoke test, and drafts a GitHub release
   with both files and the `CHANGELOG.md` section as its text. It can also be run by
   hand for an existing tag.
5. Review the draft and publish it. That starts the PyPI upload (section 3).
6. When the version is on PyPI, publish it to the MCP registry (section 4).

`Development Status :: 3 - Alpha` in `pyproject.toml` is deliberate. Raise it only when
the known limitations in `CHANGELOG.md` are closed.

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

**Prerequisite:** this server drives a real simulator, and installing the plugin does
not install one. With `pixi`, `/gazebo-mcp:setup` (or `./run_mcp.sh --setup`) downloads
the environment, Gazebo included. Without `pixi`, the user needs ROS2, Gazebo and the
`gazebo-mcp` package installed. Say so in the listing rather than letting people find
out at the first tool call.

Validate before pushing a change to the manifests:

```bash
claude plugin validate .          # if the CLI is available
python -c "import json; [json.load(open(p)) for p in ('.claude-plugin/plugin.json','.claude-plugin/marketplace.json','.mcp.json','server.json')]"
```

To list it in Anthropic's plugin directory as well, submit it at
<https://claude.ai/directory/manage> (needs a paid claude.ai plan). First run
`claude plugin validate . --profile directory --strict`.

## 3. PyPI

`.github/workflows/publish-pypi.yml` uploads the files attached to a published GitHub
release to <https://pypi.org/project/gazebo-mcp/>. It starts when you publish a release,
then waits until the owner approves the run in the `pypi` environment (Actions -> Publish
to PyPI -> Review deployments). **An upload is permanent:** a version number cannot be
used again, even after deleting it.

To retry a failed upload: Actions -> Publish to PyPI -> Run workflow, with the tag.

The upload uses trusted publishing, so no password or token is stored. It depends on a
GitHub environment named `pypi` with a required reviewer, and on this publisher in the
PyPI project settings:

| Field | Value |
|-------|-------|
| Owner | `kvgork` |
| Repository name | `gazebo-mcp` |
| Workflow name | `publish-pypi.yml` |
| Environment name | `pypi` |

## 4. MCP registry

The server is listed as `io.github.kvgork/gazebo-mcp`. No workflow updates the listing:
publish each version by hand, from the repository root, after it is on PyPI, because
`server.json` points at the PyPI package.

```bash
grep -F '<!-- mcp-name: io.github.kvgork/gazebo-mcp -->' README.md   # ownership marker
mcp-publisher login github         # OAuth; the io.github.kvgork/* namespace
mcp-publisher publish
curl "https://registry.modelcontextprotocol.io/v0.1/servers?search=io.github.kvgork/gazebo-mcp"
```
