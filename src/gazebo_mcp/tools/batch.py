"""
Comparable batch runs: reset, set poses, step, check; once per run.
"""

from gazebo_mcp.bridge.gz_cli import MAX_STEPS
from gazebo_mcp.tools._bridge_helper import (
    get_bridge,
    is_managed_world,
    reset_warnings,
    resolve_world,
)
from gazebo_mcp.tools._errors import fail
from gazebo_mcp.tools.observe import is_number, validate_expect, world_step_observe
from gazebo_mcp.tools.scene import scene_set_state
from gazebo_mcp.tools.world import reset_and_read, unmanaged_world
from gazebo_mcp.utils import OperationResult

_BATCH_FAILED = "BATCH_FAILED"

MAX_RUNS = 50

_RUN_KEYS = {"name", "steps", "set_states", "models", "expect"}
_POSITION_KEYS = ("x", "y", "z")
_ORIENTATION_KEYS = ("qx", "qy", "qz", "qw")

RUNS_GRAMMAR = (
    f'runs is a list of 1 to {MAX_RUNS} items {{"name": str, "steps": int >= 1, '
    '"set_states": [{"name": str, "x": number, "y": number, "z": number, '
    '"qx","qy","qz","qw": number (optional)}] (optional), "models": [str] (optional), '
    '"expect": [...] (optional, as in world_step_observe)}. Example: '
    '[{"name": "drop", "steps": 500, "set_states": [{"name": "box", "x": 0, "y": 0, "z": 2}], '
    '"expect": [{"model": "box", "field": "z", "op": "lt", "value": 1.0}]}]'
)


def _state_problem(state) -> str | None:
    if not isinstance(state, dict):
        return "is not an object"
    unknown = sorted(set(state) - {"name", *_POSITION_KEYS, *_ORIENTATION_KEYS})
    if unknown:
        return f"has unknown keys {unknown}"
    if not isinstance(state.get("name"), str) or not state["name"]:
        return "needs a non-empty string 'name'"
    for key in _POSITION_KEYS:
        if not is_number(state.get(key)):
            return f"needs a finite number '{key}'"
    for key in _ORIENTATION_KEYS:
        if key in state and not is_number(state[key]):
            return f"needs a finite number '{key}'"
    return None


def _run_problem(run) -> str | None:
    if not isinstance(run, dict):
        return "is not an object"
    unknown = sorted(set(run) - _RUN_KEYS)
    if unknown:
        return f"has unknown keys {unknown}"
    if not isinstance(run.get("name"), str) or not run["name"]:
        return "needs a non-empty string 'name'"
    steps = run.get("steps")
    if not isinstance(steps, int) or isinstance(steps, bool) or not 1 <= steps <= MAX_STEPS:
        return f"needs an integer 'steps' from 1 to {MAX_STEPS}"
    models = run.get("models")
    if models is not None and not (
        isinstance(models, list) and all(isinstance(m, str) for m in models)
    ):
        return "needs a list of names in 'models'"
    states = run.get("set_states")
    if states is not None:
        if not isinstance(states, list):
            return "needs a list in 'set_states'"
        for index, state in enumerate(states):
            problem = _state_problem(state)
            if problem:
                return f"set_states[{index}] {problem}"
    try:
        validate_expect(run.get("expect"))
    except ValueError as e:
        return str(e)
    return None


def validate_runs(runs) -> None:
    """Raise ``ValueError`` naming the first problem of ``runs``."""
    if not isinstance(runs, list) or not 1 <= len(runs) <= MAX_RUNS:
        raise ValueError(f"runs must be a list of 1 to {MAX_RUNS} runs. {RUNS_GRAMMAR}")
    for index, run in enumerate(runs):
        problem = _run_problem(run)
        if problem:
            raise ValueError(f"runs[{index}] {problem}. {RUNS_GRAMMAR}")


def _cause(result: OperationResult) -> str:
    return f"{result.error_code}: {result.error}"


async def _run_one(bridge, run: dict, reset_between: bool, world: str) -> tuple[dict, bool]:
    """Execute one run; return its report and whether its states were truncated."""
    report = {
        "name": run["name"],
        "passed": False,
        "sim_time": None,
        "observed_at_iterations": None,
        "states": {},
        "checks": [],
        "error": None,
    }
    try:
        if reset_between:
            await reset_and_read(bridge, world, models_only=False)

        set_states = run.get("set_states") or []
        named = [s["name"] for s in set_states] + (run.get("models") or [])
        if named:
            # Real Gazebo can acknowledge a pose for a model that does not exist.
            present = await bridge.get_entity_states(world=world)
            missing = sorted(set(named) - set(present))
            if missing:
                report["error"] = f"MODEL_NOT_FOUND: models not in world '{world}': {missing}"
                return report, False

        for state in set_states:
            result = await scene_set_state(**state, world=world)
            if not result.success:
                report["error"] = _cause(result)
                return report, False

        result = await world_step_observe(
            steps=run["steps"],
            models=run.get("models"),
            expect=run.get("expect"),
            world=world,
        )
        if not result.success:
            report["error"] = _cause(result)
            return report, False
        data = result.data
        report.update(
            passed=data["all_passed"],
            sim_time=data["sim_time"],
            observed_at_iterations=data["observed_at_iterations"],
            states=data["states"],
            checks=data["checks"],
        )
        # Absence only answers an "exists" check; anything else needs the model.
        wanted = {i["model"] for i in run.get("expect") or [] if i["field"] != "exists"}
        absent = sorted(wanted & set(data["missing"]))
        if absent:
            report["passed"] = False
            report["error"] = f"MODEL_NOT_FOUND: models not in world '{world}': {absent}"
        return report, data["truncated"]
    except Exception as e:  # noqa: BLE001 — one run's failure does not end the batch
        report["error"] = _cause(fail(e, _BATCH_FAILED))
        return report, False


async def world_run_batch(
    runs: list[dict],
    reset_between: bool = True,
    confirm_unmanaged: bool = False,
    world: str | None = None,
) -> OperationResult:
    """Run several experiments one after another, leaving the world paused.

    With ``reset_between`` every run starts from a full reset, which also removes
    models spawned at runtime. A world this server did not start is only touched
    with ``confirm_unmanaged=True``.
    """
    try:
        try:
            validate_runs(runs)
        except ValueError as e:
            return OperationResult(
                success=False,
                error=str(e),
                error_code="INVALID_RUNS",
                suggestions=["Fix the runs; nothing was executed"],
            )
        world = resolve_world(world)
        if not confirm_unmanaged and not is_managed_world(world):
            return unmanaged_world(world)
        b = get_bridge()
        if not await b.pause(world=world):
            raise RuntimeError(f"the bridge reported that pause of world '{world}' failed")

        reports, truncated = [], False
        for run in runs:
            report, cut = await _run_one(b, run, reset_between, world)
            reports.append(report)
            truncated = truncated or cut
        try:
            paused = (await b.get_world_stats(world=world)).get("paused")
        except Exception:  # noqa: BLE001 - the runs happened; the state is unknown
            paused = None
        return OperationResult(
            success=True,
            data={
                "runs": reports,
                "total": len(reports),
                "passed": sum(r["passed"] is True for r in reports),
                "failed": sum(r["passed"] is False for r in reports),
                "truncated": truncated,
                "paused": paused,
                "world": world,
                "warnings": reset_warnings(world) if reset_between else [],
            },
        )
    except Exception as e:  # noqa: BLE001
        return fail(e, _BATCH_FAILED)
