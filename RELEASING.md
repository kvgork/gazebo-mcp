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
git tag -a vX.Y.Z -m "gazebo-mcp vX.Y.Z"
git push origin vX.Y.Z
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

To list it in Anthropic's plugin directory as well, submit it at
<https://claude.ai/directory/manage> (needs a paid claude.ai plan). First run
`claude plugin validate . --profile directory --strict`.

## 3. PyPI

`.github/workflows/publish-pypi.yml` uploads the files attached to a published GitHub
release. It runs when you publish a release, or by hand for an existing tag. It uses
trusted publishing, so no password or token is stored. **An upload is permanent:** a
version number cannot be used again, even after deleting it.

Set it up once, before the first upload:

1. On GitHub: Settings -> Environments -> New environment, named `pypi`. Add yourself as
   a required reviewer if every upload should wait for your approval.
2. On <https://pypi.org/manage/account/publishing/>, add a pending publisher:

   | Field | Value |
   |-------|-------|
   | PyPI project name | `gazebo-mcp` |
   | Owner | `kvgork` |
   | Repository name | `gazebo-mcp` |
   | Workflow name | `publish-pypi.yml` |
   | Environment name | `pypi` |

3. Publish a release. The first one that can go to PyPI is v0.4.1: PyPI rejects the v0.4.0
   files because of an unknown classifier. To retry an upload: Actions -> Publish to PyPI ->
   Run workflow, with the tag.

A pending publisher does **not** reserve the name; only the first upload does. Until then
anyone can register `gazebo-mcp`, and `pip install gazebo-mcp` would run their code. Do not
advertise that command before the upload.

## 4. MCP registry

`server.json` is written and version-locked to `pyproject.toml`, but not published. It
points at the PyPI package, so publish that first.

```bash
grep -F '<!-- mcp-name: io.github.kvgork/gazebo-mcp -->' README.md   # ownership marker
mcp-publisher login github         # OAuth; the io.github.kvgork/* namespace
mcp-publisher publish
curl "https://registry.modelcontextprotocol.io/v0.1/servers?search=io.github.kvgork/gazebo-mcp"
```

Note that `Development Status :: 3 - Alpha` in `pyproject.toml` is deliberate. Do
not claim `Production/Stable` in the same release that first ships an installable
wheel; promote it once the known limitations in `CHANGELOG.md` are closed.
