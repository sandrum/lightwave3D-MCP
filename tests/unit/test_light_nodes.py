"""Light nodes: the node tools on "light:<name>", and the projected picture.
The graph is the one LightWave saved for a new light (tests/data)."""
import json
import os
import re

import pytest

import lw_mcp_projection as projection

HERE = os.path.dirname(os.path.abspath(__file__))


def graph():
    with open(os.path.join(HERE, "..", "data", "light_nodes.txt")) as handle:
        return handle.read()


def reply(text):
    return json.loads(text)


# --- The node tools in the plug-in ---------------------------------------------

@pytest.fixture
def light(fake_lwsdk_scene):
    fake_lwsdk_scene.add_light("Key", graph())
    return fake_lwsdk_scene.add_light("Fill", graph())


def test_a_light_is_found_by_name_and_by_id(ring, light):
    for name in ("light:Fill", "light:20000001"):
        assert [n["node_name"] for n in ring._get_surface_nodes(name)["nodes"]] == [
            "Light Shader", "Input"]


def test_unknown_names_say_what_was_looked_for(ring, light):
    assert ring._get_surface_nodes("light:Rim") == {"error": "light not found: Rim"}
    assert ring._get_surface_nodes("Fill") == {"error": "surface not found: Fill"}


def test_a_surface_with_such_a_name_wins(ring, light, fake_lwsdk_scene, template_graph):
    fake_lwsdk_scene.add_surface("light:Fill", template_graph)
    assert ring._get_surface_nodes("light:Fill")["nodes"][0]["node_name"] == "Surface"


def test_all_three_shader_inputs_are_listed(ring, light):
    names = [entry["name"] for entry in ring._get_node_inputs("light:Fill", "Light Shader")["inputs"]]
    assert [name for name in names if name] == [
        "Luminaire Color", "Illumination Color", "Volumetric Color"]


@pytest.mark.parametrize("input_name", ["Illumination Color", "Volumetric Color"])
def test_a_node_can_be_added_and_wired_to_the_light(ring, light, input_name):
    assert ring._add_node("light:Fill", "Image")["node_name"] == "Image (1)"
    result = ring._rewire_nodes("light:Fill", "Light Shader", input_name, "Image (1)", "")
    assert result["connected"] is True
    assert result["connections"] == ["Image (1).Color -> Light Shader." + input_name]


def test_the_light_shader_cannot_be_removed(ring, light):
    assert "is built in" in ring._remove_node("light:Fill", "Light Shader")["error"]


def test_animated_inputs_are_read_and_keyed(ring, light):
    light.envelopes = {"Image (1)": {"Opacity": [(0.0, 1.0, 0)]}}
    assert ring._get_node_channel("light:Fill", "Image (1)", "Opacity")["keys"][0]["value"] == 1.0
    assert len(ring._set_node_key("light:Fill", "Image (1)", "Opacity", 30, 0.5)["keys"]) == 2
    assert "not enveloped" in ring._get_node_channel("light:Key", "Image (1)", "Opacity")["error"]


# --- The picture as text --------------------------------------------------------

def with_picture(text=None, path="C:\\pics\\a.png", scale=(2, -1), repeat=False):
    return projection.with_picture(text or graph(), path, scale, repeat)


def wires(text):
    return re.findall(r'  \w+ "([^"]*)"', text[text.index("{ Connections"):])


def test_a_picture_is_added_and_read_back():
    text = with_picture()
    assert wires(text) == ["Light Shader", "Illumination Color", "Image (1)", "Color"]
    assert projection.picture(text) == {"node": "Image (1)", "type": "Image", "repeat": False,
                                        "filename": "C:/pics/a.png", "scale": [2.0, -1.0]}
    assert projection.picture(graph()) is None


def test_a_second_picture_takes_the_place_of_the_first():
    text = with_picture(with_picture(), path="C:/pics/b.png", repeat=True)
    assert text.count('Server "Image"') == 1
    assert projection.picture(text)["filename"] == "C:/pics/b.png"
    assert projection.picture(text)["repeat"] is True


def test_removing_the_picture_gives_the_old_graph_back():
    assert projection.without_picture(with_picture()) == graph()
    assert projection.without_picture(graph()) is None


def test_a_picture_used_for_something_else_as_well_stays():
    extra = ('  NodeName "Light Shader"\n  InputName "Volumetric Color"\n'
             '  InputNodeName "Image (1)"\n  InputOutputName "Color"\n')
    shared = with_picture().replace("{ Connections\n", "{ Connections\n" + extra)
    left = projection.without_picture(shared)
    assert 'Name "Image (1)"' in left
    assert wires(left) == ["Light Shader", "Volumetric Color", "Image (1)", "Color"]
    replaced = with_picture(shared, path="C:/pics/b.png")
    assert projection.picture(replaced)["node"] == "Image (2)"
    assert replaced.count('Server "Image"') == 2


def test_another_kind_of_node_is_unwired_but_kept():
    other = with_picture().replace('Server "Image"', 'Server "Gradient"').replace(
        "Image (1)", "Gradient (1)")
    assert projection.picture(other) == {"node": "Gradient (1)", "type": "Gradient"}
    assert projection.without_picture(other) is None
    text = with_picture(other)
    assert 'Name "Gradient (1)"' in text and projection.picture(text)["node"] == "Image (1)"


def test_a_graph_of_another_shape_is_refused():
    with pytest.raises(ValueError):
        with_picture("{ Something\n}\n")


# --- The server tools -----------------------------------------------------------

@pytest.fixture
def lamp(server, monkeypatch, fake_layout, tmp_path):
    """A light whose LightLoadNodes/LightSaveNodes work on `.text`."""
    class Lamp(object):
        text, kind, nodes_on, size, ignore_load = graph(), 2, False, [200, 100], False
        picture_file = str(tmp_path / "slide.png")
    box = Lamp()
    original = fake_layout._send_command

    def send(command, args=()):
        original(command, args)
        if command == "LightLoadNodes" and not box.ignore_load:
            with open(args[1].strip('"'), encoding="utf-8") as handle:
                box.text = handle.read()
        elif command == "LightSaveNodes" and args[1].startswith('"'):
            with open(args[1].strip('"'), "w", encoding="utf-8") as handle:
                handle.write(box.text)

    def switch(light, flag, enabled):
        box.nodes_on = enabled
        return json.dumps({"result": {"flag": flag, "now": enabled}})

    monkeypatch.setattr(fake_layout, "_send_command", send)
    monkeypatch.setattr(server.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(server, "_host_is_local", lambda: True)
    monkeypatch.setattr(server, "_query", lambda command, arg="", timeout=5.0: {
        "result": {"type": box.kind} if arg == "Light" else {"error": "light not found"}})
    monkeypatch.setattr(server, "_hierarchy_rows", lambda: [{"name": "Light", "type": "LIGHT"}])
    monkeypatch.setattr(server, "_resolve_item_id", lambda item, bones=False, kind=None: ("20000000", {}))
    monkeypatch.setattr(server, "lw_load_image", lambda name: json.dumps(
        {"result": {"image": {"size": box.size}}}))
    monkeypatch.setattr(server, "lw_set_light_flag", switch)
    return box


@pytest.mark.parametrize("kind, scale, means", [
    (2, [2.0, -1.0], "part of the cone's width"), (0, [1.0, 0.5], "metres"),
    (4, [1.0, 0.5], "metres")])
def test_the_picture_is_sized_for_the_kind_of_light(server, lamp, kind, scale, means):
    lamp.kind = kind
    result = reply(server.lw_set_light_projection("Light", lamp.picture_file))["result"]
    assert result["size_means"] == means
    assert projection.picture(lamp.text)["scale"] == scale
    assert lamp.nodes_on is True


def test_nodes_that_did_not_load_are_an_error(server, lamp):
    lamp.ignore_load = True
    assert "read back differently" in reply(
        server.lw_set_light_projection("Light", lamp.picture_file))["error"]
    assert lamp.nodes_on is False


@pytest.mark.parametrize("old", [graph(), with_picture()])
def test_a_tile_of_a_loaded_set_leaves_the_light_as_it_was(server, lamp, monkeypatch, tmp_path, old):
    """LightWave swaps in the whole set it has loaded."""
    lamp.text = old
    load = server._light_graph

    def swapped(light_id, folder, text=None):
        found = load(light_id, folder, text)
        return found.replace("{ Still", "{ UDIM") if "slide.1002.png" in found else found
    monkeypatch.setattr(server, "_light_graph", swapped)
    said = reply(server.lw_set_light_projection("Light", str(tmp_path / "slide.1002.png")))
    assert "one tile of a tile set" in said["error"] and "as it was" in said["error"]
    assert said["read"]["filename"].endswith("/slide.<UDIM>.png")
    assert lamp.text == old and lamp.nodes_on is False


def test_old_nodes_that_can_not_be_put_back_are_reported(server, lamp, monkeypatch):
    answers = iter([graph(), with_picture(), with_picture()])
    monkeypatch.setattr(server, "_light_graph", lambda *a: next(answers))
    assert "could not be put back" in reply(
        server.lw_set_light_projection("Light", lamp.picture_file))["error"]


def test_removing_a_projection(server, lamp):
    assert "projects no picture" in reply(server.lw_remove_light_projection("Light"))["error"]
    server.lw_set_light_projection("Light", lamp.picture_file)
    removed = reply(server.lw_remove_light_projection("Light"))["result"]["removed"]
    assert removed.endswith("/slide.png")
    assert lamp.text == graph()


@pytest.mark.parametrize("arguments, words", [
    ({"image": "slide.png"}, "absolute"), ({"size": 0}, "above 0"),
    ({"size": True}, "above 0"), 
    ({"light": "Nobody"}, "could not read light")])
def test_refused_before_anything_is_sent(server, lamp, fake_layout, arguments, words):
    given = dict({"light": "Light", "image": lamp.picture_file}, **arguments)
    assert words in reply(server.lw_set_light_projection(**given))["error"]
    assert fake_layout.calls == []


# --- Unknown node types freeze Layout ---------------------------------------------

def test_an_unknown_node_type_is_refused(server, fake_query):
    fake_query.replies["get_surface_nodes"] = {"result": {"nodes": [
        {"node_name": "Mine (1)", "server_user_name": "Mine"}]}}
    fake_query.replies["add_node"] = {"result": {"node_name": "x"}}
    refused = reply(server.lw_add_node("light:Light", "Multiply"))
    assert "freezes Layout" in refused["error"] and "Vec Mul" in refused["known"]
    assert "add_node" not in [asked[0] for asked in fake_query.asked]
    for given in ({"node_type": "Vec Mul"}, {"node_type": "Mine"},
                  {"node_type": "Theirs", "unlisted": True}):
        assert "result" in reply(server.lw_add_node("light:Light", **given))
