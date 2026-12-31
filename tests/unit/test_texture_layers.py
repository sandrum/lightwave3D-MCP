"""The layers of Color, Scalar and Bump Layer nodes in lw_get_node_values (PLAN.md
"Texture layers"), read from a graph LightWave wrote (tests/data/texture_layers.txt)."""
import json
import os

import pytest

import lw_mcp_nodevalues as nodevalues

HERE = os.path.dirname(os.path.abspath(__file__))


def text():
    with open(os.path.join(HERE, "..", "data", "texture_layers.txt")) as handle:
        return handle.read()


@pytest.fixture
def read(server, fake_query, monkeypatch):
    """layers(node, text): what lw_get_node_values reports for that graph."""
    monkeypatch.setattr(server, "_host_is_local", lambda: True)
    monkeypatch.setattr(server, "_timing", lambda: {"fps": 30.0})

    def layers(node, graph=None):
        fake_query.replies["get_node_values"] = {"result": {"node": node, "inputs": []}}
        monkeypatch.setattr(server, "_node_graph", lambda *args: (graph or text(), None))
        return json.loads(server.lw_get_node_values(node, "s"))["result"].get("layers")
    return layers


def test_an_image_layer_on_a_uv_map(read):
    layer = read("Color Layer (1)")[0]
    assert (layer["type"], layer["blend"], layer["opacity"], layer["on"]) == ("image", "normal", 1, True)
    assert layer["projection"] == "uv" and layer["uv_map"] == "UV Texture"
    assert layer["image"].endswith("pics/four.png") and layer["wrap"] == ["reset", "mirror"]
    assert "size" not in layer and "curves" not in layer and "animated" not in layer


def test_a_procedural_layer_names_its_settings(read):
    layer = read("Color Layer (1)", text().replace(
        'RefObject "(none)"\n                Coordinates 1', 'RefObject "Null (1)"\nCoordinates 1'))[1]
    assert (layer["type"], layer["blend"], layer["on"]) == ("procedural", "additive", False)
    assert layer["pattern"] == "Crust" and layer["value"] == [0.8, 0.2, 0.1]
    assert layer["settings"] == {"coverage": 0.4, "ledge_level": 0.5, "ledge_width": 0.3}
    assert layer["falloff"] == {"shape": "linear x", "amount": [0, 0.1, 0]}
    assert layer["reference_object"] == "Null (1)" and layer["world_coordinates"] is True


def test_animated_values_come_with_their_keys(read):
    layer = read("Scalar Layer (1)")[0]
    assert layer["blend"] == "alpha" and layer["opacity"] == 0.4 and layer["value"] == 0.8
    assert [(key["frame"], key["value"]) for key in layer["animated"]["opacity"]] == [(0, 0), (30, 1)]
    heading = layer["animated"]["rotation.H"]
    assert [key["value"] for key in heading] == [0, pytest.approx(90, abs=1e-3)]
    assert set(layer["animated"]) == {"opacity", "rotation.H", "rotation.P", "rotation.B"}


def test_a_gradient_layer(read):
    layer = read("Scalar Layer (1)")[1]
    assert layer["type"] == "gradient" and layer["input"] == "Distance to Object"
    assert layer["input_item"] == "Camera" and (layer["start"], layer["end"]) == (0, 5)
    assert layer["keys"] == [
        {"position": 0, "color": [0, 0, 0], "alpha": 1, "shape": "linear"},
        {"position": 1, "color": [1, 1, 1], "alpha": 1, "shape": "stepped"}]


def test_a_bump_layer(read):
    (layer,) = read("Bump Layer (1)")
    assert layer["bump_amplitude"] == 2.5 and layer["image"] == ""
    assert layer["inverted"] is True and layer["on"] is False


def test_another_pattern_gives_its_lines_and_unknown_numbers_stay(read):
    graph = text().replace('"Crust"', '"dented"')
    assert read("Color Layer (1)", graph)[1]["settings"] == ["0.40000001", "0.5", "0.30000001"]
    lines = text().split("\n")
    at = next(n for n, line in enumerate(lines) if line.strip() == "Projection 5")
    lines[at] = "Projection 9"
    assert read("Color Layer (1)", "\n".join(lines))[0]["projection"] == 9


def test_a_broken_layer_does_not_hide_the_others(read):
    graph = text().replace("KeyFloats 0 0", "KeyFloats 1.#INF 0")
    assert graph != text()
    first, second = read("Scalar Layer (1)", graph)
    assert first["type"] == "procedural" and second == {"type": "unsupported"}


def test_empty_and_other_nodes(read):
    lines = text().split("\n")
    at = next(n for n, line in enumerate(lines) if line.strip() == 'Name "Bump Layer (1)"')
    start = next(n for n in range(at, len(lines)) if lines[n].strip() == "{ TextureBlock")
    end = nodevalues._end(lines, start)
    assert read("Bump Layer (1)", "\n".join(lines[:start + 1] + lines[end:])) == []
    assert read("Principled BSDF (1)") is None and read("Nobody") is None


def test_a_color_layer_can_be_added(server, fake_query):
    fake_query.replies["add_node"] = {"result": {"node_name": "Color Layer (1)"}}
    assert "error" not in json.loads(server.lw_add_node("s", "Color Layer"))


# --- Changing layers --------------------------------------------------------------

COLOR, SCALAR, BUMP = "Color Layer (1)", "Scalar Layer (1)", "Bump Layer (1)"


@pytest.fixture
def surface(server, monkeypatch):
    """A surface whose graph is `state.text`. An import replaces it; `state.keep` may
    change what LightWave makes of the text."""
    state = type("State", (), {"text": text(), "loads": 0, "pictures": [], "keep": staticmethod(
        lambda graph: graph)})()

    def graph(name, direction, new=None):
        if direction == "import":
            state.text, state.loads = state.keep(new), state.loads + 1
        return state.text, None

    def picture(path, *args):
        state.pictures.append(path)
        return json.dumps({"result": {}})
    monkeypatch.setattr(server, "_host_is_local", lambda: True)
    monkeypatch.setattr(server, "_node_graph", graph)
    monkeypatch.setattr(server, "lw_load_image", picture)
    state.layers = lambda node: [server._public_layer(layer, 30.0) for layer in
                                 nodevalues.layers(state.text.split("\n"), node)]
    return state


@pytest.mark.parametrize("node, layer, settings", [
    (COLOR, 0, {"on": False, "blend": "alpha", "opacity": 0.25, "inverted": True}),
    (COLOR, 0, {"image": "C:/pics/new one.png", "wrap": ["edge", "repeat"], "wrap_amount": [2, 3],
                "antialiasing": 0, "pixel_blending": False}),
    (COLOR, 0, {"projection": "cubic", "axis": "x", "position": [1, 2, 3], "size": [4, 5, 6],
                "rotation": [10, -20, 30], "world_coordinates": True,
                "falloff": {"shape": "spherical", "amount": [1, 0, 0.5]}}),
    (COLOR, 1, {"value": [1, 0.5, 0], "pattern": "Crumple",
                "settings": {"frequencies": 2, "small_power": 0.6}}),
    (COLOR, 1, {"settings": {"coverage": 0.9, "ledge_level": 0.5, "ledge_width": 0.3}}),
    (SCALAR, 0, {"value": 0.1, "size": [2, 2, 2]}),
    (SCALAR, 1, {"input": "Slope", "input_item": "Null", "start": -1, "end": 2, "keys": [
        {"position": 0, "color": [1, 0, 0], "alpha": 0.5, "shape": "spline"}]}),
    (BUMP, 0, {"bump_amplitude": 7.5})])
def test_the_named_settings_change_and_nothing_else(server, surface, node, layer, settings):
    before = {name: surface.layers(name) for name in (COLOR, SCALAR, BUMP)}
    out = json.loads(server.lw_set_texture_layer(node, layer, settings, "s"))["result"]
    after = {name: surface.layers(name) for name in (COLOR, SCALAR, BUMP)}
    held = after[node][layer]
    for name, value in settings.items():
        assert server._same_layer(held[name], value), name
        before[node][layer][name] = held[name]
    # A UV layer has no place of its own until its projection changes.
    if "projection" in settings:
        before[node][layer] = {name: value for name, value in held.items()}
    assert before == after and out["now"]["type"] == held["type"]


def test_a_layer_keeps_its_animation(server, surface):
    animated = surface.layers(SCALAR)[0]["animated"]
    assert "error" not in json.loads(server.lw_set_texture_layer(SCALAR, 0, {"value": 0.3}, "s"))
    assert surface.layers(SCALAR)[0]["animated"] == animated
    for settings in ({"opacity": 1}, {"rotation": [0, 0, 0]}):
        assert "animated" in json.loads(server.lw_set_texture_layer(SCALAR, 0, settings, "s"))["error"]


def test_the_lines_stay_indented_by_depth(server, surface):
    """LightWave skips lines whose indentation is off."""
    server.lw_add_texture_layer(BUMP, "image", {"image": "C:/a.png"}, surface="s")
    lines = surface.text.split("\n")
    first, last = nodevalues._texture_block(lines, BUMP)
    depth = len(lines[first]) - len(lines[first].lstrip())
    for line in lines[first:last + 1]:
        depth -= 2 * (line.strip() == "}")
        assert len(line) - len(line.lstrip()) == depth
        depth += 2 * line.strip().startswith("{")


@pytest.mark.parametrize("node, kind, name, value", [
    (COLOR, "procedural", "value", [0.8, 0.8, 0.8]), (SCALAR, "procedural", "value", 0.8),
    (BUMP, "image", "bump_amplitude", 1), (COLOR, "gradient", "input", "Previous Layer")])
def test_a_new_layer_suits_its_node(server, surface, node, kind, name, value):
    count = len(surface.layers(node))
    out = json.loads(server.lw_add_texture_layer(node, kind, surface="s"))["result"]
    assert (out["layer"], out["layers"]) == (count, count + 1)
    new = surface.layers(node)[count]
    assert new["type"] == kind and new[name] == value
    assert (new["on"], new["blend"], new["opacity"]) == (True, "normal", 1)
    assert ("bump_amplitude" in new) == (node == BUMP)


def test_layers_go_in_and_out_in_order(server, surface):
    server.lw_add_texture_layer(COLOR, "gradient", {"end": 5}, at=0, surface="s")
    assert [layer["type"] for layer in surface.layers(COLOR)] == ["gradient", "image", "procedural"]
    order = [line.strip() for line in surface.text.split("\n") if line.strip().startswith('"(-')]
    assert order[:3] == sorted(order[:3], key=lambda o: int(o.strip('"()')))
    out = json.loads(server.lw_remove_texture_layer(COLOR, 1, "s"))["result"]
    assert out["layers"] == 2
    assert [layer["type"] for layer in surface.layers(COLOR)] == ["gradient", "procedural"]


def test_a_picture_is_loaded_first(server, surface):
    server.lw_set_texture_layer(COLOR, 0, {"image": "C:/pics/new.png"}, "s")
    assert surface.pictures == ["C:/pics/new.png"]
    server.lw_set_texture_layer(COLOR, 0, {"image": ""}, "s")
    assert len(surface.pictures) == 1 and surface.layers(COLOR)[0]["image"] == ""


@pytest.mark.parametrize("node, layer, settings, words", [
    (COLOR, 2, {"on": True}, "layers 0 to 1"), (COLOR, -1, {"on": True}, "no layer"),
    ("Principled BSDF (1)", 0, {"on": True}, "not a Color Layer"),
    (COLOR, 0, {}, "no settings"), (COLOR, 0, {"value": 1}, "image layers have no value"),
    (COLOR, 0, {"reference_object": "Null"}, "no reference_object"),
    (COLOR, 0, {"blend": "screen"}, "blend is one of"), (COLOR, 0, {"on": 1}, "true or false"),
    (COLOR, 0, {"image": "four.png"}, "absolute path"), (COLOR, 0, {"uv_map": 'a"b'}, "quotes"),
    (COLOR, 0, {"bump_amplitude": 1}, "TextureAmplitude"), (COLOR, 0, {"size": 2}, "list of 3"),
    (COLOR, 1, {"value": 0.5}, "list of 3"), (COLOR, 1, {"pattern": "Marvel"}, "one of"),
    (COLOR, 1, {"settings": {"contrast": 1}}, "coverage, ledge_level"),
    (COLOR, 1, {"pattern": "Turbulence", "settings": {"frequencies": 2.5}}, "whole number"),
    (COLOR, 1, {"settings": [1, 2]}, "list of 3"), (COLOR, 1, {"settings": {"coverage": "x"}}, "numbers"),
    (SCALAR, 1, {"keys": []}, "takes a list"), (SCALAR, 1, {"keys": [{"position": 0}]}, "each gradient")])
def test_a_wrong_request_loads_nothing(server, surface, node, layer, settings, words):
    assert words in json.loads(server.lw_set_texture_layer(node, layer, settings, "s"))["error"]
    assert surface.loads == 0 and surface.text == text()


@pytest.mark.parametrize("kind, at, words", [("shader", None, "a layer is one of"),
                                             ("image", 5, "at takes")])
def test_a_wrong_new_layer_loads_nothing(server, surface, kind, at, words):
    assert words in json.loads(server.lw_add_texture_layer(COLOR, kind, at=at, surface="s"))["error"]
    assert surface.loads == 0


def test_what_lightwave_does_not_keep_is_named(server, surface):
    surface.keep = lambda graph: graph.replace('ParamName "Wrong"', 'ParamName ""')
    out = json.loads(server.lw_set_texture_layer(SCALAR, 1, {"input": "Wrong"}, "s"))
    assert out["different"] == {"layer 1 input": {"sent": "Wrong", "held": ""}}


def test_a_reference_object_stops_every_graph_edit(server, surface):
    """LightWave drops it when a graph is loaded."""
    surface.text = surface.text.replace('RefObject "(none)"', 'RefObject "Null (1)"', 1)
    out = json.loads(server.lw_set_texture_layer(BUMP, 0, {"on": True}, "s"))
    assert "Null (1)" in out["error"] and surface.loads == 0
