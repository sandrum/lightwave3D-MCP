"""Bones in the transform, channel, motion option and id reads (PLAN.md "Reading
bones"): by name or id, without ever reaching the readers of other item types."""
import json

import pytest

NAMES = {"rig": "Rig", "rig2": "Rig2", "lamp": "Lamp", "40000000": "hip", "40010000": "neck",
         "40020000": "neck", "40030000": "Lamp"}
BONES = {"rig": ["40000000", "40010000"], "rig2": ["40020000", "40030000"]}


@pytest.fixture
def sdk(ring, monkeypatch):
    sdk = ring.lwsdk
    for name, value in (("LWITEM_NULL", None), ("LWI_OBJECT", 1), ("LWI_LIGHT", 2),
                        ("LWI_CAMERA", 3), ("LWI_BONE", 4), ("LWIP_POSITION", 10),
                        ("LWIP_ROTATION", 11), ("LWIP_SCALING", 12), ("LWIP_W_POSITION", 13)):
        monkeypatch.setattr(sdk, name, value, raising=False)
    monkeypatch.setattr(sdk, "itemid_to_str", lambda item: item, raising=False)

    class ItemInfo(object):
        broken = None

        def _row(self, item):
            return next((row for row in (["rig", "rig2"], ["lamp"], *BONES.values())
                         if item in row), [])

        def first(self, kind, parent):
            return {1: "rig", 2: "lamp", 4: BONES.get(parent, [None])[0]}.get(kind)

        def next(self, item):
            row = self._row(item)
            at = row.index(item) + 1
            return row[at] if at < len(row) else None

        def name(self, item):
            return NAMES[item]

        def param(self, item, kind, time):
            if kind == self.broken:
                raise RuntimeError("no such parameter")
            return (float(kind), 0.0, float(item[:4]) if item.isdigit() else 0.0)

    monkeypatch.setattr(sdk, "LWItemInfo", ItemInfo, raising=False)
    monkeypatch.setattr(ring, "_current_time", lambda: 0.5)
    return ItemInfo


@pytest.mark.parametrize("asked", ["hip", "40000000"])
def test_a_bones_transform_by_name_or_id(ring, sdk, asked):
    out = ring._get_transform(asked)
    assert out["name"] == "hip" and out["position"] == [10.0, 0.0, 4000.0]
    assert out["world_position"][0] == 13.0 and out["evaluated_at_time"] == 0.5


def test_a_shared_bone_name_lists_the_ids(ring, sdk):
    with pytest.raises(ValueError) as error:
        ring._get_transform("neck")
    assert "40010000 (in Rig)" in str(error.value) and "40020000 (in Rig2)" in str(error.value)
    assert ring._get_transform("40020000")["position"][2] == 4002.0


def test_an_item_wins_over_a_bone_of_the_same_name(ring, sdk):
    assert ring._get_item_id("Lamp") == {"name": "Lamp", "id": "lamp"}


def test_the_id_read_names_a_bones_object(ring, sdk):
    assert ring._get_item_id("hip") == {"name": "hip", "id": "40000000", "bone_of": "Rig"}
    assert "not found" in ring._get_item_id("nobody")["error"]


def test_the_general_lookup_never_returns_a_bone(ring, sdk):
    # The light, camera and object readers use it.
    assert ring._find_item("hip") is None and ring._find_item("40000000") is None


def test_a_missing_world_position_does_not_lose_the_rest(ring, sdk):
    sdk.broken = 13
    out = ring._get_transform("hip")
    assert "no such parameter" in out["world_position"] and out["scale"][0] == 12.0


# --- the server ------------------------------------------------------------

@pytest.fixture
def bone(fake_query):
    fake_query.replies.update(ids={"hip": "40000000"}, bone_of={"hip": "Rig"})
    return fake_query


def test_a_bone_name_is_only_taken_where_it_is_expected(server, bone):
    assert server._resolve_item_id("hip", bones=True)[0] == "40000000"
    item_id, why = server._resolve_item_id("hip")
    assert item_id is None and "bone of Rig" in why["error"] and "40000000" in why["error"]


def test_an_id_with_letters_is_taken_everywhere(server, fake_query):
    fake_query.replies.update(ids={"4000000A": "4000000A"}, bone_of={"4000000A": "Rig"})
    assert server._resolve_item_id("4000000A")[0] == "4000000A"


def test_a_bone_is_keyed_by_name(server, bone, fake_layout, monkeypatch):
    monkeypatch.setattr(server, "_timing", lambda: {"fps": 30.0})
    monkeypatch.setattr(server.time, "sleep", lambda seconds: None)
    out = json.loads(server.lw_set_keyframe("hip", 15, rotation=[0, 30, 0]))
    assert "error" not in out and fake_layout.calls[0] == "SelectItem 40000000"


def test_an_object_tool_refuses_a_bone_name(server, bone, fake_layout):
    out = json.loads(server.lw_save_object("hip", "C:/x/hip.lwo"))
    assert "is a bone" in out["error"] and fake_layout.calls == []
