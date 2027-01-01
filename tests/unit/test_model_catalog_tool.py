"""The model catalog (PLAN.md "Model catalog"): what is read from object files,
the scene its pictures are made with, and the three tools with the renderer
replaced."""
import asyncio
import json
import os
import struct
import subprocess

import pytest

import lw_mcp_catalog as catalog
import lw_mcp_compare as compare


def chunk(tag, data):
    return tag + struct.pack(">I", len(data)) + data + b"\0" * (len(data) % 2)


def name(text):
    data = text.encode() + b"\0"
    return data + b"\0" * (len(data) % 2)


def lwo(layers, images=(), surface="Skin", new=True):
    """layers: (name, flags, pivot, parent number from 0 or None, box centre, half size)."""
    body = b"LWO3" if new else b"LWO2"
    body += chunk(b"TAGS", name(surface))
    for count, (title, flags, pivot, parent, center, half) in enumerate(layers):
        body += chunk(b"LAYR", struct.pack(">HHfff", count, flags, *pivot) + name(title)
                      + (struct.pack(">H", parent) if parent is not None else b""))
        if half is None:
            continue
        corners = [tuple(c + s * half for c, s in zip(center, signs)) for signs in
                   ((-1, -1, -1), (1, -1, -1), (1, 1, 1), (-1, 1, 1))]
        body += chunk(b"PNTS", b"".join(struct.pack(">fff", *corner) for corner in corners))
        body += chunk(b"VMAP", b"TXUV\0\2" + name("Map") + struct.pack(">Hff", 0, 0, 0))
        body += chunk(b"POLS", b"FACE" + struct.pack(">HHHHH", 4, 0, 1, 2, 3)
                      + struct.pack(">HHHH", 3, 0, 1, 2))
        body += chunk(b"PTAG", b"SURF" + struct.pack(">HHHH", 0, 0, 1, 0))
    for image in images:
        data = image.encode() + b"\0"
        body += chunk(b"CLIP", struct.pack(">I", 1) + b"STIL" + struct.pack(">H", len(name(image)))
                      + name(image)) if not new else chunk(
            b"FORM", b"CLIP" + struct.pack(">I", 1) + b"FORM" + struct.pack(">I", 12 + len(data))
            + b"STIL" + struct.pack(">II", 4 + len(data), len(data)) + data)
    body += chunk(b"SURF", name(surface) + name("")) if not new else chunk(
        b"FORM", b"SURF" + b"NAME" + struct.pack(">I", len(name(surface))) + name(surface))
    return b"FORM" + struct.pack(">I", len(body)) + body


ROBOT = [("body", 0, (0, 1, 0), None, (0, 1, 0), .5),
         ("left arm", 0, (-1, 1.5, 0), 0, (-1, 1, 0), .25),
         ("Right Arm", 0, (1, 1.5, 0), 0, (1, 1, 0), .25),
         ("rough", 1, (0, 0, 0), None, (9, 9, 9), 1), ("empty", 0, (0, 0, 0), None, None, None)]
BOX = [("", 0, (0, 0, 0), None, (0, 0, 0), .5)]


@pytest.fixture
def project(tmp_path):
    """A project of a few objects, all saved at known times."""
    root = tmp_path / "Work" / "Robot"
    files = {"objects/robot.lwo": lwo(ROBOT, ["Robot/maps/skin.png", "Robot/maps/gone.png"]),
             "objects/blue robot.lwo": lwo(ROBOT, surface="Blue"),
             "objects/parts/head_v001.lwo": lwo(BOX), "objects/parts/head_v002.lwo": lwo(BOX),
             "objects/parts/head.lwo": lwo(BOX), "objects/parts/Lamp.LWO": lwo(BOX, new=False),
             "objects/broken.lwo": b"not an object", "maps/skin.png": b"x"}
    for count, (path, data) in enumerate(files.items()):
        target = root / path
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(data)
        os.utime(target, (1000 + count, 1000 + count))
    os.utime(root / "objects/parts/head_v002.lwo", (5000, 5000))
    return root


def test_what_a_file_tells(tmp_path):
    path = tmp_path / "a.lwo"
    path.write_bytes(lwo(ROBOT, ["a.png"]))
    entry = catalog.read(str(path))
    assert entry["points"] == 16 and entry["polygons"] == 8
    assert entry["surfaces"] == ["Skin"] and entry["uv_maps"] == ["Map"] and entry["images"] == ["a.png"]
    arm, rough, empty = entry["layers"][1], entry["layers"][3], entry["layers"][4]
    assert arm == {"number": 2, "name": "left arm", "parent": 1, "pivot": [-1, 1.5, 0], "points": 4,
                   "polygons": 2, "size": [.5, .5, .5], "center": [-1, 1, 0]}
    assert rough["hidden"] and "hidden" not in arm and "size" not in empty
    assert entry["size"] == [11.25, 9.5, 10.5]


def test_polygon_numbers_past_65279_take_more_room():
    assert catalog._tagged(4 * 10) == 10
    assert catalog._tagged(4 * 0xFF00 + 6 * 5) == 0xFF00 + 5


def layers(**centers):
    return [{"name": title.replace("_", " "), "center": center} for title, center in centers.items()]


@pytest.mark.parametrize("parts,facing", [
    (layers(Left_arm=(-1, 0, 0), right_arm=(1, 0, 0)), "+Z"),
    (layers(Left_arm=(1, 0, 0), right_arm=(-1, 0, 0)), "-Z"),
    (layers(front_skirt=(0, 0, -1), Rear=(0, 0, 1)), "-Z"),
    (layers(front=(0, 0, -1), back=(0, 0, 1), left=(-1, 0, 0), right=(1, 0, 0)), None),
    (layers(leftover=(-1, 0, 0), bright=(1, 0, 0)), None),
    (layers(left=(-1, 0, 0)), None),
])
def test_the_side_it_faces_is_told_by_its_parts(parts, facing):
    found = catalog.faces(parts)
    assert (found[0] if found else None) == facing


def test_facing_is_shared_when_all_who_know_agree():
    def entries(*known):
        return {str(n): dict({"size": [1, 1, 1]}, **({"faces": way, "faces_because": "x"} if way else {}))
                for n, way in enumerate(known)}
    for known, expected in ((("+Z", "+Z", "+Z", None), "+Z"), (("+Z", "+Z", None), None),
                            (("+Z", "+Z", "-Z", None), None)):
        found = entries(*known)
        catalog.share_facing(found)
        assert found[str(len(known) - 1)].get("faces") == expected


def test_the_catalog_of_a_project(project):
    found = {}
    counts = catalog.update(found, str(project))
    assert counts["read"] == 6 and list(counts["unreadable"]) == ["objects/broken.lwo"]
    robot = found["objects"]["objects/robot.lwo"]
    assert robot["content_directory"] == str(project.parent).replace("\\", "/")
    assert robot["missing_images"] == ["Robot/maps/gone.png"]
    assert robot["same_shape_as"] == ["objects/blue robot.lwo"]
    # The one saved last is current, whatever its number.
    assert found["objects"]["objects/parts/head_v002.lwo"]["older_versions"] == 2
    assert found["objects"]["objects/parts/head.lwo"]["older_version_of"] == "objects/parts/head_v002.lwo"
    assert "same_shape_as" not in found["objects"]["objects/parts/head.lwo"]
    found["notes"]["objects/robot.lwo"] = {"title": "Hero", "faces": "-Z"}
    os.remove(project / "objects/blue robot.lwo")
    (project / "objects/parts/Lamp.LWO").write_bytes(lwo(ROBOT))
    counts = catalog.update(found, str(project))
    assert (counts["read"], counts["unchanged"], counts["gone"]) == (1, 4, 1)
    assert "same_shape_as" in found["objects"]["objects/robot.lwo"]
    assert found["objects"]["objects/robot.lwo"]["faces"] == "-Z"


def test_the_camera_sees_the_front_and_fits_the_model():
    box = ([-1, 0, -2], [1, 4, 2])
    x, y, z, heading, pitch = catalog.camera_place(box, 0, 0, "-Z")
    assert (round(x, 6), y, pitch) == (0, 2, 0) and z < -2
    # The near face's top edge is at 92 % of half the picture.
    assert round(2 * catalog._ZOOM / (-2 - z), 3) == .92
    assert catalog.camera_place(box, 0, 0, "+Z")[2] == pytest.approx(-z)
    assert catalog.camera_place(box, 0, 89.9, "-Z")[1] > 4


def test_the_picture_scene_shows_visible_layers_where_they_were_modelled(tmp_path):
    path = tmp_path / "a.lwo"
    path.write_bytes(lwo(ROBOT))
    text = catalog.picture_scene("D:/a b/a.lwo", catalog.read(str(path)), "C:/out", 64)
    assert [line for line in text.split("\n") if line.startswith("LoadObjectLayer")] == [
        "LoadObjectLayer %d 1%07x D:/a b/a.lwo" % (n + 1, n) for n in range(3)]
    arm = text.split("LoadObjectLayer 2 ")[1].split("LoadObjectLayer")[0]
    assert "Key -1.000000 0" in arm and "Key 1.500000 0" in arm and "PivotPosition -1 1.5 0" in arm
    assert "}\nEndAttribute\nLoadObjectLayer" in text       # or the objects are never read
    assert "FrameSize 64 64" in text and '"C:/out"' in text


def test_words_in_notes_and_names_come_first(project):
    found = {}
    catalog.update(found, str(project))
    found["notes"]["objects/parts/Lamp.LWO"] = {"tags": ["arm"]}
    assert catalog.search(found, "ARM") == ["objects/parts/Lamp.LWO", "objects/blue robot.lwo",
                                            "objects/robot.lwo"]
    assert catalog.search(found, "robot skin left") == ["objects/robot.lwo"]
    assert catalog.search(found, "head_v001") == []
    assert catalog.search(found, "head_v001", older=True) == ["objects/parts/head_v001.lwo"]


@pytest.fixture
def tools(server, monkeypatch, tmp_path, project):
    """The tools, with rendering replaced; `drawn` lists what was rendered."""
    drawn = []

    def render(path, entry, target, renderer, content, size=256, timeout=120):
        drawn.append((os.path.basename(path), content))
        if "Lamp" in path:
            return "too dark"
        with open(target, "wb") as handle:
            handle.write(compare.png([b"\x10\x20\x30" * 8] * 2))

    monkeypatch.setattr(server, "_host_is_local", lambda: True)
    monkeypatch.setattr(catalog, "render", render)
    monkeypatch.setattr(server.lw_mcp_snapshot, "find_renderer", lambda: (("lwsn", "cfg", []), None))
    return {"drawn": drawn, "folder": str(project), "catalog": str(tmp_path / "cat")}


def reply(text):
    return json.loads(text[0] if isinstance(text, list) else text)


def test_making_and_remaking_a_catalog(server, tools):
    result = reply(server.lw_catalog_objects(tools["folder"], tools["catalog"]))["result"]
    assert result["objects"] == 6 and result["older_versions"] == 2 and result["pictures_made"] == 3
    assert result["pictures_failed"] == {"objects/parts/Lamp.LWO": "too dark"}
    assert result["pictures_left"] == 0 and result["with_missing_images"] == ["objects/robot.lwo"]
    assert sorted(each for each, _ in tools["drawn"]) == ["Lamp.LWO", "blue robot.lwo", "head_v002.lwo",
                                                          "robot.lwo"]
    assert set(os.listdir(tools["catalog"])) == {"catalog.json", "index.html", "pictures"}
    tools["drawn"].clear()
    reply(server.lw_note_in_catalog(tools["catalog"], "objects\\robot.lwo", title="</script>Hero",
                                    faces="-Z"))
    result = reply(server.lw_catalog_objects(tools["folder"], tools["catalog"]))["result"]
    # Only the one turned round is drawn again, and the one that failed.
    assert sorted(each for each, _ in tools["drawn"]) == ["Lamp.LWO", "robot.lwo"]
    assert result["unchanged"] == 6 and "read" not in result
    with open(os.path.join(tools["catalog"], "index.html"), encoding="utf-8") as handle:
        page = handle.read()
    assert page.count("</script>") == 1 and "Hero" in page


def test_time_running_out_leaves_the_rest_for_the_next_call(server, tools, monkeypatch):
    clock = iter([0] + [5, 20] + [99] * 50)
    monkeypatch.setattr(catalog.time, "monotonic", lambda: next(clock))
    result = reply(server.lw_catalog_objects(tools["folder"], tools["catalog"], seconds=10))["result"]
    assert result["pictures_left"] == 3 and len(tools["drawn"]) == 1


def test_looking_up_and_noting(server, tools):
    server.lw_catalog_objects(tools["folder"], tools["catalog"])
    where = tools["catalog"]
    answer = asyncio.run(server.mcp.call_tool("lw_find_in_catalog", {
        "catalog": where, "object": "objects/robot.lwo"}))
    content = getattr(answer, "content", answer)
    shown = json.loads(content[0].text)["result"]
    assert shown["file"].endswith("Work/Robot/objects/robot.lwo") and os.path.isfile(shown["file"])
    assert content[1].type == "image" and "shape" not in shown
    note = reply(server.lw_note_in_catalog(where, "objects/robot.lwo", note="use this one", tags=["hero"]))
    assert note["result"]["notes"] == {"note": "use this one", "tags": ["hero"]}
    rows = reply(server.lw_find_in_catalog(where, "hero"))["result"]
    assert rows["found"] == 1 and rows["objects"][0]["note"] == "use this one"
    assert reply(server.lw_note_in_catalog(where, "objects/robot.lwo", note="", tags=[]))["result"]["notes"] == {}
    assert reply(server.lw_find_in_catalog(where, limit=2))["result"]["found"] == 4
    assert reply(server.lw_find_in_catalog(where, object="x/Robot.lwo"))["similar"][0].endswith("robot.lwo")


def test_what_is_refused(server, tools, tmp_path):
    def refused(**changes):
        return reply(server.lw_catalog_objects(**dict(
            {"folder": tools["folder"], "catalog": tools["catalog"]}, **changes)))["error"]

    assert "outside" in refused(catalog=os.path.join(tools["folder"], "cat"))
    assert "outside" in refused(catalog=tools["folder"])
    assert "not exist" in refused(folder=str(tmp_path / "nowhere"))
    assert "absolute" in refused(catalog="cat") and "seconds" in refused(seconds=1)
    (tmp_path / "full").mkdir()
    (tmp_path / "full" / "mine.txt").write_text("x")
    assert "not empty" in refused(catalog=str(tmp_path / "full"))
    (tmp_path / "none").mkdir()
    assert "no object files" in refused(folder=str(tmp_path / "none"))
    assert tools["drawn"] == [] and not os.path.exists(tools["catalog"])
    assert "lw_catalog_objects" in reply(server.lw_find_in_catalog(tools["catalog"]))["error"]
    server.lw_catalog_objects(tools["folder"], tools["catalog"], pictures=False)
    assert tools["drawn"] == []
    assert "that catalog is of" in refused(folder=os.path.join(tools["folder"], "objects"))
    for changes in ({"object": "nope"}, {"faces": "up"}, {"tags": "hero"}):
        assert "error" in reply(server.lw_note_in_catalog(**dict(
            {"catalog": tools["catalog"], "object": "objects/robot.lwo"}, **changes)))


def test_rendering_uses_copies_of_the_configuration(tmp_path, monkeypatch):
    path, config = tmp_path / "a.lwo", tmp_path / "LW2019.CFG"
    path.write_bytes(lwo(BOX))
    config.write_text("x")
    calls = []

    def run(command, **kwargs):
        calls.append(command)
        for frame in range(4):
            with open(os.path.join(kwargs["cwd"], "out", "snap_%03d.png" % frame), "wb") as handle:
                handle.write(b"png")
        return subprocess.CompletedProcess(command, 0, b"")

    monkeypatch.setattr(catalog.subprocess, "run", run)
    monkeypatch.setattr(compare, "read_picture", lambda picture, folder, width, height: (
        [bytes([int(picture[-5])] * 3 * width)] * height, None, None))
    assert catalog.render(str(path), catalog.read(str(path)), str(tmp_path / "a.png"),
                          ("lwsn", str(config), []), "D:/project", size=8) is None
    command = calls[0]
    assert command[0] == "lwsn" and command[3] == "-dD:/project" and command[5:] == ["0", "3", "1"]
    assert os.path.dirname(command[2][2:]) != str(tmp_path) and not os.path.exists(command[4])
    assert (tmp_path / "a.png").read_bytes()[16:24] == struct.pack(">II", 32, 8)
