"""FX shapes in lw_snapshot and lw_preview_animation (PLAN.md "FX shapes in
snapshots"): the point cache, the scene rewrite that uses it, and reading the
shapes from Layout, with Layout and the renderer replaced."""
import json
import os
import struct

import pytest

import lw_mcp_lwo as lwo
import lw_mcp_snapshot as snapshot
import test_snapshot_tool
from test_snapshot_tool import SCENE, flow  # noqa: F401

CLOTH = "\n".join([
    "LoadObjectLayer 1 10000000 Objects/two words.lwo",
    "Plugin MeshDeformerHandler 2 _Bones", "EndPlugin",
    "Plugin MeshDeformerHandler 4 _NodalDisplacement", "nodes", "EndPlugin", "PluginEnabled 0",
    "Plugin MeshModifierHandler 3 _Subdivision", "EndPlugin",
    "Plugin DisplacementHandler 7 FX_MotionDrive", "ver 3", "EndPlugin",
    "Plugin DisplacementHandler 8 LW_Deform::Bend", "bend", "EndPlugin",
    "PluginUserDescLn my bend"])
DRAPED = SCENE.replace("LoadObjectLayer 1 10000000 Objects/two words.lwo", CLOTH)


def mesh(count, layer=0, height=0.0):
    points = b"".join(struct.pack(">fff", n, height, 0) for n in range(count))
    body = b"LWO2"
    for tag, data in ((b"LAYR", struct.pack(">HH", layer, 0) + b"\0" * 14), (b"PNTS", points)):
        body += tag + struct.pack(">I", len(data)) + data
    return b"FORM" + struct.pack(">I", len(body)) + body


def after(lines, start):
    """What follows the plug-in block that starts with `start`."""
    return lines[lines.index("EndPlugin", lines.index(start)) + 1]


def test_the_cache_holds_times_then_points():
    data = snapshot.point_cache([0.0, 0.5], [[(1, 2, 3)], [(4, 5, 6)]])
    assert struct.unpack(">ii2f6f", data) == (2, 1, 0.0, 0.5, 1, 2, 3, 4, 5, 6)


def test_layers_are_counted_apart():
    assert lwo.layer_sizes(mesh(3)) == {1: 3}
    assert lwo.layer_sizes(mesh(5, layer=2)) == {3: 5}


def test_the_cache_replaces_the_fx_and_nothing_else_deforms_the_item(server):
    blocks = server._parse_scene_plugins(DRAPED)
    line = next(block["first_line"] for block in blocks if block["name"] == "FX_MotionDrive")
    lines = snapshot.use_point_caches(DRAPED, blocks, {("10000000", line): "C:\\tmp\\a.mdd"},
                                      {}).split("\n")
    assert "Plugin DisplacementHandler 7 MD_Plug" in lines and '    "C:/tmp/a.mdd"' in lines
    assert not [entry for entry in lines if "FX_MotionDrive" in entry or entry == "ver 3"]
    assert after(lines, "Plugin DisplacementHandler 7 MD_Plug") != "PluginEnabled 0"
    for name in ("MeshDeformerHandler 2 _Bones", "MeshDeformerHandler 4 _NodalDisplacement",
                 "DisplacementHandler 8 LW_Deform::Bend"):
        assert after(lines, "Plugin " + name) == "PluginEnabled 0"
    assert after(lines, "Plugin MeshModifierHandler 3 _Subdivision") != "PluginEnabled 0"
    assert lines.count("PluginEnabled 0") == 3 and "PluginUserDescLn my bend" in lines
    # Everything about other items is as it was.
    assert "\n".join(lines).endswith(SCENE[SCENE.index("LoadObjectLayer 2"):])


def test_mesh_plugins_after_the_bones_belong_to_the_object(server):
    text = "\n".join([
        "LoadObjectLayer 1 10000000 Objects/a.lwo", "AddBone 40000000",
        "Plugin ItemMotionHandler 1 LW_Follower", "x", "EndPlugin", "AddBone 40010000",
        "Plugin DisplacementHandler 7 FX_Distortion", "ver 4", "EndPlugin",
        "Plugin CustomObjHandler 1 FX_Collision", "format 2", "EndPlugin",
        "AddLight 20000000", "Plugin ItemMotionHandler 1 LW_Follower", "x", "EndPlugin"])
    assert [block["item_id"] for block in server._parse_scene_plugins(text)] == [
        "40000000", "10000000", "10000000", "20000000"]


def test_only_that_item_loads_the_exported_mesh(server):
    text = snapshot.use_point_caches(DRAPED, server._parse_scene_plugins(DRAPED), {},
                                     {"10000000": (1, "C:\\tmp\\shape.lwo")})
    assert "LoadObjectLayer 1 10000000 C:/tmp/shape.lwo" in text
    assert "LoadObjectLayer 2 10000001 Objects/two words.lwo" in text


@pytest.fixture
def draped(server, flow, fake_query, monkeypatch):  # noqa: F811
    """A scene with a cloth; `sizes` is how many points Layout exports per
    frame, `size` how many the object has."""
    flow.size, flow.sizes, flow.caches = 4, {}, []
    monkeypatch.setattr(test_snapshot_tool, "SCENE", DRAPED)
    fake_query.replies["get_scene_timing"] = {"result": {
        "first_frame": 0, "last_frame": 20, "frame": 12, "fps": 30.0, "frame_step": 1}}
    write, run = server._write_file, server.subprocess.run
    layout = server._layout

    class Layout(layout):
        at = None

        def GoToFrame(self, frame):
            type(self).at = frame
            flow.calls.append(("GoToFrame", frame))

        def SaveTransformed(self, path):
            flow.calls.append(("SaveTransformed", self.at))
            count = flow.sizes.get(self.at, flow.size)
            if count is not None:
                with open(path, "wb") as handle:
                    handle.write(mesh(count, height=self.at))

    def write_object(path, overwrite, action):
        report = write(path, overwrite, action)
        if path.endswith(".lwo"):
            with open(path, "wb") as handle:
                handle.write(mesh(4))
        return report

    def render(command, **kwargs):
        folder = os.path.dirname(command[4])
        for name in sorted(os.listdir(folder)):
            if name.endswith(".mdd"):
                with open(os.path.join(folder, name), "rb") as handle:
                    flow.caches.append(handle.read())
        return run(command, **kwargs)

    monkeypatch.setattr(server, "_layout", Layout)
    monkeypatch.setattr(server, "_write_file", write_object)
    monkeypatch.setattr(server.subprocess, "run", render)
    return flow


def test_the_cloth_is_drawn_in_layouts_shape(server, draped):
    info = json.loads(server.lw_snapshot(frame=5)[0])["result"]
    assert info["fx_shapes"] and "not_shown" not in info
    scene = draped.runs[0][1]
    assert "MD_Plug" in scene and "FX_MotionDrive" not in scene
    frames, points, when = struct.unpack_from(">iif", draped.caches[0])
    assert (frames, points) == (1, 4) and when == pytest.approx(5 / 30)
    assert struct.unpack_from(">3f", draped.caches[0], 12) == (0, 5, 0)


def test_the_playhead_and_selection_are_put_back(server, draped):
    server.lw_snapshot(frame=5)
    assert [call for call in draped.calls if call[0] == "GoToFrame"] == [
        ("GoToFrame", 5), ("GoToFrame", 12)]
    assert draped.calls[-2:] == [("SelectItem", "10000002"), ("AddToSelection", "10000000")]


def test_a_preview_reads_every_frame_it_draws(server, draped, tmp_path):
    server.lw_preview_animation(str(tmp_path / "p.html"), first=0, last=20, step=10)
    assert [call[1] for call in draped.calls if call[0] == "SaveTransformed"] == [0, 10, 20]
    assert struct.unpack_from(">ii3f", draped.caches[0]) == (
        3, 4, 0.0, pytest.approx(10 / 30), pytest.approx(20 / 30))


def test_a_subdivided_cloth_loads_the_mesh_layout_exports(server, draped):
    draped.size = 9
    info = json.loads(server.lw_snapshot()[0])["result"]
    assert info["fx_shapes"] and "not_shown" not in info
    line = next(line for line in draped.runs[0][1].split("\n")
                if line.startswith("LoadObjectLayer 1 10000000"))
    assert line.endswith("shape_0_12.lwo")


def test_a_changing_number_of_points_is_reported(server, draped, tmp_path):
    draped.sizes = {10: 5}
    info = json.loads(server.lw_preview_animation(str(tmp_path / "p.html"), first=0, last=20,
                                                  step=10)[0])["result"]
    assert "changing number" in info["not_shown"] and "fx_shapes" not in info
    assert "FX_MotionDrive" in draped.runs[0][1]


def test_layout_not_answering_stops_it(server, draped, monkeypatch):
    draped.size = None
    monkeypatch.setattr(server, "_SHAPE_SECONDS", 0)
    assert "dialog may be open" in json.loads(server.lw_snapshot())["error"]
    assert draped.runs == [] and ("GoToFrame", 12) in draped.calls


def test_a_scene_without_fx_moves_nothing(server, flow):  # noqa: F811
    info = json.loads(server.lw_snapshot()[0])["result"]
    assert "fx_shapes" not in info and "not_shown" not in info
    assert not [call for call in flow.calls if call[0] in ("GoToFrame", "SaveTransformed")]
