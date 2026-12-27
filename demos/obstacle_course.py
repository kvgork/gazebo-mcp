"""Drive a two-wheeled robot around two walls to a goal, using only its wheels.

Run from the repository root: pixi run -e sim python demos/obstacle_course.py
"""

import ctypes
import math
import os
import signal
import subprocess

from _client import HERE, DemoFailed, Gazebo, check, run

GOAL = (6.0, 0.0)
WAYPOINTS = [(2.0, -1.2), (4.0, 1.2), (6.0, 0.0)]
JOINTS = ("left_wheel", "right_wheel")
WHEEL_RADIUS = 0.1
HALF_TRACK = 0.15  # half the distance between the wheels
TICK_STEPS = 500  # 0.5 s of simulated time
MAX_TICKS = 120


def die_with_parent() -> None:
    """Runs in the new process: Linux stops it when the demo ends, however that happens."""
    ctypes.CDLL(None).prctl(1, signal.SIGTERM)  # 1 is PR_SET_PDEATHSIG


def start_bridge() -> subprocess.Popen:
    """Forward the two wheel command topics from ROS to Gazebo.

    world_start bridges no command topics, so actuate_joint needs this process.
    """
    topics = [
        f"/model/robot/joint/{joint}/cmd_vel@std_msgs/msg/Float64]gz.msgs.Double"
        for joint in JOINTS
    ]
    if "CONDA_PREFIX" not in os.environ:
        raise DemoFailed("run this demo with: pixi run -e sim python demos/obstacle_course.py")
    program = f"{os.environ['CONDA_PREFIX']}/lib/ros_gz_bridge/parameter_bridge"
    print(f"starting parameter_bridge for {', '.join(JOINTS)}", flush=True)
    return subprocess.Popen(
        [program, *topics],
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
        preexec_fn=die_with_parent,
    )


def stop_bridge(bridge: subprocess.Popen) -> None:
    bridge.terminate()
    try:
        bridge.wait(timeout=10)
    except subprocess.TimeoutExpired:
        bridge.kill()
        bridge.wait()


def steer(x: float, y: float, yaw: float, target: tuple) -> dict:
    """Wheel speeds in rad/s that turn towards ``target``, then drive to it."""
    error = math.atan2(target[1] - y, target[0] - x) - yaw
    error = math.atan2(math.sin(error), math.cos(error))  # into -pi..pi
    turn = max(-1.0, min(1.0, 1.2 * error))
    speed = 0.5 if abs(error) < 0.5 else 0.0
    left = (speed - turn * HALF_TRACK) / WHEEL_RADIUS
    right = (speed + turn * HALF_TRACK) / WHEEL_RADIUS
    return {"left_wheel": round(left, 1), "right_wheel": round(right, 1)}


def y_where_x_is(path: list, x: float) -> float | None:
    """The robot's y when it first crossed ``x``."""
    for (x0, y0), (x1, y1) in zip(path, path[1:], strict=False):
        if x0 < x <= x1:
            return y0 + (y1 - y0) * (x - x0) / (x1 - x0)
    return None


def rounded(y: float | None) -> str:
    return "never" if y is None else f"{y:.2f}"


async def observe(sim: Gazebo) -> dict:
    """Step one tick, then read the robot's pose and what it touches."""
    seen = await sim.call(
        "world_step_observe", steps=TICK_STEPS, models=["robot"], include_contacts=True
    )
    touched = {
        contact[key].split("::")[0]
        for contact in seen["contacts"]
        for key in ("collision1", "collision2")
    }
    position = seen["states"]["robot"]["position"]
    qx, qy, qz, qw = seen["states"]["robot"]["orientation"]
    yaw = math.atan2(2 * (qw * qz + qx * qy), 1 - 2 * (qy * qy + qz * qz))
    return {"x": position[0], "y": position[1], "yaw": yaw, "touched": touched}


async def set_wheels(sim: Gazebo, speeds: dict, current: dict) -> None:
    """Command the wheels whose speed changes."""
    for joint in JOINTS:
        if speeds[joint] != current[joint]:
            await sim.call(
                "actuate_joint", model="robot", joint=joint, mode="vel", value=speeds[joint]
            )
            current[joint] = speeds[joint]


async def drive(sim: Gazebo) -> None:
    wheels = dict.fromkeys(JOINTS, 0.0)
    path = [(0.0, 0.0)]  # where the world file puts the robot
    seen = []
    target = 0
    sim.verbose = False  # one line per tool call would be hundreds of lines

    print("driving: one world_step_observe per tick, actuate_joint when a speed changes")
    for tick in range(MAX_TICKS):
        now = await observe(sim)
        seen.append(now)
        path.append((now["x"], now["y"]))
        if tick % 5 == 0:
            print(f"  tick {tick:3}: x = {now['x']:5.2f}, y = {now['y']:5.2f}", flush=True)
        while target < len(WAYPOINTS) and math.dist(path[-1], WAYPOINTS[target]) < 0.2:
            print(f"  reached waypoint {WAYPOINTS[target]}", flush=True)
            target += 1
        if target == len(WAYPOINTS):
            break
        await set_wheels(sim, steer(now["x"], now["y"], now["yaw"], WAYPOINTS[target]), wheels)

    await set_wheels(sim, dict.fromkeys(JOINTS, 0.0), wheels)
    for _ in range(2):  # one tick to brake, one to see that it stands still
        seen.append(await observe(sim))
        path.append((seen[-1]["x"], seen[-1]["y"]))
    sim.verbose = True

    distance = math.dist(path[-1], GOAL)
    check(distance < 0.25, f"the robot is {distance:.2f} m from the goal {GOAL}")
    drift = math.dist(path[-2], path[-1])
    check(drift < 0.01, f"it stands still: it moved {drift:.3f} m in the last tick")
    first, second = y_where_x_is(path, 2.0), y_where_x_is(path, 4.0)
    check(first is not None and first < -0.5, f"passed the first wall at y = {rounded(first)}")
    check(second is not None and second > 0.5, f"passed the second wall at y = {rounded(second)}")
    hit = sum(bool(now["touched"] & {"wall_a", "wall_b"}) for now in seen)
    check(hit == 0, f"touched a wall in {hit} of {len(seen)} observations")
    grounded = sum("ground_plane" in now["touched"] for now in seen)
    check(
        grounded == len(seen),
        f"touched the ground in {grounded} of {len(seen)} observations, so contacts are reported",
    )
    longest = max(math.dist(a, b) for a, b in zip(path, path[1:], strict=False))
    check(longest <= 0.3, f"longest move in one tick: {longest:.2f} m, so it never jumped")


async def demo(sim: Gazebo) -> None:
    bridge = start_bridge()
    try:
        await drive(sim)
    finally:
        stop_bridge(bridge)


def main() -> None:
    # The server only commands joints that are listed in its model manifest.
    os.environ["GAZEBO_MODEL_MANIFEST"] = str(HERE / "worlds/obstacle_course_manifest.json")
    run(demo, "obstacle_course.sdf")


if __name__ == "__main__":
    main()
