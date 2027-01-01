"""FX_HardLink: never applied the plain way, as it then starts with a random number of links
and every save writes that many lines (PLAN.md "FX_HardLink")."""
import json

import pytest

import lw_mcp_fx as fx

SCENE = """LWSC
8

LoadObjectLayer 1 10000000 C:chain.lwo
Plugin DisplacementHandler 7 FX_MotionDrive
ver 3
EndPlugin
UseObjGI 0
LoadObjectLayer 1 10000001 C:links.lwo
AddBone 40000001
BoneName b
Plugin DisplacementHandler 6 _DisplacementMap
EndPlugin
PluginEnabled 0
UseObjGI 0
AddLight 20000000
"""


def reply(text):
    return json.loads(text)


@pytest.fixture
def scene(server, fake_query, monkeypatch):
    """`text` is the open scene; an edit replaces it, as a reload would."""
    state = type("State", (), {"text": SCENE, "loads": 0})()

    def reload(edit):
        new, answer = edit(state.text)
        if new is None:
            return answer, None
        state.text, state.loads = new, state.loads + 1
        return None, "reloaded"

    def plugins(item, plugin_class):
        return [{"index": b["index"], "name": b["name"]} for b in server._parse_scene_plugins(state.text)
                if b["item_id"] == "10000001"]

    fake_query.replies["ids"] = {"links": "10000001"}
    monkeypatch.setattr(server.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(server, "_reload_edited_copy", reload)
    monkeypatch.setattr(server, "_scene_text", lambda: (state.text, None))
    monkeypatch.setattr(server, "_plugins_on", plugins)
    monkeypatch.setattr(server, "_registered_plugin_names", lambda plugin_class: ["FX_HardLink"])
    return state


def test_it_is_added_with_no_links_and_no_command(server, scene, fake_layout):
    out = reply(server.lw_apply_plugin("DisplacementHandler", "FX_HardLink", "links"))["result"]
    assert out["applied"] and out["index"] == 7 and out["warning"] == "reloaded" and "cloth" in out["note"]
    block = server._parse_scene_plugins(scene.text)[-1]
    assert (block["name"], block["item_id"], [line.strip() for line in block["body"]]) == (
        "FX_HardLink", "10000001", ["ver 3", "0", "0"])
    assert not any("ApplyServer" in str(call) for call in fake_layout.calls)
    assert "already" in reply(server.lw_apply_plugin("DisplacementHandler", "FX_HardLink", "links"))["error"]
    assert scene.loads == 1


def test_another_piece_mode_starts_without_links(server, scene):
    server.lw_apply_plugin("DisplacementHandler", "FX_HardLink", "links")
    scene.text = scene.text.replace("ver 3\n0\n0 \n", "ver 3\n2\n0\n1\n0 \n")     # calculated
    assert reply(server.lw_get_fx_settings("links"))["result"]["plugins"][0]["settings"] == {"piece_mode": "parts"}
    out = reply(server.lw_set_fx_settings("links", "hardlink", {"piece_mode": "point_set"}))["result"]
    assert out["settings"] == {"piece_mode": "point_set"} and "ver 3\n0\n2 \nEndPlugin" in scene.text
    reply(server.lw_set_fx_settings("links", "hardlink", {"piece_mode": "point_set"}))
    assert scene.loads == 2


def test_the_same_piece_mode_again_finds_the_links_again(server, scene):
    server.lw_apply_plugin("DisplacementHandler", "FX_HardLink", "links")
    scene.text = scene.text.replace("ver 3\n0\n0 \n", "ver 3\n2\n0\n1\n0 \n")     # calculated
    assert reply(server.lw_set_fx_settings("links", "hardlink", {"piece_mode": "parts"}))["result"]["changed"]
    assert "ver 3\n0\n0 \nEndPlugin" in scene.text and scene.loads == 2


def test_calculating_says_when_old_links_were_used(server, scene, fake_layout, fake_query, monkeypatch):
    monkeypatch.setattr(fx, "window_titles", lambda: [])
    monkeypatch.setattr(server, "_wait_for_fx", lambda seconds: None)
    monkeypatch.setattr(server, "_timing", lambda: {"first_frame": 0, "last_frame": 9, "frame": 0})
    fake_query.replies["ping"] = {"result": "pong"}
    server.lw_apply_plugin("DisplacementHandler", "FX_HardLink", "links")
    assert "kept_links" not in reply(server.lw_calculate_fx())["result"]
    scene.text = scene.text.replace("ver 3\n0\n0 \n", "ver 3\n2\n0\n1\n0 \n")
    assert "piece_mode again" in reply(server.lw_calculate_fx())["result"]["kept_links"]


def test_the_number_of_links_cannot_be_changed(server, scene):
    server.lw_apply_plugin("DisplacementHandler", "FX_HardLink", "links")
    for lines in (["ver 3", "268435456", "0 "],):
        assert "hangs" in reply(server.lw_set_plugin_settings("DisplacementHandler", 7, lines, "links"))["error"]
    assert scene.loads == 1


@pytest.mark.parametrize("lines", [["ver 3", "385193320", "0", "0 "], ["ver 3", "-10987428", "0 "]])
def test_a_wrong_number_of_links_is_not_read_as_settings(lines):
    with pytest.raises(ValueError):
        fx.decode("hardlink", lines)
