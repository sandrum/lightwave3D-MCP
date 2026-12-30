"""lw_get_bounds (PLAN.md "Object size and position"): measuring world boxes
from SaveTransformed exports, with Layout replaced."""
import json
import struct

import pytest

import lw_mcp_lwo as lwo

SCENE = """LWSC
5
CurrentFrame 7
AddNullObject 10000000 spot
LoadObjectLayer 1 10000001 Objects/floor.lwo
LoadObjectLayer 1 10000002 Objects/box.lwo
AddLight 20000000
LightName Light
"""


def chunk(tag, body):
    return tag + struct.pack(">I", len(body)) + body + b"\0" * (len(body) & 1)


def lwo_file(*corners, kind=b"LWO3"):
    body = kind + chunk(b"TAGS", b"a\0") + chunk(b"LAYR", b"\0" * 18)
    if corners:
        body += chunk(b"PNTS", b"".join(struct.pack(">fff", *c) for c in corners))
    return b"FORM" + struct.pack(">I", len(body)) + body


def test_points_and_bounds_of_an_object_file():
    found = lwo.points(lwo_file((1, 2, 3), (-1, 5, 0), kind=b"LWO2"))
    assert lwo.bounds(found) == ([-1, 2, 0], [1, 5, 3])
    assert lwo.points(lwo_file()) == []
    with pytest.raises(ValueError):
        lwo.points(b"not an object file")


@pytest.fixture
def layout(server, fake_query, monkeypatch):
    """Exports write the selected object's box."""
    state = type("State", (), {"calls": [], "boxes": {
        "10000001": [(-4, -0.1, -4), (4, 0.1, 4)],
        "10000002": [(-0.5, 0.1, -0.5), (0.5, 1.1, 0.5)]}, "silent": False})()
    fake_query.replies.update({
        "get_selection": {"result": {"selected": ["spot"]}},
        "ids": {"spot": "10000000", "floor": "10000001", "box": "10000002",
                "Light": "20000000"}})

    class Layout:
        selected = None

        def SelectItem(self, item_id):
            state.calls.append(("SelectItem", item_id))
            Layout.selected = item_id

        def SaveTransformed(self, path):
            state.calls.append(("SaveTransformed", Layout.selected))
            if not state.silent:
                with open(path, "wb") as handle:
                    handle.write(lwo_file(*state.boxes[Layout.selected]))

    def write(path, overwrite, action):
        action(Layout())
        return {"written": not state.silent}

    monkeypatch.setattr(server, "_layout", Layout)
    monkeypatch.setattr(server, "_write_file", write)
    monkeypatch.setattr(server.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(server, "_scene_text", lambda: (SCENE, None))
    return state


def test_every_object_with_geometry_is_measured(server, layout):
    out = json.loads(server.lw_get_bounds())["result"]
    assert out["frame"] == 7 and [o["item"] for o in out["objects"]] == ["floor", "box"]
    box = out["objects"][1]
    assert box["size"] == [1, 1, 1] and box["center"] == [0, 0.6, 0] and box["points"] == 2
    assert out["overlaps"] == []                    # resting on the floor only touches it
    assert layout.calls[-1] == ("SelectItem", "10000000")        # selection put back


def test_shared_volume_is_reported(server, layout):
    layout.boxes["10000002"] = [(0, 0, 0), (1, 1, 1)]
    out = json.loads(server.lw_get_bounds(["box", "floor"]))["result"]
    assert out["overlaps"] == [["box", "floor"]]


def test_an_object_without_points_has_no_box(server, layout):
    layout.boxes["10000002"] = []
    out = json.loads(server.lw_get_bounds(["box"]))["result"]
    entry = out["objects"][0]
    assert entry["points"] == 0 and "min" not in entry and "could not be measured" in entry["note"]
    assert out["overlaps"] == []


@pytest.mark.parametrize("items", [["Light"], ["spot"], ["box", "Light"], ["missing"], []])
def test_nothing_is_selected_unless_every_item_has_geometry(server, layout, items):
    assert "error" in json.loads(server.lw_get_bounds(items))
    assert layout.calls == []


def test_a_layer_is_reported_by_the_name_layout_gives_it(server, layout, fake_query,
                                                        monkeypatch):
    scene = ("LWSC\n5\nLoadObjectLayer 1 10000001 Objects/two.lwo\n"
             "LoadObjectLayer 2 10000002 Objects/two.lwo\n")
    monkeypatch.setattr(server, "_scene_text", lambda: (scene, None))
    fake_query.replies["ids"] = {"two:Lid": "10000001", "two:Base": "10000002"}
    fake_query.replies["get_selection"] = {"result": {"selected": [], "items": [
        {"name": "two:Lid"}, {"name": "two:Base"}]}}
    out = json.loads(server.lw_get_bounds())["result"]
    assert [entry["item"] for entry in out["objects"]] == ["two:Lid", "two:Base"]


def test_no_export_is_an_error(server, layout):
    layout.silent = True
    assert "nothing was exported" in json.loads(server.lw_get_bounds())["error"]
