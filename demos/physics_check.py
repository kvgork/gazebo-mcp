"""Check Gazebo's physics against the free-fall formula, once and then as a batch.

Run from the repository root: pixi run -e sim python demos/physics_check.py
"""

from _client import Gazebo, check, run


def height(seen: dict) -> float:
    return seen["states"]["box"]["position"][2]


async def demo(sim: Gazebo) -> None:
    # Lift the box (1 m high, so its centre rests at z = 0.5) to z = 3.
    await sim.call("scene_set_state", name="box", x=0, y=0, z=3)

    # After 0.3 s of free fall: z = 3 - 9.8 * 0.3**2 / 2 = 2.559
    seen = await sim.call(
        "world_step_observe",
        steps=300,
        models=["box"],
        expect=[{"model": "box", "field": "z", "op": "near", "value": 2.559, "tol": 0.02}],
    )
    check(seen["all_passed"] is True, f"falling as the formula says: z = {height(seen):.3f} m")

    seen = await sim.call(
        "world_step_observe",
        steps=2000,
        models=["box"],
        include_contacts=True,
        expect=[{"model": "box", "field": "z", "op": "near", "value": 0.5, "tol": 0.02}],
    )
    check(seen["all_passed"] is True, f"came to rest: z = {height(seen):.3f} m")
    touching = [
        {contact["collision1"].split("::")[0], contact["collision2"].split("::")[0]}
        for contact in seen["contacts"]
    ]
    check({"box", "ground_plane"} in touching, "the box touches the ground")

    # Each run starts from a reset world. The last one expects something impossible,
    # to show that a check can fail.
    batch = await sim.call(
        "world_run_batch",
        runs=[
            {
                "name": "drop from 2 m",
                "set_states": [{"name": "box", "x": 0, "y": 0, "z": 2}],
                "steps": 300,
                "expect": [
                    {"model": "box", "field": "z", "op": "near", "value": 1.559, "tol": 0.02}
                ],
            },
            {
                "name": "drop from 3 m",
                "set_states": [{"name": "box", "x": 0, "y": 0, "z": 3}],
                "steps": 300,
                "expect": [
                    {"model": "box", "field": "z", "op": "near", "value": 2.559, "tol": 0.02}
                ],
            },
            {
                "name": "drop from 5 m",
                "set_states": [{"name": "box", "x": 0, "y": 0, "z": 5}],
                "steps": 300,
                "expect": [
                    {"model": "box", "field": "z", "op": "near", "value": 4.559, "tol": 0.02}
                ],
            },
            {
                "name": "wrong on purpose",
                "set_states": [{"name": "box", "x": 0, "y": 0, "z": 3}],
                "steps": 300,
                "expect": [{"model": "box", "field": "z", "op": "gt", "value": 5}],
            },
        ],
    )
    for one in batch["runs"]:
        z = one["states"]["box"]["position"][2] if "box" in one["states"] else None
        print(f"  {one['name']}: passed={one['passed']}, z = {z if z is None else round(z, 3)}")
    failed = [one["name"] for one in batch["runs"] if not one["passed"]]
    check(
        batch["passed"] == 3 and batch["failed"] == 1 and failed == ["wrong on purpose"],
        "three runs passed, and only the wrong one failed",
    )
    check(batch["runs"][3]["error"] is None, "it failed on its check, not on an error")


def main() -> None:
    run(demo, "playground.sdf")


if __name__ == "__main__":
    main()
