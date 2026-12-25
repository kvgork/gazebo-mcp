"""
Every ``gz`` command-line call and output parser (stdlib only).

Nothing here raises for a missing binary or a timeout: callers get ``None`` or
``False`` and decide what that means. ``gz`` exit codes prove nothing
(a service call that times out still exits 0), so results are read from output.

All functions block; async callers must run them in an executor.
"""

import ast
import base64
import contextlib
import json
import re
import shutil
import subprocess
import tempfile
import time
import xml.etree.ElementTree as ET
from dataclasses import dataclass
from typing import IO

_RESET_KINDS = ("all", "model_only", "time_only")
_STRINGMSG_PREFIX = 'data: "'
_WORLD_STATS_TOPIC = re.compile(r"^/world/([^/]+)/stats$")
_ANSI = re.compile(r"\x1b\[[0-9;]*m")
# gz writes several diagnostics on one line; each starts with one of these.
_DIAGNOSTIC = re.compile(r"(?=Error Code \d+:|Error \[|Warning \[)")
_UNRESOLVED_URI = re.compile(r"Msg: Unable to find uri\[([^\]]*)\]")
# `gz topic -l` takes about 2 s.
_LIST_TIMEOUT_S = 8.0
# Physics steps one request may ask for.
MAX_STEPS = 1_000_000


def gz_bin() -> str | None:
    """Path of the ``gz`` executable, or ``None``."""
    return shutil.which("gz")


_ANSI = re.compile(r"\x1b\[[0-9;]*m")


def run_gz(args: list[str], timeout: float) -> subprocess.CompletedProcess | None:
    """Run ``gz <args>``; ``None`` when there is no binary or it timed out."""
    binary = gz_bin()
    if binary is None:
        return None
    try:
        result = subprocess.run(
            [binary, *args],
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            errors="replace",
            timeout=timeout,
        )
    except (FileNotFoundError, PermissionError, subprocess.TimeoutExpired):
        return None
    # gz colours its messages even when they do not go to a terminal.
    result.stdout, result.stderr = _ANSI.sub("", result.stdout), _ANSI.sub("", result.stderr)
    return result


def parse_last_json_object(text: str) -> dict | None:
    """
    Return the last complete top-level JSON object in ``text``.

    A one-shot ``gz topic -e`` can flush several buffered messages before it
    closes, so the output is decoded object by object.
    """
    text = text.strip()
    decoder = json.JSONDecoder()
    index, last = 0, None
    while index < len(text):
        if text[index].isspace():
            index += 1
            continue
        try:
            obj, index = decoder.raw_decode(text, index)
        except json.JSONDecodeError:
            break
        if isinstance(obj, dict):
            last = obj
    return last


def _read_topic(topic: str, timeout: float) -> dict | None:
    result = run_gz(["topic", "-e", "-n", "1", "--json-output", "-t", topic], timeout)
    if result is None:
        return None
    return parse_last_json_object(result.stdout)


# World statistics and control.


def _seconds(stamp: dict) -> float:
    # proto3 JSON omits zero fields and writes 64-bit integers as strings.
    # Rounded to a nanosecond, so 1.636 does not come out as 1.6360000000000001.
    return round(int(stamp.get("sec", 0)) + int(stamp.get("nsec", 0)) * 1e-9, 9)


def message_stamp(obj: dict) -> float | None:
    """Sim time of a message's ``header.stamp``; ``None`` when it has no header."""
    header = obj.get("header")
    return None if header is None else _seconds(header.get("stamp", {}))


def parse_world_stats(obj: dict) -> dict:
    """Normalise a ``WorldStatistics`` message. ``step_size`` is unknown while paused."""
    return {
        "sim_time": _seconds(obj.get("simTime", {})),
        "real_time": _seconds(obj.get("realTime", {})),
        "iterations": int(obj.get("iterations", 0)),
        "paused": bool(obj.get("paused", False)),
        "rtf": obj.get("realTimeFactor"),
        "step_size": _seconds(obj.get("stepSize", {})) or None,
    }


def world_stats(world: str, timeout: float = 3.0) -> dict | None:
    """One statistics sample of ``world``, or ``None``."""
    obj = _read_topic(f"/world/{world}/stats", timeout)
    return None if obj is None else parse_world_stats(obj)


def list_worlds(timeout: float = _LIST_TIMEOUT_S) -> list[str] | None:
    """Names of the worlds with a statistics topic; ``None`` if the listing failed."""
    topics = topic_list(timeout)
    if topics is None:
        return None
    matches = (_WORLD_STATS_TOPIC.match(topic) for topic in topics)
    return [match.group(1) for match in matches if match]


def build_world_control_request(pause: bool | None, multi_step: int, reset: str | None) -> str:
    """Text-format ``gz.msgs.WorldControl``. ``ValueError`` if empty or the reset is unknown."""
    parts = []
    if pause is not None:
        parts.append(f"pause: {'true' if pause else 'false'}")
    if multi_step > 0:
        parts.append(f"multi_step: {int(multi_step)}")
    if reset is not None:
        if reset not in _RESET_KINDS:
            raise ValueError(f"Unknown reset '{reset}'; expected one of {_RESET_KINDS}")
        parts.append(f"reset: {{{reset}: true}}")
    if not parts:
        raise ValueError("Empty world control request")
    return ", ".join(parts)


def world_control(
    world: str,
    *,
    pause: bool | None = None,
    multi_step: int = 0,
    reset: str | None = None,
    timeout: float = 5.0,
) -> bool:
    """Send a world control request; true only when Gazebo answers ``data: true``."""
    request = build_world_control_request(pause, multi_step, reset)
    result = run_gz(
        [
            "service", "-s", f"/world/{world}/control",
            "--reqtype", "gz.msgs.WorldControl",
            "--reptype", "gz.msgs.Boolean",
            "--timeout", "3000",
            "--req", request,
        ],
        timeout,
    )
    return result is not None and "data: true" in result.stdout


# Scene, poses and topics.


def parse_scene_model_names(text: str) -> list[str]:
    """Names of the top-level ``model {`` blocks of a text-format ``Scene``."""
    lines = text.split("\n")
    names = []
    for index, line in enumerate(lines):
        if not line.startswith("model {"):
            continue
        for following in lines[index + 1:index + 5]:
            match = re.search(r'^\s*name:\s*"([^"]+)"', following)
            if match:
                names.append(match.group(1))
                break
    return names


def scene_model_names(world: str, timeout: float = 5.0) -> list[str] | None:
    """Model names in ``world``; ``None`` when the scene service gave no answer."""
    result = run_gz(
        [
            "service", "-s", f"/world/{world}/scene/info",
            "--reqtype", "gz.msgs.Empty",
            "--reptype", "gz.msgs.Scene",
            "--timeout", "3000",
            "--req", "",
        ],
        timeout,
    )
    if result is None or not result.stdout.strip() or "timed out" in result.stdout:
        return None
    return parse_scene_model_names(result.stdout)


def _vector(data: dict, keys: str = "xyz") -> list[float]:
    return [float(data.get(key, 0.0)) for key in keys]


def parse_pose_snapshot(obj: dict) -> dict[str, dict]:
    """
    Map name to pose for a ``Pose_V`` message.

    Links and visuals share the message and may reuse names; models are listed
    first, so the first entry of a name wins.
    """
    poses: dict[str, dict] = {}
    for entry in obj.get("pose", []):
        poses.setdefault(
            entry.get("name", ""),
            {
                "position": _vector(entry.get("position", {})),
                "orientation": _vector(entry.get("orientation", {}), "xyzw"),
            },
        )
    return poses


def pose_snapshot(world: str, timeout: float = 3.0) -> dict[str, dict] | None:
    """All poses of ``world`` from one message (answers while paused), or ``None``."""
    obj = _read_topic(f"/world/{world}/pose/info", timeout)
    return None if obj is None else parse_pose_snapshot(obj)


def topic_list(timeout: float = _LIST_TIMEOUT_S) -> list[str] | None:
    """Advertised gz topics; ``None`` when the listing failed or timed out."""
    result = run_gz(["topic", "-l"], timeout)
    if result is None or result.returncode != 0:
        return None
    return [line.strip() for line in result.stdout.splitlines() if line.strip().startswith("/")]


def parse_topic_info(text: str) -> dict[str, bool] | None:
    """Whether ``gz topic -i`` output lists publishers and subscribers; ``None`` if unreadable."""
    info = {}
    for key in ("publishers", "subscribers"):
        if f"{key.capitalize()} [" in text:
            info[key] = True
        elif f"No {key} on topic" in text:
            info[key] = False
        else:
            return None
    return info


def topic_info(topic: str, timeout: float = 8.0) -> dict[str, bool] | None:
    """``{"publishers": bool, "subscribers": bool}`` of a gz topic, or ``None``."""
    result = run_gz(["topic", "-i", "-t", topic], timeout)
    return None if result is None else parse_topic_info(result.stdout)


def contact_topics(
    world: str, model: str | None = None, timeout: float = _LIST_TIMEOUT_S
) -> list[str] | None:
    """
    Contact sensor topics of ``world``, optionally of one model.

    Only default sensor topic names (``.../model/M/.../sensor/S/contact``) are found.
    ``None`` when the listing failed.
    """
    topics = topic_list(timeout)
    if topics is None:
        return None
    prefix = f"/world/{world}/model/"
    return [
        topic
        for topic in topics
        if topic.startswith(prefix)
        and "/sensor/" in topic
        and topic.endswith("/contact")
        and (model is None or f"/model/{model}/" in topic)
    ]


def parse_contacts(obj: dict) -> list[dict]:
    """Flatten a ``Contacts`` message."""
    return [
        {
            "collision1": contact.get("collision1", {}).get("name", ""),
            "collision2": contact.get("collision2", {}).get("name", ""),
            "positions": [_vector(point) for point in contact.get("position", [])],
            "normals": [_vector(normal) for normal in contact.get("normal", [])],
            "depths": [float(depth) for depth in contact.get("depth", [])],
        }
        for contact in obj.get("contact", [])
    ]


# Subscriptions and images.


@dataclass
class Subscription:
    """A running ``gz topic -e`` and the file it streams into."""

    proc: subprocess.Popen
    output: IO[bytes]
    failed: bool = False  # the child exited by itself, so silence proves nothing


# A listener ends by itself after this many seconds, so one that outlives a killed
# server cannot linger. A camera step of thousands of steps in a very slow world can
# take longer; its capture then fails with an error that says how far the world got.
SUBSCRIPTION_MAX_S = "60"


def open_subscription(topic: str) -> Subscription | None:
    """
    Subscribe to ``topic``; finish with :func:`collect_subscription`.

    Output goes to a temporary file: a pipe would fill and block the child.
    ``None`` when there is no ``gz``.
    """
    binary = gz_bin()
    if binary is None:
        return None
    output = tempfile.TemporaryFile()
    try:
        proc = subprocess.Popen(
            [binary, "topic", "-e", "--json-output", "-d", SUBSCRIPTION_MAX_S, "-t", topic],
            stdin=subprocess.DEVNULL,
            stdout=output,
            stderr=subprocess.DEVNULL,
        )
    except (FileNotFoundError, PermissionError):
        output.close()
        return None
    except BaseException:
        output.close()
        raise
    return Subscription(proc, output)


def close_subscription(handle: Subscription) -> None:
    """Kill and reap the child if it still runs, and drop its output. Safe to repeat."""
    try:
        if handle.proc.poll() is None:
            handle.proc.kill()
        handle.proc.wait()
    finally:
        handle.output.close()


def _last_message(output: IO[bytes]) -> dict | None:
    """
    The last complete message in ``output``, one JSON object per line.

    A camera records hundreds of megabytes, so only the tail is read.
    """
    size = output.seek(0, 2)
    length = 1 << 16
    while True:
        start = max(0, size - length)
        output.seek(start)
        lines = output.read().split(b"\n")
        if start:
            del lines[0]  # cut off by the read
        for line in reversed(lines):
            try:
                message = json.loads(line)
            except ValueError:
                continue
            if isinstance(message, dict):
                return message
        if not start:
            output.seek(0)
            return parse_last_json_object(output.read().decode("utf-8", errors="replace"))
        length *= 4


def collect_subscription(handle: Subscription, settle: float = 0.2) -> dict | None:
    """
    Wait ``settle`` seconds, stop the child and return the last complete message.

    ``None`` when nothing arrived; ``handle.failed`` tells whether the child
    had exited by itself.
    """
    try:
        time.sleep(settle)
        handle.failed = handle.proc.poll() is not None
        handle.proc.terminate()
        try:
            handle.proc.wait(timeout=2.0)
        except subprocess.TimeoutExpired:
            handle.proc.kill()
            handle.proc.wait()
        return _last_message(handle.output)
    finally:
        close_subscription(handle)


def decode_image(obj: dict) -> dict:
    """Decode an ``Image`` message to packed RGB. ``ValueError`` for other formats."""
    width = int(obj.get("width", 0))
    height = int(obj.get("height", 0))
    pixel_format = obj.get("pixelFormatType", "UNKNOWN_PIXEL_FORMAT")
    channels = {"RGB_INT8": 3, "BGR_INT8": 3, "L_INT8": 1}.get(pixel_format)
    if channels is None:
        raise ValueError(f"Unsupported pixel format '{pixel_format}'")
    data = base64.b64decode(obj.get("data", ""))
    expected = width * height * channels
    if expected == 0 or len(data) != expected:
        raise ValueError(
            f"Image data is {len(data)} bytes, expected {expected} for "
            f"{width}x{height} {pixel_format}"
        )
    if pixel_format == "RGB_INT8":
        rgb = data
    else:
        buffer = bytearray(width * height * 3)
        if pixel_format == "BGR_INT8":
            buffer[0::3], buffer[1::3], buffer[2::3] = data[2::3], data[1::3], data[0::3]
        else:
            buffer[0::3] = buffer[1::3] = buffer[2::3] = data
        rgb = bytes(buffer)
    return {"width": width, "height": height, "rgb": rgb}


def camera_frame(topic: str, timeout: float = 5.0) -> dict | None:
    """One raw ``Image`` message from ``topic`` (see :func:`decode_image`), or ``None``."""
    return _read_topic(topic, timeout)


# World files.


def decode_stringmsg(text: str) -> str:
    """Decode the text form of a ``gz.msgs.StringMsg`` reply. ``ValueError`` if it is not one."""
    text = text.strip()
    if not (text.startswith(_STRINGMSG_PREFIX) and text.endswith('"')):
        raise ValueError("Not a StringMsg reply")
    body = text[len(_STRINGMSG_PREFIX):-1]
    try:
        return ast.literal_eval('b"' + body + '"').decode("utf-8")
    except (SyntaxError, UnicodeDecodeError) as exc:
        raise ValueError(f"Malformed StringMsg reply: {exc}") from exc


def generate_world_sdf(world: str, timeout: float = 8.0) -> str | None:
    """SDF of the running ``world``, or ``None``."""
    result = run_gz(
        [
            "service", "-s", f"/world/{world}/generate_world_sdf",
            "--reqtype", "gz.msgs.SdfGeneratorConfig",
            "--reptype", "gz.msgs.StringMsg",
            "--timeout", "5000",
            "--req", "",
        ],
        timeout,
    )
    if result is None:
        return None
    try:
        return decode_stringmsg(result.stdout)
    except ValueError:
        return None


def spawns_model(sdf: str) -> bool:
    """Whether spawning ``sdf`` adds a model (lights and actors are not listed as models)."""
    return any(tag in sdf for tag in ("<model", "<robot", "<include"))


def parse_physics(sdf: str) -> dict[str, float]:
    """``step_size`` and ``rtf`` of a world's ``<physics>`` element, as far as it has them."""
    try:
        physics = ET.fromstring(sdf).find("world/physics")
    except ET.ParseError:
        return {}
    found = {}
    for key, tag in (("step_size", "max_step_size"), ("rtf", "real_time_factor")):
        text = None if physics is None else physics.findtext(tag)
        with contextlib.suppress(TypeError, ValueError):
            found[key] = float(text)
    return found


def _sdf_errors(output: str) -> tuple[list[str], bool]:
    """Unresolved URIs of ``gz sdf -k`` output, and whether anything else is wrong."""
    unresolved, reading_errors, other = [], False, False
    for line in _ANSI.sub("", output).splitlines():
        for part in _DIAGNOSTIC.split(line):
            if not part.startswith("Error"):
                continue
            uri = _UNRESOLVED_URI.search(part)
            if uri:
                unresolved.append(uri.group(1))
            elif "Error reading element" in part:
                reading_errors = True
            # sdformat announces every unresolved URI this way first.
            elif "sdf::findFile()" not in part:
                other = True
    return unresolved, other or (reading_errors and not unresolved)


def validate_sdf(path: str, timeout: float = 15.0) -> dict:
    """
    Check an SDF file with ``gz sdf -k``.

    ``valid`` is ``None`` when the file could not be fully checked: a timeout, or
    the only errors are URIs (listed in ``unresolved``) that ``gz sdf -k``
    cannot resolve, such as ``model://`` and Fuel ones. Without ``gz`` only XML
    well-formedness is checked (``validator: "xml-only"``).
    """

    def verdict(valid, messages, validator="gz sdf -k", unresolved=()):
        return {
            "valid": valid,
            "messages": messages,
            "validator": validator,
            "unresolved": list(unresolved),
        }

    if gz_bin() is None:
        try:
            ET.parse(path)
        except (ET.ParseError, OSError) as exc:
            return verdict(False, [str(exc)], "xml-only")
        return verdict(True, [], "xml-only")

    result = run_gz(["sdf", "-k", path], timeout)
    if result is None:
        return verdict(None, ["gz sdf -k timed out"])
    output = result.stdout + "\n" + result.stderr
    messages = [
        line.strip() for line in output.splitlines() if line.strip() and line.strip() != "Valid."
    ]
    if result.returncode == 0 and "Valid." in result.stdout:
        return verdict(True, messages)
    unresolved, other = _sdf_errors(output)
    return verdict(None if unresolved and not other else False, messages, unresolved=unresolved)
