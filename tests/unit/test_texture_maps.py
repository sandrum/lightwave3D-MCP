"""Materials from texture maps: reading file names, the node graph, and the two tools
(PLAN.md "Material from texture maps")."""
import json
import struct

import pytest

import lw_mcp_compare
import lw_mcp_lwo
import lw_mcp_maps as maps

NAMES = maps.table()
PB, ST = maps.SHADERS


@pytest.mark.parametrize("name, kind, group, tile, green", [
    ("arm-main_ARM_AO.1001.png", "ao", "arm-main_ARM", 1001, None),
    ("frame_Mech Inner_BaseColor.1002.png", "color", "frame_Mech Inner", 1002, None),
    ("plate_Normal_OpenGL.1001.png", "normal", "plate", 1001, "up"),
    ("plate_Normal_DirectX.png", "normal", "plate", None, "down"),
    ("rock_wall_nor_gl_4k.exr", "normal", "rock_wall", None, "up"),
    ("rock_wall_arm_4k.jpg", "orm", "rock_wall", None, None),
    ("Rock029_4K-JPG_NormalDX.jpg", "normal", "Rock029_4K-JPG", None, "down"),
    ("Rock029_4K-JPG_AmbientOcclusion.jpg", "ao", "Rock029_4K-JPG", None, None),
    ("RockBaseColor.png", "color", "Rock", None, None),
    ("wood_Base_Color.png", "color", "wood", None, None),
    ("gun Roughness.png", "roughness", "gun", None, None),
    ("Body_10_Metallic.1001.png", "metallic", "Body_10", 1001, None),
    ("holiday.png", None, "holiday", None, None),
])
def test_file_names(name, kind, group, tile, green):
    assert maps.read_name(name, NAMES) == {"kind": kind, "set": group, "tile": tile,
                                           "green": green}


def test_own_endings_come_first_and_wrong_ones_are_refused():
    own = maps.table({"roughness": "rau", "height": ["Bump", "hoch"]})
    assert maps.read_name("a_Rau.png", own)["kind"] == "roughness"
    assert maps.read_name("a_hoch.png", own)["kind"] == "height"
    for wrong in ({"shine": ["x"]}, {"color": [""]}, {"color": 5}):
        with pytest.raises(ValueError):
            maps.table(wrong)


def test_sets_join_tiles_and_keep_strangers_apart():
    found, other = maps.sets(["t/a_BaseColor.1002.png", "t/a_BaseColor.1001.png", "t/b_AO.png",
                              "t/a_Albedo.png", "t/photo.jpg", "t/readme.txt"])
    assert [one["name"] for one in found] == ["a", "b"]
    assert found[0]["maps"]["color"]["file"] == "t/a_Albedo.png" and other == ["t/photo.jpg"]
    assert found[0]["also"] == ["t/a_BaseColor.1001.png", "t/a_BaseColor.1002.png"]
    found, other = maps.sets(["t/a_BaseColor.1002.png", "t/a_BaseColor.1001.png"])
    assert found[0]["maps"]["color"] == {"file": "t/a_BaseColor.1001.png", "tiles": [1001, 1002],
                                         "green": None} and other == []


@pytest.mark.parametrize("kind, found, words", [
    ("metallic", [([0] * 3, [1] * 3)], "black"), ("metallic", [([0] * 3, [9] * 3)], None),
    ("metallic", [([255] * 3, [255] * 3)], None), ("ao", [([255] * 3, [255] * 3)], "white"),
    ("normal", [([128, 128, 255], [128, 128, 255])], "the same"),
    ("height", [([0] * 3, [0] * 3), ([99] * 3, [99] * 3)], None),
    ("color", [([0] * 3, [0] * 3)], None), ("metallic", [], None),
])
def test_blank_maps(kind, found, words):
    why = maps.blank(kind, found)
    assert why is None if words is None else words in why


def entry(path, tiles=(), green=None):
    return {"file": path, "tiles": list(tiles), "green": green}


def planned(kinds, shader=PB, **options):
    return maps.plan({k: entry("C:/t/%s.png" % k) for k in kinds}, "UV", shader, shader + " (1)",
                     **options)


def test_every_map_feeds_its_input_and_occlusion_darkens_the_color():
    nodes, wires, values, used, unused = planned(
        ["color", "ao", "roughness", "metallic", "normal", "height", "opacity", "emissive"])
    by_input = {wire[:2]: wire[2:] for wire in wires}
    names = {name: "\n".join(data) for _, name, _, data, _ in nodes}
    color, ao = by_input[("Multiply (1)", "A")][0], by_input[("Multiply (1)", "B")][0]
    assert "C:/t/color.png" in names[color] and "C:/t/ao.png" in names[ao]
    assert by_input[(PB + " (1)", "Color")] == ("Multiply (1)", "Result")
    assert by_input[(PB + " (1)", "Roughness")][1] == "Luma"
    assert by_input[(PB + " (1)", "Bump")][1] == "Bump"
    clip = names[by_input[("Surface", "Clip")][0]]
    assert "InvertColor 1" in clip and "opacity" in clip
    assert values == {"Luminous": 1.0} and unused == {} and len(used) == 8
    for kind, name, _, data, _ in nodes:
        text = "\n".join(data)
        if kind in ("Image", "NormalMap"):
            assert 'UV "UV"' in text and "Mapping 5" in text
            assert ("Color_Space_RGB 0 0" in text) == (
                "color.png" not in text and "emissive.png" not in text)


def test_a_packed_map_gives_three_channels_but_own_maps_win():
    _, wires, _, used, _ = planned(["color", "orm"])
    from_packed = {(wire[1], wire[3]) for wire in wires if wire[2] == "Image (1)"}
    assert from_packed == {("Roughness", "Green"), ("Metallic", "Blue"), ("B", "Red")}
    _, wires, _, used, _ = planned(["color", "orm", "roughness"])
    assert used["roughness"] == ["Roughness"] and "Roughness" not in used["orm"]


def test_gloss_is_turned_into_roughness_and_back():
    nodes, wires, *_ = planned(["gloss"])
    assert "InvertColor 1" in nodes[0][3] and wires[0][1] == "Roughness"
    nodes, wires, *_ = planned(["roughness"], ST)
    assert "InvertColor 1" in nodes[0][3] and wires[0][1] == "Glossiness"
    *_, unused = planned(["roughness", "gloss", "metallic", "ao"], ST)
    assert set(unused) == {"gloss", "metallic", "ao"}


def test_a_directx_normal_has_its_green_turned():
    for green, row in (("down", "InvertY 1"), ("up", "InvertY 0"), (None, "InvertY 0")):
        nodes, *_ = maps.plan({"normal": entry("n.png", green=green)}, "UV", PB, PB + " (1)")
        assert row in nodes[0][3]


def test_tiles_are_loaded_as_one_picture():
    row = maps.image_data("a.1001.png", "UV", tiled=True)
    assert "    { UDIM" in row and "      10" in row
    assert "    { Still" in maps.image_data("a.png", "UV")


def test_only_node_types_lightwave_knows(server, template_graph):
    """An unknown type hangs Layout; its Multiply node is stored as Vec Mul."""
    every = ["color", "ao", "roughness", "metallic", "normal", "height", "opacity", "emissive"]
    for shader in maps.SHADERS:
        nodes, wires, *_ = planned(every, shader)
        text = maps.graph(template_graph.split("\n"), shader, shader + " (1)", nodes, wires)
        types = [line.strip()[8:-1] for line in text if line.startswith('  Server "')]
        assert set(types) - {"Surface", "Input"} <= set(server._NODE_TYPES)
        assert maps.wires_of(text) == set(wires) | {
            ("Surface", "Material", shader + " (1)", "Material")}
    with pytest.raises(KeyError):
        maps.graph(template_graph.split("\n"), PB, "x", [("Mystery", "m", (0, 0), [], "")], [])


# --- UV maps in an object file ----------------------------------------------------

def uv_chunk(name, points, tag=b"VMAP"):
    values = b"".join(lw_mcp_lwo._index(p) + (lw_mcp_lwo._index(0) if tag == b"VMAD" else b"")
                      + struct.pack(">ff", .5, .5) for p in points)
    return lw_mcp_lwo._chunk(tag, b"TXUV" + struct.pack(">H", 2) + lw_mcp_lwo._name(name) + values)


def with_maps(*extra):
    data = lw_mcp_lwo.build([(0, 0, 0), (0, 0, 1), (1, 0, 1), (2, 0, 1)], [(0, 1, 2)], "skin")
    return data + b"".join(extra)


def test_the_uv_map_a_surface_is_in():
    assert lw_mcp_lwo.uv_maps(with_maps(), "skin") == ([], [])
    assert lw_mcp_lwo.uv_maps(with_maps(uv_chunk("A", [3])), "skin") == (["A"], ["A"])
    data = with_maps(uv_chunk("A", [3]), uv_chunk("B", [0, 1]), uv_chunk("C", [2], b"VMAD"))
    assert lw_mcp_lwo.uv_maps(data, "skin") == (["A", "B", "C"], ["B", "C"])


def new_surface(name, glossy):
    sized = name.encode() + b"\0" * (2 - len(name) % 2)
    body = (b"SURF" + b"    " + struct.pack(">I", len(sized)) + sized + b"Glossy Reflections\0\0"
            + b"VALU    \0\0\0\x08int\0" + struct.pack(">I", glossy))
    return lw_mcp_lwo._chunk(b"FORM", body)


def test_glossy_reflections_of_a_surface():
    data = b"FORM\0\0\0\0LWO3" + new_surface("dull", 0) + new_surface("shiny", 1)
    assert lw_mcp_lwo.glossy_reflections(data, "dull") is False
    assert lw_mcp_lwo.glossy_reflections(data, "shiny") is True
    assert lw_mcp_lwo.glossy_reflections(data, "other") is None
    assert lw_mcp_lwo.glossy_reflections(with_maps(), "skin") is False


# --- The tools --------------------------------------------------------------------

@pytest.fixture
def scene(server, fake_query, template_graph, monkeypatch, tmp_path):
    """One surface, "skin", with the saved graph of a Principled BSDF. Importing replaces it;
    `change` stands for what LightWave makes of it."""
    thing = tmp_path / "thing.lwo"
    thing.write_bytes(with_maps(uv_chunk("Main", [0, 1, 2])))
    state = type("State", (), {"graph": template_graph, "loads": 0, "object": thing,
                               "change": staticmethod(lambda text: text)})()

    def graph(surface, direction, text=None):
        if text is not None:
            state.loads += 1
            state.graph = state.change(text)
        return state.graph, None

    monkeypatch.setattr(server, "_host_is_local", lambda: True)
    monkeypatch.setattr(server, "_node_graph", graph)
    monkeypatch.setattr(server, "_surface_files", lambda surface: ([str(thing)], None))
    monkeypatch.setattr(maps, "ranges", lambda paths: {})
    fake_query.replies["get_color_space"] = {"result": {"slots": dict.fromkeys(
        ("8bit_files", "float_files", "palette_files"), "Linear")}}
    state.folder = tmp_path / "tex"
    state.folder.mkdir()
    for name in ("skin_BaseColor.1001.png", "skin_BaseColor.1002.png", "skin_Roughness.1001.png",
                 "skin_Normal.1001.png"):
        (state.folder / name).write_bytes(b"x")
    return state


def put(server, scene, where=None, **options):
    options.setdefault("replace", True)
    return json.loads(server.lw_set_texture_maps("skin", where or str(scene.folder), **options))


def test_a_folder_becomes_a_material(server, scene):
    out = put(server, scene)["result"]
    assert out["uv"] == "Main" and out["material"] == "skin" and out["not_used"] == {}
    assert out["maps"]["color"]["tiles"] == [1001, 1002]
    wires = maps.wires_of(scene.graph.split("\n"))
    assert ("Surface", "Material", "Principled BSDF (1)", "Material") in wires
    assert ("Principled BSDF (1)", "Normal", "NormalMap (1)", "Normal") in wires
    text = " ".join(out["warnings"])
    assert "1002" in text and "normal_green" in text and "Glossy Reflections" in text
    assert scene.graph.count('    Name "Principled BSDF (1)"') == 1


def test_the_finder_lists_without_changing(server, scene):
    out = json.loads(server.lw_find_texture_maps(str(scene.folder)))["result"]
    assert out["sets"][0]["maps"]["color"] == {"file": "skin_BaseColor.1001.png",
                                               "tiles": [1001, 1002]}
    assert scene.loads == 0


def test_blank_maps_are_left_out_and_metal_is_switched_off(server, scene, monkeypatch):
    (scene.folder / "skin_Metallic.1001.png").write_bytes(b"x")
    monkeypatch.setattr(maps, "ranges", lambda paths: {p: ([0] * 3, [0] * 3) for p in paths
                                                       if "Metallic" in p})
    out = put(server, scene)["result"]
    assert "black" in out["not_used"]["metallic"] and "metallic" not in out["maps"]
    found = server._find_node_input(scene.graph.split("\n"), "Principled BSDF (1)", "Metallic")
    assert found["stored"] == [0.0]


@pytest.mark.parametrize("options, words", [
    ({"where": "C:/nowhere/at all"}, "no folder"), ({"where": {"color": "C:/no.png"}}, "a file"),
    ({"where": {"shine": "C:/no.png"}}, "no map called"), ({"uv": "Other"}, "no UV map called"),
    ({"shader": "Glass"}, "shader must be"), ({"opacity": "soft"}, "opacity must be"),
    ({"normal_green": "left"}, "up or down"), ({"material": "wood"}, "no maps here fit"),
    ({"leave_out": ["shine"]}, "no map called"), ({"bump": "high"}, "bump must be"),
    ({"leave_out": ["color", "roughness", "normal"]}, "none of the maps"),
])
def test_refusals_change_nothing(server, scene, options, words):
    assert words in put(server, scene, **options)["error"] and scene.loads == 0


def test_textures_are_not_replaced_unasked(server, scene):
    put(server, scene)
    loads = scene.loads
    out = put(server, scene, replace=False)
    assert "replace=True" in out["error"] and "NormalMap (1)" in out["nodes"]
    assert scene.loads == loads
    assert "NormalMap (1)" in put(server, scene)["result"]["removed_nodes"]


def test_a_second_file_of_a_map_is_told(server, scene):
    (scene.folder / "skin_Rough.png").write_bytes(b"x")
    assert "there twice" in " ".join(put(server, scene)["result"]["warnings"])


def test_several_materials_or_uv_maps_ask_which(server, scene):
    scene.object.write_bytes(with_maps(uv_chunk("A", [0]), uv_chunk("B", [0, 1])))
    assert "several UV maps: B, A" in put(server, scene)["error"]
    assert put(server, scene, uv="A")["result"]["uv"] == "A"
    (scene.folder / "hair_BaseColor.png").write_bytes(b"x")
    assert put(server, scene, uv="A")["result"]["material"] == "skin"
    assert put(server, scene, uv="A", material="Hair")["result"]["material"] == "hair"
    (scene.folder / "skin_BaseColor.1001.png").rename(scene.folder / "bone_BaseColor.1001.png")
    scene.object.write_bytes(with_maps())
    assert "no UV map" in put(server, scene)["error"]


def test_a_picture_loaded_before_as_a_single_one_puts_the_old_material_back(server, scene):
    before = scene.graph
    scene.change = lambda text: text.replace("{ UDIM", "{ Still")
    out = put(server, scene)
    assert "lw_remove_image" in out["error"] and "put back" in out["error"]
    assert scene.graph == before


def test_a_kept_color_space_is_told_only_when_it_matters(server, scene, fake_query):
    scene.change = lambda text: text.replace("          Color_Space_RGB 0 0\n", "")
    assert "RGB space" not in " ".join(put(server, scene)["result"]["warnings"])
    fake_query.replies["get_color_space"] = {"result": {"slots": {"8bit_files": "sRGB"}}}
    assert "RGB space" in " ".join(put(server, scene)["result"]["warnings"])


def test_wires_may_come_back_in_another_order(server, scene):
    def turned(text):
        head, tail = text.split("{ Connections\n")
        rows = tail.split("\n")[:-2]
        groups = [rows[i:i + 4] for i in range(0, len(rows), 4)]
        return head + "{ Connections\n" + "\n".join(r for g in groups[::-1] for r in g) + "\n}\n"
    scene.change = turned
    assert "result" in put(server, scene)


# --- displacement -----------------------------------------------------------------

A1, A2, A3 = "10000001", "10000002", "10000003"


def displaced(kinds=("height",), **options):
    nodes, wires, _, used, _ = planned(kinds, **options)
    return {wire[:2]: wire[2:] for wire in wires}, {n[1]: "\n".join(n[3]) for n in nodes}, used


def test_a_height_map_moves_the_surface():
    wires, nodes, used = displaced(displace=(1, 0), bump=0)
    assert wires[("Surface", "Displacement")] == ("Image (1)", "Luma") and len(nodes) == 1
    assert used == {"height": ["Displacement of the surface"]} and (PB + " (1)", "Bump") not in wires
    wires, nodes, used = displaced(displace=(2, -0.5), bump=3)
    assert wires[("Surface", "Displacement")] == ("Add (1)", "Result")
    assert wires[("Add (1)", "A")] == ("Multiply (1)", "Result")
    assert wires[("Multiply (1)", "A")] == ("Image (1)", "Luma")
    assert "2 2 2" in nodes["Multiply (1)"] and "-0.5 -0.5 -0.5" in nodes["Add (1)"]
    assert used["height"][0] == "Bump" and wires[(PB + " (1)", "Bump")] == ("Image (1)", "Bump")


def test_it_keeps_clear_of_the_other_maps():
    wires, nodes, _ = displaced(("color", "ao", "height", "opacity"), displace=(2, 0), bump=0)
    assert wires[(PB + " (1)", "Color")] == ("Multiply (1)", "Result")
    assert wires[("Surface", "Displacement")] == ("Multiply (2)", "Result")
    assert ("Surface", "Clip") in wires and len(nodes) == 6


def test_polygons_and_subpatches_are_counted():
    owners = lw_mcp_lwo._chunk(b"PTAG", b"SURF" + struct.pack(">4H", 0, 0, 1, 1))
    body = b"LWO2" + lw_mcp_lwo._chunk(b"TAGS", b"a\0b\0") + b"".join(
        lw_mcp_lwo._chunk(b"POLS", kind + b"\0\0") + owners for kind in (b"FACE", b"PTCH", b"FACE"))
    data = b"FORM" + struct.pack(">I", len(body)) + body
    assert lw_mcp_lwo.polygons(data, "a") == {1: [2, 1]} and lw_mcp_lwo.polygons(data, "c") == {}
    layered = data + lw_mcp_lwo._chunk(b"LAYR", struct.pack(">HH", 4, 0) + bytes(14)) + lw_mcp_lwo._chunk(
        b"POLS", b"PTCH\0\0") + owners
    layered = b"FORM" + struct.pack(">I", len(layered) - 8) + layered[8:]
    assert lw_mcp_lwo.polygons(layered, "b") == {1: [2, 1], 5: [0, 1]}


@pytest.fixture
def bodies(server, scene, fake_query, monkeypatch):
    """Two copies of the object, and a layer without the surface; `stuck` ones can't be
    switched on."""
    class Layout(object):
        held, stuck, item = {A1: [False, 0.0], A2: [False, 0.0]}, "", None

        def SelectItem(self, item):
            self.item = item

        def BumpDisplacementDistance(self, distance):
            self.held[self.item][1] = distance

        def BumpDisplacement(self):
            if self.item != self.stuck:
                self.held[self.item][0] = not self.held[self.item][0]
    state = Layout()
    state.held = {A1: [False, 0.0], A2: [False, 0.0]}
    (scene.folder / "skin_Height.1001.png").write_bytes(b"x")
    data = scene.object.read_bytes() + lw_mcp_lwo._chunk(b"POLS", b"FACE\0\0") + lw_mcp_lwo._chunk(
        b"PTAG", b"SURF" + struct.pack(">2H", 0, 0))
    scene.object.write_bytes(data[:4] + struct.pack(">I", len(data) - 8) + data[8:])
    monkeypatch.setattr(server, "_scene_text", lambda: ("LWSC\n8\n" + "".join(
        "LoadObjectLayer %d %s %s\n" % (layer, item, scene.object.as_posix())
        for layer, item in ((1, A1), (1, A2), (7, A3))), None))
    fake_query.replies["get_scene_info"] = {"result": {"filename": ""}}
    monkeypatch.setattr(server, "_content_directory", lambda: None)
    monkeypatch.setattr(server, "_object_properties", lambda item: {
        "flags": {"bump_enable": state.held[item][0]}, "bump_distance": state.held[item][1]})
    monkeypatch.setattr(server, "_layout", lambda: state)
    clock = iter(range(1000))
    monkeypatch.setattr(server.time, "monotonic", lambda: next(clock))
    monkeypatch.setattr(server.time, "sleep", lambda seconds: None)
    return state


def test_every_object_with_the_surface_is_switched_on(server, scene, bodies):
    out = put(server, scene, displace=-0.2, displace_zero=0)["result"]
    assert bodies.held == {A1: [True, 0.2], A2: [True, 0.2]}
    assert out["displacement"]["metres"] == [-0.2, 0.0] and out["displacement"]["objects"] == [A1, A2]
    assert any("only points move" in words for words in out["warnings"])
    assert "-1 -1 -1" in scene.graph and "Bump" not in str(out["maps"]["height"]["feeds"])


def test_a_distance_in_use_is_kept_for_the_other_surfaces(server, scene, bodies):
    bodies.held[A1] = [True, 0.1]
    put(server, scene, displace=0.2)
    assert bodies.held == {A1: [True, 0.1], A2: [True, 0.1]}
    assert "2 2 2" in scene.graph and "-1 -1 -1" in scene.graph
    bodies.held[A2] = [True, 0.5]
    loads = scene.loads
    assert "different bump distances" in put(server, scene, displace=0.2)["error"]
    assert scene.loads == loads


def test_what_was_switched_is_put_back_when_it_fails(server, scene, bodies):
    before, bodies.stuck = scene.graph, A2
    assert "object " + A2 in put(server, scene, displace=0.2)["error"]
    assert bodies.held == {A1: [False, 0.0], A2: [False, 0.0]} and scene.graph == before
    bodies.stuck, scene.change = "", lambda text: text if text == before else before
    assert "put back" in put(server, scene, displace=0.2)["error"]
    assert bodies.held == {A1: [False, 0.0], A2: [False, 0.0]}


@pytest.mark.parametrize("options, words", [
    ({"displace": 0}, "not 0"), ({"displace": float("inf")}, "not 0"), ({"displace": "1"}, "not 0"),
    ({"displace": 1, "displace_zero": 2}, "0 (black)"),
    ({"displace": 1, "leave_out": ["height"]}, "left out as asked")])
def test_displacement_refusals_change_nothing(server, scene, bodies, options, words):
    assert words in put(server, scene, **options)["error"]
    assert scene.loads == 0 and not bodies.held[A1][0]


@pytest.mark.skipif(__import__("sys").platform != "win32", reason="Windows reads the pictures")
def test_windows_finds_a_small_spot_on_a_black_map(tmp_path):
    rows = [bytes(3 * 300) for _ in range(300)]
    black, spot = tmp_path / "a black.png", tmp_path / "spot.png"
    black.write_bytes(lw_mcp_compare.png(rows))
    rows[150] = bytes(3 * 150) + b"\xff\x80\x00" + bytes(3 * 149)
    spot.write_bytes(lw_mcp_compare.png(rows))
    broken = tmp_path / "broken.png"
    broken.write_bytes(b"no picture")
    found = maps.ranges([str(broken), str(black), str(spot)])
    assert found == {str(black): ([0] * 3, [0] * 3), str(spot): ([0] * 3, [255, 128, 0])}
