"""lw_compare_image (PLAN.md "Comparing with a picture"): reading pictures
through Windows, the outlines and numbers, and the tool with the renderer
replaced."""
import asyncio
import base64
import json
import os
import struct
import sys

import pytest

import lw_mcp_compare as compare
import lw_mcp_snapshot as snapshot

windows = pytest.mark.skipif(sys.platform != "win32", reason="Windows decodes the pictures")
RED, GREEN, BLUE, WHITE = b"\xff\0\0", b"\0\xff\0", b"\0\0\xff", b"\xff" * 3


def boxed(width, height, left, top, right, bottom, inside=230, outside=20):
    """A light box on a dark ground."""
    return [b"".join(bytes([inside if left <= x < right and top <= y < bottom else outside]) * 3
                     for x in range(width)) for y in range(height)]


def tiff(rows, orientation):
    width, height, data = len(rows[0]) // 3, len(rows), b"".join(rows)
    tags = [(256, 3, 1, width), (257, 3, 1, height), (258, 3, 3, 8), (259, 3, 1, 1), (262, 3, 1, 2),
            (273, 4, 1, 0), (274, 3, 1, orientation), (277, 3, 1, 3), (278, 3, 1, height),
            (279, 4, 1, len(data)), (284, 3, 1, 1)]
    after = 8 + 2 + 12 * len(tags) + 4
    out = struct.pack("<2sHIH", b"II", 42, 8, len(tags))
    for tag, kind, count, value in tags:
        value = {258: after, 273: after + 6}.get(tag, value)
        short = kind == 3 and count == 1
        out += struct.pack("<HHI", tag, kind, count) + struct.pack("<HH" if short else "<I", *(
            (value, 0) if short else (value,)))
    return out + b"\0" * 4 + struct.pack("<HHH", 8, 8, 8) + data


def quarters(rows):
    """The color in the middle of each quarter: top left, top right, below."""
    width, height = len(rows[0]) // 3, len(rows)
    return [rows[height * j // 4][width * i // 4 * 3:width * i // 4 * 3 + 3]
            for j in (1, 3) for i in (1, 3)]


FOUR = [RED * 20 + GREEN * 20] * 10 + [BLUE * 20 + WHITE * 20] * 10


@windows
@pytest.mark.parametrize("orientation,size,colors", [
    (1, (40, 20), [RED, GREEN, BLUE, WHITE]),
    (4, (40, 20), [BLUE, WHITE, RED, GREEN]),
    (5, (20, 40), [RED, BLUE, GREEN, WHITE]),
    (6, (20, 40), [BLUE, RED, WHITE, GREEN]),
    (8, (20, 40), [GREEN, WHITE, RED, BLUE]),
])
def test_a_photo_is_turned_the_way_it_is_shown(tmp_path, orientation, size, colors):
    path = tmp_path / "it's a $photo.tif"
    path.write_bytes(tiff(FOUR, orientation))
    rows, full, why = compare.read_picture(str(path), str(tmp_path), size=40)
    assert why is None and full == size
    assert (len(rows[0]) // 3, len(rows)) == size and quarters(rows) == colors


@windows
def test_a_picture_is_scaled_to_the_size_asked_for(tmp_path):
    path = tmp_path / "a.png"
    path.write_bytes(compare.png([b"\0\0\0\xff\xff\xff" * 150] * 200))
    rows, full, _ = compare.read_picture(str(path), str(tmp_path), width=37, height=53)
    assert full == (300, 200) and len(rows) == 53 and {len(row) for row in rows} == {37 * 3}
    # Fine stripes become grey; picking single pixels would leave black or white.
    assert all(90 < value < 165 for row in rows for value in row)


@windows
def test_a_file_that_is_no_picture(tmp_path):
    path = tmp_path / "a.jpg"
    path.write_text("hello")
    assert "cannot read" in compare.read_picture(str(path), str(tmp_path), size=64)[2]


def test_transparent_parts_become_grey():
    assert compare._rows(bytes([10, 20, 30, 255, 10, 20, 30, 0]), 2, 1, 2, 1) == [
        bytes([30, 20, 10, 128, 128, 128])]


def test_outlines_follow_the_edge_of_a_shape():
    bits = compare.outlines(compare.grey(boxed(60, 40, 20, 10, 40, 30)))
    assert bits[20].bit_count() <= 4
    found = [x for x in range(60) if bits[20] >> x & 1]
    assert min(found) in (19, 20) and max(found) in (39, 40)
    assert not any(compare.outlines(compare.grey(boxed(60, 40, 0, 0, 0, 0))))


def test_the_score_is_100_for_the_same_and_near_0_by_chance():
    def score(shift):
        one, two = boxed(120, 90, 30, 20, 70, 60), boxed(120, 90, 30 + shift, 20, 70 + shift, 60)
        return compare.measure(one, two)[0]["outlines"]["of_picture_met_by_scene"]

    assert score(0) == 100 and 20 < score(10) < 80
    everywhere = [(1 << 40) - 1] * 40
    assert compare.agreement([1] * 40, everywhere, 40, 1) is None
    assert compare.agreement([0] * 40, [1] * 40, 40, 1) is None
    # Lines all over meet half of anything; that counts for nothing.
    stripes = [sum(1 << x for x in range(0, 40, 2))] * 40
    assert compare.agreement([(1 << 40) - 1] * 40, stripes, 40, 0) == 0


def test_brightness_is_told_part_by_part():
    numbers, _ = compare.measure(boxed(90, 90, 60, 0, 90, 30, 255, 0), boxed(90, 90, 0, 0, 0, 0))
    assert numbers["picture"]["brightness"] == [[0, 0, 100], [0, 0, 0], [0, 0, 0]]
    assert numbers["scene"]["average_color"] == "#141414"


def test_the_sheet_has_four_parts():
    one, two = boxed(30, 20, 5, 5, 15, 15), boxed(30, 20, 5, 5, 15, 15, 100)
    rows = compare.sheet(one, two, compare.measure(one, two)[1])
    assert len(rows) == 44 and {len(row) for row in rows} == {64 * 3}
    assert rows[10][10 * 3] == 230 and rows[10][44 * 3] == 100 and rows[34][10 * 3] == 165
    assert b"\xff\xff\xff" in rows[34][34 * 3:]


def test_the_scene_is_rendered_in_the_pictures_shape():
    from test_snapshot_tool import SCENE
    text, info, _ = snapshot.edit_scene(SCENE, "out", 300, height=400)
    assert text.count("FrameSize 300 400") == 2
    assert info["height"] == 400 and info["camera_size"] == [1920, 1080]
    assert "camera_size" not in snapshot.edit_scene(SCENE, "out", 300)[1]


@pytest.fixture
def scene(server, monkeypatch, tmp_path):
    """A picture on disk and a renderer that returns what `state` holds."""
    image = tmp_path / "image.png"
    image.write_bytes(compare.png(boxed(60, 80, 20, 20, 40, 60)))
    state = {"image": str(image), "calls": []}

    def render(folder, renderer, content, *args):
        state["calls"].append(args)
        path = os.path.join(folder, "snap_007.png")
        with open(path, "wb") as handle:
            handle.write(compare.png(boxed(args[2], args[6], 20, 20, 40, 60)))
        return {7: path}, {"camera": "Camera", "width": args[2], "height": args[6],
                           "seconds": 1.0, "camera_size": [640, 480]}, None

    monkeypatch.setattr(server, "_host_is_local", lambda: True)
    monkeypatch.setattr(server, "_render_copy", render)
    monkeypatch.setattr(server, "_with_renderer",
                        lambda width, timeout, action: action(str(tmp_path), "lwsn", "D:/project"))
    return state


@windows
def test_the_scene_beside_the_picture(server, scene, tmp_path):
    saved = tmp_path / "sheet.png"
    result = asyncio.run(server.mcp.call_tool("lw_compare_image", {
        "image": scene["image"], "size": 80, "frame": 7, "quick": True, "save_as": str(saved)}))
    content = getattr(result, "content", result)
    info = json.loads(content[0].text)["result"]
    assert scene["calls"] == [((7, 7, 1), None, 60, 180, None, True, 80)]
    assert info["outlines"]["of_picture_met_by_scene"] == 100 and info["frame"] == 7
    assert info["image_size"] == [60, 80] and "camera_size" not in info
    assert "set it to 360 x 480" in info["shape_note"]
    assert base64.b64decode(content[1].data) == saved.read_bytes()
    assert "already exists" in json.loads(server.lw_compare_image(
        scene["image"], save_as=str(saved)))["error"]


@windows
def test_a_finished_render_needs_no_layout(server, scene, tmp_path):
    other = tmp_path / "render.png"
    other.write_bytes(compare.png(boxed(120, 160, 40, 40, 80, 120)))
    info = json.loads(server.lw_compare_image(scene["image"], render=str(other), size=80)[0])["result"]
    assert scene["calls"] == [] and "shape_note" not in info
    assert info["outlines"]["of_scene_met_by_picture"] >= 95
    other.write_bytes(compare.png(boxed(160, 80, 40, 40, 80, 60)))
    info = json.loads(server.lw_compare_image(scene["image"], render=str(other), size=80)[0])["result"]
    assert "stretched from 160 x 80" in info["shape_note"]


@pytest.mark.parametrize("kwargs,why", [
    ({"image": "image.png"}, "absolute"), ({"image": None}, "absolute"),
    ({"image": "C:/nowhere/a.png"}, "no such file"), ({"render": "C:/nowhere/a.png"}, "no such file"),
    ({"size": 20}, "size"), ({"size": True}, "size"), ({"save_as": "C:/a.jpg"}, ".png"),
    ({"only": []}, "object"), ({"frame": 3, "render": "image"}, "leave them out"),
])
def test_bad_arguments_render_nothing(server, scene, kwargs, why):
    if kwargs.get("render") == "image":
        kwargs = dict(kwargs, render=scene["image"])
    out = json.loads(server.lw_compare_image(**dict({"image": scene["image"]}, **kwargs)))
    assert why in out["error"] and scene["calls"] == []
