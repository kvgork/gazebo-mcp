# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project aims to
follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.3.0] - 2026-07-25

First release installable as a wheel, and the first with a test suite running in
CI. `0.2.0` was an in-repo version that was never tagged; its changes are folded
into this entry.

### Added

- **Unified FastMCP server.** A single app serves 19 lean `world_*` / `scene_*` /
  `sensor_*` / `param_*` / `actuate_*` tools plus 69 curated legacy tools and the
  `gz://sensor/{name}` resources. It is now the only server.
- **Streamable-HTTP transport** (`--http`, default `127.0.0.1:8931`) alongside the
  default stdio transport, with per-session `Mcp-Session-Id` isolation, a session
  cap with LRU eviction, and a loud startup warning that the transport carries no
  authentication.
- **Actuation tools** — `actuate_*` for link wrenches, joint commands, and joint
  trajectories, with a JETANK joint manifest shipped as package data.
- **Sensor and parameter tools** — sensor list/snapshot/camera-image and
  parameter list/get/set across the modern, classic, mock, and node backends.
- **Capability areas** — multi-robot coordination (6 tools), advanced sensors
  (8), Nav2 navigation and path planning (10), SLAM and mapping (6), and
  developer-experience/debugging (12).
- **Backend selection** via `GAZEBO_BACKEND`: `modern` (Fortress/Garden/Harmonic),
  `classic` (deprecated), `mock` (no simulator required), and `sim_interfaces`
  (REP-2018, via `ros_gz_sim`'s gzserver component; namespace configurable with
  `GAZEBO_SIM_INTERFACES_NS`, default `/gz_server`).
- **`MockGazeboAdapter`** — a deterministic simulator-free backend, which is what
  makes the suite runnable in CI.
- **Actuation safety backstop** — bounds are clamped at the pre-adapter
  chokepoint; `GAZEBO_STRICT_BOUNDS=1` raises instead of clamping.
- **`python -m gazebo_mcp`** as an entry point alongside the `gazebo-mcp-server`
  console script, for clients that cannot resolve a console script on PATH.
- **Marketplace and registry manifests** — `.claude-plugin/plugin.json`,
  `.claude-plugin/marketplace.json`, `.mcp.json`, and `server.json`.
- **CI actually tests the project.** New jobs: the mock suite in a locked pixi
  environment, a build job that asserts the wheel ships the server package and
  smoke-tests the installed entry points without ROS2, and a manifest job that
  fails if a published manifest drifts from `pyproject.toml`'s version.
- `CHANGELOG.md` and `RELEASING.md`.

### Fixed

- **The published wheel could not start the server.** The server package lived at
  the repository root as `gz_mcp_server/`, outside the `src/` layout that
  setuptools packages, so it was absent from every built distribution while
  `fastmcp_server.main()` depended on it via a `sys.path` insertion of the repo
  root. Installing the package and running `gazebo-mcp-server` therefore failed
  outside a source checkout. The tree moved to `src/gazebo_mcp/server/` and the
  path manipulation is gone. A CI job now asserts the wheel's contents.
- **`ClassicGazeboAdapter` service calls raised `NameError`.** `_call_service`
  awaited `asyncio.sleep` in a module that never imported `asyncio` — latent
  since the adapter was introduced.
- **`run_mcp.sh` was hardcoded to a maintainer's home directory** and executed a
  module retired during the server consolidation. It now resolves its own
  location and prefers the repo's pixi environment.
- **`pytest.ini` silently shadowed `[tool.pytest.ini_options]`** in
  `pyproject.toml`, disabling `asyncio_mode`, `minversion`, and
  `--strict-config`. The configuration is consolidated into `pyproject.toml`.
- **`test_p3_progress_spike` asserted a guarantee the MCP SDK does not make.** It
  required the per-request `progress_callback` to observe every progress
  notification, but that callback is torn down when `call_tool` returns while the
  trailing notification arrives on a separate stream over Streamable HTTP — the
  behaviour `test_p5_progress` already documented as correct. The test read as
  flaky and its recorded verdict contradicted its sibling. It now asserts the
  callback is an in-order prefix of the authoritative session-level capture,
  which still gates delivery completeness.
- `verify_mcp_installation.sh` checked for two files retired during the server
  consolidation and probed `import pyyaml` (the module is `yaml`), so it reported
  failures on a healthy install and passes on a broken one.
- `deployment/gazebo-mcp.service`, `install_mcp_global.sh`,
  `scripts/show_metrics.py`, `MCP_SETUP_GUIDE.md`, the README client-config
  snippet, and the demo guide all invoked `python -m gazebo_mcp.server[.server]`,
  retired during the same consolidation. They now use `python -m gazebo_mcp`.
- Modern-backend `param_get`/`param_set` used a nonexistent transport; they now
  drive the `gz param` CLI with correctly typed payloads.
- `sensor_snapshot` on the modern backend is binary-safe and tolerates the
  multiple concatenated JSON objects `gz topic --json-output` emits under load.
- Pose readback uses the name-carrying `Pose_V` message instead of a bridged
  `TFMessage` that emitted empty frame names.
- Malformed `parameter_bridge` topic arguments in `gazebo_bridge.launch.py` made
  the bridge exit at startup and bridge nothing, including services.
- Legacy array-item schema fidelity is preserved on the unified app.
- Non-monotonic or negative trajectory `time_from_start` values are rejected.
- Validators reject non-finite numerics.
- Per-waypoint trajectory joint-limit clamping, with `joint_names` wiring.

### Changed

- The local `mcp/` package was renamed so it no longer shadows the installed MCP
  SDK, then folded into `gazebo_mcp.server` by this release.
- The hand-rolled and SDK low-level servers are retired. `gazebo-mcp-server` and
  the pixi `serve` task point at the unified app; the `-sdk` variants are gone.
- `sensor_list` accepts `response_format=detailed|concise` and `param_set`
  reports the adapter's real `applied` result rather than assuming success.
- Lint is enforced: ruff configuration moved to the `[tool.ruff.lint]` section
  and the 700+ existing findings are fixed rather than suppressed, so
  `ruff check src tests` is now a blocking CI gate.
- Redundant `sys.path` preambles were removed from test modules and shipped
  adapters in favour of pytest's `pythonpath` setting.

### Deprecated

- `ClassicGazeboAdapter` (Gazebo 11) — scheduled for removal in 2.0.0. Use the
  modern backend.

### Removed

- `scripts/test_mcp_server.py` and `scripts/verify_phase2_tools.py`, which
  imported a module retired during the server consolidation.
- The top-level `pytest.ini`.

### Known limitations

- `sensor_camera_image` on the modern backend raises `NotImplementedError`.
- The JETANK SDF is blocked upstream: several `jetank_description` links carry no
  `<inertial>` block, so `gz sdf` drops most links.
- With no Gazebo running the server falls back to the mock backend and keeps
  answering in the same shape, and several legacy `gazebo_*` tools return
  simulated results even against a live simulator. Set `GAZEBO_STRICT_BACKEND=1`
  to make a missing backend a hard failure. Auditing the remaining mock-result
  paths is tracked in `docs/implementation/REMAINING_WORK.md`.
- Concurrent real-backend HTTP sessions share one rclpy context, so the first
  teardown shuts it down for the others. Mock HTTP (the CI default) is
  unaffected.
- The package is not published to PyPI, so `server.json` is prepared but not yet
  submitted to the MCP registry. See `RELEASING.md`.

## [0.1.0] - 2026-05-13

- Initial tagged release.

[0.3.0]: https://github.com/kvgork/gazebo-mcp/releases/tag/v0.3.0
[0.1.0]: https://github.com/kvgork/gazebo-mcp/releases/tag/v0.1.0
