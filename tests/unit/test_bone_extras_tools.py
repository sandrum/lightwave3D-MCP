"""Bones extras (ROADMAP4.md category 11): the LWBoneInfo read, adding bones,
the readable bone switches, the limited bones number, the bone source and the
joint-style display, and the ring read behind them."""
import json

import pytest


def reply(text):
    return json.loads(text)


def bone(name, bone_id, parent="Rig", kind="z_axis", **flags):
    base = {"active": False, "limited_range": False, "strength_multiply": True,
            "weight_map_only": False, "weight_normalization": True, "joint_comp": False,
            "joint_comp_parent": False, "muscle_flex": False, "muscle_flex_parent": False}
    base.update(flags)
    return {"name": name, "id": bone_id, "parent": parent, "type": kind, "flags": base,
            "weight_map": None, "strength": 1.0, "rest_length": 1.0}


B1, B2 = bone("B1", "40000000"), bone("B2", "40010000", parent="B1")
HIER = {"result": {"items": [
    {"name": "Rig", "type": "OBJECT", "bones": [{"id": "40000000", "name": "B1"},
                                                  {"id": "40010000", "name": "B2"}]},
    {"name": "Other", "type": "OBJECT"}, {"name": "Light", "type": "LIGHT"}]}}


def bones(*items):
    return {"result": {"object": "Rig", "bones": list(items)}}


@pytest.fixture
def rig(server, fake_layout, fake_query):
    fake_query.replies["ids"] = {"Rig": "10000000", "Other": "10000001"}
    fake_query.replies["get_hierarchy"] = HIER
    return fake_query


SCENE = """LWSC
5
AddNullObject 10000000 Rig
UseBonesFrom 10000001
BoneMode 0
AddBone 40000000
BoneName B1
BoneForceDrawAsJoint
BoneType 0
AddBone 40010000
BoneName B2
BoneType 0
AddNullObject 10000001 Other
BoneMode 2
"""


@pytest.fixture
def scene(server, monkeypatch):
    box = type("Box", (), {"text": SCENE})()

    def text():
        value = box.text
        if isinstance(value, list):
            value = value.pop(0) if len(value) > 1 else value[0]
        return value, None

    monkeypatch.setattr(server, "_scene_text", text)
    return box


# --- sections of a scene file ----------------------------------------------

def test_a_section_runs_from_its_line_to_the_next_item(server):
    assert server._section_lines(SCENE, "40000000") == ["BoneName B1", "BoneForceDrawAsJoint",
                                                       "BoneType 0"]
    assert server._section_lines(SCENE, "10000000") == ["UseBonesFrom 10000001", "BoneMode 0"]
    assert server._section_lines(SCENE, "10000001") == ["BoneMode 2"]


def test_a_section_id_matches_any_case_and_a_missing_one_is_none(server):
    assert server._section_lines("AddBone 4000ABCD\nX\n", "4000abcd") == ["X"]
    assert server._section_lines(SCENE, "99999999") is None


# --- reading ---------------------------------------------------------------

def test_the_bones_come_back_as_the_ring_read_them(server, rig):
    rig.replies["get_bones_info"] = bones(B1, B2)
    out = reply(server.lw_get_bones("Rig"))["result"]
    assert out["object"] == "Rig" and [b["name"] for b in out["bones"]] == ["B1", "B2"]
    assert ("get_bones_info", "Rig") in rig.asked and "bone_source_id" not in out


def test_the_scene_settings_are_added_on_request(server, rig, scene):
    rig.replies["get_bones_info"] = bones(dict(B1), dict(B2))
    out = reply(server.lw_get_bones("Rig", include_scene_settings=True))["result"]
    assert out["bone_source_id"] == "10000001"
    assert [b["draw_as_joint"] for b in out["bones"]] == [True, False]


def test_an_object_without_a_bone_source_reports_none(server, rig, scene):
    rig.replies["get_bones_info"] = bones(dict(B1))
    scene.text = SCENE.replace("UseBonesFrom 10000001\n", "")
    assert reply(server.lw_get_bones("Rig", include_scene_settings=True))["result"][
        "bone_source_id"] is None


def test_a_missing_scene_copy_still_returns_the_bones(server, rig, monkeypatch):
    rig.replies["get_bones_info"] = bones(dict(B1))
    monkeypatch.setattr(server, "_scene_text", lambda: (None, "remote host"))
    out = reply(server.lw_get_bones("Rig", include_scene_settings=True))["result"]
    assert out["scene_settings_error"] == "remote host" and out["bones"][0]["name"] == "B1"


def test_an_unknown_object_is_reported(server, rig):
    rig.replies["get_bones_info"] = {"result": {"error": "object not found: Ghost"}}
    assert "not found" in reply(server.lw_get_bones("Ghost"))["error"]


# --- adding bones ----------------------------------------------------------

NEW = bone("Spine", "40020000")


@pytest.mark.parametrize("joint,parent,select,command", [
    (False, "", "10000000", "AddBone"), (True, "", "10000000", "AddJoint"),
    (False, "B1", "40000000", "AddChildBone"), (True, "40010000", "40010000", "AddChildJoint")])
def test_each_add_command_is_sent_after_selecting_its_target(
        server, rig, fake_layout, joint, parent, select, command):
    rig.replies["get_bones_info"] = [bones(B1, B2), bones(B1, B2, NEW)]
    out = reply(server.lw_add_bone("Rig", "Spine", parent_bone=parent, joint=joint))["result"]
    assert fake_layout.calls == ["SelectItem " + select, command + " Spine"]
    assert out["bone"]["id"] == "40020000"


def test_a_bone_that_never_shows_up_is_an_error(server, rig, fake_layout):
    rig.replies["get_bones_info"] = bones(B1, B2)
    assert "expected one new bone" in reply(server.lw_add_bone("Rig", "Spine"))["error"]


def test_an_unknown_parent_is_refused_and_the_choices_listed(server, rig, fake_layout):
    rig.replies["get_bones_info"] = bones(B1, B2)
    out = reply(server.lw_add_bone("Rig", "Spine", parent_bone="nope"))
    assert out["bones"] == ["B1", "B2"] and fake_layout.calls == []


@pytest.mark.parametrize("name", ["", "   ", "a\nb", None, 5])
def test_a_bad_bone_name_is_refused(server, rig, fake_layout, name):
    assert "name must be" in reply(server.lw_add_bone("Rig", name))["error"]
    assert fake_layout.calls == []


def test_joint_must_be_a_bool(server, rig, fake_layout):
    assert "joint must be" in reply(server.lw_add_bone("Rig", "x", joint="yes"))["error"]


def test_an_unknown_object_cannot_get_a_bone(server, rig, fake_layout):
    rig.replies["get_bones_info"] = {"result": {"error": "object not found: Ghost"}}
    assert "not found" in reply(server.lw_add_bone("Ghost", "x"))["error"]
    assert fake_layout.calls == []


# --- bone switches ---------------------------------------------------------

def test_a_switch_is_toggled_only_when_it_differs_and_read_back(server, rig, fake_layout):
    rig.replies["get_bones_info"] = [bones(B1), bones(bone("B1", "40000000", active=True))]
    out = reply(server.lw_set_bone_flag("40000000", "active", True))["result"]
    assert fake_layout.calls == ["SelectItem 40000000", "BoneActive"] and out["changed"] is True


def test_a_switch_already_in_the_wanted_state_sends_nothing(server, rig, fake_layout):
    rig.replies["get_bones_info"] = bones(bone("B1", "40000000", active=True))
    out = reply(server.lw_set_bone_flag("40000000", "active", True))["result"]
    assert out["changed"] is False and fake_layout.calls == []


@pytest.mark.parametrize("flag,command", [
    ("limited_range", "BoneLimitedRange"), ("strength_multiply", "BoneStrengthMultiply"),
    ("joint_comp", "BoneJointComp"), ("joint_comp_parent", "BoneJointCompParent"),
    ("muscle_flex", "BoneMuscleFlex"), ("muscle_flex_parent", "BoneMuscleFlexParent")])
def test_every_readable_switch_maps_to_its_command(server, rig, fake_layout, flag, command):
    wanted = not B1["flags"][flag]
    rig.replies["get_bones_info"] = [bones(B1), bones(bone("B1", "40000000", **{flag: wanted}))]
    reply(server.lw_set_bone_flag("40000000", flag, wanted))
    assert fake_layout.calls == ["SelectItem 40000000", command]


def test_a_switch_that_does_not_take_is_an_error(server, rig, fake_layout):
    rig.replies["get_bones_info"] = bones(B1)
    out = reply(server.lw_set_bone_flag("40000000", "active", True))
    assert "did not change" in out["error"]


def test_weight_map_only_needs_a_weight_map(server, rig, fake_layout):
    rig.replies["get_bones_info"] = bones(B1)
    assert "no weight map" in reply(server.lw_set_bone_flag("40000000", "weight_map_only", True))["error"]
    assert fake_layout.calls == []


def test_weight_map_only_can_be_turned_off_without_a_map(server, rig, fake_layout):
    rig.replies["get_bones_info"] = [bones(bone("B1", "40000000", weight_map_only=True)),
                                     bones(bone("B1", "40000000"))]
    assert reply(server.lw_set_bone_flag("40000000", "weight_map_only", False))["result"]["changed"]


@pytest.mark.parametrize("args", [
    ("40000000", "twist", True), ("40000000", "active", "yes"), ("B1", "active", True),
    ("99999999", "active", True)])
def test_bad_switch_requests_are_refused_before_sending(server, rig, fake_layout, args):
    rig.replies["get_bones_info"] = bones(B1)
    assert "error" in reply(server.lw_set_bone_flag(*args)) and fake_layout.calls == []


# --- limited bones ---------------------------------------------------------

def test_the_limited_bones_number_is_sent_and_read_back(server, rig, fake_layout):
    rig.replies["get_bone_mode"] = {"result": {"limited_bones": 6, "bone_mode": "full"}}
    out = reply(server.lw_set_limited_bones("Rig", 6))["result"]
    assert fake_layout.calls == ["SelectItem 10000000", "NumLimitedBones 6"]
    assert out == {"item": "Rig", "limited_bones": 6, "bone_mode": "full"}


@pytest.mark.parametrize("number", [-1, 1001, 2.5, "3", True, None])
def test_a_bad_limited_bones_number_is_refused(server, rig, fake_layout, number):
    assert "whole number" in reply(server.lw_set_limited_bones("Rig", number))["error"]
    assert fake_layout.calls == []


def test_a_number_that_does_not_stick_is_an_error(server, rig, fake_layout):
    rig.replies["get_bone_mode"] = {"result": {"limited_bones": 4}}
    assert "reads 4" in reply(server.lw_set_limited_bones("Rig", 6))["error"]


# --- bone source -----------------------------------------------------------

def test_a_bone_source_is_resolved_to_an_id_sent_and_read_back(server, rig, fake_layout, scene):
    out = reply(server.lw_set_bone_source("Rig", "Other"))["result"]
    assert fake_layout.calls == ["SelectItem 10000000", "BoneSource 10000001"]
    assert out == {"item": "Rig", "bone_source": "Other", "bone_source_id": "10000001"}


def test_none_sends_zero_and_expects_no_line(server, rig, fake_layout, scene):
    scene.text = SCENE.replace("UseBonesFrom 10000001\n", "")
    out = reply(server.lw_set_bone_source("Rig", "none"))["result"]
    assert fake_layout.calls[-1] == "BoneSource 0" and out["bone_source"] is None


def test_an_unknown_source_is_refused_because_layout_would_ignore_it(server, rig, fake_layout, scene):
    assert "could not resolve source" in reply(server.lw_set_bone_source("Rig", "Ghost"))["error"]
    assert fake_layout.calls == []


def test_a_bone_source_that_is_not_saved_is_an_error(server, rig, fake_layout, scene):
    scene.text = SCENE.replace("UseBonesFrom 10000001\n", "")
    assert "UseBonesFrom None" in reply(server.lw_set_bone_source("Rig", "Other"))["error"]


# --- joint-style drawing ---------------------------------------------------

def test_the_joint_style_is_left_alone_when_it_already_matches(server, rig, fake_layout, scene):
    scene.text = [SCENE, SCENE]       # B2 has no BoneForceDrawAsJoint; the read-back still lacks it
    out = reply(server.lw_set_bone_draw_as_joint("40010000", False))["result"]
    assert out["changed"] is False and fake_layout.calls == []


def test_turning_it_on_sends_one_toggle_and_reads_it_back(server, rig, fake_layout, scene):
    on = SCENE.replace("BoneName B2\n", "BoneName B2\nBoneForceDrawAsJoint\n")
    scene.text = [SCENE, on]
    out = reply(server.lw_set_bone_draw_as_joint("40010000", True))["result"]
    assert fake_layout.calls == ["SelectItem 40010000", "BoneMayaStyleDraw"] and out["changed"] is True


def test_a_toggle_that_does_not_show_is_an_error(server, rig, fake_layout, scene):
    scene.text = SCENE
    assert "reads draw_as_joint=False" in reply(
        server.lw_set_bone_draw_as_joint("40010000", True))["error"]


@pytest.mark.parametrize("args", [("B1", True), ("40010000", "yes"), ("99999999", True)])
def test_bad_joint_style_requests_are_refused(server, rig, fake_layout, scene, args):
    assert "error" in reply(server.lw_set_bone_draw_as_joint(*args)) and fake_layout.calls == []


# --- the ring --------------------------------------------------------------

@pytest.fixture
def sdk_bones(ring, monkeypatch):
    sdk = ring.lwsdk
    consts = {"LWITEM_NULL": None, "LWI_OBJECT": 1, "LWI_BONE": 4, "LWIP_POSITION": 10,
              "LWIP_ROTATION": 11, "LWBONEF_ACTIVE": 1, "LWBONEF_LIMITED_RANGE": 2,
              "LWBONEF_SCALE_STRENGTH": 4, "LWBONEF_WEIGHT_MAP_ONLY": 8,
              "LWBONEF_WEIGHT_NORM": 16, "LWBONEF_JOINT_COMP": 32,
              "LWBONEF_JOINT_COMP_PAR": 64, "LWBONEF_MUSCLE_FLEX": 128,
              "LWBONEF_MUSCLE_FLEX_PAR": 256, "LWBONETYPE_ZAXIS": 0, "LWBONETYPE_JOINT": 1}
    for name, value in consts.items():
        monkeypatch.setattr(sdk, name, value, raising=False)
    monkeypatch.setattr(sdk, "itemid_to_str", lambda item: item, raising=False)
    state = {"broken": set()}

    class ItemInfo(object):
        def first(self, kind, parent):
            if kind == 1:
                return "rig"
            return "40000000" if parent == "rig" else None

        def next(self, item):
            return "40010000" if item == "40000000" else None

        def name(self, item):
            return {"rig": "Rig", "40000000": "B1", "40010000": "B2"}[item]

        def parent(self, item):
            return "rig" if item == "40000000" else "40000000"

    class BoneInfo(object):
        def flags(self, bone):
            return 5 | (32 if bone == "40010000" else 0)

        def type(self, bone):
            return 1 if bone == "40010000" else 0

        def strength(self, bone):
            return 0.5

        def restLength(self, bone):
            return 2.0

        def restParam(self, bone, kind):
            return (1.0, 2.0, 3.0) if kind == 10 else (0.1, 0.2, 0.3)

        def falloff(self, bone):
            if "falloff" in state["broken"]:
                raise RuntimeError("no falloff")
            return 5

        def limits(self, bone):
            return (0.5, 3.0)

        def jointComp(self, bone):
            return (0.4, 0.6)

        def muscleFlex(self, bone):
            return (1.0, 1.0)

        def muscleBulge(self, bone):
            return (1.0, 1.0)

        def twist(self, bone):
            return 0.25

        def weightMap(self, bone):
            return "Upper"

    monkeypatch.setattr(sdk, "LWItemInfo", ItemInfo, raising=False)
    monkeypatch.setattr(sdk, "LWBoneInfo", BoneInfo, raising=False)
    monkeypatch.setattr(ring, "_find_item", lambda name, kinds: "rig" if name == "Rig" else None)
    monkeypatch.setattr(ring, "_item_name", lambda item: "Rig")
    monkeypatch.setattr(ring, "_resolve_name", lambda ii, item: ii.name(item))
    return state


def test_ring_reports_every_bone_setting(ring, sdk_bones):
    out = ring._get_bones_info("Rig")
    assert out["object"] == "Rig" and [b["name"] for b in out["bones"]] == ["B1", "B2"]
    first, second = out["bones"]
    assert first["id"] == "40000000" and first["parent"] == "Rig" and second["parent"] == "B1"
    assert first["flags"]["active"] is True and first["flags"]["limited_range"] is False
    assert first["flags"]["strength_multiply"] is True and first["flags_raw"] == 5
    assert second["flags"]["joint_comp"] is True
    assert (first["type"], second["type"]) == ("z_axis", "joint")
    assert first["strength"] == 0.5 and first["rest_length"] == 2.0
    assert first["rest_position"] == [1.0, 2.0, 3.0]
    assert first["rest_rotation"] == pytest.approx([0.1, 0.2, 0.3])
    assert first["limits"] == [0.5, 3.0] and first["joint_comp_amounts"] == [0.4, 0.6]
    assert first["twist"] == 0.25 and first["weight_map"] == "Upper" and first["falloff"] == 5


def test_ring_keeps_reading_when_one_part_fails(ring, sdk_bones):
    sdk_bones["broken"].add("falloff")
    first = ring._get_bones_info("Rig")["bones"][0]
    assert "falloff_error" in first and first["strength"] == 0.5


def test_ring_reports_an_unknown_object(ring, sdk_bones):
    assert "not found" in ring._get_bones_info("Ghost")["error"]
