"""Values of simple nodes (Color, Scalar, Image, Gradient, textures): the text of
a saved graph (tests/data/simple_nodes.txt, written by LightWave) and the tools."""
import json
import os

import pytest

import lw_mcp_nodevalues as nodevalues

HERE = os.path.dirname(os.path.abspath(__file__))
CRUMPLE, GRADIENT, NORMAL = "Crumple (1)", "Gradient (1)", "NormalMap (1)"
KEYS = [{"position": 0, "color": [1, 0, 0], "alpha": 1, "mode": 0},
        {"position": 0.25, "color": [0, 1, 0], "alpha": 0.5, "mode": 2}]


def graph():
    with open(os.path.join(HERE, "..", "data", "simple_nodes.txt")) as handle:
        return handle.read().split("\n")


def reply(text):
    return json.loads(text)


# --- The text ---------------------------------------------------------------------

def test_every_kind_of_value_is_read():
    held = {v["name"]: (v["type"], v["value"]) for v in nodevalues.values(graph(), CRUMPLE)}
    assert held["FgColor"] == ("vparam3", pytest.approx([0.502] * 3, abs=1e-3))
    assert held["SmallScale"] == ("vparam", [0.75])
    assert held["Blending"] == ("number", 0)
    assert held["ReferenceObject"] == ("text", "")
    normal = {v["name"]: (v["type"], v["value"]) for v in nodevalues.values(graph(), NORMAL)}
    assert normal["Image"] == ("image", "")
    assert normal["MipMapStrength"] == ("number", 1)
    assert nodevalues.find(graph(), GRADIENT, "Keys")["value"] == []
    assert "unsupported" not in [kind for kind, _ in list(held.values()) + list(normal.values())]


def test_materials_and_unknown_nodes_have_none():
    assert nodevalues.values(graph(), "Conductor (1)") == []
    assert nodevalues.values(graph(), "Light Shader") == []
    assert nodevalues.values(graph(), "Nobody") == []


def test_names_may_have_the_spaces_lightwave_shows():
    assert nodevalues.find(graph(), CRUMPLE, "Small Scale")["name"] == "SmallScale"
    assert nodevalues.find(graph(), CRUMPLE, "Smaller") is None


@pytest.mark.parametrize("node, name, value", [
    (CRUMPLE, "FgColor", [0.1, 0.2, 0.3]), (CRUMPLE, "SmallScale", [0.4]),
    (CRUMPLE, "Blending", 2), (CRUMPLE, "ReferenceObject", "Null (1)"),
    (NORMAL, "MipMapStrength", 0.5), (NORMAL, "Image", "C:/pics/a b.png"),
    (GRADIENT, "Keys", KEYS)])
def test_writing_changes_that_value_and_nothing_else(node, name, value):
    before = graph()
    after = nodevalues.with_value(before, nodevalues.find(before, node, name), value)
    assert nodevalues.find(after, node, name)["value"] == value

    def rest(lines):
        return [(n, v["name"], v["value"]) for n in (CRUMPLE, NORMAL, GRADIENT, "Vec Mul (1)")
                for v in nodevalues.values(lines, n) if (n, v["name"]) != (node, name)]
    assert rest(after) == rest(before)
    back = nodevalues.with_value(after, nodevalues.find(after, node, name),
                                 nodevalues.find(before, node, name)["value"])
    assert [line.rstrip() for line in back][:20] == [line.rstrip() for line in before][:20]
    assert len(back) == len(before)


def test_envelopes_are_written_and_read():
    curves = [{"keys": [{"value": float(n), "time": 0.0, "shape": 0},
                        {"value": 1.0, "time": 1.5, "shape": 3}], "behaviors": (1, 2)}
              for n in range(3)]
    before = graph()
    after = nodevalues.with_numbers(before, nodevalues.find(before, CRUMPLE, "FgColor"),
                                    [0, 0, 0], curves)
    assert nodevalues.find(after, CRUMPLE, "FgColor")["curves"] == curves
    assert nodevalues.find(after, CRUMPLE, "BgColor")["curves"] == []


# --- The tools --------------------------------------------------------------------

@pytest.fixture
def box(server, monkeypatch, fake_query):
    """The graph as LightWave would hold it: loading replaces it."""
    class Box(object):
        lines, loads, images, spoil = graph(), 0, [], None
    held = Box()

    def exchange(surface, direction, text=None):
        if direction == "import":
            held.loads += 1
            held.lines = (held.spoil(text) if held.spoil else text).split("\n")
            return text, None
        return "\n".join(held.lines), None

    def load_image(path):
        held.images.append(path)
        return json.dumps({"error": "file does not exist"} if "missing" in path else {"result": {}})

    monkeypatch.setattr(server, "_node_graph", exchange)
    monkeypatch.setattr(server, "_host_is_local", lambda: True)
    monkeypatch.setattr(server, "_timing", lambda: {"fps": 30.0})
    monkeypatch.setattr(server, "lw_load_image", load_image)
    fake_query.replies["get_node_values"] = {"result": {"inputs": []}}
    fake_query.replies["set_node_input"] = {"result": {"error": "no stored value"}}
    return held


def test_values_are_listed_with_their_envelopes(server, box):
    server.lw_set_node_envelope(CRUMPLE, "Rotation", [{"frame": 0, "value": [0, 0, 0]},
                                                      {"frame": 15, "value": [1, 2, 3]}])
    inputs = {i["name"]: i for i in reply(server.lw_get_node_values(CRUMPLE))["result"]["inputs"]}
    assert sorted(inputs["Rotation"]["envelope"]) == ["Rotation.B", "Rotation.H", "Rotation.P"]
    last = inputs["Rotation"]["envelope"]["Rotation.P"][1]
    assert (last["frame"], last["value"]) == (15, 2)
    assert inputs["Blending"]["value"] == 0 and inputs["Blending"]["enveloped"] is False


def test_values_the_plugin_gave_are_left_alone(server, box, fake_query):
    given = {"result": {"inputs": [{"name": "Roughness"}]}}
    fake_query.replies["get_node_values"] = given
    assert reply(server.lw_get_node_values("Principled BSDF (1)")) == given


@pytest.mark.parametrize("node, name, value, held", [
    (CRUMPLE, "Small Scale", 0.4, [0.4]), (CRUMPLE, "FgColor", [1, 0, 0], [1, 0, 0]),
    (CRUMPLE, "Blending", 2, 2), (CRUMPLE, "ReferenceObject", "Null", "Null"),
    (NORMAL, "Image", "", "")])
def test_setting_reports_what_is_held(server, box, node, name, value, held):
    result = reply(server.lw_set_node_input(node, name, value))["result"]
    assert result["value"] == held and result["set"] is True
    assert box.images == []     # a normal map is loaded with the graph, as linear


# --- Pictures -----------------------------------------------------------------------

@pytest.fixture
def pictures(tmp_path):
    for name in ("rock_Normal.1001.png", "rock_Normal.1003.png", "rock_Normal.1002.jpg", "one.png"):
        (tmp_path / name).write_bytes(b"x")
    return str(tmp_path).replace("\\", "/") + "/"


def block(lines, node=NORMAL):
    a, b = nodevalues.find(lines, node, "Image")["block"]
    return [line.strip() for line in lines[a:b + 1]]


def test_a_tile_set_is_set_and_read_as_udim(server, box, pictures):
    path = pictures + "rock_Normal.<UDIM>.png"
    result = reply(server.lw_set_node_input(NORMAL, "Image", path))["result"]
    assert (result["value"], result["tiles"]) == (path, [1001, 1003])
    assert block(box.lines)[:6] == ["{ Image", "{ Clip", "{ UDIM", '"%srock_Normal.1001.png"' % pictures,
                                    "10", "}"]
    inputs = {i["name"]: i for i in reply(server.lw_get_node_values(NORMAL))["result"]["inputs"]}
    assert (inputs["Image"]["type"], inputs["Image"]["value"]) == ("image", path)


def test_a_normal_map_is_marked_linear(server, box, pictures):
    answer = reply(server.lw_set_node_input(NORMAL, "Image", pictures + "one.png"))["result"]
    assert "Color_Space_RGB 0 0" in block(box.lines) and "warning" not in answer


@pytest.mark.parametrize("slot, warned", [("sRGB", True), ("Linear", False)])
def test_a_color_space_lightwave_kept_is_told(server, box, pictures, fake_query, slot, warned):
    fake_query.replies["get_color_space"] = {"result": {"slots": dict.fromkeys(
        ("8bit_files", "float_files", "palette_files"), slot)}}
    box.spoil = lambda text: text.replace("Color_Space_RGB 0 0", "")
    answer = reply(server.lw_set_node_input(NORMAL, "Image", pictures + "one.png"))["result"]
    assert ("keeps its color space" in answer.get("warning", "")) is warned


def test_other_pictures_keep_the_mark_of_the_one_before(box):
    found = nodevalues.find(box.lines, NORMAL, "Image")
    plain = nodevalues.with_value(box.lines, found, "C:/a.png")
    assert not nodevalues.marked_linear(plain, nodevalues.find(plain, NORMAL, "Image"))
    linear = nodevalues.with_value(box.lines, found, "C:/a.png", linear=True)
    assert nodevalues.marked_linear(linear, nodevalues.find(linear, NORMAL, "Image"))


@pytest.mark.parametrize("name, words", [
    ("none.<UDIM>.png", "no tiles found"), ("gone/rock.<UDIM>.png", "no tiles found"),
    ("none.png", "does not exist")])
def test_missing_pictures_load_nothing(server, box, pictures, name, words):
    assert words in reply(server.lw_set_node_input(NORMAL, "Image", pictures + name))["error"]
    assert box.loads == 0


def test_a_picture_lightwave_swaps_for_a_loaded_one_is_put_back(server, box, pictures):
    before = list(box.lines)
    box.spoil = lambda text: text.replace("one.png", "rock_Normal.1001.png")
    answer = reply(server.lw_set_node_input(NORMAL, "Image", pictures + "one.png"))
    assert "Not changed" in answer["error"] and "lw_remove_image" in answer["error"]
    assert answer["read"].endswith("rock_Normal.1001.png") and box.lines == before


def test_gradient_keys_are_sorted_and_named(server, box):
    keys = [{"position": 1, "color": [0, 0, 1], "shape": "stepped"},
            {"position": 0, "color": [1, 0, 0], "alpha": 0.5, "shape": "spline"}]
    result = reply(server.lw_set_node_input(GRADIENT, "Keys", keys))["result"]
    assert [(k["position"], k["alpha"], k["shape"]) for k in result["value"]] == [
        (0, 0.5, "spline"), (1, 1, "stepped")]


@pytest.mark.parametrize("node, name, value, words", [
    (CRUMPLE, "FgColor", 1, "three numbers"), (CRUMPLE, "SmallScale", "big", "one number"),
    (CRUMPLE, "Blending", [1, 2], "one number"), (CRUMPLE, "ReferenceObject", 'a"b', "without quotes"),
    (CRUMPLE, "Nothing", 1, "no value called"), (NORMAL, "Image", "a.png", "absolute path"),
    (NORMAL, "Image", "C:/missing.png", "does not exist"), (GRADIENT, "Keys", "red", "takes a list"),
    (GRADIENT, "Keys", [{"position": 0}], "needs a position and a color"),
    (GRADIENT, "Keys", [{"position": 0, "color": [0, 0, 0], "shape": "wavy"}], "shape"),
    (GRADIENT, "Keys", [{"position": 0, "color": [0, 0, 0], "mode": 1}], "each gradient key"),
    ("Conductor (1)", "Color", "red", "doesn't take such a value")])
def test_bad_values_load_nothing(server, box, node, name, value, words):
    answer = reply(server.lw_set_node_input(node, name, value))
    assert words in answer.get("result", answer)["error"]
    assert box.loads == 0


def test_a_silent_ring_is_not_asked_twice(server, box, fake_query):
    fake_query.replies["set_node_input"] = {"error": "timed out"}
    assert reply(server.lw_set_node_input(CRUMPLE, "SmallScale", 1)) == {"error": "timed out"}
    assert box.loads == 0


def test_an_animated_value_is_not_set(server, box):
    server.lw_set_node_envelope(CRUMPLE, "SmallScale", [{"frame": 0, "value": 1}])
    assert "is animated" in reply(server.lw_set_node_input(CRUMPLE, "SmallScale", 2))["error"]
    assert reply(server.lw_remove_node_envelope(CRUMPLE, "SmallScale"))["result"]["value"] == [1]
    assert "result" in reply(server.lw_set_node_input(CRUMPLE, "SmallScale", 2))


def test_settings_cannot_be_animated(server, box):
    assert "can have an envelope" in reply(
        server.lw_set_node_envelope(CRUMPLE, "Blending", [{"frame": 0, "value": 1}]))["error"]


def test_a_value_lightwave_changed_is_an_error(server, box):
    box.spoil = lambda text: text.replace("Blending 1.5", "Blending 1")
    answer = reply(server.lw_set_node_input(CRUMPLE, "Blending", 1.5))
    assert "not what was sent" in answer["error"] and answer["read"] == 1


def test_a_wire_is_warned_about(server, box):
    at = box.lines.index("{ Connections") + 1
    box.lines[at:at] = ['  NodeName "%s"' % CRUMPLE, '  InputName "Small Scale"',
                        '  InputNodeName "Input"', '  InputOutputName "x"']
    assert "from Input" in reply(server.lw_set_node_input(CRUMPLE, "SmallScale", 2))["result"]["warning"]
    assert "warning" not in reply(server.lw_set_node_input(CRUMPLE, "Opacity", 1))["result"]


def test_keys_open_for_wiring_are_kept(server, box):
    server.lw_set_node_input(GRADIENT, "Keys", [{"position": 0, "color": [1, 0, 0]}])
    box.lines = [line.replace("ShowInput 0", "ShowInput 1") for line in box.lines]
    assert "open for wiring" in reply(server.lw_set_node_input(GRADIENT, "Keys", []))["error"]
