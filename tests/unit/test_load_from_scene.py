"""Loading items from another scene file (PLAN.md "Loading items from another scene")."""
import json
import os
import re

import pytest

import lw_mcp_lwo
import lw_mcp_scenefile as scenefile

NEW = """LWSC
8

FramesPerSecond 30
LoadObjectLayer 1 10000000 Objects/body.lwo
ParentItem 10000002
AddBone 40000000
BoneName arm
ParentItem 10000000
LoadObjectLayer 2 10000001 Objects/body.lwo
ParentItem 10000000
AddNullObject 10000002 rig
AddNullObject 10000003 spare
GlobalMipmapMultiplier 1
RadiosityCacheFilePath D:Projects/cache.dat
AddLight 20000000
LightName Key
AddLight 20000001
LightName Lamp
ParentItem 10000003
AddCamera 30000000
CameraName Cam
TargetItem 10000001
SolidBackdrop 0
SaveRGBImagesPrefix D:/Renders/x
"""
OLD = re.sub(r"(LoadObjectLayer \d|AddNullObject|AddLight|AddCamera|AddBone) \w{8}", r"\1",
             NEW.replace("LWSC\n8", "LWSC\n3").replace("GlobalMipmapMultiplier 1", "AmbientColor 1 1 1"))


def named(text):
    return [(item["id"], item["name"], item["parent"]) for item in scenefile.items(text)]


@pytest.mark.parametrize("text", [NEW, OLD])
def test_items_are_read_with_and_without_numbers(text):
    assert named(text) == [
        ("10000000", "body", "10000002"), ("10000001", "body", "10000000"), ("10000002", "rig", None),
        ("10000003", "spare", None), ("20000000", "Key", None), ("20000001", "Lamp", "10000003"),
        ("30000000", "Cam", None)]
    found = scenefile.items(text)
    assert found[0]["bones"] == 1 and found[0]["links"] == [] and found[1]["layer"] == 2
    assert found[6]["links"] == [("TargetItem", "10000001")]


def test_a_picked_item_brings_its_parents_and_children_only():
    found = scenefile.items(NEW)
    assert scenefile.family(found, {"10000001"}) == {"10000000", "10000001", "10000002"}
    assert scenefile.family(found, {"10000003"}) == {"10000003", "20000001"}


def test_the_scenes_own_settings_are_not_part_of_the_last_item():
    found = scenefile.items(NEW)
    assert not scenefile.needs_files(NEW, found, {"10000003", "20000001", "30000000"})
    assert scenefile.needs_files(NEW, found, {"10000000"})


def test_trimming_drops_links_to_what_stays_behind():
    found = scenefile.items(NEW)
    text = scenefile.trimmed(NEW, found, {"30000000"})
    assert named(text) == [("30000000", "Cam", None)] and "TargetItem" not in text
    assert scenefile.lost_links(found, {"30000000"}) == [{"item": "Cam", "link": "TargetItem", "to": "body"}]


def test_trimming_an_unnumbered_scene_counts_its_links_again():
    text = scenefile.trimmed(OLD, scenefile.items(OLD), {"10000003", "20000001"})
    assert named(text) == [("10000000", "spare", None), ("20000000", "Lamp", "10000000")]


def test_files_are_looked_for_where_lightwave_does(tmp_path):
    (tmp_path / "Objects").mkdir()
    (tmp_path / "Objects" / "body.lwo").write_bytes(b"x")
    inside, shots, deep = (str(tmp_path / part / "a.lws") for part in ("Scenes/x/y", "shots", "a/b"))
    assert scenefile.find("Objects/body.lwo", inside, None)
    assert scenefile.find("Objects/body.lwo", shots, None)
    assert scenefile.find("Objects/body.lwo", deep, None) is None
    assert scenefile.find("Objects/body.lwo", deep, str(tmp_path))


def test_missing_pictures_of_an_object_are_found(tmp_path):
    (tmp_path / "Objects").mkdir()
    clip = b"\0\0\0\1STIL" + b"\0\x10" + b"Images/tex.png\0\0"
    body = b"LWO2" + lw_mcp_lwo._chunk(b"CLIP", clip)
    (tmp_path / "Objects" / "body.lwo").write_bytes(b"FORM" + len(body).to_bytes(4, "big") + body)
    scene = str(tmp_path / "Scenes" / "a.lws")
    assert scenefile.missing(scenefile.items(NEW), scene, None) == ["Images/tex.png (picture of Objects/body.lwo)"]
    (tmp_path / "Images").mkdir()
    (tmp_path / "Images" / "tex.png").write_bytes(b"x")
    assert scenefile.missing(scenefile.items(NEW), scene, None) == []


class Layout:
    """Holds a scene as text; loads items at the end of each kind and deletes with children."""

    def __init__(self):
        self.sent, self.picked = [], []
        self.rows = [("AddLight", "20000000", "", "Light", None), ("AddCamera", "30000000", "", "Camera", None)]

    def text(self):
        out = ["LWSC", "8", "FramesPerSecond 24"]
        for word, item_id, rest, name, parent in sorted(self.rows, key=lambda row: row[1][0]):
            out.append(("%s %s %s" % (word, item_id, rest)).strip())
            out += ["%sName %s" % (word[3:], name)] if word in ("AddLight", "AddCamera") else []
            out += ["ParentItem " + parent] if parent else []
        return "\n".join(out) + "\n"

    def _send_command(self, command, args=()):
        self.sent.append(command)
        if command != "LoadElementsFromScene":
            return
        with open(args[1]) as handle:
            text = handle.read()
        self.source, lines, ids = args[1], text.splitlines(), {}
        found = [item for item in scenefile.items(text) if scenefile.KINDS[item["kind"]] & args[0]]
        for item in found:
            taken = [int(row[1], 16) for row in self.rows if row[1][0] == item["id"][0]]
            ids[item["id"]] = "%08X" % (max(taken) + 1 if taken else int(item["id"][0]) << 28)
            word, _, rest = lines[item["lines"][0]].partition(item["id"])
            self.rows.append((word.strip(), ids[item["id"]], rest.strip(), item["name"], item["parent"]))
        self.rows = [row[:4] + (ids.get(row[4], row[4]) if row[1] in ids.values() else row[4],) for row in self.rows]

    def AutoConfirm(self, on):
        pass

    def SelectItem(self, item_id):
        self.picked = [item_id]

    def AddToSelection(self, item_id):
        self.picked.append(item_id)

    def ClearSelected(self):
        gone = set(self.picked)
        while any(row[4] in gone and row[1] not in gone for row in self.rows):
            gone |= {row[1] for row in self.rows if row[4] in gone}
        self.rows = [row for row in self.rows if row[1] not in gone]


@pytest.fixture
def lw(server, monkeypatch):
    layout = Layout()
    layout.titles = []
    monkeypatch.setattr(server, "_layout", lambda: layout)
    monkeypatch.setattr(server.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(server, "_host_is_local", lambda: True)
    monkeypatch.setattr(server, "_content_directory", lambda: None)
    monkeypatch.setattr(server, "_scene_text", lambda: (layout.text(), None))
    monkeypatch.setattr(server, "_hierarchy_rows", lambda: layout.rows)
    monkeypatch.setattr(server.lw_mcp_fx, "window_titles", lambda: layout.titles)
    return layout


@pytest.fixture
def project(tmp_path):
    for folder in ("Objects", "Scenes"):
        (tmp_path / folder).mkdir()
    (tmp_path / "Objects" / "body.lwo").write_bytes(b"x")
    path = tmp_path / "Scenes" / "new.lws"
    path.write_text(NEW)
    return path


def names(layout):
    return [row[3] for row in layout.rows]


def test_everything_is_loaded_from_the_file_itself(server, lw, project):
    out = json.loads(server.lw_load_from_scene(str(project)))["result"]
    assert len(out["loaded"]) == 7 and lw.source == str(project)
    assert "30 frames per second, this one at 24" in out["warning"]


def test_items_without_files_come_from_a_trimmed_copy(server, lw, project):
    out = json.loads(server.lw_load_from_scene(str(project), items=["Lamp"]))["result"]
    assert names(lw) == ["Light", "Camera", "spare", "Lamp"] and out["brought_along"] == ["spare"]
    assert lw.source != str(project) and not os.path.exists(lw.source)


def test_picked_objects_come_from_the_file_and_the_rest_goes_again(server, lw, project):
    out = json.loads(server.lw_load_from_scene(str(project), items=["10000001"]))["result"]
    assert lw.source == str(project)
    assert names(lw) == ["Light", "Camera", "body", "body", "rig"]
    assert sorted(out["brought_along"]) == ["body", "rig"]


@pytest.mark.parametrize("arguments, reason", [
    ({"items": ["body"]}, "2 items are named body"), ({"items": ["nobody"]}, "no item named"),
    ({"kinds": ["bones"]}, "kinds are"), ({"items": []}, "nothing to load")])
def test_unclear_requests_load_nothing(server, lw, project, arguments, reason):
    assert reason in json.loads(server.lw_load_from_scene(str(project), **arguments))["error"]
    assert lw.sent == []


def test_what_layout_would_ask_about_is_refused(server, lw, project):
    old = project.parent / "old.lws"
    old.write_text(OLD)
    assert "older LightWave" in json.loads(server.lw_load_from_scene(str(old)))["error"]
    os.remove(str(project.parent.parent / "Objects" / "body.lwo"))
    assert json.loads(server.lw_load_from_scene(str(project)))["missing"] == ["Objects/body.lwo"]
    assert lw.sent == []


def test_an_unexpected_question_is_reported(server, lw, project):
    lw.titles = ["File Not Found"]
    assert "Click No to All" in json.loads(server.lw_load_from_scene(str(project)))["error"]


def test_other_files_are_refused(server, lw, tmp_path):
    other = tmp_path / "notes.txt"
    other.write_text("hello")
    assert "not a LightWave scene" in json.loads(server.lw_get_scene_file_items(str(other)))["error"]
    assert "absolute" in json.loads(server.lw_get_scene_file_items("a.lws"))["error"]


def test_listing_a_scene(server, lw, project):
    out = json.loads(server.lw_get_scene_file_items(str(project)))["result"]
    assert out["missing"] == []
    assert out["items"][1] == {"id": "10000001", "name": "body", "kind": "object", "layer": 2,
                               "parent": "10000000 body"}


def test_clearing_objects_when_there_are_none_sends_nothing(server, lw, monkeypatch):
    monkeypatch.setattr(server, "_hierarchy_rows", lambda: [{"name": "Light", "type": "LIGHT"}])
    assert json.loads(server.lw_clear_items("objects"))["result"] == {"sent": None, "removed": []}
    assert lw.sent == []
