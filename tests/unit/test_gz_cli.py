"""
``gz_cli``, ``utils.png`` and the new exception classes.

Gazebo output used here is only the real captures in ``tests/fixtures/gz``.
"""

import base64
import struct
import subprocess
import sys
import zlib
from pathlib import Path

import pytest

from gazebo_mcp.bridge import gz_cli
from gazebo_mcp.utils import exceptions
from gazebo_mcp.utils.png import downsample_rgb, encode_rgb_png

FIXTURES = Path(__file__).resolve().parents[1] / "fixtures" / "gz"


def fixture_text(name: str) -> str:
    return (FIXTURES / name).read_text()


def fixture_json(name: str) -> dict:
    return gz_cli.parse_last_json_object(fixture_text(name))


def fake_gz(monkeypatch, stdout: str | None, returncode: int = 0, stderr: str = "") -> list:
    """Patch in a ``gz`` that prints ``stdout`` (``None`` = timeout); returns the calls."""
    calls = []

    def run(args, timeout):
        calls.append(args)
        if stdout is None:
            return None
        return subprocess.CompletedProcess(args, returncode, stdout, stderr)

    monkeypatch.setattr(gz_cli, "gz_bin", lambda: "gz")
    monkeypatch.setattr(gz_cli, "run_gz", run)
    return calls


# Parsers on the real captures.


def test_stats_running():
    stats = gz_cli.parse_world_stats(fixture_json("stats_running.json"))
    assert stats["sim_time"] == pytest.approx(0.295)
    assert stats["real_time"] == pytest.approx(2.388487203)
    assert stats["iterations"] == 295
    assert stats["step_size"] == pytest.approx(0.001)
    assert stats["rtf"] == pytest.approx(0.9931354477849107)
    assert stats["paused"] is False


def test_stats_paused():
    stats = gz_cli.parse_world_stats(fixture_json("stats_paused.json"))
    assert stats["paused"] is True
    assert stats["sim_time"] == pytest.approx(1.75)
    assert stats["iterations"] == 1750
    assert stats["step_size"] is None
    assert stats["rtf"] is None


def test_stats_after_reset():
    stats = gz_cli.parse_world_stats(fixture_json("stats_after_reset.json"))
    assert (stats["sim_time"], stats["real_time"], stats["iterations"]) == (0.0, 0.0, 0)
    assert stats["paused"] is True


def test_pose_snapshot():
    poses = gz_cli.parse_pose_snapshot(fixture_json("pose_info_paused.json"))
    assert {"ground", "box", "cam", "spawned"} <= set(poses)
    assert poses["box"]["position"][2] == pytest.approx(0.5, abs=1e-3)
    assert poses["cam"]["position"] == [-3.0, 0.0, 1.0]
    assert poses["ground"] == {"position": [0.0, 0.0, 0.0], "orientation": [0.0, 0.0, 0.0, 1.0]}


def test_scene_model_names():
    names = gz_cli.parse_scene_model_names(fixture_text("scene_info.txt"))
    assert {"ground", "box"} <= set(names)
    assert "l" not in names


def test_contacts():
    contacts = gz_cli.parse_contacts(fixture_json("contact.json"))
    assert len(contacts) == 1
    contact = contacts[0]
    assert (contact["collision1"], contact["collision2"]) == ("box::l::c", "ground::l::c")
    assert len(contact["positions"]) == len(contact["normals"]) == len(contact["depths"]) == 4
    assert contact["positions"][0][:2] == [0.5, 0.5]
    assert gz_cli.parse_contacts({}) == []


def test_decode_camera_fixture():
    image = gz_cli.decode_image(fixture_json("camera.json"))
    assert (image["width"], image["height"]) == (64, 48)
    assert len(image["rgb"]) == 64 * 48 * 3


def test_decode_stringmsg_fixture():
    sdf = gz_cli.decode_stringmsg(fixture_text("world_sdf_stringmsg.txt"))
    assert sdf.startswith("<sdf")
    assert "<world name='probe'>" in sdf


@pytest.mark.parametrize("text", ["", "Service call timed out", 'data: "abc', 'data: "a" + "b"'])
def test_decode_stringmsg_rejects(text):
    with pytest.raises(ValueError):
        gz_cli.decode_stringmsg(text)


def test_parse_last_json_object():
    assert gz_cli.parse_last_json_object('{"a": 1}\n{"a": 2}\n{"a":') == {"a": 2}
    assert gz_cli.parse_last_json_object("") is None
    assert gz_cli.parse_last_json_object("not json") is None
    assert gz_cli.parse_last_json_object("[1]") is None


# No binary, timeout and no answer.


def test_no_binary():
    # conftest makes gz_bin() return None.
    assert gz_cli.run_gz(["topic", "-l"], 1.0) is None
    assert gz_cli.world_stats("probe") is None
    assert gz_cli.list_worlds() is None
    assert gz_cli.topic_list() is None
    assert gz_cli.contact_topics("probe") is None
    assert gz_cli.world_control("probe", pause=True) is False
    assert gz_cli.scene_model_names("probe") is None
    assert gz_cli.pose_snapshot("probe") is None
    assert gz_cli.open_subscription("/x") is None
    assert gz_cli.camera_frame("/x") is None
    assert gz_cli.generate_world_sdf("probe") is None


def test_run_gz_real_process_timeout_and_missing_binary(monkeypatch):
    monkeypatch.setattr(gz_cli, "gz_bin", lambda: sys.executable)
    assert gz_cli.run_gz(["-c", "print(1)"], 10.0).stdout == "1\n"
    assert gz_cli.run_gz(["-c", "import time; time.sleep(30)"], 0.2) is None
    monkeypatch.setattr(gz_cli, "gz_bin", lambda: "/nonexistent/gz")
    assert gz_cli.run_gz([], 1.0) is None
    assert gz_cli.open_subscription("/x") is None


@pytest.mark.parametrize("stdout", [None, ""])
def test_timeout_or_silence(monkeypatch, stdout):
    fake_gz(monkeypatch, stdout)
    assert gz_cli.world_stats("probe") is None
    # A listing that printed nothing and succeeded is empty; a timeout is unknown.
    expected = None if stdout is None else []
    assert gz_cli.topic_list() == expected
    assert gz_cli.list_worlds() == expected
    assert gz_cli.scene_model_names("probe") is None
    assert gz_cli.pose_snapshot("probe") is None
    assert gz_cli.camera_frame("/x") is None
    assert gz_cli.generate_world_sdf("probe") is None
    assert gz_cli.world_control("probe", pause=True) is False


def test_scene_service_timeout(monkeypatch):
    fake_gz(monkeypatch, "Service call timed out\n")
    assert gz_cli.scene_model_names("probe") is None


def test_queries_with_fixture_output(monkeypatch):
    calls = fake_gz(monkeypatch, fixture_text("stats_running.json"))
    assert gz_cli.world_stats("probe")["iterations"] == 295
    assert calls[-1][-1] == "/world/probe/stats"

    fake_gz(monkeypatch, fixture_text("pose_info_paused.json"))
    assert "spawned" in gz_cli.pose_snapshot("probe")

    fake_gz(monkeypatch, fixture_text("scene_info.txt"))
    assert "box" in gz_cli.scene_model_names("probe")

    fake_gz(monkeypatch, fixture_text("world_sdf_stringmsg.txt"))
    assert gz_cli.generate_world_sdf("probe").startswith("<sdf")


def test_topic_filtering(monkeypatch):
    contact = "/world/probe/model/box/link/l/sensor/cs/contact"
    other = "/world/probe/model/box2/link/l/sensor/cs/contact"
    fake_gz(monkeypatch, "\n".join(["/clock", "/world/probe/stats", contact, other]) + "\n")
    assert gz_cli.list_worlds() == ["probe"]
    assert gz_cli.contact_topics("probe") == [contact, other]
    assert gz_cli.contact_topics("probe", "box") == [contact]
    assert gz_cli.contact_topics("elsewhere") == []


# World control.


@pytest.mark.parametrize(
    "args, expected",
    [
        ((True, 0, None), "pause: true"),
        ((False, 0, None), "pause: false"),
        ((True, 100, None), "pause: true, multi_step: 100"),
        ((True, 0, "all"), "pause: true, reset: {all: true}"),
        ((None, 0, "model_only"), "reset: {model_only: true}"),
        ((None, 0, "time_only"), "reset: {time_only: true}"),
    ],
)
def test_build_world_control_request(args, expected):
    assert gz_cli.build_world_control_request(*args) == expected


@pytest.mark.parametrize("args", [(None, 0, "bogus"), (None, 0, None)])
def test_build_world_control_request_rejects(args):
    with pytest.raises(ValueError):
        gz_cli.build_world_control_request(*args)


def test_world_control_reads_the_reply(monkeypatch):
    calls = fake_gz(monkeypatch, "data: true\n")
    assert gz_cli.world_control("probe", pause=True, multi_step=5) is True
    assert "/world/probe/control" in calls[0]
    assert calls[0][-1] == "pause: true, multi_step: 5"
    fake_gz(monkeypatch, "Service call timed out\n")
    assert gz_cli.world_control("probe", pause=True) is False


# Subscriptions.


def stream(monkeypatch, tmp_path, code: str) -> gz_cli.Subscription:
    """A real subscription whose ``gz`` is a Python script running ``code``."""
    script = tmp_path / "gz"
    script.write_text(f"#!{sys.executable}\nimport sys, time\n{code}\n")
    script.chmod(0o755)
    monkeypatch.setattr(gz_cli, "gz_bin", lambda: str(script))
    return gz_cli.open_subscription("/t")


def test_subscription_returns_the_last_message(monkeypatch, tmp_path):
    # Far more than a pipe holds, then a half-written message.
    code = (
        "for i in range(20000): print('{\"a\": %d}' % i)\n"
        "print('{\"a\":', flush=True)\ntime.sleep(30)"
    )
    handle = stream(monkeypatch, tmp_path, code)
    assert gz_cli.collect_subscription(handle, settle=1.0) == {"a": 19999}
    assert handle.failed is False
    assert handle.proc.returncode is not None and handle.output.closed


def test_silent_subscription_is_reaped(monkeypatch, tmp_path):
    handle = stream(monkeypatch, tmp_path, "time.sleep(30)")
    assert gz_cli.collect_subscription(handle, settle=0.2) is None
    assert handle.failed is False
    assert handle.proc.returncode < 0 and handle.output.closed
    gz_cli.close_subscription(handle)


def test_subscription_that_exits_by_itself_is_flagged(monkeypatch, tmp_path):
    handle = stream(monkeypatch, tmp_path, "sys.exit(1)")
    assert gz_cli.collect_subscription(handle, settle=1.0) is None
    assert handle.failed is True


def test_open_subscription_command(monkeypatch):
    seen = {}
    monkeypatch.setattr(gz_cli, "gz_bin", lambda: "gz")
    monkeypatch.setattr(subprocess, "Popen", lambda cmd, **kw: seen.update(cmd=cmd, **kw))
    gz_cli.open_subscription("/t").output.close()
    assert seen["cmd"] == ["gz", "topic", "-e", "--json-output", "-d", "60", "-t", "/t"]
    assert seen["stdin"] == subprocess.DEVNULL
    assert seen["stdout"] != subprocess.PIPE


def test_message_stamp():
    assert gz_cli.message_stamp(fixture_json("camera.json")) == pytest.approx(0.475)
    assert gz_cli.message_stamp(fixture_json("contact.json")) == pytest.approx(0.373)
    assert gz_cli.message_stamp({}) is None


# Image formats.


def image(pixel_format: str, data: bytes) -> dict:
    return {
        "width": 2,
        "height": 1,
        "data": base64.b64encode(data).decode(),
        "pixelFormatType": pixel_format,
    }


def test_decode_bgr_and_luminance():
    bgr = gz_cli.decode_image(image("BGR_INT8", bytes([1, 2, 3, 4, 5, 6])))
    assert bgr["rgb"] == bytes([3, 2, 1, 6, 5, 4])
    gray = gz_cli.decode_image(image("L_INT8", bytes([7, 9])))
    assert gray["rgb"] == bytes([7, 7, 7, 9, 9, 9])


def test_decode_image_rejects():
    with pytest.raises(ValueError, match="RGBA_INT8"):
        gz_cli.decode_image(image("RGBA_INT8", bytes(8)))
    with pytest.raises(ValueError, match="expected 6"):
        gz_cli.decode_image(image("RGB_INT8", bytes(5)))


# SDF validation.


def test_validate_sdf_xml_only(tmp_path):
    good = tmp_path / "good.sdf"
    good.write_text("<sdf version='1.10'><world name='w'/></sdf>")
    broken = tmp_path / "broken.sdf"
    broken.write_text("<sdf><world>")
    assert gz_cli.validate_sdf(str(good)) == {
        "valid": True,
        "messages": [],
        "validator": "xml-only",
        "unresolved": [],
    }
    result = gz_cli.validate_sdf(str(broken))
    assert result["valid"] is False and result["messages"]
    assert gz_cli.validate_sdf(str(tmp_path / "missing.sdf"))["valid"] is False


def test_validate_sdf_with_gz(monkeypatch):
    calls = fake_gz(monkeypatch, "Valid.\n")
    assert gz_cli.validate_sdf("w.sdf") == {
        "valid": True,
        "messages": [],
        "validator": "gz sdf -k",
        "unresolved": [],
    }
    assert calls == [["sdf", "-k", "w.sdf"]]

    fake_gz(monkeypatch, "", returncode=255, stderr="Error Code 1: bad\n")
    result = gz_cli.validate_sdf("w.sdf")
    assert result["valid"] is False
    assert result["messages"] == ["Error Code 1: bad"]


def test_validate_sdf_timeout(monkeypatch):
    fake_gz(monkeypatch, None)
    assert gz_cli.validate_sdf("w.sdf") == {
        "valid": None,
        "messages": ["gz sdf -k timed out"],
        "validator": "gz sdf -k",
        "unresolved": [],
    }


def test_failed_listing_is_not_empty(monkeypatch):
    fake_gz(monkeypatch, "", returncode=1)
    assert gz_cli.topic_list() is None
    assert gz_cli.list_worlds() is None


# Real `gz sdf -k` output (sdformat 14), which puts its two loggers on one line.
_CALLBACK = (
    "\x1b[1;31mError [Utils.cc:176]\x1b[0m Tried to use callback in sdf::findFile(), but the "
    "callback is empty.  Did you call sdf::setFindCallback()?"
)
_NO_URI = (
    'Error Code 14: [/sdf/world[@name="w"]/include[0]/uri:/w.sdf:L2]: '
    "Msg: Unable to find uri[model://x]\n"
)


@pytest.mark.parametrize(
    "extra, valid",
    [
        ("", None),
        ("Error Code 9: Msg: Error reading element <world>\n", None),
        ("Error Code 5: Msg: Invalid light type with a value of [nope].\n", False),
    ],
)
def test_validate_sdf_with_unresolved_uris(monkeypatch, extra, valid):
    fake_gz(monkeypatch, "", returncode=255, stderr=_CALLBACK + _NO_URI + extra)
    result = gz_cli.validate_sdf("w.sdf")
    assert result["valid"] is valid
    assert result["unresolved"] == ["model://x"]


def test_validate_sdf_reading_error_alone_is_invalid(monkeypatch):
    stderr = "Error Code 9: Msg: Error reading element <world>\n"
    fake_gz(monkeypatch, "", returncode=255, stderr=stderr)
    assert gz_cli.validate_sdf("w.sdf")["valid"] is False


def test_long_capture_reads_only_the_tail(monkeypatch, tmp_path):
    """A camera records megabytes; the whole file must not be parsed into memory."""
    code = (
        "print('{\"a\": 1}')\nprint('{\"b\": \"' + 'x' * 3_000_000 + '\"}')\n"
        "print('{\"a\":', flush=True)\ntime.sleep(30)"
    )
    handle = stream(monkeypatch, tmp_path, code)
    monkeypatch.setattr(
        gz_cli, "parse_last_json_object", lambda text: pytest.fail("parsed the whole capture")
    )
    assert len(gz_cli.collect_subscription(handle, settle=1.0)["b"]) == 3_000_000


# PNG.


def png_chunks(png: bytes) -> dict[bytes, bytes]:
    chunks, offset = {}, 8
    while offset < len(png):
        (length,) = struct.unpack(">I", png[offset : offset + 4])
        chunks[png[offset + 4 : offset + 8]] = png[offset + 8 : offset + 8 + length]
        offset += 12 + length
    return chunks


def test_encode_rgb_png():
    rgb = bytes(range(18))
    png = encode_rgb_png(3, 2, rgb)
    assert png[:8] == b"\x89PNG\r\n\x1a\n"
    chunks = png_chunks(png)
    assert struct.unpack(">IIBBBBB", chunks[b"IHDR"]) == (3, 2, 8, 2, 0, 0, 0)
    assert zlib.decompress(chunks[b"IDAT"]) == b"\x00" + rgb[:9] + b"\x00" + rgb[9:]


def test_encode_rgb_png_wrong_size():
    with pytest.raises(ValueError):
        encode_rgb_png(2, 2, bytes(11))


def test_downsample():
    rgb = b"".join(bytes([i, i, i]) for i in range(16))
    width, height, out = downsample_rgb(4, 4, rgb, 2, 2)
    assert (width, height) == (2, 2)
    assert out == b"".join(bytes([i, i, i]) for i in (0, 2, 8, 10))
    assert downsample_rgb(4, 4, rgb, 640, 480) == (4, 4, rgb)
    assert downsample_rgb(4, 4, rgb, 2, 100)[:2] == (2, 2)


# Exceptions.


@pytest.mark.parametrize(
    "error, code",
    [
        (exceptions.GzCliNotFoundError(), "GZ_CLI_NOT_FOUND"),
        (exceptions.WorldNotFoundError("a", ["b"]), "WORLD_NOT_FOUND"),
        (exceptions.WorldPausedError(), "WORLD_PAUSED"),
        (exceptions.StepIncompleteError(100, 7), "STEP_INCOMPLETE"),
        (exceptions.RosBridgeUnavailableError("/world/a/create"), "ROS_BRIDGE_UNAVAILABLE"),
        (exceptions.NoContactSensorsError("a", "box"), "NO_CONTACT_SENSORS"),
    ],
)
def test_new_exceptions(error, code):
    assert isinstance(error, exceptions.GazeboMCPError)
    assert error.error_code == code
    assert len(error.suggestions) == 1


def test_new_exception_payloads():
    assert "GAZEBO_MCP_PIXI_ENV" in exceptions.GzCliNotFoundError().message
    assert "'sim'" in exceptions.GzCliNotFoundError().message
    assert exceptions.WorldNotFoundError("a", ["b"]).available_worlds == ["b"]
    assert exceptions.StepIncompleteError(100, 7).iterations_reached == 7
    assert "may still execute" in exceptions.StepIncompleteError(100, 7).message
    assert isinstance(exceptions.NoContactSensorsError("a"), LookupError)


@pytest.mark.parametrize(
    "name, expected",
    [
        ("topic_info_subscribed.txt", {"publishers": False, "subscribers": True}),
        ("topic_info_published.txt", {"publishers": True, "subscribers": False}),
        ("topic_info_unused.txt", {"publishers": False, "subscribers": False}),
    ],
)
def test_parse_topic_info(name, expected):
    assert gz_cli.parse_topic_info((FIXTURES / name).read_text()) == expected


def test_parse_topic_info_of_unreadable_output():
    assert gz_cli.parse_topic_info("") is None
