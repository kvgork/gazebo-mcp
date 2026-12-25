# gazebo-mcp v0.4.0 Implementation Plan

Date: 2026-12-23 (revised after plan critique and user decisions, same day).
Planner session: `20261223-193649-gazebo-mcp-v040-project-plan`.
Scope source: `.agent-state/20261223-193649-gazebo-mcp-v040/scratch/confirmed.md` (user-confirmed).

## 0. Hard constraints (scope lock)

- Repo `/mnt/data/workspaces/gazebo-mcp`, local branch `release/v0.4.0` on top of `release/v0.3.0` (tip `d0d1f93`).
- Exactly the 12 items below. Nothing is pushed, tagged, published or released. No PR.
- Out of scope: real Nav2/SLAM, MCP SDK v2 migration, Classic-backend features, Docker, PyPI upload, the JETANK
  repo, `.mcp.json` scope redesign, the user's own MCP client configuration.
- Items 9-12 are the smallest version that works. No new frameworks, no new runtime dependencies (stdlib only).
- Tool names and signatures in section 3 are **frozen**. A unit that needs a different signature stops and reports;
  it does not improvise.
- Parallel units never run `git add`, `git commit`, `git stash` or any other git write. The orchestrator commits
  after each wave.
- Never use `pkill`/`killall`, and never `pgrep -f` with an unbracketed pattern. Stop Gazebo only through the
  process this code started (section 3.3).

### The 12 items

| # | Item | Units | Mock/unit test | Live test (`@pytest.mark.gazebo`) |
|---|------|-------|----------------|-----------------------------------|
| 1 | Pin `mcp>=1.27,<2`; CI starts the server from the installed wheel | U1 | `tests/unit/test_packaging_pins.py` | n/a |
| 2 | Mock mode starts without ROS2 | U1 | `tests/unit/test_no_ros_import.py` | n/a |
| 3 | No `gazebo_connected: true` / success-with-empty-data when no Gazebo runs | U2, U5A, U5B, U6A, U7 | `test_gz_cli.py`, `test_modern_v040.py`, `test_bridge_v040.py`, `test_v040_tools_mock.py`, `test_v040_surface.py` | `test_v040_live_honesty.py` |
| 4 | Caller env honoured under pixi; tools default to the configured world | U1, U4, U5B, U6A | `test_packaging_pins.py`, `test_bridge_v040.py`, `test_v040_tools_mock.py` | n/a |
| 5 | Fabricating legacy tools return `NOT_IMPLEMENTED` on a real backend; mock results labelled | U4, U5B | `test_legacy_honesty.py`, `test_bridge_v040.py` | `test_v040_live_honesty.py` |
| 6 | Lean (+ new) tools are the default surface; one env setting restores legacy | U7 | `test_v040_surface.py` | n/a |
| 7 | Real `sim_time` and `paused`; lean pause/resume/reset | U2, U5A, U5B, U6A, U7 | `test_gz_cli.py`, `test_modern_v040.py`, `test_v040_tools_mock.py` | `test_v040_live_loop.py` |
| 8 | Real camera images | U2, U5A, U6A | `test_gz_cli.py`, `test_modern_v040.py` | `test_v040_live_loop.py` |
| 9 | Step + observe + check in one call | U5A, U6A, U7 | `test_modern_v040.py`, `test_v040_tools_mock.py` | `test_v040_live_loop.py` |
| 10 | Contact/collision queries | U2, U5A, U5B, U6A, U7 | `test_gz_cli.py`, `test_modern_v040.py`, `test_v040_tools_mock.py` | `test_v040_live_loop.py` |
| 11 | Start/stop/save/validate worlds | U2, U3, U5A, U6B, U7 | `test_gz_process.py`, `test_gz_cli.py`, `test_v040_lifecycle_mock.py` | `test_v040_live_lifecycle.py` |
| 12 | Recording, replay, batch runs | U3, U6A, U6B, U7 | `test_gz_process.py`, `test_v040_tools_mock.py`, `test_v040_lifecycle_mock.py` | `test_v040_live_lifecycle.py` |

Unit test files live in `tests/unit/`, the `test_v040_*` files in `tests/integration/`.

### Future work (explicitly NOT in v0.4.0)

gz-transport Python bindings instead of one CLI process per call; spawn/delete/set-pose over the `gz` CLI (probed
working today, not adopted); a `ControlWorld` fallback for hosts without `gz`; JPEG and the `quality` parameter;
runtime (post-launch) recording; seeking inside a replay; contacts without a contact sensor; per-HTTP-session
worlds on a real backend; a path root for lifecycle tools; a memory cap on the launched Gazebo; removing the 69
legacy tools.

## 1. Facts this plan relies on

"probe" = planner, 2026-12-23, this repo. "coordinator" = orchestrator live probe the same day (gz sim 8.10.0,
headless EGL). "code" = read in the tree at `d0d1f93`. "fixture" = real gz output saved under
`.agent-state/20261223-193649-gazebo-mcp-v040/scratch/fixtures/`.

**Packaging / environment**

- `mcp` 1.27.1 is installed; the 0.3.0 wheel with `mcp` 2.4.1 fails on `No module named 'mcp.server.fastmcp'`
  (coordinator). `pyproject.toml:31`, `requirements.txt:5` and `pixi.toml` say `mcp>=0.1.0`; `pixi.lock` records
  that constraint for the editable package, so the lock must be refreshed (code).
- `modern_adapter.py:11`, `classic_adapter.py:22`, `sim_interfaces_adapter.py:46` import ROS messages at module
  top; `bridge/adapters/__init__.py:3-5` and `bridge/factory.py:7-9` import Classic and Modern eagerly (code).
- CI's wheel smoke only runs `--help` and an import (`.github/workflows/ci.yml:120-131`); the build matrix is
  Python 3.10/3.11/3.12.
- pixi `[activation.env]` overrides caller-set variables (coordinator). An activation script with
  `export VAR="${VAR:-default}"` honours the caller on pixi 0.69.0 (probe).
- `gz` exists only in the pixi `sim` and `full` environments. `run_mcp.sh:22` runs the default environment,
  which has no `gz` (code, critic A4).
- Version sites: `pyproject.toml:7`, `pixi.toml:3`, `package.xml:5`, `.claude-plugin/plugin.json:4`,
  `.claude-plugin/marketplace.json:16`, `server.json:6` and `:16`; CI gates agreement (`ci.yml:173-194`).
- The Bash sandbox masks `**/secrets.*`, including a `pydantic_settings` module, so every command that imports
  `mcp` fails there with `No module named 'pydantic_settings.sources.providers.secrets'` (probe). **Run such
  commands, and every live Gazebo command, with `dangerouslyDisableSandbox: true`.**
- `mcp` 1.27.1 `FastMCP.tool()` accepts `annotations: ToolAnnotations` (code, `fastmcp/server.py:403`).

**Test suite**

- Baseline: 670 passed, 8 skipped, 17 deselected; ruff clean (coordinator).
- An autouse fixture forcing mock for every non-gazebo test gave 2 failed, 668 passed, 8 skipped (probe, with a
  simpler fixture than U1 writes). The two failures are both named `test_get_bridge_connection_failure`.
- About 250 existing tests patch `use_real_gazebo` to `False` to reach the legacy fallback branches (critic M2).
- Surface-pinning tests: `tests/integration/test_p3_http.py:67,187-226,294-310`,
  `tests/integration/test_p3_schema_fidelity.py:35-60`, `tests/integration/test_p2_sensors.py:250-252`.
  `tests/unit/test_sdk_server_parity.py` pins the registry at 69 and is unaffected.

**Code behaviour to change**

- `tools/simulation_tools.py:402-409` returns `gazebo_connected: True` whenever a bridge object exists;
  `pause_simulation`, `unpause_simulation`, `reset_simulation` return success from their else branch when the
  bridge failed (`:63-97`, `:132-166`, `:206-240`); `list_worlds` and `_discover_worlds` fall back to
  `["default"]` (`:454-464`, `:507`).
- `ModernGazeboAdapter.list_entities` returns `[]` on no output; `get_world_properties` hardcodes
  `sim_time=0.0, paused=False`; `sensor_camera_image` raises `NotImplementedError`; `list_sensors` and
  `param_list` return `[]` with no Gazebo; `shutdown` iterates `_control_clients` (`:1553-1558`).
  `get_entity_state` runs one `gz topic` subprocess per model (`:328-382`) and
  `GazeboBridgeNode.get_model_list` calls it per entity (`gazebo_bridge_node.py:616-633`).
- `get_bridge()` builds the real bridge without `config`/`world` (`_bridge_helper.py:97`). 24 parameters in
  `server/app.py` and every lean tool default to `world="default"`.
- `_with_session_bridge` resolves the bridge before the delegate runs (`app.py:96`), so a failed ROS2
  connection leaves the tool as an unstructured error.
- `bridge/detection.py:76-101`: `GAZEBO_BACKEND=auto` with no Gazebo builds a mock adapter unless
  `GAZEBO_STRICT_BACKEND` is set. That variable is read nowhere else.
- `GAZEBO_LEGACY_TOOLS=0` drops only 8 deprecated tools (`server/legacy_mount.py:285-300`). The registry has 69
  legacy tools in 10 modules: nav2 10, slam 6, multi_robot 6, advanced_sensor 8, developer 12, ros2 5,
  model_management 7, world 5, simulation 7, sensor 3.

**Gazebo behaviour**

- Launch: `gz sim -s -r --headless-rendering --render-engine-api-backend egl <world.sdf>` (coordinator, probe).
- No gz running: `gz topic -l` exits 0 with empty output; `gz service ... scene/info` prints
  `Service call timed out` and exits 0; a stats read blocks (probe). Exit codes prove nothing.
- Stats (fixtures `stats_running.json`, `stats_paused.json`, `stats_after_reset.json`): `sec` and `iterations`
  are strings; `paused: true` only when paused; proto3 omits zeros, so missing `sec`/`nsec`/`iterations` mean 0.
  **While paused `stepSize` is `{}` and `realTimeFactor` is absent**: step size is unknown from a paused read.
- Control: `gz service -s /world/<w>/control --reqtype gz.msgs.WorldControl --reptype gz.msgs.Boolean --timeout 3000 --req '<text>'`.
  `reset: {all: true}` also unpauses unless `pause: true` is in the same request (coordinator).
  `reset all` **removes models spawned at runtime** (coordinator P5).
- `multi_step` is asynchronous: the service returns at once and steps then run at about real time. After
  `multi_step: 3000` at 1 ms only 101 steps were done when the service returned (coordinator P3).
  `multi_step: 100` advanced iterations by exactly 100 and stayed paused.
- `/world/<w>/pose/info` answers while paused and one message holds every model (fixture
  `pose_info_paused.json`, coordinator P4).
- **Sensor topics publish only while simulation time advances.** A contact topic publishes nothing while
  paused, even with the box resting on the ground; subscribing first and then stepping delivers the message,
  also for `multi_step: 1` (coordinator P1). On a running world a contact sensor with nothing touching it
  publishes nothing (probe). A camera on a paused world is unreliable: `multi_step: 1` gave no frame,
  `multi_step: 100` gave one for a 10 Hz sensor (coordinator P2).
- Camera JSON: `width`, `height`, `step`, base64 `data`, `pixelFormatType: "RGB_INT8"` (fixture `camera.json`).
- Contact JSON: `contact[]` with `collision1.name`, `collision2.name`, `position[]`, `normal[]`, `depth[]`
  (fixture `contact.json`). Needs world plugin `gz-sim-contact-system` and a contact sensor on the link.
- Save: `gz service -s /world/<w>/generate_world_sdf --reqtype gz.msgs.SdfGeneratorConfig --reptype gz.msgs.StringMsg --timeout 5000 --req ''`
  prints `data: "<escaped sdf>"` (fixture `world_sdf_stringmsg.txt`);
  `ast.literal_eval('b"' + body + '"').decode("utf-8")` decodes it and the result passes `gz sdf -k` (probe).
- Validate: `gz sdf -k <file>` prints `Valid.` and exits 0; a malformed file exits 255 with `Error Code` lines.
- Recording is a launch flag. `--record-path` on an existing non-empty directory silently records to
  `<dir>(1)` (coordinator P6). Under pixi `state.tlog` is 0 bytes unless the gz process has
  `GZ_TRANSPORT_LOG_SQL_PATH=$CONDA_PREFIX/share/gz/gz-transport13/sql` (coordinator; directory exists, probe).
- Playback: `gz sim -s -r --playback <dir>` with the same variable works; the replay world is named `default`.
- `gz service` and `gz topic` called through `run_in_executor` inside asyncio with a spinning rclpy node:
  10 of 10 pairs worked, 0.42 s per pair (coordinator P7).
- Process handling: SIGINT to the group stops gz in about a second. `atexit` handlers do not run on SIGTERM
  (coordinator P8). `PR_SET_PDEATHSIG` set from a worker thread kills the child when that thread ends
  (coordinator test), so it cannot be used with `asyncio.to_thread`.
- `GZ_PARTITION` isolates gz instances (coordinator; used by probes).
- `parameter_bridge` is at `$CONDA_PREFIX/lib/ros_gz_bridge/parameter_bridge` in `-e full` (probe).

**UNVERIFIED (the units that touch these verify and report)**

- Reading stats or poses from a replay after `End of log file reached`.
- The 0.5 s subscriber settle time before a step (section 2, decision 7); U8 measures it with `multi_step: 1`.
- A world SDF with no `<plugin>` gets Physics, UserCommands and SceneBroadcaster by default (gz-sim behaviour,
  consistent with the existing live tests spawning into `empty.sdf`; not probed today).
- The full fabrication list in the legacy tools (sampled by grep). U4 and U5B classify all 69 in test tables.
- Whether the `pixi.lock` refresh needs network.
- `stdio_client` environment handling in the SDK (the smoke passes `env` explicitly either way).

## 2. Design decisions

1. **Surface.** `GAZEBO_LEGACY_TOOLS=1` mounts the 69 legacy tools; anything else mounts none.
   `GAZEBO_SIM_TOOLS=1` adds the 5 `sim_*` shims. Counts:

   | Transport | Default | `GAZEBO_MCP_ALLOW_LIFECYCLE=1` | plus legacy | plus sim |
   |-----------|---------|-------------------------------|-------------|----------|
   | stdio | 30 | 30 (always has lifecycle) | 99 | +5 |
   | `--http` | 25 | 30 | 94 / 99 | +5 |

   Over HTTP the five lifecycle tools (`world_start`, `world_stop`, `world_save`, `world_validate`,
   `world_replay`) are not registered unless `GAZEBO_MCP_ALLOW_LIFECYCLE=1` (user decision D3).
2. **World resolution.** Every lean tool takes `world: str | None = None`. `None` resolves to the active
   world, else `GazeboConfig.world_name`. The active world is **not** a module global: on the mock backend it
   is an attribute of the bridge object (per HTTP session through the existing ContextVar scoping); on a real
   backend it is the world of the live process-manager handle. Real bridges are built with `config` and
   `world=config.world_name`, and `world_start`/`world_stop` update `bridge.world` on the singleton so legacy
   tools and resources follow.
3. **pixi and launcher.** `GAZEBO_BACKEND`/`GAZEBO_WORLD_NAME` move to an only-if-unset activation script.
   `run_mcp.sh` runs `pixi run -e "${GAZEBO_MCP_PIXI_ENV:-sim}"` (user decision D1).
4. **Tests force mock centrally** through an autouse fixture in `tests/conftest.py`, which also makes
   `gz_cli.gz_bin()` return `None`, so no mock-suite test can reach a real `gz`.
5. **Honesty gate.** `tools/_honesty.py` has `mock_only` (functions whose real branch fabricates: return
   `NOT_IMPLEMENTED` on a real backend before the body runs; label mock results) and `unavailable` (for
   "bridge unavailable" else branches: `GAZEBO_NOT_RUNNING` on a real backend, legacy fallback kept and
   labelled on mock). 45 functions carry `mock_only` and stay registered (user decision D5).
6. **`GAZEBO_BACKEND=auto` never yields mock.** With no Gazebo detected, detection raises
   `GazeboNotRunningError`. Mock is explicit only. `GAZEBO_STRICT_BACKEND` is a documented no-op (D4). So
   "backend is mock" from the environment always equals "the adapter is the mock".
7. **`gz` CLI transport and one observation rule.** `bridge/gz_cli.py` (stdlib only) holds every `gz` call and
   parser. `ModernGazeboAdapter` pause, resume, reset and step use it; there is no `ControlWorld` fallback
   (D1; the changelog states the regression for hosts without `gz`). Spawn, delete and set-pose stay on the
   `ros_gz` services. All `gz_cli` calls from async code go through one adapter helper that uses
   `run_in_executor`; polling uses `asyncio.sleep`.
   **Observation rule (stated once, applied everywhere):** sensor topics publish only while sim time advances.
   A sensor read on a paused world returns `WORLD_PAUSED` and names the stepping alternative. Reads that
   belong to a step are pause, subscribe, step, collect: subscribers stream to a file, the LAST message is used,
   and a message not stamped after the baseline is discarded (a paused camera delivers one stale frame). On a running world, silence on a contact topic for the
   read window counts as zero contacts only if iterations advanced across the window.
8. **A step is finished or it is an error.** `step` pauses a running world first, reads the baseline, sends
   `multi_step`, and polls until `iterations >= baseline + steps`. It fails when iterations stop advancing for
   3 s or an overall cap of `max(30, steps * 0.02)` s passes. That raises `StepIncompleteError` (`STEP_INCOMPLETE`,
   with the iterations reached); it never returns success. Every observation payload carries
   `observed_at_iterations`.
9. **Poses come from one snapshot.** `gz_cli.pose_snapshot(world)` reads one `Pose_V` message and returns
   every model; `world_step_observe` and `world_run_batch` use it once per step, not once per model.
10. **Distinct error codes.** `GZ_CLI_NOT_FOUND`, `ROS2_NOT_CONNECTED`, `ROS_BRIDGE_UNAVAILABLE`,
    `WORLD_NOT_FOUND` (with `available_worlds`), `GAZEBO_NOT_RUNNING`, `WORLD_PAUSED`, `STEP_INCOMPLETE`,
    `UNMANAGED_WORLD`, `NOT_IMPLEMENTED`. One mapper, `tools/_errors.fail`, used by every lean tool. Every
    adapter read first calls `_require_world`, so no lean tool returns empty success with Gazebo down.
11. **Managed Gazebo and cleanup.** `bridge/gz_process.py` starts Gazebo through a small stdlib supervisor,
    `python -m gazebo_mcp.bridge.gz_supervisor`, in its own session. The manager holds the write end of the
    supervisor's stdin pipe. The supervisor starts the command as its child (stdin `DEVNULL`) and, on stdin
    EOF (server gone for any reason, SIGKILL included), on SIGTERM, or when asked to stop, signals its process
    group with SIGINT, then SIGTERM, then SIGKILL. `stop()` closes the pipe and waits. `app_lifespan` does not
    stop it (it runs once per session). No `atexit`, no `PR_SET_PDEATHSIG`, no signal handlers in the server.
    `world_start` refuses when the world name is already live in the partition. One managed world at a time.
12. **Destructive tools ask before touching a world this server did not start.** `world_reset` and
    `world_run_batch` return `UNMANAGED_WORLD` unless `confirm_unmanaged=true`; the mock backend is exempt (D2).
13. **File safety.** `world_save` refuses to overwrite and requires a `.sdf` or `.world` suffix. A non-empty
    `record_path` is rejected.
14. **`world_start` reports, it does not inject.** It lists `missing_systems` among Physics, UserCommands,
    SceneBroadcaster, Contact, Sensors, ApplyLinkWrench with what each absence disables.
15. **Bounded output.** Contacts are capped at 100, observed models at 50, batch runs at 50, each with a
    `truncated` flag. Images: requested size at most `MAX_IMAGE_DIM` (4096) and the existing 1.5 MB base64 cap;
    real frames are downsampled to the requested size, never upscaled. PNG only; `quality` is ignored.
16. **Mock mirrors the real semantics it can.** Mock `step` leaves the world paused. Mock reset restores the
    entities loaded by a mock `world_start` and removes runtime-spawned ones (as real reset does). Mock contact
    reads on a paused world return `WORLD_PAUSED` like the real backend.

## 3. Frozen API

### 3.1 MCP tools

Existing 19, names unchanged: `world_step`, `world_set_physics`, `world_seed`, `world_get_stats`, `scene_spawn`,
`scene_get_state`, `scene_set_state`, `scene_remove`, `scene_list_models`, `actuate_wrench`,
`actuate_clear_wrench`, `actuate_joint`, `actuate_joint_trajectory`, `sensor_list`, `sensor_snapshot`,
`sensor_camera_image`, `param_list`, `param_get`, `param_set`. Changes: `world: str | None = None` everywhere;
`sensor_camera_image` gains `step: int = 0`.

Each tool function is `async def` in `gazebo_mcp.tools.<module>`, returns `OperationResult`, and is wrapped in
`server/app.py` with the same parameters plus `ctx: Context | None = None`. Hints: R = `readOnlyHint=True`;
D = `destructiveHint=True`; W = neither (state-changing, not destructive).

```text
tools/world.py
  world_get_stats(world=None)                                                            [R] (existing, new payload)
      data: {"sim_time": float, "real_time": float|null, "iterations": int, "paused": bool,
             "rtf": float|null, "step_size": float|null, "world": str, "backend": str}
  world_step(steps: int = 1, world=None)                                                 [W] (existing)
      data adds "paused": true, "iterations": int. Error STEP_INCOMPLETE carries data.iterations_reached.
  world_pause(world=None)                                                                [W]
      data: {"paused": true, "sim_time": float, "iterations": int, "world": str}
  world_resume(world=None)                                                               [W]
      data: {"paused": false, "sim_time": float, "iterations": int, "world": str}
  world_reset(models_only: bool = False, confirm_unmanaged: bool = False, world=None)    [D]
      data: {"reset": true, "models_only": bool, "paused": bool, "sim_time": float, "world": str}
      "paused" is the state from before the reset, preserved. Removes models spawned at runtime.
      errors: UNMANAGED_WORLD (real backend, world not started by this server, confirm_unmanaged false)

tools/observe.py
  world_step_observe(steps: int = 1, models: list[str] | None = None, expect: list[dict] | None = None,
                     include_contacts: bool = False, world=None)                         [W]
      expect item: {"model": str, "field": "x"|"y"|"z"|"qx"|"qy"|"qz"|"qw"|"exists",
                    "op": "lt"|"le"|"gt"|"ge"|"eq"|"near", "value": number|bool, "tol": float (default 1e-3)}
      data: {"steps": int, "sim_time": float, "paused": true, "observed_at_iterations": int, "world": str,
             "states": {name: {"position": [x,y,z], "orientation": [x,y,z,w]}}, "missing": [name],
             "checks": [{"index","model","field","op","value","actual","passed"}], "all_passed": bool|null,
             "truncated": bool,
             "contacts": [...], "contact_topics": [str], "contacts_error": str|null   (only with include_contacts)}
      models=None means every model in the snapshot, first 50 by name (truncated true when more).
      Malformed expect: INVALID_EXPECT before stepping, with the grammar repeated in the error text.
      all_passed is null when expect is empty. The world is left paused.

tools/scene.py
  scene_get_contacts(model: str | None = None, world=None)                               [R]
      data: {"contacts": [{"collision1": str, "collision2": str, "positions": [[x,y,z]],
                           "normals": [[x,y,z]], "depths": [float]}],
             "count": int, "truncated": bool, "topics": [str], "observed_at_iterations": int, "world": str}
      errors: WORLD_PAUSED (use world_step_observe(include_contacts=true)), NO_CONTACT_SENSORS,
              NOT_IMPLEMENTED (classic / sim_interfaces)

tools/sensor.py
  sensor_camera_image(topic: str, resolution: str = "640x480", quality: int = 60, step: int = 0, world=None)  [W]
      step = 0: plain read; on a paused world returns WORLD_PAUSED telling the caller to pass step
                (at least sensor period / step size, e.g. 100).
      step > 0: subscribe, advance exactly `step` steps, collect; the world is left paused.
      errors add: WORLD_PAUSED, NO_FRAME_CAPTURED (step given but no frame arrived; suggest a larger step)

tools/lifecycle.py   (stdio always; HTTP only with GAZEBO_MCP_ALLOW_LIFECYCLE=1)
  world_start(sdf_path: str, paused: bool = False, record_path: str | None = None,
              with_ros_bridge: bool = True, headless_rendering: bool = True, timeout: float = 30.0)  [W]
      data: {"world": str, "sdf_path": <absolute>, "pid": int, "paused": bool, "record_path": str|null,
             "ros_bridge": bool, "ready_after_s": float, "missing_systems": {system: what_it_disables},
             "warnings": [str]}
      errors: WORLD_FILE_NOT_FOUND, INVALID_SDF, WORLD_ALREADY_RUNNING, RECORD_PATH_NOT_EMPTY,
              GZ_CLI_NOT_FOUND, WORLD_START_FAILED
  world_stop()                                                                           [D]
      data: {"stopped": bool, "world": str|null, "forced": bool,
             "recording": {"path": str, "tlog_bytes": int} | null}
      errors: NO_MANAGED_WORLD; RECORDING_EMPTY (returned with data.stopped true: the world IS stopped)
  world_save(output_path: str, world=None)                                               [W]
      data: {"output_path": <absolute>, "bytes": int, "world": str}
      errors: DIRECTORY_NOT_FOUND, FILE_EXISTS, INVALID_ARGUMENT (suffix not .sdf/.world), WORLD_SAVE_FAILED
  world_validate(sdf_path: str | None = None, sdf: str | None = None)                    [R]
      exactly one of the two; data: {"valid": bool, "messages": [str], "validator": "gz sdf -k"|"xml-only"}
      errors: INVALID_ARGUMENT, WORLD_FILE_NOT_FOUND
  world_replay(log_path: str, paused: bool = False, timeout: float = 30.0)               [W]
      data: {"world": "default", "pid": int, "log_path": <absolute>, "paused": bool, "ready_after_s": float}
      errors: LOG_NOT_FOUND, WORLD_ALREADY_RUNNING, GZ_CLI_NOT_FOUND, WORLD_START_FAILED, NOT_IMPLEMENTED (mock)

tools/batch.py
  world_run_batch(runs: list[dict], reset_between: bool = True, confirm_unmanaged: bool = False, world=None)  [D]
      run item: {"name": str, "steps": int, "set_states": [{"name": str, "x": float, "y": float, "z": float,
                 "qx","qy","qz","qw" optional}] (optional), "models": [str] (optional), "expect": [...] (optional)}
      data: {"runs": [{"name","passed": bool|null,"sim_time","observed_at_iterations","states","checks",
                       "error": str|null}],
             "total": int, "passed": int, "failed": int, "truncated": bool, "paused": true, "world": str}
      The world is paused before the first run and stays paused. A model that is missing after a reset is a
      run error, not a silent skip. More than 50 runs: INVALID_RUNS. Malformed runs: INVALID_RUNS before
      anything executes, with the grammar repeated. errors add: UNMANAGED_WORLD.
```

Error payload for every lean tool: `OperationResult(success=False, error=..., error_code=..., suggestions=[...])`.

### 3.2 `gazebo_mcp/bridge/gz_cli.py`, `utils/png.py`, exceptions (U2 produces)

`gz_cli` is stdlib only and never raises for a missing binary or a timeout; it returns `None`/`[]`/`False`.
Callers decide what that means. `gz` only: there is no `ign` fallback.

```text
gz_bin() -> str | None                                   # shutil.which("gz")
run_gz(args: list[str], timeout: float) -> subprocess.CompletedProcess | None
        # stdin=DEVNULL, capture_output, text=True, errors="replace"; None: no binary or timeout
parse_last_json_object(text: str) -> dict | None
parse_world_stats(obj: dict) -> dict        # keys sim_time, real_time, iterations, paused, rtf, step_size
world_stats(world: str, timeout: float = 3.0) -> dict | None
list_worlds(timeout: float = 3.0) -> list[str]           # W for every listed /world/W/stats
build_world_control_request(pause: bool | None, multi_step: int, reset: str | None) -> str
world_control(world: str, *, pause: bool | None = None, multi_step: int = 0, reset: str | None = None,
              timeout: float = 5.0) -> bool              # reset in {None, "all", "model_only", "time_only"}
parse_scene_model_names(text: str) -> list[str]
scene_model_names(world: str, timeout: float = 5.0) -> list[str] | None
parse_pose_snapshot(obj: dict) -> dict[str, dict]        # name -> {"position": [x,y,z], "orientation": [x,y,z,w]}
pose_snapshot(world: str, timeout: float = 3.0) -> dict[str, dict] | None
topic_list(timeout: float = 3.0) -> list[str]
contact_topics(world: str, model: str | None = None, timeout: float = 3.0) -> list[str]
parse_contacts(obj: dict) -> list[dict]
open_subscription(topic: str) -> subprocess.Popen | None        # gz topic -e -n 1 --json-output -t <topic>
collect_subscription(proc: subprocess.Popen, timeout: float) -> dict | None   # kills the child on timeout
decode_image(obj: dict) -> dict                          # {"width","height","rgb": bytes}
camera_frame(topic: str, timeout: float = 5.0) -> dict | None
decode_stringmsg(text: str) -> str
generate_world_sdf(world: str, timeout: float = 8.0) -> str | None
validate_sdf(path: str, timeout: float = 15.0) -> dict   # {"valid","messages","validator"}
```

`utils/png.py`: `encode_rgb_png(width, height, rgb: bytes) -> bytes`;
`downsample_rgb(width, height, rgb, max_width, max_height) -> tuple[int, int, bytes]`.

`utils/exceptions.py`, new `GazeboMCPError` subclasses, each with its `error_code` and one suggestion:
`GzCliNotFoundError` (`GZ_CLI_NOT_FOUND`; message names `GAZEBO_MCP_PIXI_ENV` and the pixi `sim` environment),
`WorldNotFoundError(world, available_worlds)` (`WORLD_NOT_FOUND`), `WorldPausedError` (`WORLD_PAUSED`),
`StepIncompleteError(steps, iterations_reached)` (`STEP_INCOMPLETE`),
`RosBridgeUnavailableError(service)` (`ROS_BRIDGE_UNAVAILABLE`).

### 3.3 `gazebo_mcp/bridge/gz_supervisor.py` and `gz_process.py` (U3 produces)

```text
gz_supervisor (module, run as: python -m gazebo_mcp.bridge.gz_supervisor --log <file> -- <command...>)
    Starts <command> as a child in its own (the supervisor's) process group, stdin DEVNULL, stdout/stderr to
    <file>. Loop: poll the child, select() on stdin with a 0.2 s timeout. Child exited -> exit with its code.
    stdin EOF or SIGTERM -> stop sequence: ignore SIGINT/SIGTERM in itself, killpg(0, SIGINT), wait 5 s,
    killpg(0, SIGTERM), wait 3 s, killpg(0, SIGKILL).

gz_process:
@dataclass GzWorldHandle: world: str; pid: int; pgid: int; sdf_path: str | None; record_path: str | None;
                          playback_path: str | None; bridge_pid: int | None; paused: bool; ready_after_s: float;
                          warnings: list[str]
class GzStartError(Exception)       # .code in {"WORLD_ALREADY_RUNNING", "WORLD_START_FAILED", "GZ_CLI_NOT_FOUND"}
world_name_from_sdf(path: str) -> str                    # ValueError on malformed XML or no <world name=...>
initial_models_from_sdf(path: str) -> dict[str, dict]    # top-level <model>: name -> {"position","orientation"}
missing_systems(path: str) -> dict[str, str]             # system -> what its absence disables
transport_log_sql_path() -> str | None
parameter_bridge_bin() -> str | None
build_gz_command(sdf_path: str | None, *, paused: bool, record_path: str | None, playback_path: str | None,
                 headless_rendering: bool) -> list[str]
bridge_args(world: str) -> list[str]                     # create, remove, set_pose services only
class GzProcessManager:
    __init__(self, command_builder=build_gz_command, ready_probe=None, live_worlds=None, gz_bin=None,
             bridge_bin=parameter_bridge_bin, clock=time.monotonic, sleep=time.sleep)
    handle -> GzWorldHandle | None                       (property; None when the supervisor is gone)
    is_managed(self, world: str) -> bool
    start(self, sdf_path: str | None, *, paused: bool = False, record_path: str | None = None,
          playback_path: str | None = None, with_ros_bridge: bool = True, headless_rendering: bool = True,
          ready_timeout: float = 30.0) -> GzWorldHandle
    stop(self, timeout: float = 12.0) -> dict            # {"stopped","world","forced","record_path","tlog_bytes"}
get_process_manager() -> GzProcessManager                # process singleton
reset_process_manager() -> None                          # stop if running, drop the singleton (tests, lifespan)
```

`ready_probe`, `live_worlds` and `gz_bin` default to lazily imported `gz_cli` functions; unit tests inject them.

### 3.4 Bridge layer (U5A, U5B produce)

```text
bridge/gazebo_interface.py — GazeboInterface, NON-abstract additions:
    async def get_world_stats(self, world="default") -> dict          # default: built from get_world_properties
                                                                      # (sim_time, paused; other keys None)
    async def get_entity_states(self, world="default") -> dict[str, dict]   # default: loop list_entities +
                                                                            # get_entity_state
    async def get_contacts(self, model=None, world="default") -> dict       # default: NotImplementedError
    async def step_with_contacts(self, steps: int, world="default") -> dict # default: NotImplementedError
            # {"step": <step result>, "contacts": [...], "topics": [str]}; topics [] when no contact sensor
    async def get_world_sdf(self, world="default") -> str                   # default: NotImplementedError
  get_contacts returns {"contacts": [...], "topics": [...], "observed_at_iterations": int};
  raises LookupError when no contact topic matches, WorldPausedError on a paused world.
  step results always contain {"sim_time", "steps", "paused", "iterations"}.
  sensor_camera_image on Modern and Mock accepts step: int = 0.

bridge/gazebo_bridge_node.py — GazeboBridgeNode (world None -> self.world):
    active_world: str | None = None                                   (attribute; used by the mock backend)
    async def get_world_stats(self, world=None) -> dict
    async def get_entity_states(self, world=None) -> dict[str, dict]
    async def get_contacts(self, model=None, world=None) -> dict
    async def step_with_contacts(self, steps: int, world=None) -> dict
    async def get_world_sdf(self, world=None) -> str
    async def pause(self, world=None) -> bool
    async def resume(self, world=None) -> bool
    async def reset(self, models_only: bool = False, world=None) -> bool
    async def sensor_camera_image(self, topic, resolution="640x480", quality=60, world=None, step: int = 0)

tools/_bridge_helper.py:
    resolve_world(world: str | None = None) -> str
    set_active_world(name: str | None) -> None       # mock: attribute on the current bridge; real: bridge.world
    get_active_world() -> str | None
    is_managed_world(world: str) -> bool             # True on mock; real: get_process_manager().is_managed(world)

tools/_errors.py:
    fail(e: Exception, default_code: str, **data) -> OperationResult
```

`fail` mapping: a `GazeboMCPError` keeps its own `error_code` and `suggestions` (so `ROS2_NOT_CONNECTED`,
`GZ_CLI_NOT_FOUND`, `WORLD_NOT_FOUND`, `WORLD_PAUSED`, `STEP_INCOMPLETE`, `ROS_BRIDGE_UNAVAILABLE`,
`GAZEBO_NOT_RUNNING` stay distinct); `NotImplementedError` -> `NOT_IMPLEMENTED`; anything else -> `default_code`.
`WorldNotFoundError` adds `available_worlds` to the payload data.

### Changes after the review

The pre-release review changed behaviour after this API was frozen. Where this
section and the text above differ, this section and the code are right.

- 46 legacy functions are gated, not 45.
- `world_reset(models_only=true)` is `NOT_IMPLEMENTED` on the modern backend.
- `world_step`, `world_step_observe`, a batch run and `sensor_camera_image(step=)`
  accept at most 1,000,000 steps (`INVALID_ARGUMENT`; `INVALID_RUNS` for a batch).
- A stepped camera capture records the last 10,000 steps; a contact read during a
  step records the last 500.
- `scene_spawn` and `scene_set_state` return `verified`; a pose that did not take
  effect is `POSE_NOT_APPLIED`.
- `actuate_*` return the values sent and `clamped`, and fail when nothing would
  receive the command (`ROS_BRIDGE_UNAVAILABLE`, `ACTUATE_OP_FAILED`).
- `world_validate` returns `valid: null` and `unresolved` for URIs it cannot
  resolve; `world_start` accepts such worlds and reports them in `warnings`.
- `world_start` refuses a timeout above 600 s. `world_stop` returns
  `MANAGED_WORLD_DIED` (with `exit_code`, `log_tail`) for a world that had ended,
  and `cancelled_start` when it interrupted a start. Calls without `world` return
  `MANAGED_WORLD_DIED` instead of falling back to the configured world.
- `ground_plane` is listed. Unknown values are `null`.
- A failed listing or read is an error, never an empty result.
- `GAZEBO_MCP_ALLOWED_HOSTS` extends the accepted `Host` headers over HTTP.
- A recording that contains a world reset replays with an empty scene.

## 4. Test seams

The seam is the MCP tool call on `build_app()` through the in-memory client
(`client_session(mcp._mcp_server)`, as in `tests/integration/test_p2_sensors.py:219-222`), on the mock backend
and on a live headless Gazebo. It exists already and is the highest seam there is. Vocabulary:
`skills/tdd/SKILL.md`.

Lower seams, each because the top seam cannot reach the code without a simulator:

- `gz_cli` parsers, fed only with the real captures in `tests/fixtures/gz/` (never hand-written gz output).
- `ModernGazeboAdapter` with `gz_cli` functions monkeypatched (step completion, subscribe-then-step order,
  event-loop responsiveness).
- `GzProcessManager` and the supervisor with real dummy child processes.
- Import hygiene and packaging in a subprocess.

Negative control: `tests/integration/test_v040_negative_control.py` runs the live tests' predicates against the
mock backend and requires them to fail, so a live test cannot pass on mock data.

## 5. Units

Common rules:

- Lint: `pixi run -e dev ruff check src tests scripts/wheel_smoke.py` prints `All checks passed!`. Units in a parallel wave lint
  only their own files (`ruff check <own files>`); the orchestrator lints the tree at the join. Never run
  `ruff check --fix` across the tree.
- Mock suite: `pixi run -e dev pytest -q -m "not gazebo"` (`dangerouslyDisableSandbox: true`). Units in a
  parallel wave run only the test files named in their acceptance.
- Live commands are always wrapped and isolated:
  `GZ_PARTITION=<unique> ROS_DOMAIN_ID=<1..100> ROS_AUTOMATIC_DISCOVERY_RANGE=LOCALHOST systemd-run --user --scope -q -p MemoryMax=6G -p MemoryHigh=5G -p MemorySwapMax=0 -- pixi run -e full pytest --with-gazebo -m gazebo -q <file> --timeout=120`.
  Check `MemAvailable` first; three files in parallel need about 18 GB of headroom with these caps.
- Report what was run with its output, what was not verified, and any deviation.

### U1 — Packaging, launcher, import hygiene, test isolation, versions (items 1, 2, 4)

Steps:

1. `pyproject.toml`: `version = "0.4.0"`; dependency `"mcp>=1.27,<2"`. `requirements.txt:5`: `mcp>=1.27,<2`.
2. `pixi.toml`: `version = "0.4.0"`; `mcp = ">=1.27,<2"`; remove `GAZEBO_BACKEND` and `GAZEBO_WORLD_NAME` from
   `[activation.env]`; add `[activation] scripts = ["scripts/pixi_env_defaults.sh"]`.
3. Create `scripts/pixi_env_defaults.sh`: `export GAZEBO_BACKEND="${GAZEBO_BACKEND:-modern}"` and
   `export GAZEBO_WORLD_NAME="${GAZEBO_WORLD_NAME:-empty}"`.
4. Refresh the lock (`pixi install -e dev`, `pixi install -e full`), confirm `pixi install --locked -e dev`
   exits 0. If the solve needs network and is refused, stop and report; do not hand-edit `pixi.lock`.
5. `run_mcp.sh`: the pixi branch becomes
   `exec pixi run --manifest-path "$HERE/pixi.toml" -e "${GAZEBO_MCP_PIXI_ENV:-sim}" python -m gazebo_mcp "$@"`;
   update the header comment (the `sim` environment brings `gz`; set `GAZEBO_MCP_PIXI_ENV=default` for a
   lighter, mock-only server). `install_mcp_global.sh:279-282`: replace the printed legacy tool groups with the
   lean default and the `GAZEBO_LEGACY_TOOLS=1` opt-in.
6. Version sites to `0.4.0`: `package.xml:5`, `.claude-plugin/plugin.json:4`,
   `.claude-plugin/marketplace.json:16`, `server.json:6` and `:16`. In the three manifests rewrite the
   descriptions and keywords so they no longer advertise Nav2/SLAM workflows (`server.json` description under
   100 characters). In `server.json`: `GAZEBO_STRICT_BACKEND` described as "no effect since 0.4.0, kept for
   compatibility"; the documented `GAZEBO_WORLD_NAME` default matches the code default (`default`); add entries
   for `GAZEBO_LEGACY_TOOLS`, `GAZEBO_MCP_ALLOW_LIFECYCLE` and `GAZEBO_MCP_PIXI_ENV`.
7. `bridge/adapters/__init__.py`: lazy names through module `__getattr__` (PEP 562); keep `__all__`.
   `bridge/factory.py`: import Classic and Modern inside their branches.
8. `tests/conftest.py`: autouse fixture `_force_mock_backend(request, monkeypatch)`. Skip when the test has
   the `gazebo` marker or `request.node.name == "test_get_bridge_connection_failure"`. Otherwise:
   `monkeypatch.setenv("GAZEBO_BACKEND", "mock")`; delete `GAZEBO_LEGACY_TOOLS`, `GAZEBO_SIM_TOOLS`,
   `GAZEBO_MCP_ALLOW_LIFECYCLE` from the environment; save `_bridge_helper._bridge_node` and
   `_connection_manager`, set both to `None`; if `gazebo_mcp.bridge.gz_cli` is importable,
   `monkeypatch.setattr(gz_cli, "gz_bin", lambda: None)`; on teardown call `destroy()` on any bridge created
   during the test, call `gz_process.reset_process_manager()` if that module is importable, and restore the
   saved singletons. Use `importlib.util.find_spec` for the two optional modules (they arrive in wave 2).
9. `tests/unit/test_no_ros_import.py`: subprocess `sys.executable -c <program>` with `GAZEBO_BACKEND=mock`. The
   program sets `sys.modules[name] = None` for `rclpy`, `geometry_msgs`, `sensor_msgs`, `std_msgs`,
   `ros_gz_interfaces`, `nav_msgs`, `std_srvs`, `tf2_ros`, `tf2_msgs`, `gazebo_msgs`, `rosgraph_msgs`,
   `trajectory_msgs`, `simulation_interfaces`; imports `gazebo_mcp.server.app`; calls `build_app()`; runs
   `gazebo_mcp.tools.world.world_step(steps=1)` with `asyncio.run`; prints `OK` on success. Assert return code 0
   and `OK`. Second test: `gazebo_mcp.bridge.adapters.MockGazeboAdapter` resolves under the same blocking.
10. `tests/unit/test_packaging_pins.py`: text checks for the `>=1.27,<2` pin in the three files; `pixi.toml`
    `[activation.env]` has neither variable; the activation script has `:-modern}` and `:-empty}`;
    `run_mcp.sh` contains `GAZEBO_MCP_PIXI_ENV:-sim`. Use `tomllib` only on Python 3.11+, else regex.
11. Create `scripts/wheel_smoke.py` (must run on Python 3.10: use `asyncio.wait_for`, not `asyncio.timeout`).
    With `stdio_client` and `StdioServerParameters(command=sys.executable, args=["-m", "gazebo_mcp"],
    env={**os.environ, "GAZEBO_BACKEND": "mock"})`: initialize; `list_tools` has `world_step` and at least 19
    tools; `call_tool("world_step", {"steps": 5})` is not an error and its payload has `success: true` and
    `sim_time > 0`; print `WHEEL SMOKE OK tools=<n>`. 60 s overall limit; non-zero exit otherwise.
12. `.github/workflows/ci.yml`, wheel smoke step: add
    `GAZEBO_BACKEND=mock /tmp/smoke/bin/python "$GITHUB_WORKSPACE/scripts/wheel_smoke.py"`; update its comment.
    Lint job: lint `scripts/wheel_smoke.py` too (older files in `scripts/` have ruff errors and stay untouched).

Acceptance:

- `pixi run -e dev ruff check src tests scripts/wheel_smoke.py` prints `All checks passed!`;
  `pixi run -e dev ruff check --target-version py310 scripts/wheel_smoke.py` prints `All checks passed!`.
- `pixi run -e dev pytest -q tests/unit/test_no_ros_import.py tests/unit/test_packaging_pins.py`: `passed`, no
  `failed`.
- `pixi run -e dev pytest -q -m "not gazebo"`: a line matching `\d+ passed, 8 skipped, 17 deselected`, no
  `failed`, no `error`.
- `GAZEBO_BACKEND=mock GAZEBO_WORLD_NAME=mine pixi run -e dev bash -c 'echo $GAZEBO_BACKEND $GAZEBO_WORLD_NAME'`
  prints `mock mine`; with both unset it prints `modern empty`.
- `pixi run -e dev python -c "import yaml,sys; yaml.safe_load(open('.github/workflows/ci.yml')); print('YAML OK')"`
  prints `YAML OK`.
- `git diff --stat pixi.lock` shows a small diff; `git diff pixi.lock | grep '^[+-]' | grep -v 'mcp\|^+++\|^---'`
  prints nothing (only the `mcp` constraint changed; gz-sim stays 8.10.0). Report any other line.
- The CI smoke lines run verbatim locally in a fresh venv under `$TMPDIR` (network for pip;
  `dangerouslyDisableSandbox: true`): build with `pixi run -e dev python -m pip wheel --no-deps -w "$TMPDIR/v040whl" .`,
  install, run `scripts/wheel_smoke.py` from outside the repo; last line starts with `WHEEL SMOKE OK`;
  `pip show mcp` shows `Version: 1.`.
- `bash -n run_mcp.sh` exits 0 and `grep -c 'GAZEBO_MCP_PIXI_ENV:-sim' run_mcp.sh` prints `1`.
- `grep -c '0.4.0' pyproject.toml pixi.toml package.xml server.json .claude-plugin/plugin.json .claude-plugin/marketplace.json`
  shows 1, 1, 1, 2, 1, 1.

### U2 — `gz_cli`, PNG, exceptions, fixtures (CLI level of items 3, 7, 8, 9, 10, 11)

Steps:

1. Copy the eight files of `.agent-state/20261223-193649-gazebo-mcp-v040/scratch/fixtures/` unchanged into
   `tests/fixtures/gz/` (`cmp` each copy). These are the only gz outputs the tests may use. The fixture world is
   named `probe`; its models are `ground`, `box`, `cam`, `spawned`; its collisions are `box::l::c` and
   `ground::l::c`.
2. `src/gazebo_mcp/utils/exceptions.py`: add the five classes of 3.2, following the constructor pattern of the
   existing `GazeboMCPError` subclasses in that file.
3. `src/gazebo_mcp/utils/png.py`: the two functions of 3.2 (8-bit RGB PNG with `zlib`/`struct`, chunk layout
   as `mock_adapter.py:93-117`; `ValueError` on a wrong buffer length; nearest-neighbour downsample keeping
   aspect ratio; unchanged when it already fits).
4. `src/gazebo_mcp/bridge/gz_cli.py`, API of 3.2:
   - `run_gz`: `subprocess.run([gz_bin(), *args], stdin=subprocess.DEVNULL, capture_output=True, text=True,
     errors="replace", timeout=timeout)`; `None` on no binary, `FileNotFoundError`, `PermissionError`,
     `TimeoutExpired`. No shell.
   - `parse_world_stats`: seconds = `int(d.get("sec", 0)) + int(d.get("nsec", 0)) * 1e-9` for `simTime` and
     `realTime` (missing dict means 0.0); `step_size` the same from `stepSize` but `None` when the result is 0;
     `iterations = int(obj.get("iterations", 0))`; `paused = bool(obj.get("paused", False))`;
     `rtf = obj.get("realTimeFactor")`.
   - `build_world_control_request`: parts joined with `", "`: `pause: true|false`, `multi_step: N` (N > 0),
     `reset: {all: true}` / `{model_only: true}` / `{time_only: true}`; `ValueError` for an unknown reset or an
     empty request. `world_control` is true only when the output contains `data: true`.
   - `scene_model_names`: `None` when `run_gz` is `None`, output is empty or contains `timed out`; else
     `parse_scene_model_names` (top-level `model {` blocks, as `modern_adapter.py:476-495`).
   - `parse_pose_snapshot`: for each `pose[]` entry, position `[x, y, z]` and orientation `[x, y, z, w]` with
     missing components 0.0.
   - `open_subscription`: `subprocess.Popen([gz, "topic", "-e", "-n", "1", "--json-output", "-t", topic],
     stdin=DEVNULL, stdout=PIPE, stderr=DEVNULL, text=True, errors="replace")`; `None` without a binary.
     `collect_subscription`: `communicate(timeout=timeout)`; on timeout kill and reap the child and return
     `None`; else `parse_last_json_object`.
   - `decode_image`: accept `RGB_INT8` (as is), `BGR_INT8` (swap to RGB) and `L_INT8` (replicate to RGB);
     check the decoded length; `ValueError` naming any other format.
   - `decode_stringmsg`: strip; require the `data: "` prefix and `"` suffix; decode with `ast.literal_eval`.
   - `validate_sdf`: no binary -> `xml.etree` check with `validator: "xml-only"`. With a binary: `run_gz`
     returns `None` (timeout) -> `{"valid": False, "messages": ["gz sdf -k timed out"], "validator": "gz sdf -k"}`;
     else `valid = returncode == 0 and "Valid." in stdout`, messages = other non-empty output lines.
5. `tests/unit/test_gz_cli.py`. The conftest makes `gz_bin()` return `None`; tests that need a binary patch
   `gz_cli.gz_bin` and `gz_cli.run_gz` themselves. Cover, using the fixtures: the three stats files (running:
   `sim_time == 0.295`, `iterations == 295`, `step_size == 0.001`, not paused; paused: `paused`, `step_size is
   None`, `rtf is None`; after reset: all zero, paused); `parse_pose_snapshot` (`box` z about 0.5, `spawned`
   present); `parse_scene_model_names` on `scene_info.txt` (contains `ground` and `box`); `parse_contacts` on
   `contact.json` (`box::l::c` with `ground::l::c`, four positions); `decode_image` on `camera.json`;
   `decode_stringmsg` on `world_sdf_stringmsg.txt` (starts with `<sdf`, contains `<world name='probe'>`).
   Also: every `None`/`[]` path; `scene_model_names` `None` on `Service call timed out`;
   `build_world_control_request` (pause, step, pause+reset, both `ValueError` cases); `decode_image` BGR/L
   conversions on 2-pixel inputs built in the test and rejection of another format; `validate_sdf` xml-only
   on a good and a broken file, and the timeout case with a patched binary; `collect_subscription` with a real
   child (`sys.executable -c "print('{\"a\": 1}')"`) and with a sleeping child that must be killed; PNG
   signature, IHDR, wrong-size `ValueError`, 4x4 to 2x2 downsample.

Acceptance:

- `for f in tests/fixtures/gz/*; do cmp "$f" ".agent-state/20261223-193649-gazebo-mcp-v040/scratch/fixtures/$(basename "$f")"; done`
  prints nothing; `ls tests/fixtures/gz | wc -l` prints `8`.
- `pixi run -e dev pytest -q tests/unit/test_gz_cli.py`: `passed`, no `failed`.
- `pixi run -e dev ruff check src/gazebo_mcp/bridge/gz_cli.py src/gazebo_mcp/utils/png.py src/gazebo_mcp/utils/exceptions.py tests/unit/test_gz_cli.py`
  prints `All checks passed!`.
- `grep -n "^import\|^from" src/gazebo_mcp/bridge/gz_cli.py` lists stdlib modules only.

### U3 — Supervisor and process manager (process level of items 11, 12)

Steps:

1. `src/gazebo_mcp/bridge/gz_supervisor.py` as specified in 3.3. Stdlib only, importable with nothing else
   from the package (use `if __name__ == "__main__":` and a `main(argv)` function).
2. `src/gazebo_mcp/bridge/gz_process.py`, API of 3.3:
   - `build_gz_command`: `[gz, "sim", "-s"]`, `"-r"` unless `paused`, the three headless flags when requested,
     `--record-path <dir>`, `--playback <dir>`, the SDF path. Exactly one of `sdf_path`/`playback_path`.
   - `missing_systems`: collect world-level `<plugin>` `filename`/`name` values. If the world has no plugin at
     all, treat Physics, UserCommands and SceneBroadcaster as present (gz defaults). Report each absent system:
     Physics -> "nothing moves; world_step has no effect"; UserCommands -> "scene_spawn, scene_remove,
     scene_set_state, world_run_batch set_states"; SceneBroadcaster -> "scene_list_models, scene_get_state,
     world_step_observe states"; Contact -> "scene_get_contacts, include_contacts"; Sensors ->
     "sensor_camera_image and rendered sensors"; ApplyLinkWrench -> "actuate_wrench".
   - `start`, under a `threading.Lock`: a live handle -> `GzStartError("WORLD_ALREADY_RUNNING")`. A dead
     handle with a live bridge supervisor: stop the bridge first. `gz_bin()` is `None` ->
     `GzStartError("GZ_CLI_NOT_FOUND")`. World name from the SDF (`"default"` for playback); if it is in
     `live_worlds()` -> `GzStartError("WORLD_ALREADY_RUNNING")` with "a world of this name is already running
     and is not managed by this server". Environment: copy of `os.environ`, plus
     `GZ_TRANSPORT_LOG_SQL_PATH` when recording or replaying and `transport_log_sql_path()` is set (otherwise
     add a warning to the handle). Spawn
     `[sys.executable, "-m", "gazebo_mcp.bridge.gz_supervisor", "--log", log, "--", *command]` with
     `stdin=subprocess.PIPE`, `stdout`/`stderr` `DEVNULL`, `start_new_session=True`, `close_fds=True` (the
     default; it keeps the pipe's write end out of every other child). The log file comes from
     `tempfile.mkstemp`; close its descriptor in the parent. Catch `FileNotFoundError`/`PermissionError` from
     the spawn -> `WORLD_START_FAILED`. Poll `ready_probe(world)` every 0.25 s until `ready_timeout`; if the
     supervisor exits or the timeout passes, stop it and raise `WORLD_START_FAILED` with the last 20 log lines.
     Bridge: when requested and the binary exists, start it through a second supervisor with
     `bridge_args(world)`; if it is not alive 1.0 s later, set `bridge_pid = None` and add the warning
     "parameter_bridge exited; scene_spawn, scene_remove and scene_set_state will return
     ROS_BRIDGE_UNAVAILABLE". A missing binary gives the same `None` plus a warning.
   - `stop`, under the lock: no handle -> `{"stopped": False, ...}`. Close the stdin pipe of the bridge
     supervisor and of the gz supervisor (both first, then wait); wait up to `timeout` for the supervisors to
     exit; if a group still exists (`os.killpg(pgid, 0)` does not raise) send `SIGKILL` to that pgid and set
     `forced: True`. Only pgids of supervisors this manager started are ever signalled, and only while the
     manager still holds their `Popen` object. Report `tlog_bytes` (0 when the file is missing) when
     recording. Delete the log file on an unforced stop. Clear the handle.
   - `handle` returns `None` (and clears state) when the gz supervisor has exited.
3. `tests/unit/test_gz_process.py`:
   - command building (four combinations, the `ValueError`); `world_name_from_sdf` (good, malformed, no world);
     `initial_models_from_sdf`; `missing_systems` on a world with all six, with none (reports Contact, Sensors,
     ApplyLinkWrench only) and with only Physics; `transport_log_sql_path` with **both** `CONDA_PREFIX` and
     `sys.prefix` patched to `tmp_path` trees.
   - supervisor alone: start it around `[sys.executable, "-c", "import time; time.sleep(60)"]`, close its
     stdin, assert both processes are gone within 8 s; same with SIGTERM to the supervisor; child exiting by
     itself makes the supervisor exit.
   - manager with a `command_builder` returning the sleeping command, `gz_bin=lambda: "gz"`,
     `live_worlds=lambda: []`, `ready_probe` true on the third call: start, `is_managed`, stop, group gone,
     `forced` false. Second `start` while running -> `WORLD_ALREADY_RUNNING`. `live_worlds` containing the name
     -> `WORLD_ALREADY_RUNNING`. `gz_bin=lambda: None` -> `GZ_CLI_NOT_FOUND`. Probe never true with
     `ready_timeout=1.0` -> `WORLD_START_FAILED`, no child left. Two threads calling `start` at once: exactly
     one succeeds. Empty `state.tlog` -> `tlog_bytes == 0`.
   - **parent-death test (decides the mechanism):** write a driver script to `tmp_path` and run it as a real
     parent process. The driver builds a manager with the sleeping command, calls `start` inside a
     `threading.Thread`, joins the thread, prints the supervisor pid and the child pid, then sleeps. The test
     reads the pids, waits 1.5 s and asserts both are alive (the worker thread has ended); sends `SIGKILL` to
     the driver; asserts both pids are gone within 10 s (`os.kill(pid, 0)` raises `ProcessLookupError`).

Acceptance:

- `pixi run -e dev pytest -q tests/unit/test_gz_process.py --timeout=120`: `passed`, no `failed`.
- `grep -n "pkill\|killall\|atexit\|PR_SET_PDEATHSIG" src/gazebo_mcp/bridge/gz_process.py src/gazebo_mcp/bridge/gz_supervisor.py`
  prints nothing.
- `pixi run -e dev ruff check src/gazebo_mcp/bridge/gz_process.py src/gazebo_mcp/bridge/gz_supervisor.py tests/unit/test_gz_process.py`
  prints `All checks passed!`.

### U4 — Legacy honesty gate (item 5; item 4 for legacy signatures)

Steps:

1. `src/gazebo_mcp/tools/_honesty.py`:
   - `mock_only(reason: str)`: decorator factory (`functools.wraps`). Not mock (`backend_is_mock()` false):
     return `OperationResult(success=False, error_code="NOT_IMPLEMENTED", error="<fn> is not implemented for
     a real Gazebo backend: <reason>", suggestions=[...])` before the body or its argument validation runs.
     Mock: run the body; on success with a dict payload set `data["mock"] = True`, `data["backend"] = "mock"`.
     Records the function in `GATED: dict[str, list[str]]`.
   - `unavailable(fn_name: str) -> OperationResult | None`: `None` on the mock backend; on a real backend an
     `OperationResult(success=False, error_code="GAZEBO_NOT_RUNNING", ...)`.
   - `label_mock(result) -> OperationResult`: adds the two mock keys to a successful dict payload.
2. Apply `@mock_only("<short reason>")` as the outermost decorator on these 44 functions (the 45th,
   `set_simulation_speed`, is in a file U5B owns):
   - `nav2_tools.py` (10): `initialize_nav2`, `send_nav_goal`, `cancel_nav_goal`, `get_nav_status`, `plan_path`,
     `visualize_path`, `create_occupancy_map`, `update_costmap`, `follow_waypoints`, `plan_coverage_path`.
   - `slam_tools.py` (6): `start_slam`, `save_slam_map`, `load_slam_map`, `localize_robot`,
     `get_localization_quality`, `detect_loop_closure`.
   - `multi_robot_tools.py` (6): `spawn_robot_fleet`, `get_fleet_status`, `send_fleet_command`,
     `apply_swarm_behavior`, `visualize_robot_network`, `enable_multi_robot_collision_avoidance`.
   - `advanced_sensor_tools.py` (8): `fuse_sensor_data`, `visualize_sensor_data`, `process_sensor_data`,
     `calibrate_sensor`, `monitor_sensor_health`, `record_sensor_stream`, `detect_objects_in_view`,
     `segment_camera_image`.
   - `developer_tools.py` (8): `add_debug_marker`, `highlight_model`, `start_recording`, `stop_recording`,
     `playback_recording`, `save_snapshot`, `restore_snapshot`, `profile_simulation`.
   - `world_tools.py` (4): `save_world` (suggest `world_save`), `get_world_properties` (suggest
     `world_get_stats`), `set_world_property`, `set_gravity`.
   - `sensor_tools.py` (2): `list_sensors` (suggest `sensor_list`), `get_sensor_data` (suggest
     `sensor_snapshot`).
3. Classify the other 18 public functions of these files (`developer_tools.py`: `clear_debug_markers`,
   `launch_rviz`, `add_rviz_visualization`, `identify_bottlenecks`; `world_tools.py`: `load_world`;
   `sensor_tools.py`: `subscribe_sensor_stream`; `ros2_tools.py` 5; `model_management.py` 7):
   - the real branch itself returns invented data -> `@mock_only`;
   - only the "bridge unavailable" else branch returns success -> at the top of that else branch insert
     `r = unavailable("<fn>")` and `if r is not None: return r`, and pass the existing fallback result through
     `label_mock`. The ~250 tests that patch `use_real_gazebo` to `False` run on the mock backend and keep
     passing;
   - returns only instructions for the user (`launch_rviz`) -> unchanged.
4. In `model_management.py` and `ros2_tools.py`, change every `world: str = "default"` parameter that is
   passed to the bridge into `world: str | None = None` (the bridge resolves `None` to its configured world).
5. `tests/unit/test_legacy_honesty.py`:
   - `DECISIONS`: every one of the 62 public functions of the 9 modules owned here mapped to `"gated"`,
     `"unavailable"`, `"real"` or `"instructions"`; a test that it covers exactly the public functions found
     with `inspect`; a test that `GATED` restricted to these modules equals the `"gated"` rows;
   - for every gated function, `GAZEBO_BACKEND=modern`: calling it with no arguments returns
     `NOT_IMPLEMENTED`, with `get_bridge` patched **in that tool module's namespace** to raise `AssertionError`;
   - for every `"unavailable"` function, `GAZEBO_BACKEND=modern` and `use_real_gazebo` patched to `False` in
     its module: valid arguments return `success False`, `error_code == "GAZEBO_NOT_RUNNING"`; on mock the
     same call succeeds with `mock True`;
   - one function per gated module on mock with valid arguments: `mock True`, `backend == "mock"`;
   - registry path: the `build_registry()` handler for `gazebo_get_nav_status` under `modern` returns
     `NOT_IMPLEMENTED`.
6. Run the existing unit tests of these modules; adjust only assertions that compare a whole `data` dict and
   now see the two extra keys.

Acceptance:

- `pixi run -e dev pytest -q tests/unit/test_legacy_honesty.py`: `passed`, no `failed`.
- `pixi run -e dev pytest -q tests/unit/test_nav2_tools.py tests/unit/test_slam_tools.py tests/unit/test_multi_robot_tools.py tests/unit/test_advanced_sensor_tools.py tests/unit/test_developer_tools.py tests/unit/test_sensor_world_tools.py tests/unit/test_ros2_tools.py tests/unit/test_model_management.py tests/unit/test_p2_deprecation.py`:
  `passed`, no `failed`.
- `grep -c "@mock_only" src/gazebo_mcp/tools/nav2_tools.py src/gazebo_mcp/tools/slam_tools.py src/gazebo_mcp/tools/multi_robot_tools.py src/gazebo_mcp/tools/advanced_sensor_tools.py`
  prints 10, 6, 6, 8.
- `pixi run -e dev ruff check` on this unit's files prints `All checks passed!`.

### U5A — Modern adapter, interface, detection (items 3, 7, 8, 9, 10, 11)

Depends on U2. Runs in parallel with U5B; signatures in 3.4 are the contract.

Steps:

1. `bridge/gazebo_interface.py`: the five non-abstract additions of 3.4 with the stated defaults.
2. `bridge/detection.py`: when nothing is detected raise `GazeboNotRunningError` ("GAZEBO_BACKEND=auto found
   no running Gazebo; start one or set GAZEBO_BACKEND=mock explicitly"). Remove the mock fallback and the
   `GAZEBO_STRICT_BACKEND` read; keep one comment that the variable is accepted and ignored.
   `tests/unit/test_detection_strict.py`: the two fallback tests become "raises `GazeboNotRunningError` with
   the variable unset / set to 0"; the strict test stays as "raises with it set" (same behaviour).
3. `bridge/adapters/modern_adapter.py`:
   - helpers: `async def _cli(self, fn, *args, **kwargs)` = `await loop.run_in_executor(None,
     functools.partial(fn, *args, **kwargs))`, the **only** way this class calls `gz_cli` or encodes a PNG;
     `_require_gz()` raises `GzCliNotFoundError` when `gz_cli.gz_bin()` is `None`;
     `async def _require_world(self, world) -> dict`: `_require_gz()`, then stats through `_cli`; `None` ->
     `list_worlds`: non-empty -> `WorldNotFoundError(world, worlds)`, empty -> `GazeboNotRunningError`;
     remembers the last non-`None` `step_size` per world in `self._step_size` (default 0.001).
   - `get_world_stats` = `_require_world`. `get_world_properties` takes `sim_time`/`paused` from it.
   - `list_entities`: `_require_world`, then `scene_model_names`; `None` -> `GazeboNotRunningError`; `[]` is a
     valid answer. `get_entity_states`: `_require_world`, then `pose_snapshot` and `scene_model_names` run
     together with `gather`; `None` from either -> `GazeboNotRunningError`; keep **only** snapshot entries whose
     name is a scene model. The raw `Pose_V` also carries links, visuals and lights (live check: `ground, box,
     cam, l, v, sunVisual, sun`), which must never be reported as models. `get_entity_state` uses the same
     filtered result and raises `ModelNotFoundError` for an unknown name.
   - `gz topic -l` takes about 2 s per call (live check), `stats` and `pose_snapshot` about 0.1 s. Never call
     `topic_list`, `contact_topics` or `list_worlds` twice in one operation, and run independent reads together.
   - `list_sensors`, `sensor_snapshot`, `param_list`, `param_get`, `param_set`, `apply_wrench_topic`,
     `clear_wrench`, `command_joint`, `command_joint_trajectory`: call `_require_world` first.
   - `_call_service_async`: a service that is not available raises `RosBridgeUnavailableError(service_name)`
     instead of `GazeboNotRunningError`.
   - `pause_simulation`/`unpause_simulation`: `_require_world`, `world_control(pause=...)`; false ->
     `GazeboServiceError`.
   - `reset_simulation`/`reset_world`: `paused` from `_require_world`; one request
     `world_control(pause=paused, reset="all"|"model_only")`.
   - `step(steps, world, progress_cb=None)`: `steps < 1` -> `ValueError`. `_require_world`; if not paused send
     `pause=True` and re-read stats until `paused` (up to 2 s). `baseline = iterations`.
     `world_control(pause=True, multi_step=steps)`; false -> `GazeboServiceError`. Poll stats every 0.1 s with
     `asyncio.sleep` until `iterations >= baseline + steps`; deadline
     `max(2.0, steps * self._step_size[world] * 2 + 2.0)` s; on expiry raise
     `StepIncompleteError(steps, iterations - baseline)`. Return `{"sim_time", "steps", "paused": True,
     "iterations"}`. `progress_cb` stays ignored.
   - `async def _step_capture(self, steps, topics, world) -> tuple[dict, dict[str, dict | None]]`: open one
     subscription per topic (at most 16), `await asyncio.sleep(SUBSCRIBE_SETTLE_S)` (module constant 0.5),
     `step`, then `collect_subscription(proc, 1.0)` for each through `_cli` with `asyncio.gather`; always reap
     the children, also when the step raises.
   - `get_contacts(model, world)`: stats; paused -> `WorldPausedError` (suggest
     `world_step_observe(include_contacts=true)`); `contact_topics`; none -> `LookupError`; open subscriptions
     (at most 16), sleep 1.0 s, collect each with 0.2 s through `gather`; re-read stats: if `iterations` did
     not advance -> `WorldPausedError`; return contacts (parsed, concatenated), topics and
     `observed_at_iterations`.
   - `step_with_contacts(steps, world)`: `contact_topics`; none -> plain `step`, `topics: []`,
     `contacts: []`; else `_step_capture` and parse.
   - `sensor_camera_image(topic, resolution, quality, world, step=0)`: `_require_world`; topic not in
     `topic_list` -> `KeyError(topic)`. `step == 0`: paused -> `WorldPausedError` (suggest `step=100`); else
     `camera_frame`; `None` -> `GazeboTimeoutError`. `step > 0`: `_step_capture(step, [topic])`; no capture ->
     `GazeboTimeoutError`. Then `decode_image`, `downsample_rgb` to the requested size, `encode_rgb_png`
     (all through `_cli`). Return `{"data", "format": "png", "width", "height", "source_width",
     "source_height", "synthetic": False, "backend": "modern", "observed_at_iterations"}`.
   - `get_world_sdf`: `_require_world`; `generate_world_sdf`; `None` -> `GazeboServiceError`.
   - Delete `_get_control_client`, `self._control_clients` and their use in `shutdown`.
     `_parse_last_json_object` delegates to `gz_cli.parse_last_json_object`.
4. `tests/unit/test_modern_v040.py` (`pytest.importorskip("geometry_msgs")` at the top of this file only;
   adapter built with `node=None`; `gz_cli` functions monkeypatched, `gz_bin` patched to `"gz"`):
   - `gz_bin` `None` -> `GzCliNotFoundError` from `get_world_stats`; stats `None` with `list_worlds` empty ->
     `GazeboNotRunningError`; with `["other"]` -> `WorldNotFoundError` carrying it; the same guard fires for
     `list_sensors`, `param_list`, `sensor_camera_image`, `get_contacts`, `apply_wrench_topic`;
   - `list_entities` raises on `None`, returns `[]` on `[]`; `get_entity_states` from the pose fixture returns
     exactly the scene models (no `l`, `v`, `sun`);
   - reset sends `pause=True, reset="all"` when paused and `pause=False` otherwise;
   - step on a running world sends `pause` first; a fake whose iterations rise 101 then stop raises
     `StepIncompleteError` with `iterations_reached == 101` (patch `asyncio.sleep` and the deadline clock so
     the test is fast); a fake that completes returns `iterations == baseline + steps`;
   - order: in `step_with_contacts` and camera `step=100`, `open_subscription` is called before
     `world_control(multi_step=...)` (record the call order);
   - `get_contacts` on paused stats -> `WorldPausedError`; no topics -> `LookupError`; contact fixture parsed;
     iterations not advancing -> `WorldPausedError`;
   - camera: paused and `step=0` -> `WorldPausedError`; frame from `camera.json` gives a PNG with the
     fixture's dimensions, `synthetic False`; `resolution` half the size gives the smaller IHDR; unknown topic
     -> `KeyError`;
   - responsiveness: while a patched `world_stats` blocks 0.5 s in `time.sleep`, a heartbeat task ticking
     every 0.05 s records at least 5 ticks during each of `step`, `pause_simulation`, `sensor_camera_image`;
   - `shutdown()` runs without `_control_clients`.

Acceptance:

- `pixi run -e dev pytest -q tests/unit/test_modern_v040.py tests/unit/test_detection_strict.py tests/unit/test_modern_snapshot_parse.py tests/unit/test_sim_interfaces_backend_selection.py`:
  `passed`, no `failed`, and `test_modern_v040.py` is not reported as skipped.
- `grep -n "ControlWorld\|_control_clients\|sim_time=0.0\|GAZEBO_STRICT_BACKEND\", " src/gazebo_mcp/bridge/adapters/modern_adapter.py src/gazebo_mcp/bridge/detection.py`
  prints nothing.
- `grep -c "gz_cli\." src/gazebo_mcp/bridge/adapters/modern_adapter.py` lines all sit inside `self._cli(...)`
  calls or `_require_gz` (read each hit).
- `pixi run -e dev ruff check` on this unit's files prints `All checks passed!`.

### U5B — Mock adapter, bridge node, helpers, simulation tools (items 3, 4, 5, 7, 10)

Depends on U2 and U4. Runs in parallel with U5A.

Steps:

1. `bridge/adapters/mock_adapter.py`:
   - `_MockWorld` gains `initial_entities: dict` (deep-copied on load). New method
     `load_initial_entities(world, entities: dict[str, dict])` replaces the world's entities with them.
   - `reset_simulation`: entities = deep copy of `initial_entities` (runtime-spawned ones disappear),
     `sim_time = 0.0`, `paused` unchanged. `reset_world`: same without touching `sim_time`.
   - `step`: sets `w.paused = True`; result adds `"iterations": round(w.sim_time / w.step_size)`.
   - `get_world_stats`: `{"sim_time", "real_time": None, "iterations", "paused", "rtf": w.rtf,
     "step_size": w.step_size}`.
   - `get_entity_states`: name -> `{"position", "orientation"}` for every entity.
   - `_contacts(world, model)`: unit-cube approximation: an entity touches
     `ground_plane::link::collision` when `z <= 0.5 + 1e-6`; two entities touch when their centres differ by
     less than 1.0 on all axes; names `<entity>::link::collision`.
   - `get_contacts`: paused -> `WorldPausedError`; else `{"contacts", "topics": [], "observed_at_iterations",
     "mock": True, "approximation": "unit-cube AABB"}`. `step_with_contacts`: `step` then `_contacts`, with
     `topics: ["mock"]`.
   - `sensor_camera_image(..., step=0)`: when `step > 0` call `step(step)` first; the frame stays synthetic.
   - `get_world_sdf`: SDF 1.9 with the world name and one
     `<model name=...><static>true</static><pose>x y z 0 0 0</pose><link name="link"/></model>` per entity.
2. `bridge/gazebo_bridge_node.py`: attribute `active_world = None`; the nine async methods of 3.4 (`reset`
   calls `reset_world` when `models_only`; `sensor_camera_image` passes `step` to the adapter only when it is
   non-zero). `get_simulation_stats` returns `{"simulation_time", "real_time", "paused", "iterations"}` from
   `self._run_async(self.adapter.get_world_stats(world=self.world))` and lets exceptions propagate; remove the
   `/clock` subscription. The sync `reset_simulation`/`reset_world`/`pause_physics`/`unpause_physics` stop
   swallowing `GazeboMCPError` subclasses (re-raise them; keep returning `False` only for other failures).
3. `tools/_bridge_helper.py`: real bridges built as `GazeboBridgeNode(node, config=config,
   world=config.world_name)` in `get_bridge` and `build_fresh_bridge`. Add the four functions of 3.4:
   - `get_active_world`: mock -> `get_bridge().active_world`; real -> the live process-manager handle's world
     or `None` (import `gz_process` lazily; treat an `ImportError` as `None`).
   - `set_active_world(name)`: mock -> set `get_bridge().active_world`; real -> if `_bridge_node` exists set
     its `world` to `name or GazeboConfig.from_environment().world_name`.
   - `resolve_world(world)`: explicit non-empty value, else `get_active_world()`, else the config world.
   - `is_managed_world(world)`: `True` on mock; real -> `get_process_manager().is_managed(world)`.
   Correct the `use_real_gazebo` docstring ("a bridge object could be created; true for mock too").
4. `tools/_errors.py`: `fail` as specified in 3.4.
5. `tools/simulation_tools.py`:
   - `get_simulation_status`: mock -> today's payload through `label_mock`. Real -> call
     `get_bridge().get_simulation_stats()`; success gives real values with `running: True,
     gazebo_connected: True`; any exception gives `success=True, running: False, gazebo_connected: False,
     reason: <error_code or text>`. The module global `_simulation_paused` no longer feeds this payload.
   - `get_simulation_time`: real values or `fail(e, "GET_TIME_ERROR")`.
   - `pause_simulation`, `unpause_simulation`, `reset_simulation`: in the else branch use `unavailable(...)`;
     decorate each with `@label_on_mock` from `tools/_honesty.py`. On the mock backend `use_real_gazebo()` is
     true, so the "real" branch runs against the mock adapter and must be labelled too (found in U4).
   - `list_worlds` / `_discover_worlds`: on a real backend return what `gz_cli.list_worlds()` finds (an empty
     list is a valid answer; no `["default"]` fallback); mock keeps its answer through `label_mock`.
   - `set_simulation_speed`: `@mock_only("use world_set_physics(rtf=...)")`.
   - `src/gazebo_mcp/server/adapters/simulation_tools_adapter.py:21,26,31` pass `world="default"` to pause,
     unpause and reset: an omitted world must reach the tool as `None` (as done for model_management in U4).
6. `tests/unit/test_bridge_v040.py`:
   - `resolve_world`: explicit wins; mock active world on the bridge wins over config; config otherwise; two
     bridges bound through `set_current_bridge` have independent active worlds;
   - mock adapter: stats after `step(10)` (`paused True`, `iterations == 10`); reset restores loaded initial
     entities, drops a spawned one, keeps `paused`; contacts at z=0.5, z=3, two overlapping entities;
     `get_contacts` paused -> `WorldPausedError`; `step_with_contacts`; `get_world_sdf` contains each name;
   - bridge `get_simulation_stats` propagates `GazeboNotRunningError` from a stub adapter;
   - `fail`: a `ROS2NotConnectedError` keeps `ROS2_NOT_CONNECTED` and its suggestions; `WorldNotFoundError`
     adds `available_worlds`; `NotImplementedError` -> `NOT_IMPLEMENTED`; `ValueError` -> the default code;
   - `SIMULATION_DECISIONS`: the 7 public functions of `simulation_tools.py` classified as in U4's table,
     checked against `inspect`; with `GAZEBO_BACKEND=modern` and `get_bridge` patched in
     `simulation_tools` to raise `ROS2NotConnectedError`: status has `gazebo_connected False`; pause, unpause
     and reset (with `use_real_gazebo` patched `False`) return `GAZEBO_NOT_RUNNING`; `set_simulation_speed`
     returns `NOT_IMPLEMENTED`; `list_worlds` with `gz_cli.list_worlds` patched to `[]` returns an empty list.
7. Update `tests/unit/test_simulation_tools.py`, `tests/unit/test_mock_adapter.py`,
   `tests/integration/test_workflows.py` only where they asserted the old behaviour (mock step leaving
   `paused` false, reset clearing loaded entities, hardcoded stats).

Acceptance:

- `pixi run -e dev pytest -q tests/unit/test_bridge_v040.py tests/unit/test_simulation_tools.py tests/unit/test_mock_adapter.py tests/integration/test_workflows.py`:
  `passed`, no `failed`.
- `grep -n '"gazebo_connected": True' src/gazebo_mcp/tools/simulation_tools.py` appears only after a
  successful `get_simulation_stats()` call; `grep -n '\["default"\]' src/gazebo_mcp/tools/simulation_tools.py`
  prints nothing.
- `pixi run -e dev ruff check` on this unit's files prints `All checks passed!`.
- Join check (orchestrator, after both wave-3 units): `pixi run -e dev pytest -q -m "not gazebo"` has no
  `failed` and no `error`; `ruff check src tests scripts/wheel_smoke.py` is clean.

### U6A — Lean tool functions: world, scene, sensor, observe, batch (items 3, 4, 7, 8, 9, 10, 12)

Depends on U5A and U5B. Runs in parallel with U6B.

Steps:

0. `tests/unit/test_bridge_adapter_contract.py` first (`importorskip("geometry_msgs")`): a real
   `GazeboBridgeNode` over `ModernGazeboAdapter(node=None)` with `gz_cli` patched to the fixtures; call all nine
   async passthroughs of 3.4 and check the payload keys; compare `inspect.signature` of the shared methods of the
   Mock and Modern adapters. A mismatch is a wave-3 defect: fix it in place and report it. **Every bridge call in
   this unit passes `world=world`** (the resolved world); a spy test asserts it for each lean tool.
1. `tools/world.py`, `scene.py`, `sensor.py`, `param.py`, `actuate.py`, `sim.py`: every
   `world: str = "default"` becomes `world: str | None = None` with `world = resolve_world(world)` first in
   the `try`. Every `except Exception` returns `fail(e, <the module's existing default code>)`. Sync bridge
   calls inside these async functions (`get_model_state`, `get_model_list`, `set_entity_state`,
   `delete_entity`, `spawn_entity`, `reset_*`) are wrapped in `await asyncio.to_thread(...)`.
   `sim_reset` no longer reports success when the reset returned `False` or raised.
   Update the `tools/__init__.py` docstring to describe the 30-tool surface.
2. `tools/world.py`: `world_get_stats` on `bridge.get_world_stats` (payload of 3.1; `backend` from
   `bridge.adapter.get_backend_name()`), with the adapter-introspection code deleted. `world_step` passes the
   adapter result through (`paused`, `iterations`); `StepIncompleteError` -> `fail` with
   `iterations_reached` in data. Add `world_pause`, `world_resume` (call `bridge.pause`/`resume`, then stats)
   and `world_reset`: `if not confirm_unmanaged and not is_managed_world(world)` -> `UNMANAGED_WORLD` with the
   suggestion to pass `confirm_unmanaged=true`; read `paused`; `bridge.reset`; read stats. Docstring: "also
   removes models spawned at runtime".
3. `tools/scene.py`: `scene_get_contacts`: `bridge.get_contacts`; `NoContactSensorsError` -> `NO_CONTACT_SENSORS` with
   the two requirements as suggestions; cap at 100 contacts, set `truncated`; pass through
   `mock`, `approximation`, `contacts_sim_time`, `last_contact_sim_time` and `topics_truncated`.
4. `tools/sensor.py`: `sensor_camera_image` gains `step` (negative -> `INVALID_ARGUMENT`) and passes it to the
   bridge; `GazeboTimeoutError` with `step > 0` -> `NO_FRAME_CAPTURED` ("no frame within <step> steps; pass a
   larger step"); other typed errors through `fail`. Keep the existing size checks.
5. `tools/observe.py`: `EXPECT_GRAMMAR` (one string constant with the item grammar and one example),
   `validate_expect(expect)` (raises `ValueError` naming the bad index and repeating the grammar),
   `evaluate_checks(states, expect)`, and `world_step_observe`: validate; then
   `bridge.step_with_contacts(steps, world=world)` when `include_contacts` else `bridge.step(steps,
   world=world)`; then **one** `bridge.get_entity_states(world=world)` call; select models (given list, else first 50 names sorted, `truncated`);
   names not in the snapshot go to `missing` and fail every non-`exists` check with `actual: None`; `near` is
   `abs(actual - value) <= tol`. With `include_contacts`: `contact_topics`; empty topics ->
   `contacts: [], contacts_error: "NO_CONTACT_SENSORS"`; `NotImplementedError` -> `contacts_error:
   "NOT_IMPLEMENTED"`; contacts capped at 100, with `contacts_sim_time` and
   `topics_truncated` passed through. `observed_at_iterations` from the step result (`.get`, may be `None`).
6. `tools/batch.py`: `RUNS_GRAMMAR`, `validate_runs(runs)`, `world_run_batch`: validate (more than 50 ->
   `INVALID_RUNS`); the `UNMANAGED_WORLD` check as in step 2; `bridge.pause`; for each run: when
   `reset_between`, `bridge.reset(models_only=False)` (the world stays paused because reset preserves the
   state); each `set_states` item through `tools.scene.scene_set_state` (a failure, including
   `MODEL_NOT_FOUND` for a model the reset removed, becomes that run's `error`); then `world_step_observe`.
   A failing sub-call sets `error` and `passed: False`; the batch continues. Each run reports `sim_time` and
   `observed_at_iterations`. Payload `paused: true`.
7. `tests/integration/test_v040_tools_mock.py` (functions called directly, mock backend): world default
   follows `GAZEBO_WORLD_NAME` and the active world; stats keys; pause/resume; reset keeps `paused` and
   restores loaded entities; `world_step` leaves `paused true`; `world_step_observe` with a passing and a
   failing check, `INVALID_EXPECT` with the grammar in the error and `sim_time` unchanged, a missing model,
   `include_contacts`, 60 models giving `truncated true` and 50 states, and **exactly one**
   `get_entity_states` call for 10 models (spy on the bridge); contacts on a running mock world, and
   `WORLD_PAUSED` on a paused one; `sensor_camera_image(step=5)` advances the mock by 5 steps;
   `world_run_batch`: two runs on loaded entities (one passing, one failing) with `sim_time` of each run equal
   to `steps * step_size`, a run whose model does not exist reports an error, `INVALID_RUNS`, 51 runs
   rejected; mock is exempt from `UNMANAGED_WORLD`. With `GAZEBO_BACKEND=modern`: `is_managed_world` patched
   `False` -> `world_reset` and `world_run_batch` return `UNMANAGED_WORLD` without touching the bridge
   (`get_bridge` patched to raise `AssertionError`), and `confirm_unmanaged=True` proceeds; `get_bridge`
   patched to raise `ROS2NotConnectedError` -> `world_get_stats`, `scene_list_models`, `sensor_list`,
   `param_list`, `actuate_wrench` return `ROS2_NOT_CONNECTED`; a stub bridge raising `GazeboNotRunningError`
   -> each returns `GAZEBO_NOT_RUNNING`.
8. Update `tests/unit/test_lean_tools.py`, `tests/unit/test_actuate_tools.py`, `tests/unit/test_p2_tools.py`,
   `tests/integration/test_p4_sim.py` only where the changes above break an assertion.

Acceptance:

- `pixi run -e dev pytest -q tests/integration/test_v040_tools_mock.py tests/unit/test_lean_tools.py tests/unit/test_actuate_tools.py tests/unit/test_p2_tools.py tests/integration/test_p4_sim.py`:
  `passed`, no `failed`.
- `grep -rn 'world: str = "default"' src/gazebo_mcp/tools/world.py src/gazebo_mcp/tools/scene.py src/gazebo_mcp/tools/sensor.py src/gazebo_mcp/tools/param.py src/gazebo_mcp/tools/actuate.py src/gazebo_mcp/tools/sim.py`
  prints nothing.
- `pixi run -e dev ruff check` on this unit's files prints `All checks passed!`.

### U6B — Lifecycle tool functions (items 11, 12)

Depends on U3, U5A and U5B. Runs in parallel with U6A.

Steps:

1. `tools/lifecycle.py`, the five tools of 3.1. None of them calls `get_bridge()` on a real backend except
   `world_save`.
   - Path handling: resolve every path with `os.path.abspath(os.path.expanduser(p))` and return the absolute
     path in data.
   - `world_validate`: with `sdf`, write it to a `tempfile` (deleted afterwards) and validate that file;
     `gz_cli.validate_sdf` in `asyncio.to_thread` on every backend.
   - `world_start`, real: file missing -> `WORLD_FILE_NOT_FOUND` (when the argument is a bare name such as
     `empty.sdf`, suggest an absolute path or one of gz's installed worlds); `record_path` exists and is not
     empty -> `RECORD_PATH_NOT_EMPTY`; `gz_cli.gz_bin()` is `None` -> `GZ_CLI_NOT_FOUND`; `validate_sdf`
     invalid, or `world_name_from_sdf` raising `ValueError` -> `INVALID_SDF` with the messages;
     `get_process_manager().start(...)` in `asyncio.to_thread`; `GzStartError.code` -> the error code;
     `set_active_world(handle.world)`; payload includes `missing_systems(path)` and `handle.warnings`.
     Mock: check the file; `world_name_from_sdf`; `set_active_world(name)`;
     `get_bridge().adapter.load_initial_entities(name, initial_models_from_sdf(path))`; payload with `pid: 0,
     ros_bridge: False, mock: True`; `record_path` given -> `NOT_IMPLEMENTED`.
   - `world_stop`, real: `manager.stop()` in a thread; `stopped` false -> `NO_MANAGED_WORLD`;
     `set_active_world(None)`; when recording was requested and `tlog_bytes == 0` -> `success False,
     error_code RECORDING_EMPTY`, error text "the world was stopped; the recording is empty, do not call
     world_stop again", with the normal data attached (`stopped: true`). Mock: clear the active world;
     `stopped: True, mock: True`.
   - `world_save`: suffix not `.sdf`/`.world` -> `INVALID_ARGUMENT`; parent directory missing ->
     `DIRECTORY_NOT_FOUND`; file exists -> `FILE_EXISTS`; `sdf = await bridge.get_world_sdf(world)`; write
     with mode `"x"`; errors through `fail(e, "WORLD_SAVE_FAILED")`. Mock payload carries `mock: True`.
   - `world_replay`, real: `log_path` must be a directory containing `state.tlog`, else `LOG_NOT_FOUND`;
     `manager.start(None, playback_path=..., paused=paused, with_ros_bridge=False)`;
     `set_active_world("default")`. Mock: `NOT_IMPLEMENTED`.
2. `tests/integration/test_v040_lifecycle_mock.py`:
   - mock backend: `world_validate` on a good and a broken string (`validator == "xml-only"`, because the
     conftest hides `gz`) and with both or neither argument (`INVALID_ARGUMENT`); `world_start` on a small SDF
     written to `tmp_path` loads its models (then `scene_list_models` shows them and `world_reset` restores
     them); `world_save` writes a file, refuses to overwrite (`FILE_EXISTS`), refuses `.txt`; `world_stop`;
     `world_replay` -> `NOT_IMPLEMENTED`; `world_start(record_path=...)` -> `NOT_IMPLEMENTED`;
   - real backend selected (`GAZEBO_BACKEND=modern`), no simulator: `world_start` with `gz` hidden ->
     `GZ_CLI_NOT_FOUND` naming `GAZEBO_MCP_PIXI_ENV`; non-empty `record_path` -> `RECORD_PATH_NOT_EMPTY`;
     missing file -> `WORLD_FILE_NOT_FOUND`; a model-only SDF -> `INVALID_SDF`; with a fake manager injected
     through `monkeypatch.setattr(gz_process, "get_process_manager", ...)`: success payload carries
     `missing_systems` and warnings, `GzStartError("WORLD_ALREADY_RUNNING")` maps through, `world_stop` with
     `tlog_bytes 0` gives `RECORDING_EMPTY` with `data["stopped"] is True`, `world_stop` with nothing running
     gives `NO_MANAGED_WORLD`; `world_replay` on a directory without `state.tlog` -> `LOG_NOT_FOUND`. None of
     these calls `get_bridge` (patched to raise `AssertionError`).

Acceptance:

- `pixi run -e dev pytest -q tests/integration/test_v040_lifecycle_mock.py`: `passed`, no `failed`.
- `pixi run -e dev ruff check src/gazebo_mcp/tools/lifecycle.py tests/integration/test_v040_lifecycle_mock.py`
  prints `All checks passed!`.
- Join check (orchestrator, after both wave-4 units): `pixi run -e dev pytest -q -m "not gazebo"` has no
  `failed`/`error` other than the surface tests listed in U7 step 6; report any by name.

### U7 — MCP surface (items 3, 6, 7, 9, 10, 11, 12)

Depends on U6A and U6B.

Steps:

1. `server/app.py`:
   - `build_app(transport: str = "stdio") -> FastMCP`. Lifecycle tools are registered when
     `transport != "http"` or `os.getenv("GAZEBO_MCP_ALLOW_LIFECYCLE") == "1"`.
   - `_with_session_bridge`: if resolving the bridge raises, log at debug level and call `coro_fn()` with no
     binding, so the delegate's own `get_bridge()` fails inside its `try` and returns a structured error.
   - All 24 `world: str = "default"` parameters become `world: str | None = None`; `world_reset` and
     `world_run_batch` expose `confirm_unmanaged`; `sensor_camera_image` exposes `step`.
   - Register the 11 new tools with `@mcp.tool(annotations=ToolAnnotations(...))` using the R/W/D hints of
     3.1 (`readOnlyHint=True` for R; `destructiveHint=True` for D; `readOnlyHint=False,
     destructiveHint=False` for W). The five lifecycle tools go through
     `_with_session_bridge` **only when `backend_is_mock()`** (mock worlds live on the session's own bridge); on a
     real backend they run without it, because they must work with no bridge.
   - Docstrings (they are the tool descriptions): `world_step_observe` includes `EXPECT_GRAMMAR` with its
     example; `world_run_batch` includes `RUNS_GRAMMAR` with its example; `world_reset` and `world_run_batch`
     say that a reset removes runtime-spawned models and state the `confirm_unmanaged` rule;
     `scene_get_contacts` and `sensor_camera_image` state the observation rule in one sentence;
     `world_start` says it needs `gz` on `PATH` and reports `missing_systems`; `world_replay` says the replay
     world is named `default`; `actuate_*` say they need the user's own ROS bridge for wrench/joint topics.
   - Export `LEAN_TOOL_NAMES` (30) and `LIFECYCLE_TOOL_NAMES` (5).
   - `app_lifespan` does **not** stop the managed world: the SDK enters the lifespan once per session, so a
     closing HTTP session would kill the world of the others. The supervisor stops Gazebo when the server
     process ends, for any reason.
   - Module/`build_app` docstrings and the final log line: lean count, transport, legacy opt-in.
2. `server/legacy_mount.py`: `register_legacy_tools` returns 0 without building the registry unless
   `os.getenv("GAZEBO_LEGACY_TOOLS") == "1"`; remove the `exclude_deprecated` branch and
   `_DEPRECATED_LEGACY_TOOLS`; for every tool whose function is in `_honesty.GATED`, prefix its description
   with `MOCK-ONLY: returns NOT_IMPLEMENTED on a real backend. `. Rewrite the module docstring.
3. `src/gazebo_mcp/fastmcp_server.py`: `build_app(transport=args.transport)`; fix the docstring (`:5-7`) and
   the HTTP warning text to mention that lifecycle tools are off unless `GAZEBO_MCP_ALLOW_LIFECYCLE=1`.
4. `src/gazebo_mcp/server/README.md`: describe the surface table of section 2 decision 1.
5. `tests/integration/test_v040_surface.py` (MCP seam, in-memory client, mock unless stated):
   - `build_app()`: names equal `LEAN_TOOL_NAMES`, 30 tools, none starts with `gazebo_`;
   - `build_app("http")`: 25 tools, none in `LIFECYCLE_TOOL_NAMES`; with `GAZEBO_MCP_ALLOW_LIFECYCLE=1`: 30;
   - `GAZEBO_LEGACY_TOOLS=1`: 99 (stdio), 94 (`"http"`); `gazebo_get_nav_status` description starts with
     `MOCK-ONLY`; `GAZEBO_LEGACY_TOOLS=0`: 30; `GAZEBO_SIM_TOOLS=1`: 35;
   - annotations: `world_get_stats`, `scene_get_contacts`, `world_validate` have `readOnlyHint` true;
     `world_reset`, `world_stop`, `world_run_batch` have `destructiveHint` true;
   - descriptions: `world_step_observe` contains `op`, `near` and an example; `world_run_batch` contains
     `set_states`; `world_reset` contains `confirm_unmanaged`;
   - the default `list_tools` dump (name, description, input schema of every tool, `json.dumps`) is under
     32000 characters;
   - one `call_tool` per new tool on mock with a `success` assertion, including `world_step_observe` with a
     check, `world_run_batch` with one run, `sensor_camera_image` with `step=5`;
   - `call_tool("world_get_stats", {})` reports the world from `GAZEBO_WORLD_NAME`;
   - structured errors: `GAZEBO_BACKEND=modern` with `_bridge_helper.ConnectionManager` patched to raise:
     `call_tool("world_get_stats", {})` has `isError` false and `error_code == "ROS2_NOT_CONNECTED"`;
     `call_tool("world_validate", {"sdf": "<sdf version='1.9'><world name='w'/></sdf>"})` succeeds;
   - `GAZEBO_BACKEND=auto` with detection finding nothing (patch the detector's four `_check_*` methods to
     return `False` and `ConnectionManager` to a stub with a dummy node): `world_get_stats` returns
     `GAZEBO_NOT_RUNNING`, never a mock payload;
   - HTTP, two sessions on mock (pattern of `test_p3_http.py:187-226`, with lifecycle allowed): session A
     `world_start` on an SDF named `wa`; session B's `world_get_stats` (no `world`) still reports the
     configured world; A's `world_stop` does not change B. A's own
     `world_get_stats` reports `wa` and A's `scene_list_models` lists the SDF's models; B's does not;
   - the managed world outlives a session: with a fake process manager, `GAZEBO_BACKEND=modern` and two
     sequential client sessions on one app, closing the first does not call `stop`.
6. Update the surface-pinning tests:
   - `tests/integration/test_p3_http.py`: build with `build_app("http")`; `EXPECTED_TOOL_COUNT = 25`; fix the
     comment and docstring; `test_p3_http_legacy_tool_isolation` sets `GAZEBO_LEGACY_TOOLS=1`; add
     `test_p3_http_legacy_restored_tool_count` (94).
   - `tests/integration/test_p3_schema_fidelity.py`: both tests set `GAZEBO_LEGACY_TOOLS=1`.
   - `tests/integration/test_p2_sensors.py:205-252`: keep the 19-name subset assertions; replace
     `len(names) > 19` with `names == set(LEAN_TOOL_NAMES)`; fix the docstring.
   - `tests/unit/test_sdk_server_parity.py` and `tests/unit/test_p3_stdio_default.py`: run; change only if
     `build_app`'s new parameter breaks them.

Acceptance:

- `pixi run -e dev pytest -q tests/integration/test_v040_surface.py tests/integration/test_p3_http.py tests/integration/test_p3_schema_fidelity.py tests/integration/test_p2_sensors.py tests/unit/test_sdk_server_parity.py tests/unit/test_p3_stdio_default.py`:
  `passed`, no `failed`.
- `pixi run -e dev pytest -q -m "not gazebo"`: no `failed`, no `error`.
- `grep -c 'world: str = "default"' src/gazebo_mcp/server/app.py` prints `0`.
- `GAZEBO_BACKEND=mock pixi run -e dev python scripts/wheel_smoke.py` ends with `WHEEL SMOKE OK tools=30`.
- `pixi run -e dev ruff check src tests scripts/wheel_smoke.py` prints `All checks passed!`.

### U8 — Live headless-Gazebo tests and negative control (items 3, 5, 7, 8, 9, 10, 11, 12)

Depends on U7. Runs alone.

Fix scope: a live defect in a file of U2, U3, U5A, U5B, U6A, U6B or U7 is fixed in place (nothing else is
writing), with the matching mock/unit test adjusted, and listed in the report. A live assertion is never
weakened to pass.

Steps:

1. `worlds/v040_test.sdf`: copy
   `.agent-state/20261223-193649-gazebo-mcp-v040/scratch/planner/probe_world.sdf` unchanged (world `v040`;
   Physics, UserCommands, SceneBroadcaster, Contact, Sensors; `ground_plane`; dynamic `box` at z=0.5 with a
   contact sensor; static `floater` at (5, 5, 5) with a contact sensor; static `camera` model, 320x240, topic
   `camera`, 10 Hz, 1 ms steps). It loaded and published today.
2. `tests/integration/live_gz.py` (helpers, no tests):
   - `require_live()`: skip unless `gz` is on `PATH` and `rclpy` imports;
   - `live_env(tag)`: a context manager built on `pytest.MonkeyPatch()` (usable from module-scoped fixtures)
     that sets `GAZEBO_BACKEND=modern`, `GZ_PARTITION` (keep one already set by the command line, else
     `v040_<tag>_<pid>`), `ROS_DOMAIN_ID` (keep one already set, else `1 + pid % 100`),
     `ROS_AUTOMATIC_DISCOVERY_RANGE=LOCALHOST`; clears the bridge singletons; on exit calls
     `gz_process.reset_process_manager()`, destroys the bridge and undoes the environment;
   - `wait_until(predicate, timeout, interval=0.2)`; `call(client, name, args)` -> decoded payload;
   - predicates used by the live tests **and** by the negative control: `is_real_stats(d)` (`backend ==
     "modern"`, no `mock` key, `real_time` not `None`), `is_real_frame(content)` (PNG whose pixels are not all
     one colour and no "synthetic" text item), `is_real_contact(d)` (no `mock` key and a non-empty `topics`
     list of `/world/...` names), `is_real_start(d)` (`pid > 0`, no `mock` key).
   - No fixed sleeps except one named constant `PAUSE_SETTLE_S = 0.5` used by the single "iterations do not
     change while paused" check.
3. `tests/integration/test_v040_negative_control.py` (**not** marked `gazebo`; runs in the mock suite): on the
   mock backend through the MCP client, each of the four predicates returns `False` for the corresponding
   mock result (`world_get_stats`, `sensor_camera_image`, `scene_get_contacts` on a running mock world,
   `world_start`).
4. `tests/integration/test_v040_live_honesty.py` (`gazebo`; nothing is started; `GAZEBO_WORLD_NAME=v040`):
   through the MCP client `world_get_stats`, `scene_list_models`, `scene_get_state`, `sensor_list`, `param_list`,
   `sensor_camera_image` (topic `/camera`), `scene_get_contacts` and `actuate_wrench` each return
   `success false` with `error_code == "GAZEBO_NOT_RUNNING"`; with `GAZEBO_LEGACY_TOOLS=1`,
   `gazebo_get_simulation_status` returns `gazebo_connected false` and `gazebo_get_nav_status` returns
   `NOT_IMPLEMENTED`; with `GAZEBO_BACKEND=auto`, `world_get_stats` returns `GAZEBO_NOT_RUNNING`.
5. `tests/integration/test_v040_live_loop.py` (`gazebo`): one module-scoped world started with the
   `world_start` tool on `worlds/v040_test.sdf` (`with_ros_bridge=False`), stopped in teardown. In order:
   - start payload: `is_real_start`, `missing_systems` lists only `ApplyLinkWrench`;
   - stats: `is_real_stats`, `sim_time > 0`, `paused false`, `step_size == 0.001`, world `v040`;
   - running world: `scene_get_contacts(model="box")` has `box::link::collision` with
     `ground_plane::link::collision`, `is_real_contact`; `scene_get_contacts(model="floater")` has `count 0`
     with one topic; `scene_get_contacts(model="camera")` -> `NO_CONTACT_SENSORS`;
     `sensor_camera_image("/camera", "320x240")` satisfies `is_real_frame` with IHDR 320x240, and `160x120`
     gives 160x120;
   - still running: `sensor_camera_image(step=150)` and, after `world_resume`, `world_step_observe(steps=1,
     include_contacts=true)`: `frame_sim_time` and `contacts_sim_time` are greater than the `sim_time` read just
     before the call and not greater than the one read after it; then `world_resume`;
   - `scene_spawn` returns `ROS_BRIDGE_UNAVAILABLE` (this world has no bridge), not success and not a generic code;
   - `world_pause`: `paused true`; two stats reads `PAUSE_SETTLE_S` apart have equal `iterations`;
   - paused world: `scene_get_contacts` -> `WORLD_PAUSED`; `sensor_camera_image(step=0)` -> `WORLD_PAUSED`;
     `sensor_camera_image(step=150)` returns a real frame and iterations advanced by exactly 150;
   - `world_step(100)`: iterations advance by exactly 100; `world_step(3000)`: by exactly 3000, `paused true`
     (the step-completion check; allow this test 30 s);
   - `world_step_observe(steps=1, models=["box"], include_contacts=True)`: contact box/ground present
     (subscribe-then-step with a single step; if this fails, raise `SUBSCRIBE_SETTLE_S`, re-run, and report the
     value that works);
   - `world_step_observe(steps=50, models=["box"], expect=[z near 0.5 tol 0.05, exists])`: `all_passed true`,
     `observed_at_iterations` equals the stats iterations read right after; a false expectation gives
     `all_passed false`; a model `nope` appears in `missing`;
   - `world_reset` while paused: `paused true`, `sim_time < 0.01`; `world_resume`, then `wait_until`
     `sim_time` grows; `world_reset` while running: `paused false`.
6. `tests/integration/test_v040_live_lifecycle.py` (`gazebo`): `world_validate` on the world file (`valid`,
   validator `gz sdf -k`) and on a broken string; `world_start` with `record_path=tmp_path/"rec"`; second
   `world_start` -> `WORLD_ALREADY_RUNNING`; a `GzProcessManager()` created directly in the test and asked to
   start the same file -> `WORLD_ALREADY_RUNNING` ("not managed"); `world_save` to `tmp_path/"saved.sdf"`,
   then `world_validate` of it is valid and it names world `v040`; saving again -> `FILE_EXISTS`;
   `world_run_batch` with two runs on `box` (`set_states` z=2.0, 100 steps, expect `z lt 2.0`; and an
   expectation that must fail): `passed 1, failed 1`, each run's `sim_time` within one step of 0.1, payload
   `paused true` (when the start payload said `ros_bridge false`, skip this test naming
   `parameter_bridge`); with `is_managed_world` patched false, `world_reset` -> `UNMANAGED_WORLD` and the
   iterations keep counting; `world_stop` -> `recording.tlog_bytes > 0`; `world_start` again with the same,
   now non-empty `record_path` -> `RECORD_PATH_NOT_EMPTY`; `world_replay` of the recording -> world
   `default`, `wait_until` `world_get_stats` succeeds once (report whether stats stay readable after the log
   ends); `world_stop`; `world_stop` again -> `NO_MANAGED_WORLD`. Finally assert every pid from the payloads
   is gone. Also: the world started by `world_start` in one client session is still running and usable from a
   second client session opened after the first one closed.
7. Supervisor on the real thing (in the lifecycle file): start a world through a driver subprocess as in U3's
   parent-death test but with the real `gz` command, SIGKILL the driver, assert no `/world/v040/stats` topic
   remains in that partition within 15 s.
8. Run each of the three live files alone with the wrapper of the common rules, each with its own
   `GZ_PARTITION` and `ROS_DOMAIN_ID`; each must finish in about a minute. Then run the three concurrently
   (three background commands, each wrapped, each isolated) once.
9. Re-run `tests/integration/test_p0b_real_roundtrip.py` with the same wrapper and its own `GZ_PARTITION` and
   `ROS_DOMAIN_ID` on the command line (its `adapter.step` now uses the `gz` CLI).

Acceptance (each live command uses the wrapper and isolation of the common rules):

- `tests/integration/test_v040_live_honesty.py`: `passed`, no `failed`, no `skipped`.
- `tests/integration/test_v040_live_loop.py`: `passed`, no `failed`, no `skipped`.
- `tests/integration/test_v040_live_lifecycle.py`: `passed`, no `failed`; at most the one documented
  `parameter_bridge` skip.
- `tests/integration/test_p0b_real_roundtrip.py`: `passed`.
- `pixi run -e dev pytest -q tests/integration/test_v040_negative_control.py`: `passed`, no `failed`.
- `pgrep -af "[g]z sim"` after the runs lists no process started by these tests.
- `pixi run -e dev pytest -q -m "not gazebo"`: no `failed`; `ruff check src tests scripts/wheel_smoke.py` clean.

### U9 — Documentation and changelog (all items)

Depends on U8. Runs alone, last. Touches no source or test file.

Steps:

1. `CHANGELOG.md`: `## [0.4.0] - 2026-12-23` above 0.3.0.
   Breaking: default surface is 30 lean tools (25 over HTTP); `GAZEBO_LEGACY_TOOLS=1` restores the 69 legacy
   tools; 45 legacy functions return `NOT_IMPLEMENTED` on a real backend (list them); `GAZEBO_BACKEND=auto`
   no longer falls back to mock and `GAZEBO_STRICT_BACKEND` has no effect; `world` defaults to the configured
   world; pixi no longer overrides caller environment; `run_mcp.sh` uses the pixi `sim` environment;
   **pause, resume, reset and step on the modern backend now need the `gz` CLI on `PATH` (no `ros_gz`
   `ControlWorld` fallback)**; mock `step` leaves the world paused; `mcp>=1.27,<2`.
   Added: the 11 tools, `sensor_camera_image(step=...)`, distinct error codes, the supervisor.
   Fixed: items 2, 3, 7, 8. State that 0.3.0 was never released on its own; correct the 0.3.0 sentences about
   `GAZEBO_STRICT_BACKEND`.
2. `README.md`: replace the 88-tool statements (`:16`, `:364`) with the surface table; tool table for the 11
   new tools with hints and requirements; the observation rule in three sentences; a perceive/act/verify
   example (`world_start`, `world_step_observe` with `expect`, `sensor_camera_image(step=100)`); environment
   table (`GAZEBO_LEGACY_TOOLS`, `GAZEBO_MCP_ALLOW_LIFECYCLE`, `GAZEBO_MCP_PIXI_ENV`, `GZ_PARTITION`
   recommended so the server only sees its own simulators, `GAZEBO_STRICT_BACKEND` as a no-op); error-code
   table; safety notes (HTTP has no authentication, lifecycle tools are off there by default, `world_save`
   never overwrites, `confirm_unmanaged`); reset removes runtime-spawned models; recording is launch-time
   only and needs an empty directory; a replay world is named `default`; `actuate_*` need the user's own
   bridge.
3. `MCP_SETUP_GUIDE.md`: the same environment table; the launcher's `sim` default.
4. `docs/implementation/REMAINING_WORK.md`: correct the `GAZEBO_STRICT_BACKEND` claim; append the Future-work
   list of section 0 and everything U8 reported as unverified.
5. `RELEASING.md`: wheel smoke command; "run the mock suite once in `-e full`".
6. `tests/README.md`: central mock forcing (and that it hides `gz`), fixtures directory, live files, the
   wrapper command.
7. Check every tool name in the docs against `LEAN_TOOL_NAMES` and every count against
   `tests/integration/test_v040_surface.py`.

Acceptance:

- `grep -n "88 MCP tools\|total of 88" README.md` prints nothing.
- `grep -n "^## \[0.4.0\]" CHANGELOG.md` prints one line; `grep -c "ControlWorld" CHANGELOG.md` is at least 1.
- `grep -rn "GAZEBO_STRICT_BACKEND" README.md MCP_SETUP_GUIDE.md CHANGELOG.md docs/implementation/REMAINING_WORK.md`:
  every hit describes it as having no effect (read each).
- `pixi run -e dev python -c "from gazebo_mcp.server.app import LEAN_TOOL_NAMES as n; t = open('README.md').read(); print('MISSING', [x for x in sorted(n) if x not in t])"`
  prints `MISSING []` (`dangerouslyDisableSandbox: true`).

## 6. Execution shape

11 units in 7 waves. Small: U2, U3, U6B, U9. Medium: U1, U4, U5B, U7, U8. Large: U5A, U6A. Each of
`modern_adapter.py`, `gazebo_interface.py`, `gazebo_bridge_node.py`, `mock_adapter.py` and `server/app.py` has
exactly one owner. Parallel waves are 2, 3 and 4; inside them units touch disjoint files, code against the
frozen signatures of section 3, lint and test only their own files, and the orchestrator runs the full suite at
each join. Documentation runs after the live tests.

```yaml
execution_shape:
  units:
    - id: U1
      phases: [1]
      depends_on: []
      assignee: implementation-executor
      rationale: "Items 1, 2, 4: pins, launcher env, lazy adapter imports, central test isolation, versions, wheel smoke."
      owns_files:
        - pyproject.toml
        - requirements.txt
        - pixi.toml
        - pixi.lock
        - package.xml
        - server.json
        - .claude-plugin/plugin.json
        - .claude-plugin/marketplace.json
        - .github/workflows/ci.yml
        - run_mcp.sh
        - install_mcp_global.sh
        - scripts/pixi_env_defaults.sh
        - scripts/wheel_smoke.py
        - src/gazebo_mcp/bridge/adapters/__init__.py
        - src/gazebo_mcp/bridge/factory.py
        - tests/conftest.py
        - tests/unit/test_no_ros_import.py
        - tests/unit/test_packaging_pins.py
      steps:
        - "pyproject.toml, requirements.txt, pixi.toml: pin mcp to >=1.27,<2 and set version 0.4.0"
        - "pixi.toml and scripts/pixi_env_defaults.sh: only-if-unset activation script for the two GAZEBO variables"
        - "pixi.lock: refresh for dev and full, confirm --locked passes"
        - "run_mcp.sh: pixi sim environment by default, GAZEBO_MCP_PIXI_ENV override; install_mcp_global.sh: printed tool groups"
        - "package.xml, server.json, .claude-plugin json files: version 0.4.0, honest descriptions, new env entries"
        - "bridge/adapters/__init__.py and bridge/factory.py: lazy Classic and Modern imports"
        - "tests/conftest.py: autouse mock forcing, gz hidden, env cleared, bridge and process manager teardown"
        - "tests/unit/test_no_ros_import.py and tests/unit/test_packaging_pins.py"
        - "scripts/wheel_smoke.py and .github/workflows/ci.yml: start the installed server and call a tool"
      acceptance:
        - "pixi run -e dev ruff check src tests scripts/wheel_smoke.py -> All checks passed!"
        - "pixi run -e dev ruff check --target-version py310 scripts/wheel_smoke.py -> All checks passed!"
        - "pixi run -e dev pytest -q tests/unit/test_no_ros_import.py tests/unit/test_packaging_pins.py -> passed, no failed"
        - "pixi run -e dev pytest -q -m 'not gazebo' -> N passed, 8 skipped, 17 deselected, no failed"
        - "caller env probe under pixi -> mock mine when set, modern empty when unset"
        - "yaml.safe_load of .github/workflows/ci.yml -> YAML OK"
        - "git diff pixi.lock touches only the mcp constraint"
        - "fresh venv with the built wheel, CI smoke lines verbatim -> WHEEL SMOKE OK"
    - id: U2
      phases: [2]
      depends_on: [U1]
      assignee: general-purpose
      rationale: "All gz CLI calls and parsers, PNG encoder, new exception classes, real gz fixtures."
      owns_files:
        - src/gazebo_mcp/bridge/gz_cli.py
        - src/gazebo_mcp/utils/png.py
        - src/gazebo_mcp/utils/exceptions.py
        - tests/fixtures/gz
        - tests/unit/test_gz_cli.py
      steps:
        - "tests/fixtures/gz: copy the eight scratch fixtures unchanged"
        - "src/gazebo_mcp/utils/exceptions.py: five new error classes"
        - "src/gazebo_mcp/utils/png.py: encode_rgb_png and downsample_rgb"
        - "src/gazebo_mcp/bridge/gz_cli.py: API of plan section 3.2"
        - "tests/unit/test_gz_cli.py: parsers on the fixtures, None paths, subscriptions with real children, PNG"
      acceptance:
        - "cmp of every fixture against the scratch original -> no output, 8 files"
        - "pixi run -e dev pytest -q tests/unit/test_gz_cli.py -> passed, no failed"
        - "pixi run -e dev ruff check on the unit's files -> All checks passed!"
    - id: U3
      phases: [2]
      depends_on: [U1]
      assignee: general-purpose
      rationale: "Pipe-held supervisor and process manager: start, readiness, record, playback, stop, parent-death cleanup."
      owns_files:
        - src/gazebo_mcp/bridge/gz_supervisor.py
        - src/gazebo_mcp/bridge/gz_process.py
        - tests/unit/test_gz_process.py
      steps:
        - "src/gazebo_mcp/bridge/gz_supervisor.py: child in own group, stop on stdin EOF or SIGTERM, SIGINT then SIGTERM then SIGKILL"
        - "src/gazebo_mcp/bridge/gz_process.py: API of plan section 3.3 with lock, live-world refusal, bridge liveness, missing_systems"
        - "tests/unit/test_gz_process.py: builders, supervisor, manager, concurrency, parent-death test with a real SIGKILLed parent"
      acceptance:
        - "pixi run -e dev pytest -q tests/unit/test_gz_process.py --timeout=120 -> passed, no failed"
        - "grep for pkill, killall, atexit, PR_SET_PDEATHSIG in the two source files -> no output"
        - "pixi run -e dev ruff check on the unit's files -> All checks passed!"
    - id: U4
      phases: [2]
      depends_on: [U1]
      assignee: general-purpose
      rationale: "Item 5: mock_only and unavailable gates on the legacy tool modules, decision table for 62 functions."
      owns_files:
        - src/gazebo_mcp/tools/_honesty.py
        - src/gazebo_mcp/tools/nav2_tools.py
        - src/gazebo_mcp/tools/slam_tools.py
        - src/gazebo_mcp/tools/multi_robot_tools.py
        - src/gazebo_mcp/tools/advanced_sensor_tools.py
        - src/gazebo_mcp/tools/developer_tools.py
        - src/gazebo_mcp/tools/world_tools.py
        - src/gazebo_mcp/tools/sensor_tools.py
        - src/gazebo_mcp/tools/ros2_tools.py
        - src/gazebo_mcp/tools/model_management.py
        - tests/unit/test_legacy_honesty.py
        - tests/unit/test_nav2_tools.py
        - tests/unit/test_slam_tools.py
        - tests/unit/test_multi_robot_tools.py
        - tests/unit/test_advanced_sensor_tools.py
        - tests/unit/test_developer_tools.py
        - tests/unit/test_sensor_world_tools.py
        - tests/unit/test_ros2_tools.py
        - tests/unit/test_model_management.py
      steps:
        - "src/gazebo_mcp/tools/_honesty.py: mock_only, unavailable, label_mock, GATED"
        - "seven legacy tool modules: decorate the 44 listed functions"
        - "remaining 18 functions: classify with the three-way rule of plan U4 step 3"
        - "model_management.py and ros2_tools.py: world None default where passed to the bridge"
        - "tests/unit/test_legacy_honesty.py: decision table, gate, unavailable, labels, registry path"
        - "existing unit tests of these modules: adjust only whole-dict assertions"
      acceptance:
        - "pixi run -e dev pytest -q tests/unit/test_legacy_honesty.py -> passed, no failed"
        - "pixi run -e dev pytest -q on the nine existing unit test files of plan U4 -> passed, no failed"
        - "grep -c '@mock_only' on nav2, slam, multi_robot, advanced_sensor tool files -> 10, 6, 6, 8"
        - "pixi run -e dev ruff check on the unit's files -> All checks passed!"
    - id: U5A
      phases: [3]
      depends_on: [U2]
      assignee: implementation-executor
      rationale: "Single owner of modern_adapter and the interface: guards, completed steps, subscribe-then-step, camera, contacts, auto detection."
      owns_files:
        - src/gazebo_mcp/bridge/gazebo_interface.py
        - src/gazebo_mcp/bridge/adapters/modern_adapter.py
        - src/gazebo_mcp/bridge/detection.py
        - tests/unit/test_modern_v040.py
        - tests/unit/test_detection_strict.py
        - tests/unit/test_modern_snapshot_parse.py
      steps:
        - "bridge/gazebo_interface.py: five non-abstract methods with the defaults of plan section 3.4"
        - "bridge/detection.py and tests/unit/test_detection_strict.py: auto raises when nothing is detected"
        - "bridge/adapters/modern_adapter.py: _cli, _require_gz, _require_world, stats, snapshot poses, guards on every read and publish"
        - "bridge/adapters/modern_adapter.py: CLI pause, resume, reset, step with completion deadline"
        - "bridge/adapters/modern_adapter.py: _step_capture, get_contacts, step_with_contacts, camera with step, world sdf, remove control clients"
        - "tests/unit/test_modern_v040.py: guards, step completion, call order, paused rules, camera, heartbeat"
      acceptance:
        - "pixi run -e dev pytest -q tests/unit/test_modern_v040.py tests/unit/test_detection_strict.py tests/unit/test_modern_snapshot_parse.py tests/unit/test_sim_interfaces_backend_selection.py -> passed, no failed, test_modern_v040 not skipped"
        - "grep for ControlWorld and _control_clients in modern_adapter.py -> no output"
        - "pixi run -e dev ruff check on the unit's files -> All checks passed!"
    - id: U5B
      phases: [3]
      depends_on: [U2, U4]
      assignee: implementation-executor
      rationale: "Single owner of mock_adapter, bridge node, bridge helper, error mapper and simulation_tools."
      owns_files:
        - src/gazebo_mcp/bridge/adapters/mock_adapter.py
        - src/gazebo_mcp/bridge/gazebo_bridge_node.py
        - src/gazebo_mcp/tools/_bridge_helper.py
        - src/gazebo_mcp/tools/_errors.py
        - src/gazebo_mcp/tools/simulation_tools.py
        - src/gazebo_mcp/server/adapters/simulation_tools_adapter.py
        - tests/unit/test_bridge_v040.py
        - tests/unit/test_simulation_tools.py
        - tests/unit/test_mock_adapter.py
        - tests/integration/test_workflows.py
      steps:
        - "bridge/adapters/mock_adapter.py: initial entities, reset semantics, paused after step, stats, states, contacts, camera step, world sdf"
        - "bridge/gazebo_bridge_node.py: active_world, nine async methods, real get_simulation_stats, typed errors not swallowed"
        - "tools/_bridge_helper.py: real bridge with config and world, resolve_world, active world per bridge or from the manager, is_managed_world"
        - "tools/_errors.py: fail mapper"
        - "tools/simulation_tools.py: honest status, time, pause, unpause, reset, list_worlds, gate set_simulation_speed"
        - "tests/unit/test_bridge_v040.py and three existing test files"
      acceptance:
        - "pixi run -e dev pytest -q tests/unit/test_bridge_v040.py tests/unit/test_simulation_tools.py tests/unit/test_mock_adapter.py tests/integration/test_workflows.py -> passed, no failed"
        - "grep for the default-world fallback list in simulation_tools.py -> no output"
        - "pixi run -e dev ruff check on the unit's files -> All checks passed!"
    - id: U6A
      phases: [4]
      depends_on: [U5A, U5B]
      assignee: implementation-executor
      rationale: "Lean tool functions: world default, error mapping, pause, resume, reset, contacts, camera step, step_observe, batch."
      owns_files:
        - src/gazebo_mcp/tools/__init__.py
        - src/gazebo_mcp/tools/world.py
        - src/gazebo_mcp/tools/scene.py
        - src/gazebo_mcp/tools/sensor.py
        - src/gazebo_mcp/tools/param.py
        - src/gazebo_mcp/tools/actuate.py
        - src/gazebo_mcp/tools/sim.py
        - src/gazebo_mcp/tools/observe.py
        - src/gazebo_mcp/tools/batch.py
        - tests/integration/test_v040_tools_mock.py
        - tests/unit/test_bridge_adapter_contract.py
        - tests/integration/test_p4_sim.py
        - tests/unit/test_lean_tools.py
        - tests/unit/test_actuate_tools.py
        - tests/unit/test_p2_tools.py
      steps:
        - "six lean tool modules: world None default, fail mapper, sync bridge calls in to_thread"
        - "tools/world.py: real stats, step passthrough, world_pause, world_resume, world_reset with UNMANAGED_WORLD"
        - "tools/scene.py: scene_get_contacts with cap; tools/sensor.py: camera step and NO_FRAME_CAPTURED"
        - "tools/observe.py: grammar constant, validate_expect, evaluate_checks, world_step_observe on one pose snapshot"
        - "tools/batch.py: grammar constant, validate_runs, world_run_batch paused and comparable"
        - "tests/integration/test_v040_tools_mock.py and the four existing test files"
      acceptance:
        - "pixi run -e dev pytest -q tests/integration/test_v040_tools_mock.py tests/unit/test_lean_tools.py tests/unit/test_actuate_tools.py tests/unit/test_p2_tools.py tests/integration/test_p4_sim.py -> passed, no failed"
        - "grep for the literal default world in the six lean tool modules -> no output"
        - "pixi run -e dev ruff check on the unit's files -> All checks passed!"
    - id: U6B
      phases: [4]
      depends_on: [U3, U5A, U5B]
      assignee: general-purpose
      rationale: "Lifecycle tool functions: start, stop, save, validate, replay with their refusals."
      owns_files:
        - src/gazebo_mcp/tools/lifecycle.py
        - tests/integration/test_v040_lifecycle_mock.py
      steps:
        - "tools/lifecycle.py: world_validate, world_start, world_stop, world_save, world_replay per plan U6B"
        - "tests/integration/test_v040_lifecycle_mock.py: mock paths and real-backend refusals with a fake manager"
      acceptance:
        - "pixi run -e dev pytest -q tests/integration/test_v040_lifecycle_mock.py -> passed, no failed"
        - "pixi run -e dev ruff check on the unit's files -> All checks passed!"
    - id: U7
      phases: [5]
      depends_on: [U6A, U6B]
      assignee: implementation-executor
      rationale: "Single owner of server/app.py: transports, new tools with annotations, lean default, lifespan cleanup, surface tests."
      owns_files:
        - src/gazebo_mcp/server/app.py
        - src/gazebo_mcp/server/legacy_mount.py
        - src/gazebo_mcp/server/README.md
        - src/gazebo_mcp/fastmcp_server.py
        - tests/integration/test_v040_surface.py
        - tests/integration/test_p3_http.py
        - tests/integration/test_p3_schema_fidelity.py
        - tests/integration/test_p2_sensors.py
        - tests/unit/test_sdk_server_parity.py
        - tests/unit/test_p3_stdio_default.py
      steps:
        - "server/app.py: build_app(transport), lifecycle gating over HTTP, unbound fallback in _with_session_bridge"
        - "server/app.py: world None on 24 parameters, 11 new tools with annotations and grammar docstrings, name sets, lifespan stops the managed world"
        - "server/legacy_mount.py: mount only when GAZEBO_LEGACY_TOOLS is 1, MOCK-ONLY description prefix"
        - "fastmcp_server.py and server/README.md: pass the transport, describe the surface"
        - "tests/integration/test_v040_surface.py: counts per transport, annotations, descriptions, structured errors, auto backend, two HTTP sessions"
        - "test_p3_http.py, test_p3_schema_fidelity.py, test_p2_sensors.py: edits of plan U7 step 6"
      acceptance:
        - "pixi run -e dev pytest -q on the six files of plan U7 acceptance -> passed, no failed"
        - "pixi run -e dev pytest -q -m 'not gazebo' -> no failed, no error"
        - "GAZEBO_BACKEND=mock pixi run -e dev python scripts/wheel_smoke.py -> WHEEL SMOKE OK tools=30"
        - "pixi run -e dev ruff check src tests scripts/wheel_smoke.py -> All checks passed!"
    - id: U8
      phases: [6]
      depends_on: [U7]
      assignee: implementation-executor
      rationale: "Live headless-Gazebo tests for items 3, 5 and 7-12 through the MCP seam, plus the negative control."
      owns_files:
        - worlds/v040_test.sdf
        - tests/integration/live_gz.py
        - tests/integration/test_v040_negative_control.py
        - tests/integration/test_v040_live_honesty.py
        - tests/integration/test_v040_live_loop.py
        - tests/integration/test_v040_live_lifecycle.py
      steps:
        - "worlds/v040_test.sdf: copy of the planner probe world"
        - "tests/integration/live_gz.py: skip rules, isolated environment context, wait_until, shared predicates"
        - "tests/integration/test_v040_negative_control.py: predicates are false on mock results"
        - "tests/integration/test_v040_live_honesty.py: no gz running, exact error codes"
        - "tests/integration/test_v040_live_loop.py: stats, running and paused sensor rules, completed steps, step_observe, reset"
        - "tests/integration/test_v040_live_lifecycle.py: validate, start with recording, refusals, save, batch, unmanaged, stop, replay, parent death"
        - "run each file alone wrapped and isolated, then the three together, then test_p0b_real_roundtrip.py isolated"
      acceptance:
        - "wrapped live run of tests/integration/test_v040_live_honesty.py -> passed, no failed, no skipped"
        - "wrapped live run of tests/integration/test_v040_live_loop.py -> passed, no failed, no skipped"
        - "wrapped live run of tests/integration/test_v040_live_lifecycle.py -> passed, no failed"
        - "wrapped live run of tests/integration/test_p0b_real_roundtrip.py -> passed"
        - "pixi run -e dev pytest -q tests/integration/test_v040_negative_control.py -> passed, no failed"
        - "pixi run -e dev pytest -q -m 'not gazebo' -> no failed"
    - id: U9
      phases: [7]
      depends_on: [U8]
      assignee: general-purpose
      rationale: "Changelog, README, setup guide and backlog written against the behaviour the live tests confirmed."
      owns_files:
        - CHANGELOG.md
        - README.md
        - MCP_SETUP_GUIDE.md
        - RELEASING.md
        - tests/README.md
        - docs/implementation/REMAINING_WORK.md
      steps:
        - "CHANGELOG.md: 0.4.0 entry with every breaking change, including the gz CLI requirement"
        - "README.md: surface table, new tools, observation rule, environment and error tables, safety notes, example"
        - "MCP_SETUP_GUIDE.md, RELEASING.md, tests/README.md, REMAINING_WORK.md: edits of plan U9"
      acceptance:
        - "grep for the 88-tool statements in README.md -> no output"
        - "grep -n '^## \\[0.4.0\\]' CHANGELOG.md -> one line"
        - "README names every tool in LEAN_TOOL_NAMES -> MISSING []"
  waves:
    - [U1]
    - [U2, U3, U4]
    - [U5A, U5B]
    - [U6A, U6B]
    - [U7]
    - [U8]
    - [U9]
  shared_writes: []
```

Notes on the shape:

- U5B imports `tools/_honesty.py` (U4) and the exception classes (U2); U5A needs only U2 and U1.
- `server/adapters/*_adapter.py` are not edited: the gated tools get their warning through the description
  prefix in `legacy_mount.py` (U7).
- The orchestrator commits after each wave (suggested: `fix(packaging)`, `feat(bridge)`, `feat(bridge)!`,
  `feat(tools)`, `feat(server)!`, `test(live)`, `docs(release)`).

## 7. Post-join gate (orchestrator, after wave 7)

1. `pixi run -e dev ruff check src tests scripts/wheel_smoke.py` prints `All checks passed!`.
2. `pixi run -e dev pytest -q -m "not gazebo"`: no failures. Record the totals in the changelog entry.
3. The same mock suite once in the full environment, `pixi run -e full pytest -q -m "not gazebo"`: no
   failures (it has a real `gz` on `PATH`; the conftest must still hide it).
4. The three live files and `test_p0b_real_roundtrip.py` on the final tree, each wrapped and isolated as in
   the common rules.
5. Build the deliverable wheel without touching existing artefacts: `rm -rf build` (not `dist`), then
   `pixi run -e dev python -m build --outdir dist` (or `python -m pip wheel --no-deps -w dist .`); expect
   `dist/gazebo_mcp-0.4.0-py3-none-any.whl`.
6. Install that wheel into a fresh venv outside the repo, no ROS2; `scripts/wheel_smoke.py` with
   `GAZEBO_BACKEND=mock` ends with `WHEEL SMOKE OK tools=30`.
7. Version drift: run the Python block of `ci.yml` "Check manifests parse and versions agree" locally.
8. The final report lists the 45 gated functions and everything in the section 1 UNVERIFIED list that no unit
   closed.

## 8. Risks

| Risk | Where it shows | Handling |
|------|----------------|----------|
| `world=None` resolves to `empty` under pixi where tests passed the literal `default` | U6A, U7 mock tests | Fix the test's expectation, not the rule; report each change. |
| Parallel waves 3 and 4 code against frozen signatures | joins after waves 3 and 4 | Full mock suite and tree lint at each join; a mismatch is fixed against section 3, not by changing it. |
| The 0.5 s subscriber settle is too short on a loaded host | U8 step 5 (`steps=1` contact) | One constant; U8 raises it and reports the value. |
| `pixi.lock` refresh needs network | U1 step 4 | Stop and report. |
| One-shot `gz` reads cost about half a second each | every modern call | One snapshot per observation, bounded polling, no caching. |
| Long `world_step` calls block one MCP request for their sim duration | `world_step(N)` large | Completion is honest; the event loop stays free (U5A heartbeat test). |
| Hosts without `gz` lose modern pause/step/reset | users of `GAZEBO_MCP_PIXI_ENV=default` | `GZ_CLI_NOT_FOUND` names the setting; changelog states it. |
| Replay state after end of log is unknown | U8 step 6 | Assert one successful stats read; report the rest. |
| A live test leaves a gz running | U8 | Supervisor, `reset_process_manager` in teardown, pid assertions, unique partition. |
