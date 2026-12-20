"""Reading a plug-in's saved settings out of a scene file: the parser, the
temporary scene copy and the tool. The scene text below follows what Layout
2019.1.5 wrote (PLAN.md "Plug-in settings")."""
import json
import os

import pytest


def reply(text):
    return json.loads(text)


SCENE = """LWSC
5
Plugin GlobalIlluminationHandler 1 MonteCarlo
  gi data
EndPlugin
AddNullObject 10000000 Box
ChangeObject 0
Plugin ItemMotionHandler 1 LW_Oscillator
Channels 0 0 0.00 4.00
 1.0 1.0 0.0 0.0 0.0
EndPlugin
Plugin ItemMotionHandler 2 LW_Jolt
4
0
EndPlugin
PluginUserDescLn wobbly
Plugin MeshDeformerHandler 1 _Morphing
EndPlugin
PluginEnabled 0
Plugin MeshModifierHandler 3 _Subdivision
EndPlugin
Plugin DisplacementHandler 7 LW_Deform::Bend
Version 2
1
EndPlugin
LoadObjectLayer 1 10000001 C:Users/me/Other.lwo
Plugin DisplacementHandler 7 LW_Deform::Twist
Version 9
EndPlugin
AddLight 20000000
LightName Light
Plugin LightHandler 1 DistantLight
EndPlugin
AddCamera 30000000
CameraName Camera
Plugin EnvironmentHandler 1 LW_TextureEnvironment
1
0
EndPlugin
Plugin VolumetricHandler 1 LW_GroundFog
3
-4
EndPlugin
Plugin ImageFilterHandler 1 LW_PyNegative
PCore C:Program Files/x/negative.py
EndPlugin
"""


@pytest.fixture
def blocks(server):
    return server._parse_scene_plugins(SCENE)


def test_the_parser_finds_every_block_with_its_class_number_and_name(blocks):
    seen = [(b["file_class"], b["index"], b["name"]) for b in blocks]
    assert seen[0] == ("GlobalIlluminationHandler", 1, "MonteCarlo")
    assert ("ItemMotionHandler", 2, "LW_Jolt") in seen
    assert ("MeshModifierHandler", 3, "_Subdivision") in seen
    assert len(blocks) == 11


def test_blocks_before_the_first_item_have_no_item_and_later_ones_take_the_section_id(blocks):
    by_name = {b["name"]: b for b in blocks}
    assert by_name["MonteCarlo"]["item_id"] is None
    assert by_name["LW_Oscillator"]["item_id"] == "10000000"
    assert by_name["LW_Deform::Twist"]["item_id"] == "10000001"
    assert by_name["DistantLight"]["item_id"] == "20000000"
    assert by_name["LW_GroundFog"]["item_id"] == "30000000"


def test_body_is_the_lines_between_the_markers(blocks):
    osc = next(b for b in blocks if b["name"] == "LW_Oscillator")
    assert osc["body"] == ["Channels 0 0 0.00 4.00", " 1.0 1.0 0.0 0.0 0.0"]
    assert next(b for b in blocks if b["name"] == "_Subdivision")["body"] == []


def test_enabled_and_description_come_from_the_lines_after_endplugin(blocks):
    jolt = next(b for b in blocks if b["name"] == "LW_Jolt")
    morph = next(b for b in blocks if b["name"] == "_Morphing")
    assert jolt["description"] == "wobbly" and jolt["enabled"] is True
    assert morph["enabled"] is False and morph["description"] is None


def test_a_later_plugin_does_not_inherit_the_previous_ones_flags(blocks):
    assert next(b for b in blocks if b["name"] == "_Subdivision")["enabled"] is True


def test_an_empty_or_pluginless_scene_gives_no_blocks(server):
    assert server._parse_scene_plugins("") == []
    assert server._parse_scene_plugins("LWSC\n5\nAddNullObject 10000000 X\n") == []


def test_a_name_with_spaces_and_a_block_without_a_name_parse(server):
    out = server._parse_scene_plugins("Plugin ItemMotionHandler 1\nEndPlugin\n"
                                      "Plugin ItemMotionHandler 2 My Plug In\nEndPlugin\n")
    assert [b["name"] for b in out] == ["", "My Plug In"]


# --- the tool --------------------------------------------------------------

@pytest.fixture
def scene(server, fake_query, monkeypatch):
    fake_query.replies["ids"] = {"Box": "10000000", "Other": "10000001"}
    monkeypatch.setattr(server, "_scene_text", lambda: (SCENE, None))
    return fake_query


def test_an_item_plugins_settings_are_returned_raw(server, scene):
    out = reply(server.lw_get_plugin_settings("ItemMotionHandler", 1, "Box"))["result"]
    assert out["name"] == "LW_Oscillator" and out["enabled"] is True
    assert out["lines"] == ["Channels 0 0 0.00 4.00", " 1.0 1.0 0.0 0.0 0.0"]
    assert out["line_count"] == 2 and out["item"] == "Box"


def test_the_description_and_disabled_flag_are_reported(server, scene):
    assert reply(server.lw_get_plugin_settings("ItemMotionHandler", 2, "Box"))["result"][
        "description"] == "wobbly"
    out = reply(server.lw_get_plugin_settings("DisplacementHandler", 1, "Box"))["result"]
    assert out["name"] == "_Morphing" and out["enabled"] is False


def test_displacements_match_the_files_mesh_classes_by_number(server, scene):
    out = reply(server.lw_get_plugin_settings("DisplacementHandler", 3, "Box"))["result"]
    assert out["name"] == "_Subdivision"


def test_the_same_number_on_another_item_is_that_items_plugin(server, scene):
    box = reply(server.lw_get_plugin_settings("DisplacementHandler", 7, "Box"))["result"]
    other = reply(server.lw_get_plugin_settings("DisplacementHandler", 7, "Other"))["result"]
    assert box["name"] == "LW_Deform::Bend" and other["name"] == "LW_Deform::Twist"


@pytest.mark.parametrize("klass,name", [("EnvironmentHandler", "LW_TextureEnvironment"),
                                        ("VolumetricHandler", "LW_GroundFog"),
                                        ("ImageFilterHandler", "LW_PyNegative")])
def test_scene_wide_plugins_are_read_with_no_item(server, scene, klass, name):
    out = reply(server.lw_get_plugin_settings(klass, 1))["result"]
    assert out["name"] == name and out["item"] is None


@pytest.mark.parametrize("args", [
    ("Nope", 1, "Box"), ("ItemMotionHandler", 1, ""), ("ImageFilterHandler", 1, "Box"),
    ("ItemMotionHandler", 0, "Box"), ("ItemMotionHandler", "1", "Box"),
    ("ItemMotionHandler", True, "Box"), ("ItemMotionHandler", 1.5, "Box"),
])
def test_a_bad_request_is_refused_before_saving_anything(server, scene, monkeypatch, args):
    monkeypatch.setattr(server, "_scene_text", lambda: pytest.fail("saved a scene copy"))
    assert "error" in reply(server.lw_get_plugin_settings(*args))


def test_a_missing_plugin_says_so(server, scene):
    assert "no ItemMotionHandler plug-in number 5" in reply(
        server.lw_get_plugin_settings("ItemMotionHandler", 5, "Box"))["error"]
    assert "no ItemMotionHandler plug-in number 1" in reply(
        server.lw_get_plugin_settings("ItemMotionHandler", 1, "Other"))["error"]


def test_an_unresolvable_item_is_reported(server, scene):
    assert "could not resolve" in reply(
        server.lw_get_plugin_settings("ItemMotionHandler", 1, "Ghost"))["error"]


def test_a_failed_scene_copy_is_reported(server, fake_query, monkeypatch):
    fake_query.replies["ids"] = {"Box": "10000000"}
    monkeypatch.setattr(server, "_scene_text", lambda: (None, "no file appeared"))
    assert reply(server.lw_get_plugin_settings("ItemMotionHandler", 1, "Box")) == {
        "error": "no file appeared"}


# --- the temporary scene copy ----------------------------------------------

def test_the_scene_copy_is_read_and_its_folder_removed(server, fake_layout, monkeypatch):
    seen = {}

    def write(path, overwrite, action):
        seen["path"] = path
        with open(path, "w", encoding="utf-8") as handle:
            handle.write("LWSC\n5\n")
        action(fake_layout)
        return {"path": path, "written": True, "size": 7}

    monkeypatch.setattr(server, "_host_is_local", lambda: True)
    monkeypatch.setattr(server, "_write_file", write)
    text, why = server._scene_text()
    assert text == "LWSC\n5\n" and why is None
    assert fake_layout.calls == ["SaveSceneCopy " + seen["path"]]
    assert not os.path.exists(os.path.dirname(seen["path"]))


def test_a_copy_that_never_appears_is_reported_and_cleaned_up(server, monkeypatch):
    seen = {}

    def write(path, overwrite, action):
        seen["path"] = path
        return {"path": path, "written": False, "warning": "no file appeared - check Layout"}

    monkeypatch.setattr(server, "_host_is_local", lambda: True)
    monkeypatch.setattr(server, "_write_file", write)
    text, why = server._scene_text()
    assert text is None and "no file appeared" in why
    assert not os.path.exists(os.path.dirname(seen["path"]))


def test_a_remote_layout_cannot_be_read(server, monkeypatch):
    monkeypatch.setattr(server, "_host_is_local", lambda: False)
    text, why = server._scene_text()
    assert text is None and "same machine" in why
