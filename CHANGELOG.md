# Changelog

All notable changes to this project are documented here. The format follows
[Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and the project aims to
follow [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.5.0] - 2026-12-27

A cleanup release: tool names and schemas are the same as in 0.4.1. It also fixes
three bugs in the server and has new demos.

### Breaking changes

Code that imports the package can break. Removed, all unused by the server:

- Modules `gazebo_mcp.config`, `gazebo_mcp.utils.profiler` and
  `gazebo_mcp.bridge.world_provisioner`.
- `GazeboBridgeNode.provisioner`.
- `gazebo_mcp.utils.converters`: `json_to_ros_msg`, `poses_to_dict_list`,
  `dict_list_to_poses`.
- `gazebo_mcp.utils.geometry.wrap_to_pi` (use `normalize_angle`).
- `gazebo_mcp.utils.logger`: `log_sensor_event`, `log_world_event`,
  `set_global_log_level`, `configure_file_logging`, `timed_operation`.
- `gazebo_mcp.utils.validators`: `validate_directory_path`, `validate_parameters`.
- The dependencies `pydantic` and `pyyaml` are no longer declared (`mcp` still
  installs `pydantic`), and `types-pyyaml` and the `docs` extra are gone.

### Removed

- Scripts that could not work or had a replacement: metrics viewer, asset
  generator, Humble bridge and TF relay scripts, world proxy, old adapter and
  protocol test scripts.
- `install_mcp_global.sh`, `uninstall_mcp_global.sh` and
  `verify_mcp_installation.sh`: they targeted Humble. Use the plugin or
  `run_mcp.sh --setup`.
- `deployment/`: the install script and systemd unit did not work.
- `package.xml`, `requirements.txt` and `requirements-dev.txt`: the package never
  built with colcon, and `pyproject.toml` lists the dependencies.
- Unused configuration, launch files, worlds, model manifest copy and Git LFS
  rules.
- The old demos, examples and tutorials: they crashed, did not use MCP or linked to
  missing files.
- Outdated guides, API reference, diagrams page and `MCP_SETUP_GUIDE.md`. What was
  still true is in `README.md`.
- Finished and abandoned implementation plans.

### Fixed

- The server no longer reports `GAZEBO_NOT_RUNNING` or a refused step when a single
  query to a healthy Gazebo gets lost, which happens a few times in a thousand. It
  asks once more, and sends a step again only if the world has not moved.
- A finished step no longer now and then returns `paused: false` for a paused world.
- `actuate_joint` with `mode="pos"` refuses NaN and infinite values, as the other
  modes already did.

### Added

- Three demos that use the MCP tools, with a guide in `demos/README.md`.
- `scripts/check_docs.py`, which finds broken links and file names in the docs.
- `docs/legacy-tools.md` and `docs/guides/actuation-safety.md`.

### Known limitations

- Two unanswered `gz` calls in a row still give an error.
- Simulations in one `ROS_DOMAIN_ID` receive each other's joint commands when their
  models have the same name.

## [0.4.1] - 2026-12-27

### Changed

- **Installing the environment is a separate step.** `run_mcp.sh` used to download about
  1 GB during the first start, longer than an MCP client waits. Without the environment
  it now stops at once and names the command: `/gazebo-mcp:setup` for the plugin,
  `./run_mcp.sh --setup` for a clone. An environment you already installed in a clone
  keeps working; plugin users run the setup command once.
- The plugin keeps the environment in its data folder, so an update no longer
  downloads it again.
- `run_mcp.sh` uses the versions in `pixi.lock` as they are and never rewrites the file.
- The plugin passes on `GAZEBO_BACKEND` and `GAZEBO_WORLD_NAME` from your shell.

### Added

- The `/gazebo-mcp:setup` command, and a plugin icon.
- A workflow that uploads a published release to PyPI. See `RELEASING.md`.

### Fixed

- Removed a package classifier that PyPI does not know, which made it reject the v0.4.0
  upload. CI and the release workflow now check the classifiers.

## [0.4.0] - 2026-12-24

The server now reports what Gazebo did, or says that it does not know. Several
calls that succeeded in 0.3.0 now fail. 0.3.0 was never tagged or released on its
own, so this release also includes the 0.3.0 changes.

### Breaking changes

- **The default surface is 30 lean tools (25 over HTTP).** The 69 legacy
  `gazebo_*` tools are no longer registered. To get them back, set
  `GAZEBO_LEGACY_TOOLS=1`.
- **Over HTTP, `world_start`, `world_stop`, `world_save`, `world_validate` and
  `world_replay` are not registered.** Set `GAZEBO_MCP_ALLOW_LIFECYCLE=1` if you
  need them there. They are always registered over stdio.
- **46 legacy functions return `NOT_IMPLEMENTED` on a real backend**, because they
  never talked to a simulator. They are listed below. Stop relying on their
  results, or set `GAZEBO_BACKEND=mock` if made-up data is what you want. Their
  descriptions start with `MOCK-ONLY`.
- **No Gazebo means an error.** A legacy tool without a connection returns
  `GAZEBO_NOT_RUNNING` instead of mock data. `GAZEBO_BACKEND=auto` no longer falls
  back to mock. `GAZEBO_STRICT_BACKEND` has no effect. Start a world, or set
  `GAZEBO_BACKEND=mock` yourself. Mock results of legacy tools are labelled.
- **The default world is `empty` everywhere.** A tool without a `world` argument
  uses the world started with `world_start`, else `GAZEBO_WORLD_NAME`. If your
  world is called `default`, set `GAZEBO_WORLD_NAME=default`.
- **`world_step`, `world_pause`, `world_resume`, `world_reset` and the legacy
  pause, unpause and reset need the `gz` command on `PATH`** on the modern backend.
  There is no `ros_gz` `ControlWorld` fallback any more. A host that had only the
  ROS bridge must install `gz`, or it gets `GZ_CLI_NOT_FOUND`. Spawning, deleting
  and moving models still go through the `ros_gz` services.
- **`run_mcp.sh` uses the pixi `sim` environment**, which contains Gazebo. Run
  `pixi install -e sim` once before your client starts the server. To choose
  another environment, set `GAZEBO_MCP_PIXI_ENV`.
- **pixi no longer overrides `GAZEBO_BACKEND` and `GAZEBO_WORLD_NAME`.** A value
  set in your shell or client config now takes effect. Check that you do not have a
  stale one.
- **`install_mcp_global.sh` no longer configures mock when ROS2 is missing.** Pass
  `--mock` to register the mock backend.
- **Unknown values are `null`**, not `0.0`, `false` or an empty object: velocity
  (`twist`), sensor `active`, `paused` and `sim_time`. Code that reads these must
  accept `null`.
- **Failures that used to look like success are now errors.** A duplicate or
  dropped spawn is `MODEL_SPAWN_FAILED`. Moving or removing an unknown model is
  `MODEL_NOT_FOUND`. A pose that did not take effect is `POSE_NOT_APPLIED`. A
  wrench or joint command that nothing would receive is an error. A failed read is
  an error, not an empty list. Check `success` and `error_code`.
- **A models-only reset is refused on modern Gazebo** (`NOT_IMPLEMENTED`), because
  Gazebo accepts it and does nothing. Use a full reset.
- **`world_step` leaves the world paused**, on the mock backend too. A step that
  does not finish is `STEP_INCOMPLETE`. One request may ask for at most 1,000,000
  steps.
- **The model list includes `ground_plane`**, which was hidden before.
- **`mcp>=1.27,<2` is required.** `mcp` 2.x does not work with this server.

#### Legacy functions that are now mock-only

Each is exposed as `gazebo_<name>`.

- Nav2 (10): `initialize_nav2`, `send_nav_goal`, `cancel_nav_goal`,
  `get_nav_status`, `plan_path`, `visualize_path`, `create_occupancy_map`,
  `update_costmap`, `follow_waypoints`, `plan_coverage_path`
- Developer tools (9): `add_debug_marker`, `highlight_model`, `start_recording`,
  `stop_recording`, `playback_recording`, `save_snapshot`, `restore_snapshot`,
  `profile_simulation`, `identify_bottlenecks`
- Advanced sensors (8): `fuse_sensor_data`, `visualize_sensor_data`,
  `process_sensor_data`, `calibrate_sensor`, `monitor_sensor_health`,
  `record_sensor_stream`, `detect_objects_in_view`, `segment_camera_image`
- SLAM (6): `start_slam`, `save_slam_map`, `load_slam_map`, `localize_robot`,
  `get_localization_quality`, `detect_loop_closure`
- Multi-robot (6): `spawn_robot_fleet`, `get_fleet_status`, `send_fleet_command`,
  `apply_swarm_behavior`, `visualize_robot_network`,
  `enable_multi_robot_collision_avoidance`
- World (4): `save_world`, `get_world_properties`, `set_world_property`,
  `set_gravity`
- Sensors (2): `list_sensors`, `get_sensor_data`
- Simulation (1): `set_simulation_speed`

Lean tools replace some of them: `world_save`, `world_set_physics`, `sensor_list`
and `sensor_snapshot`.

### Added

- Eleven lean tools: `world_start`, `world_stop`, `world_save`, `world_validate`,
  `world_replay`, `world_pause`, `world_resume`, `world_reset`,
  `world_step_observe`, `world_run_batch`, `scene_get_contacts`.
- `sensor_camera_image(step=N)` advances the world and returns the frame.
- A supervisor process that stops the Gazebo this server started when the server
  goes away, also after `SIGKILL`.
- Separate error codes, so a stopped Gazebo, a missing bridge and a wrong world
  name can be told apart. A world that this server started and that ended by
  itself is `MANAGED_WORLD_DIED`; `world_stop` then returns `exit_code` and
  `log_tail`. Stopping a start in progress returns `cancelled_start`.
- `warnings` on `world_reset` and `world_run_batch` when the world is being recorded:
  Gazebo replays a recording that contains a reset with an empty scene.
- `verified` on `scene_spawn` and `scene_set_state`, `clamped` and the requested
  values on actuation, and `valid: null` with `unresolved` from `world_validate`
  for files with `model://` or Fuel URIs.
- `GAZEBO_MCP_ALLOWED_HOSTS`, to accept other `Host` headers over HTTP.
- `install_mcp_global.sh --mock`.

### Fixed

- Mock mode starts without ROS2.
- No `gazebo_connected: true` or success with empty data when no Gazebo runs.
- Sim time and pause state are read from Gazebo instead of being fixed at 0 and
  `false`.
- `sensor_camera_image` on the modern backend returns frames instead of raising
  `NotImplementedError`.
- Closing one HTTP session no longer shuts down ROS for the others.
- A `gz://sensor/{name}` read takes a new sample instead of serving a cached one.
- The server announces its own version, not the MCP SDK's.
- The release workflow runs the mock test suite and fails on an empty changelog
  section.

### Safety

- A Gazebo you started yourself is never stopped or taken over. Tools still act on
  it: they can spawn, move, remove, pause and step. `world_reset` and
  `world_run_batch` ask for `confirm_unmanaged=true` before they touch it.
- **The opt-in `sim_reset` (`GAZEBO_SIM_TOOLS=1`) and the legacy
  `gazebo_reset_simulation` reset such a world without asking.**
- HTTP has no login. Keep it on `127.0.0.1` or put authentication in front of it.
- `scene_spawn` accepts SDF that can load plugin libraries (code) present on the
  machine, also over HTTP.

### Known limitations

- Contacts need a contact sensor with its default topic name. A sensor with a
  custom `<topic>` is not found.
- A stepped camera capture only sees frames from the last 10,000 steps.
- A recording that contains a world reset (`world_reset`, `world_run_batch`)
  replays with an empty scene.
- On a real Gazebo, contact and camera reads typically take 2 to 6 seconds, and
  `world_start` about 10.
- `world_pause` waits until a running step ends; it cannot interrupt one.
- The real-time factor setting cannot be read back from Gazebo, so
  `world_set_physics` reports `rtf_verified: false`.
- The `classic` and `sim_interfaces` adapters were not tested against a live
  simulator for this release.
- `actuate_*` need your own ROS bridge or controller for their topics. The
  `duration` of a wrench is not honoured.

## [0.3.0] - 2026-07-25

_Never tagged or released on its own; released as part of 0.4.0._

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
- With no Gazebo running the server could fall back to the mock backend, and
  several legacy `gazebo_*` tools returned simulated results even against a live
  simulator. This entry used to advise `GAZEBO_STRICT_BACKEND=1`; that variable has
  no effect. Both problems are fixed in 0.4.0.
- Concurrent real-backend HTTP sessions share one rclpy context, so the first
  teardown shuts it down for the others. Mock HTTP (the CI default) is
  unaffected.
- The package is not published to PyPI, so `server.json` is prepared but not yet
  submitted to the MCP registry. See `RELEASING.md`.

## [0.1.0] - 2026-05-13

- Initial tagged release.

[0.5.0]: https://github.com/kvgork/gazebo-mcp/releases/tag/v0.5.0
[0.4.1]: https://github.com/kvgork/gazebo-mcp/releases/tag/v0.4.1
[0.4.0]: https://github.com/kvgork/gazebo-mcp/releases/tag/v0.4.0
[0.1.0]: https://github.com/kvgork/gazebo-mcp/releases/tag/v0.1.0
