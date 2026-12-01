"""Selection and delete tools (lw_select, lw_delete_item, lw_clear_items),
run against the recording stand-ins. They check which commands go out, in
what order, and how the read-back is reported; what LightWave does with
them was confirmed live (PLAN.md "Selection and deleting")."""
import json

import pytest


def reply(text):
    return json.loads(text)


def row(name, kind="OBJECT", bones=()):
    entry = {"name": name, "type": kind, "parent": None}
    if bones:
        entry["bones"] = [{"name": b, "type": "BONE", "id": "4000000%d" % i}
                          for i, b in enumerate(bones)]
    return entry


def hierarchy(*rows):
    return {"result": {"items": list(rows)}}


# --- lw_select -------------------------------------------------------------

@pytest.mark.parametrize("mode,command", [
    ("parent", "SelectParent"), ("child", "SelectChild"),
    ("next_sibling", "NextSibling"), ("previous_sibling", "PreviousSibling"),
    ("first", "FirstItem"), ("last", "LastItem"),
    ("next", "NextItem"), ("previous", "PreviousItem"),
    ("all_objects", "SelectAllObjects"), ("all_lights", "SelectAllLights"),
    ("all_cameras", "SelectAllCameras"),
])
def test_modes_without_a_name_send_a_bare_command(server, fake_layout, fake_query, mode, command):
    fake_query.replies["get_selection"] = {"result": {"selected": ["A"]}}
    out = reply(server.lw_select(mode))["result"]
    assert fake_layout.calls == [command]
    assert out["selected"] == ["A"]


def test_name_modes_pass_the_name(server, fake_layout, fake_query):
    server.lw_select("by_name", "  T_Child ")
    server.lw_select("by_partial_name", "Sib")
    assert fake_layout.calls == ["SelectByName T_Child", "SelectByPartialName Sib"]


def test_unknown_mode_or_missing_name_sends_nothing(server, fake_layout, fake_query):
    assert "error" in reply(server.lw_select("everything"))
    assert "error" in reply(server.lw_select("by_name"))
    assert "error" in reply(server.lw_select("by_partial_name", "  "))
    assert fake_layout.calls == []


def test_all_bones_is_refused_when_the_scene_has_none(server, fake_layout, fake_query):
    fake_query.replies["get_hierarchy"] = hierarchy(row("Null"), row("Light", "LIGHT"))
    assert "error" in reply(server.lw_select("all_bones"))
    assert fake_layout.calls == []


def test_all_bones_is_sent_when_there_are_bones(server, fake_layout, fake_query):
    fake_query.replies["get_hierarchy"] = hierarchy(row("Null", bones=["B1"]))
    server.lw_select("all_bones")
    assert fake_layout.calls == ["SelectAllBones"]


def test_all_bones_is_refused_when_the_scene_cannot_be_read(server, fake_layout, fake_query):
    assert "error" in reply(server.lw_select("all_bones"))
    assert fake_layout.calls == []


# --- lw_delete_item --------------------------------------------------------

def test_delete_selects_by_id_and_answers_the_dialog(server, fake_layout, fake_query):
    fake_query.replies["ids"] = {"Box": "10000003"}
    fake_query.replies["get_hierarchy"] = [hierarchy(row("Box"), row("Light", "LIGHT")),
                                           hierarchy(row("Light", "LIGHT"))]
    out = reply(server.lw_delete_item("Box"))["result"]
    assert fake_layout.calls == ["AutoConfirm 1", "SelectItem 10000003", "ClearSelected",
                                 "AutoConfirm 0"]
    assert out["removed"] == ["Box"]


def test_delete_reports_the_children_that_went_with_it(server, fake_layout, fake_query):
    fake_query.replies["ids"] = {"Parent": "10000000"}
    fake_query.replies["get_hierarchy"] = [hierarchy(row("Parent"), row("Kid"), row("Other")),
                                           hierarchy(row("Other"))]
    out = reply(server.lw_delete_item("Parent"))["result"]
    assert sorted(out["removed"]) == ["Kid", "Parent"]


def test_delete_can_remove_a_bone_by_id(server, fake_layout, fake_query):
    fake_query.replies["get_hierarchy"] = [hierarchy(row("Null", bones=["B1", "B2"])),
                                           hierarchy(row("Null", bones=["B1"]))]
    out = reply(server.lw_delete_item("40000001"))["result"]
    assert fake_layout.calls[1:3] == ["SelectItem 40000001", "ClearSelected"]
    assert out["removed"] == ["B2"]


def test_delete_refuses_the_only_light_or_camera(server, fake_layout, fake_query):
    fake_query.replies["ids"] = {"Light": "20000000", "Camera": "30000000"}
    fake_query.replies["get_hierarchy"] = hierarchy(row("Box"), row("Light", "LIGHT"),
                                                    row("Camera", "CAMERA"))
    assert "only light" in reply(server.lw_delete_item("Light"))["error"]
    assert "only camera" in reply(server.lw_delete_item("Camera"))["error"]
    assert fake_layout.calls == []


def test_delete_allows_a_light_when_another_remains(server, fake_layout, fake_query):
    fake_query.replies["ids"] = {"Lamp": "20000001"}
    fake_query.replies["get_hierarchy"] = [
        hierarchy(row("Light", "LIGHT"), row("Lamp", "LIGHT")), hierarchy(row("Light", "LIGHT"))]
    out = reply(server.lw_delete_item("Lamp"))["result"]
    assert out["removed"] == ["Lamp"]


def test_delete_without_auto_confirm_leaves_the_setting_alone(server, fake_layout, fake_query):
    fake_query.replies["ids"] = {"Box": "10000003"}
    server.lw_delete_item("Box", auto_confirm=False)
    assert fake_layout.calls == ["SelectItem 10000003", "ClearSelected"]


def test_delete_of_an_unknown_item_sends_nothing(server, fake_layout, fake_query):
    assert "error" in reply(server.lw_delete_item("Nope"))
    assert fake_layout.calls == []


def test_auto_confirm_is_switched_back_off_if_the_delete_fails(server, monkeypatch, fake_query):
    calls = []

    class Failing(object):
        def AutoConfirm(self, value):
            calls.append("AutoConfirm %d" % value)

        def SelectItem(self, item):
            calls.append("SelectItem " + item)

        def ClearSelected(self):
            raise RuntimeError("boom")

    monkeypatch.setattr(server, "_layout", lambda: Failing())
    monkeypatch.setattr(server.time, "sleep", lambda seconds: None)
    fake_query.replies["ids"] = {"Box": "10000003"}
    assert "error" in reply(server.lw_delete_item("Box"))
    assert calls == ["AutoConfirm 1", "SelectItem 10000003", "AutoConfirm 0"]


# --- lw_clear_items --------------------------------------------------------

@pytest.mark.parametrize("kind,command", [
    ("objects", "ClearAllObjects"), ("lights", "ClearAllLights"), ("cameras", "ClearAllCameras"),
])
def test_clear_sends_the_matching_command(server, fake_layout, fake_query, kind, command):
    fake_query.replies["get_hierarchy"] = [hierarchy(row("A"), row("B")), hierarchy()]
    out = reply(server.lw_clear_items(kind))["result"]
    assert fake_layout.calls == ["AutoConfirm 1", command, "AutoConfirm 0"]
    assert out["removed"] == ["A", "B"]


def test_clearing_bones_needs_an_object_and_selects_it_first(server, fake_layout, fake_query):
    assert "error" in reply(server.lw_clear_items("bones"))
    assert fake_layout.calls == []
    fake_query.replies["ids"] = {"Rig": "10000002"}
    fake_query.replies["get_hierarchy"] = [hierarchy(row("Rig", bones=["B1"])), hierarchy(row("Rig"))]
    out = reply(server.lw_clear_items("bones", object="Rig"))["result"]
    assert fake_layout.calls == ["AutoConfirm 1", "SelectItem 10000002", "ClearAllBones",
                                 "AutoConfirm 0"]
    assert out["removed"] == ["B1"]


def test_clear_refuses_an_unknown_kind(server, fake_layout, fake_query):
    assert "error" in reply(server.lw_clear_items("everything"))
    assert fake_layout.calls == []
