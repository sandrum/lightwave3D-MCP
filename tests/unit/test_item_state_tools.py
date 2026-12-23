"""Per-item settings: the server tools against canned ring replies, and the
ring's reading against a stand-in interface."""
import json

import pytest


def reading(**changes):
    row = {"kind": "object", "name": "Box", "active": True, "locked": False, "visibility": 7,
           "color_index": -1, "color_rgb": [0.4, 0.9, 0.9], "icon_scale": 1.0,
           "show_children": True, "show_channels": False}
    row.update(changes)
    return {"result": {"items": [row]}}


@pytest.fixture
def box(fake_query):
    fake_query.replies["ids"] = {"Box": "10000000", "Light": "20000000"}
    return fake_query


def test_get_translates_codes_to_names(server, fake_layout, box):
    box.replies["get_item_state"] = reading(color_index=5)
    out = json.loads(server.lw_get_item_state("Box"))["result"]
    assert (out["visibility"], out["color"]) == ("textured_wire", 5)
    assert fake_layout.calls == []


def test_a_number_outside_the_palette_is_a_custom_colour(server, fake_layout, box):
    box.replies["get_item_state"] = reading(color_index=32567392)
    assert json.loads(server.lw_get_item_state("Box"))["result"]["color"] == "custom"


def test_set_sends_each_command_and_reads_back(server, fake_layout, box):
    box.replies["get_item_state"] = reading(active=False, locked=True, visibility=3,
                                            color_index=8, icon_scale=2.0,
                                            show_children=False, show_channels=True)
    out = json.loads(server.lw_set_item_state(
        "Box", active=False, locked=True, visibility="wireframe", color=8, icon_scale=2,
        show_children=False, show_channels=True))
    assert fake_layout.calls == [
        "SelectItem 10000000", "ItemActive 0", "ItemLock 1", "ItemShowChildren 0",
        "ItemShowChannels 1", "ItemVisibility 3", "ItemColor 8", "ItemIconScale 2.0"]
    assert out["result"]["state"]["color"] == 8


def test_set_reports_what_did_not_apply(server, fake_layout, box):
    box.replies["get_item_state"] = reading()
    out = json.loads(server.lw_set_item_state("Box", locked=True))
    assert out["not_applied"] == {"locked": {"wanted": True, "read_back": False}}


def test_a_light_is_visible_or_hidden(server, fake_layout, box):
    box.replies["get_item_state"] = reading(kind="light", name="Light", visibility=1)
    out = json.loads(server.lw_set_item_state("Light", visibility="visible"))
    assert fake_layout.calls == ["SelectItem 20000000", "ItemVisibility 1"]
    assert out["result"]["state"]["visibility"] == "visible"


@pytest.mark.parametrize("item,kwargs", [
    ("Box", {}), ("Box", {"color": 0}), ("Box", {"color": 15}), ("Box", {"icon_scale": 0}),
    ("Box", {"visibility": "visible"}), ("Light", {"visibility": "wireframe"}),
    ("Nobody", {"locked": True})])
def test_a_bad_request_sends_nothing(server, fake_layout, box, item, kwargs):
    assert "error" in json.loads(server.lw_set_item_state(item, **kwargs))
    assert fake_layout.calls == []


def test_the_ring_reads_an_item(ring, monkeypatch):
    class Items(object):
        def first(self, kind, parent):
            return 1 if kind == 1 else None

        def next(self, item):
            return None

        def name(self, item):
            return "Box"

        def flags(self, item):
            return 1

    class Interface(object):
        def itemFlags(self, item):
            return 8 | 2

        def itemVis(self, item):
            return 7

        def itemColor(self, item):
            return 12

        def itemColorRgba(self, item, state):
            return (0.5, 0.25, 1.0, 1.0)

        def itemIconScale(self, item):
            raise RuntimeError("no scale")

    for name, value in (("LWItemInfo", Items), ("LWInterfaceInfo", Interface),
                        ("LWITEMF_ACTIVE", 1), ("LWITEMF_SHOWCHILDREN", 2),
                        ("LWITEMF_SHOWCHANNELS", 4), ("LWITEMF_LOCKED", 8),
                        ("LWITEMCOL_NORMAL", 1), ("LWI_OBJECT", 1), ("LWI_LIGHT", 2),
                        ("LWI_CAMERA", 3), ("LWITEM_NULL", None)):
        monkeypatch.setattr(ring.lwsdk, name, value, raising=False)
    assert "not found" in ring._get_item_state("Nobody")["error"]
    state = ring._get_item_state("Box")["items"][0]
    assert ring._get_item_state("")["items"] == [state]
    assert state["kind"] == "object"
    assert state["locked"] and state["show_children"] and not state["show_channels"]
    assert state["color_rgb"] == [0.5, 0.25, 1.0]
    assert state["icon_scale"] == "error: no scale"
