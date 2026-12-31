"""Items moved by FX_Link and its relatives in lw_snapshot and lw_preview_animation
(PLAN.md "Hard bodies and FX_Link in snapshots"), with Layout and the renderer
replaced."""
import json
import math
import re

import pytest

import lw_mcp_snapshot as snapshot
import test_snapshot_tool
from test_snapshot_tool import SCENE, flow  # noqa: F401


def motion(value):
    """An item's nine channels, one holding a nested block as a modifier would."""
    out = ["ObjectMotion", "NumChannels 9"]
    for channel in range(9):
        out += ["Channel %d" % channel, "{ Envelope", "  1", "  Key %d 0 0 0 0 0 0 0 0" % value]
        out += ["  { Extra", "    1", "  }"] if channel == 4 else []
        out += ["  Behaviors 1 1", "}"]
    return out


RIDER = "\n".join(
    ["AddNullObject 10000005 rider"] + motion(7)
    + ["IKInitCustomFrame 0", "Plugin ItemMotionHandler 1 FX_Link", " LINK 0 10000003 0 0 0 0 1 1 1 0",
       "EndPlugin", "Plugin ItemMotionHandler 2 LW_Follower", "x", "EndPlugin", "PluginEnabled 1",
       "AddNullObject 10000006 still"] + motion(8) + [""])
LINKED = SCENE.replace("AddCamera", RIDER + "AddCamera", 1)


def keys(scene, item):
    """[[(value, time), ...] per channel] of one item in a scene."""
    section = scene[scene.index(item):]
    section = section[:section.index("IKInitCustomFrame")] if item.endswith("5") else section
    return [[tuple(map(float, key.split()[1:3])) for key in part.split("\n") if "Key " in key]
            for part in re.split(r"\nChannel \d", section)[1:10]]


@pytest.fixture
def linked(server, flow, fake_query, monkeypatch):  # noqa: F811
    monkeypatch.setattr(test_snapshot_tool, "SCENE", LINKED)
    fake_query.replies["ids"]["rider"] = "10000005"
    fake_query.replies.update({
        "get_scene_timing": {"result": {"first_frame": 0, "last_frame": 20, "frame": 12,
                                        "fps": 30.0, "frame_step": 1}},
        "get_transform": {"result": {"position": [1, 2, 3], "rotation": [.1, .2, .3],
                                     "scale": [1, 1, 2], "world_position": [9, 9, 9]}}})
    return flow


def test_a_linked_item_is_drawn_where_layout_has_it(server, linked):
    info = json.loads(server.lw_snapshot(frame=6)[0])["result"]
    assert info["fx_motions"] == ["rider"] and "particles" not in info
    scene = linked.runs[0][1]
    assert keys(scene, "AddNullObject 10000005") == [
        [(value, .2)] for value in (1, 2, 3, .1, .2, .3, 1, 1, 2)]
    lines = scene.split("\n")
    for plugin in ("Plugin ItemMotionHandler 1 FX_Link", "Plugin ItemMotionHandler 2 LW_Follower"):
        assert lines[lines.index("EndPlugin", lines.index(plugin)) + 1] == "PluginEnabled 0"
    assert "PluginEnabled 1" not in lines
    # The next item is as it was, and the playhead is back.
    assert scene[scene.index("AddNullObject 10000006"):].startswith(
        "\n".join(["AddNullObject 10000006 still"] + motion(8)))
    assert linked.calls[-1] == ("GoToFrame", 12)


def test_a_preview_gets_a_key_per_frame_without_a_full_turn_back(server, linked, fake_query,
                                                                 tmp_path):
    def at(heading):
        return {"result": {"position": [0, 0, 0], "rotation": [heading, 0, 0], "scale": [1, 1, 1]}}
    fake_query.replies["get_transform"] = [at(3.0), at(-3.0), at(-2.5)]
    server.lw_preview_animation(str(tmp_path / "p.html"), first=0, last=20, step=10)
    heading = keys(linked.runs[0][1], "AddNullObject 10000005")[3]
    assert [when for _, when in heading] == pytest.approx([0, 10 / 30, 20 / 30])
    turn = 2 * math.pi
    assert [value for value, _ in heading] == pytest.approx([3.0, turn - 3.0, turn - 2.5])


def test_an_item_that_cannot_be_read_stops_it(server, linked, fake_query):
    fake_query.replies["get_transform"] = {"error": "item not found: rider"}
    assert "where rider is" in json.loads(server.lw_snapshot())["error"]
    assert linked.runs == [] and linked.calls[-1] == ("GoToFrame", 12)


def test_a_switched_off_link_is_left_alone(server, linked, monkeypatch):
    monkeypatch.setattr(test_snapshot_tool, "SCENE", LINKED.replace(
        "EndPlugin\nPlugin ItemMotionHandler 2", "EndPlugin\nPluginEnabled 0\nPlugin ItemMotionHandler 2"))
    info = json.loads(server.lw_snapshot()[0])["result"]
    assert "fx_motions" not in info and not [c for c in linked.calls if c[0] == "GoToFrame"]


def test_a_layer_and_a_light_are_found_by_their_id(server):
    text = "\n".join(["LoadObjectLayer 2 10000001 a.lwo"] + motion(1)
                     + ["AddLight 20000000"] + motion(2) + [""])
    out = snapshot.use_motions(text, server._parse_scene_plugins(text), {
        "20000000": [(0.0, [5.0] * 9)]})
    assert out.startswith("\n".join(["LoadObjectLayer 2 10000001 a.lwo"] + motion(1)))
    assert keys(out, "AddLight 20000000")[8] == [(5.0, 0.0)]
