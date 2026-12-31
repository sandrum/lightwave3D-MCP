"""Animation curve tools, run against a stand-in motion file: SaveMotion
writes the current text and LoadMotion replaces it. The file format itself was
checked live against evaluated positions (PLAN.md "Animation curves")."""
import json
import math
import types

import pytest

# Three channels, shaped like a real .mot: a TCB curve 0 -> 2 -> 0 at frames
# 0, 30, 60 (30 fps). Channel 3 is heading, stored in radians.
FLAT = "  Key 0 %s 0 0 0 0 0 0 0"


def channel(number, keys):
    return "\n".join(["Channel %d" % number, "{ Envelope", "  %d" % len(keys)] + keys
                     + ["  Behaviors 1 1", "}"])


MOTION = "\n".join([
    "LWMO", "3", "", "NumChannels 3",
    channel(0, ["  Key 0 0 0 0 0 0 0 1.999 0", "  Key 2 1 0 0.5 0 0 0 0 0",
                "  Key 0 2 0 0 0 0 -1.999 0 0"]),
    channel(1, [FLAT % "0", FLAT % "1", FLAT % "2"]),
    channel(3, [FLAT % "0", "  Key %r 1 0 0 0 0 0 0 0" % (math.pi / 2), FLAT % "2"]),
    ""])


def reply(text):
    return json.loads(text)


@pytest.fixture
def motion(server, monkeypatch, fake_layout):
    """`.text` is the item's motion; `.ignore_load` makes LoadMotion a no-op."""
    box = types.SimpleNamespace(text=MOTION, ignore_load=False, loaded=None)
    original = fake_layout._send_command

    def record(command, args=()):
        if command == "LoadMotion":
            with open(args[0], encoding="utf-8", newline="") as handle:
                box.loaded = handle.read()
            if not box.ignore_load:
                box.text = box.loaded.replace("\r\n", "\n")
        original(command, args)

    monkeypatch.setattr(fake_layout, "_send_command", record)
    monkeypatch.setattr(server, "_motion_text", lambda item_id, folder, tag: (box.text, None))
    monkeypatch.setattr(server, "_host_is_local", lambda: True)
    monkeypatch.setattr(server, "_timing", lambda: {"fps": 30.0})
    monkeypatch.setattr(server, "_resolve_item_id", lambda item, bones=False: ("10000000", {}))
    return box


def keys(server, channel_name):
    result = reply(server.lw_get_curves("Null", channel_name))["result"]
    return result["channels"][channel_name]["keys"]


def test_curves_read_in_frames_and_degrees(server, motion):
    channels = reply(server.lw_get_curves("Null"))["result"]["channels"]
    assert sorted(channels) == ["H", "X", "Y"]
    assert channels["X"]["pre_behavior"] == "constant"
    assert channels["X"]["keys"][1] == {"frame": 30.0, "value": 2.0, "shape": "tcb",
                                        "tension": 0.5, "continuity": 0.0, "bias": 0.0}
    assert channels["H"]["keys"][1]["value"] == 90.0


def test_an_unknown_or_absent_channel_is_reported(server, motion):
    assert "channel must be" in reply(server.lw_get_curves("Null", "Q"))["error"]
    assert "no SX channel" in reply(server.lw_get_curves("Null", "SX"))["error"]


def test_a_shape_changes_only_the_chosen_key(server, motion, fake_layout):
    result = reply(server.lw_set_curve("Null", ["x"], shape="linear", frames=[30]))["result"]
    assert result["verified"] is True and result["keys_changed"] == 1
    assert [k["shape"] for k in result["channels"]["X"]["keys"]] == ["tcb", "linear", "tcb"]
    assert [k["shape"] for k in keys(server, "Y")] == ["tcb"] * 3
    assert "\r\n" in motion.loaded
    assert [c.split()[0] for c in fake_layout.calls] == ["LoadMotion"]


def test_all_keys_of_several_channels_without_frames(server, motion):
    result = reply(server.lw_set_curve("Null", ["X", "Y"], shape="stepped"))["result"]
    assert result["keys_changed"] == 6


def test_tcb_settings_keep_the_ones_not_given(server, motion):
    reply(server.lw_set_curve("Null", ["X"], frames=[30], bias=-0.25))
    assert (keys(server, "X")[1]["tension"], keys(server, "X")[1]["bias"]) == (0.5, -0.25)


def test_rotation_tangents_are_written_in_radians(server, motion):
    reply(server.lw_set_curve("Null", ["H"], shape="hermite", frames=[30], in_tangent=180))
    line = motion.text.split("\n")[server._parse_motion(motion.text)["H"]["keys"][1]["line"]]
    assert float(line.split()[7]) == pytest.approx(math.pi)
    assert keys(server, "H")[1]["in_tangent"] == 180.0


def test_bezier_handles_are_written_in_seconds(server, motion):
    reply(server.lw_set_curve("Null", ["X"], shape="bezier_2d", frames=[30],
                              in_handle=[-15, 0.5], out_handle=[6, 1]))
    params = server._parse_motion(motion.text)["X"]["keys"][1]["params"]
    assert params[:4] == [-0.5, 0.5, 0.2, 1.0]
    assert keys(server, "X")[1]["in_handle"] == [-15.0, 0.5]


def test_behaviours_change_without_touching_keys(server, motion):
    result = reply(server.lw_set_curve("Null", ["X"], pre_behavior="oscillate",
                                       post_behavior="repeat"))["result"]
    assert result["keys_changed"] == 0
    assert (result["channels"]["X"]["pre_behavior"],
            result["channels"]["X"]["post_behavior"]) == ("oscillate", "repeat")


def test_a_load_that_changes_nothing_is_an_error(server, motion):
    motion.ignore_load = True
    error = reply(server.lw_set_curve("Null", ["X"], shape="linear"))["error"]
    assert "read back differently: X" in error


def test_a_frame_without_a_key_loads_nothing(server, motion, fake_layout):
    answer = reply(server.lw_set_curve("Null", ["X"], shape="linear", frames=[31]))
    assert answer["key_frames"] == [0.0, 30.0, 60.0]
    assert fake_layout.calls == []


def test_a_setting_for_another_shape_loads_nothing(server, motion, fake_layout):
    error = reply(server.lw_set_curve("Null", ["X"], shape="linear", tension=1))["error"]
    assert "does not apply" in error
    assert fake_layout.calls == []


@pytest.mark.parametrize("kwargs", [
    {"channels": ["X"]},
    {"channels": "X", "shape": "linear"},
    {"channels": ["Q"], "shape": "linear"},
    {"channels": ["X"], "shape": "bezier"},
    {"channels": ["X"], "tension": 2},
    {"channels": ["X"], "post_behavior": "loop"},
    {"channels": ["X"], "shape": "bezier_2d", "in_handle": [5, 1]},
    {"channels": ["X"], "shape": "bezier_2d", "out_handle": [0, 1]},
    {"channels": ["X"], "shape": "bezier_2d", "out_handle": [5]},
])
def test_bad_values_are_refused(server, motion, fake_layout, kwargs):
    assert "error" in reply(server.lw_set_curve("Null", **kwargs))
    assert fake_layout.calls == []
