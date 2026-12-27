"""Spawn a ball, let it fall, and check with numbers and a camera that it did.

Run from the repository root: pixi run -e sim python demos/first_world.py
"""

import base64
import tempfile

from _client import Gazebo, check, run

BALL = """<sdf version="1.9"><model name="ball"><link name="link">
  <inertial><mass>1.0</mass><inertia><ixx>0.036</ixx><iyy>0.036</iyy><izz>0.036</izz></inertia></inertial>
  <collision name="collision"><geometry><sphere><radius>0.3</radius></sphere></geometry></collision>
  <visual name="visual"><geometry><sphere><radius>0.3</radius></sphere></geometry>
    <material><diffuse>1 0 0 1</diffuse></material></visual>
</link></model></sdf>"""


async def picture(sim: Gazebo) -> bytes:
    """One camera frame as PNG bytes. The camera only publishes while time advances."""
    content = await sim.content(
        "sensor_camera_image", topic="/camera", resolution="320x240", step=150
    )
    images = [block for block in content if block.type == "image"]
    check(bool(images), "the camera returned an image")
    return base64.b64decode(images[0].data)


async def demo(sim: Gazebo) -> None:
    stats = await sim.call("world_get_stats")
    print(f"  backend {stats['backend']}, paused: {stats['paused']}")
    before = await picture(sim)
    check(await picture(sim) == before, "a second picture is the same: nothing moves yet")

    spawned = await sim.call("scene_spawn", name="ball", sdf=BALL, x=-1.5, y=0, z=2)
    check(spawned["verified"] is True, "Gazebo confirms the ball was spawned")
    models = (await sim.call("scene_list_models"))["models"]
    check("ball" in models, f"the ball is listed: {', '.join(sorted(models))}")

    # 2000 steps of 1 ms are 2 seconds. A ball of radius 0.3 m then lies at z = 0.3.
    seen = await sim.call(
        "world_step_observe",
        steps=2000,
        models=["ball"],
        expect=[{"model": "ball", "field": "z", "op": "near", "value": 0.3, "tol": 0.02}],
    )
    height = seen["states"]["ball"]["position"][2]
    check(seen["all_passed"] is True, f"the ball fell to the ground: z = {height:.3f} m")

    after = await picture(sim)
    check(after != before, "the camera sees a different picture than before")
    with tempfile.NamedTemporaryFile(prefix="ball_", suffix=".png", delete=False) as file:
        file.write(after)
    print(f"  picture saved to {file.name}")

    await sim.call("scene_remove", name="ball")


def main() -> None:
    run(demo, "playground.sdf")


if __name__ == "__main__":
    main()
