"""Item creation and naming tools (lw_add_item, lw_clone_item,
lw_rename_item, lw_set_light_type), run against the recording stand-ins.
They check which commands go out, in what order, and how the scene read-back
is reported; what LightWave does with them was confirmed live (PLAN.md
"Item creation and naming")."""
import json

import pytest


def reply(text):
    return json.loads(text)


def scene(*names):
    return {"result": {"scene_name": "(unnamed)", "items": list(names)}}


# --- lw_add_item -----------------------------------------------------------

@pytest.mark.parametrize("kind,command", [
    ("null", "AddNull"), ("camera", "AddCamera"), ("distant_light", "AddDistantLight"),
    ("point_light", "AddPointLight"), ("spot_light", "AddSpotlight"),
    ("linear_light", "AddLinearLight"), ("area_light", "AddAreaLight"),
])
def test_each_kind_sends_its_own_command(server, fake_layout, fake_query, kind, command):
    fake_query.replies["get_scene_info"] = scene("Light")
    server.lw_add_item(kind, "Thing")
    assert fake_layout.calls == [command + " Thing"]


def test_add_reports_what_appeared(server, fake_layout, fake_query):
    fake_query.replies["get_scene_info"] = [scene("Light", "Camera"),
                                            scene("Light", "Camera", "Key")]
    result = reply(server.lw_add_item("spot_light", "Key"))["result"]
    assert result["created"] == ["Key"]
    assert result["renamed_or_removed"] == []


def test_add_reports_the_rename_on_a_name_clash(server, fake_layout, fake_query):
    fake_query.replies["get_scene_info"] = [scene("Null_A"), scene("Null_A (1)", "Null_A (2)")]
    result = reply(server.lw_add_item("null", "Null_A"))["result"]
    assert result["created"] == ["Null_A (1)", "Null_A (2)"]
    assert result["renamed_or_removed"] == ["Null_A"]


def test_add_notices_a_new_item_that_shares_a_name_with_another_kind(server, fake_layout, fake_query):
    fake_query.replies["get_scene_info"] = [scene("Live_Key", "Camera"),
                                            scene("Live_Key", "Live_Key", "Camera")]
    result = reply(server.lw_add_item("null", "Live_Key"))["result"]
    assert result["created"] == ["Live_Key"]
    assert result["renamed_or_removed"] == []


def test_add_uses_a_default_name_and_keeps_spaces(server, fake_layout, fake_query):
    fake_query.replies["get_scene_info"] = scene()
    server.lw_add_item("camera")
    server.lw_add_item("null", "  My Null  ")
    assert fake_layout.calls == ["AddCamera MCP_Camera", "AddNull My Null"]


def test_add_refuses_unknown_kinds_including_raw_light_plugins(server, fake_layout, fake_query):
    for kind in ("bone", "light", "plugin_light", ""):
        assert "error" in reply(server.lw_add_item(kind))
    assert fake_layout.calls == []


def test_add_warns_when_the_scene_cannot_be_read(server, fake_layout, fake_query):
    out = reply(server.lw_add_item("null", "A"))
    assert out["result"] == "sent AddNull A" and "warning" in out


# --- lw_clone_item ---------------------------------------------------------

def test_clone_selects_by_id_then_clones(server, fake_layout, fake_query):
    fake_query.replies["ids"] = {"Box": "10000003"}
    fake_query.replies["get_scene_info"] = [scene("Box"), scene("Box (1)", "Box (2)", "Box (3)")]
    result = reply(server.lw_clone_item("Box", 2))["result"]
    assert fake_layout.calls == ["SelectItem 10000003", "Clone 2"]
    assert result["created"] == ["Box (1)", "Box (2)", "Box (3)"]


@pytest.mark.parametrize("count", [0, -1, 101, 2.5, "2"])
def test_clone_refuses_bad_counts(server, fake_layout, fake_query, count):
    fake_query.replies["ids"] = {"Box": "10000003"}
    assert "error" in reply(server.lw_clone_item("Box", count))
    assert fake_layout.calls == []


def test_clone_of_an_unknown_item_sends_nothing(server, fake_layout, fake_query):
    assert "error" in reply(server.lw_clone_item("Nope"))
    assert fake_layout.calls == []


# --- lw_rename_item --------------------------------------------------------

def test_rename_selects_by_numeric_id_first(server, fake_layout, fake_query):
    fake_query.replies["ids"] = {"Lamp": "20000003"}
    fake_query.replies["get_scene_info"] = scene("Key")
    out = reply(server.lw_rename_item("Lamp", "Key"))["result"]
    assert fake_layout.calls == ["SelectItem 20000003", "Rename Key"]
    assert out["items"] == ["Key"]


def test_rename_takes_a_bone_id_straight_through(server, fake_layout, fake_query):
    server.lw_rename_item("40000004", "Spine_01")
    assert fake_layout.calls == ["SelectItem 40000004", "Rename Spine_01"]


def test_rename_refuses_an_empty_name_and_unknown_items(server, fake_layout, fake_query):
    fake_query.replies["ids"] = {"Lamp": "20000003"}
    assert "error" in reply(server.lw_rename_item("Lamp", "   "))
    assert "error" in reply(server.lw_rename_item("Nope", "X"))
    assert fake_layout.calls == []


# --- lw_set_light_type -----------------------------------------------------

@pytest.mark.parametrize("light_type,command,number", [
    ("distant", "DistantLight", 0), ("point", "PointLight", 1), ("spot", "Spotlight", 2),
    ("linear", "LinearLight", 3), ("Area", "AreaLight", 4),
])
def test_each_light_type_sends_its_bare_command(server, fake_layout, fake_query,
                                                light_type, command, number):
    fake_query.replies["ids"] = {"Lamp": "20000001"}
    fake_query.replies["get_light_info"] = {"result": {"type": number}}
    out = reply(server.lw_set_light_type("Lamp", light_type))["result"]
    assert fake_layout.calls == ["SelectItem 20000001", command]
    assert out["expected_type"] == number and out["type"] == number


def test_light_type_refuses_non_lights_and_unknown_types(server, fake_layout, fake_query):
    fake_query.replies["ids"] = {"Cam": "30000001", "Lamp": "20000001"}
    assert "error" in reply(server.lw_set_light_type("Cam", "point"))
    assert "error" in reply(server.lw_set_light_type("Lamp", "custom"))
    assert fake_layout.calls == []
