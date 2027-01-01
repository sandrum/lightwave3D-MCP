"""The tools that change one kind of item take its ID, refuse another kind's, and
find the right item when an object, a light and a camera share a name (PLAN.md
"Reading items by ID")."""
import json

import pytest

import test_camera_tools
import test_light_tools
import test_object_tools

ROWS = [{"name": "Lamp", "type": kind, "id": item} for kind, item in (
    ("OBJECT", "1000000a"), ("LIGHT", "20000003"), ("CAMERA", "30000002"))]
ID = {"object": "1000000a", "light": "20000003", "camera": "30000002"}

CALLS = [
    ("light", lambda s, i: s.lw_set_light(i, intensity=0.5)),
    ("light", lambda s, i: s.lw_set_light_type(i, "spot")),
    ("light", lambda s, i: s.lw_set_light_properties(i, shadow_type="off")),
    ("light", lambda s, i: s.lw_set_light_flag(i, "volumetric", False)),
    ("camera", lambda s, i: s.lw_set_camera(i, zoom_factor=2.0)),
    ("camera", lambda s, i: s.lw_set_camera_properties(i, pixel_aspect=1.5)),
    ("camera", lambda s, i: s.lw_set_camera_flag(i, "stereo", True)),
    ("object", lambda s, i: s.lw_set_object_properties(i, dissolve=0.5)),
    ("object", lambda s, i: s.lw_set_object_flag(i, "matte", True)),
]


@pytest.fixture
def scene(server, fake_layout, fake_query):
    fake_query.replies.update({
        "ids": {"Lamp": "1000000a"},            # the ring stops at the object
        "get_hierarchy": {"result": {"items": ROWS}},
        "get_light_info": {"result": {"name": "Lamp", "type": 2}},
        "get_light_properties": test_light_tools.props(),
        "get_camera_properties": test_camera_tools.props(),
        "get_object_properties": test_object_tools.props()})
    return fake_layout


@pytest.mark.parametrize("kind, call", CALLS)
@pytest.mark.parametrize("given", ["id", "Lamp"])
def test_the_right_item_is_selected(server, scene, kind, call, given):
    call(server, ID[kind] if given == "id" else given)
    picked = [line for line in scene.calls if str(line).startswith("SelectItem")]
    assert picked and set(picked) == {"SelectItem " + ID[kind]}


@pytest.mark.parametrize("kind, call", CALLS)
def test_another_kinds_id_sends_nothing(server, scene, kind, call):
    for other in set(ID) - {kind}:
        assert "not the ID of any " + kind in call(server, ID[other])
    assert scene.calls == []


def test_a_name_of_no_such_item(server, scene, fake_query):
    fake_query.replies["get_hierarchy"] = {"result": {"items": ROWS[:1]}}
    assert server._resolve_item_id("Lamp", kind="light") == (
        None, {"error": "no light is called Lamp (1000000a is)"})
    assert server._resolve_item_id("Lamp", kind="object")[0] == "1000000a"
    assert server._resolve_item_id("Nobody", kind="light")[0] is None


def test_only_a_shared_name_costs_another_question(server, scene, fake_query):
    fake_query.replies["ids"] = {"Key": "20000003"}
    assert server._resolve_item_id("Key", kind="light")[0] == "20000003"
    assert [command for command, _ in fake_query.asked] == ["get_item_id"]


def test_the_hierarchy_has_every_items_id(ring, monkeypatch):
    sdk = ring.lwsdk
    items = {"object": ["1000000a"], "light": ["20000003"], "camera": ["30000002"]}

    class ItemInfo(object):
        def first(self, kind, parent):
            return items[kind][0] if kind in items else None

        def next(self, item):
            return None

        def name(self, item):
            return "Lamp"

        def parent(self, item):
            return None
        target = goal = pole = parent

    for name, value in (("LWITEM_NULL", None), ("LWI_OBJECT", "object"), ("LWI_LIGHT", "light"),
                        ("LWI_CAMERA", "camera"), ("LWI_BONE", "bone"), ("LWItemInfo", ItemInfo),
                        ("itemid_to_str", lambda item: item)):
        monkeypatch.setattr(sdk, name, value, raising=False)
    found = json.loads(json.dumps(ring._get_hierarchy()))["items"]
    assert [(row["type"], row["id"]) for row in found] == [
        ("OBJECT", "1000000a"), ("LIGHT", "20000003"), ("CAMERA", "30000002")]
