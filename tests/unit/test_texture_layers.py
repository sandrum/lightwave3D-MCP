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
