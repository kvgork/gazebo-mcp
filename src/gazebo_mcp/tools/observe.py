"""
Step, observe and check in one call.

The world is stepped, one pose snapshot is read, and the caller's expectations
are evaluated against it, so an agent gets a pass or fail that belongs to one
known moment (``observed_at_iterations``).
"""

import math

from gazebo_mcp.tools._bridge_helper import get_bridge, resolve_world
from gazebo_mcp.tools._errors import fail, too_many_steps
from gazebo_mcp.tools.scene import CONTACT_DETAIL_KEYS, MAX_CONTACTS
from gazebo_mcp.utils import OperationResult
from gazebo_mcp.utils.exceptions import NoContactSensorsError

_OBSERVE_FAILED = "OBSERVE_FAILED"

MAX_MODELS = 50
_DEFAULT_TOL = 1e-3

_NUMERIC_FIELDS = {"x": 0, "y": 1, "z": 2, "qx": 0, "qy": 1, "qz": 2, "qw": 3}
_ITEM_KEYS = {"model", "field", "op", "value", "tol"}
_OPS = {
    "lt": lambda actual, value, tol: actual < value,
    "le": lambda actual, value, tol: actual <= value,
    "gt": lambda actual, value, tol: actual > value,
    "ge": lambda actual, value, tol: actual >= value,
    "eq": lambda actual, value, tol: actual == value,
    "near": lambda actual, value, tol: abs(actual - value) <= tol,
}

EXPECT_GRAMMAR = (
    'expect is a list of items {"model": str, "field": "x"|"y"|"z"|"qx"|"qy"|"qz"|"qw"|"exists", '
    '"op": "lt"|"le"|"gt"|"ge"|"eq"|"near", "value": number|bool, "tol": number (default 1e-3, '
    'used by near)}. Field "exists" takes op "eq" and a bool value; every other field takes a '
    'number. Example: [{"model": "box", "field": "z", "op": "near", "value": 0.5, "tol": 0.01}]'
)


def is_number(value) -> bool:
    """A finite int or float; bool is not a number here."""
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _item_problem(item) -> str | None:
    if not isinstance(item, dict):
        return "is not an object"
    unknown = sorted(set(item) - _ITEM_KEYS)
    if unknown:
        return f"has unknown keys {unknown}"
    if not isinstance(item.get("model"), str) or not item["model"]:
        return "needs a non-empty string 'model'"
    field, op = item.get("field"), item.get("op")
    if not isinstance(field, str) or (field != "exists" and field not in _NUMERIC_FIELDS):
        return f"has an unknown field {field!r}"
    if not isinstance(op, str) or op not in _OPS:
        return f"has an unknown op {op!r}"
    if "value" not in item:
        return "needs a 'value'"
    if field == "exists":
        if op != "eq" or not isinstance(item["value"], bool):
            return "with field 'exists' needs op 'eq' and a bool value"
    elif not is_number(item["value"]):
        return "needs a finite number 'value'"
    tol = item.get("tol", _DEFAULT_TOL)
    if not is_number(tol) or tol < 0:
        return "needs a non-negative number 'tol'"
    return None


def validate_expect(expect) -> None:
    """Raise ``ValueError`` naming the first bad item of ``expect``."""
    if expect is None:
        return
    if not isinstance(expect, list):
        raise ValueError(f"expect must be a list. {EXPECT_GRAMMAR}")
    for index, item in enumerate(expect):
        problem = _item_problem(item)
        if problem:
            raise ValueError(f"expect[{index}] {problem}. {EXPECT_GRAMMAR}")


def evaluate_checks(states: dict, expect: list | None) -> list[dict]:
    """One result per expect item; a model without a state has ``actual`` None."""
    checks = []
    for index, item in enumerate(expect or []):
        model, field, op = item["model"], item["field"], item["op"]
        value = item["value"]
        state = states.get(model)
        if field == "exists":
            actual = state is not None
        elif state is None:
            actual = None
        else:
            vector = state["orientation" if field.startswith("q") else "position"]
            actual = vector[_NUMERIC_FIELDS[field]]
        passed = actual is not None and bool(_OPS[op](actual, value, item.get("tol", _DEFAULT_TOL)))
        checks.append(
            {
                "index": index,
                "model": model,
                "field": field,
                "op": op,
                "value": value,
                "actual": actual,
                "passed": passed,
            }
        )
    return checks


def _invalid(code: str, message: str) -> OperationResult:
    return OperationResult(
        success=False,
        error=message,
        error_code=code,
        suggestions=["Fix the argument; nothing was stepped"],
    )


async def _step(bridge, steps: int, world: str, include_contacts: bool) -> tuple[dict, dict]:
    """Step once; with contacts when asked for and the backend can report them."""
    if not include_contacts:
        return await bridge.step(steps, world=world), {}
    try:
        result = await bridge.step_with_contacts(steps, world=world)
    except NoContactSensorsError as e:
        missing = e.error_code
    except NotImplementedError:  # raised before anything is stepped
        missing = "NOT_IMPLEMENTED"
    else:
        topics = result["topics"]
        contacts = {
            "contacts": result["contacts"][:MAX_CONTACTS],
            "contact_topics": topics,
            # No topic means nothing was observed, which is not "no contacts".
            "contacts_error": None if topics else "NO_CONTACT_SENSORS",
            "contacts_truncated": len(result["contacts"]) > MAX_CONTACTS,
        }
        if not topics:
            contacts["contacts_note"] = (
                "only default contact topic names are searched; a sensor with a "
                "custom <topic> is not found"
            )
        contacts.update({key: result[key] for key in CONTACT_DETAIL_KEYS if key in result})
        return result["step"], contacts
    return await bridge.step(steps, world=world), {
        "contacts": [],
        "contact_topics": [],
        "contacts_error": missing,
    }


async def world_step_observe(
    steps: int = 1,
    models: list[str] | None = None,
    expect: list[dict] | None = None,
    include_contacts: bool = False,
    world: str | None = None,
) -> OperationResult:
    """Step the world, read the poses once, and check expectations against them.

    The world is left paused. ``models=None`` reports the first ``MAX_MODELS``
    models by name. ``all_passed`` is None when ``expect`` is empty.
    """
    try:
        try:
            validate_expect(expect)
        except ValueError as e:
            return _invalid("INVALID_EXPECT", str(e))
        if not isinstance(steps, int) or isinstance(steps, bool) or steps < 1:
            return _invalid("INVALID_ARGUMENT", f"steps must be an integer >= 1, got {steps!r}")
        if refusal := too_many_steps(steps):
            return refusal
        if models is not None and not (
            isinstance(models, list) and all(isinstance(m, str) for m in models)
        ):
            return _invalid("INVALID_ARGUMENT", "models must be a list of model names")

        world = resolve_world(world)
        b = get_bridge()
        step, contacts = await _step(b, steps, world, include_contacts)
    except Exception as e:  # noqa: BLE001
        return fail(e, _OBSERVE_FAILED)

    try:
        snapshot = await b.get_entity_states(world=world)
        requested = sorted(snapshot) if models is None else list(dict.fromkeys(models))
        selected = requested[:MAX_MODELS]
        named = set(models or []) | {item["model"] for item in expect or []}
        checks = evaluate_checks(snapshot, expect)
        contacts_truncated = contacts.pop("contacts_truncated", False)
        data = {
            "steps": steps,
            "sim_time": step.get("sim_time"),
            "paused": step.get("paused"),
            **({"overshoot": step["overshoot"]} if "overshoot" in step else {}),
            "observed_at_iterations": step.get("iterations"),
            "world": world,
            "states": {name: snapshot[name] for name in selected if name in snapshot},
            "missing": sorted(named - set(snapshot)),
            "checks": checks,
            "all_passed": all(c["passed"] for c in checks) if checks else None,
            "truncated": len(requested) > MAX_MODELS or contacts_truncated,
            **contacts,
        }
        return OperationResult(success=True, data=data)
    except Exception as e:  # noqa: BLE001 — the world did advance; say so
        return fail(
            e,
            _OBSERVE_FAILED,
            steps_completed=steps,
            observed_at_iterations=step.get("iterations"),
        )
