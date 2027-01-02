"""lw_set_surface edits the shader node's inputs in the exported node graph
(PLAN.md "lw_set_surface without the crash"). Uses the graph LightWave saved and
the stand-in ring of the envelope tests."""
import json

import pytest

from test_node_envelope_tools import NODE, lw  # noqa: F401


def stored(server, lw, name):
    return server._find_node_input(lw.text.split("\n"), NODE, name)["stored"]


def call(server, **props):
    return json.loads(server.lw_set_surface("CONNECTOR", **props))


def test_several_properties_go_in_with_one_import(server, lw):
    before = lw.text.split("\n")
    out = call(server, color=[0.2, 0.4, 1.0], luminosity=0.3, transparency=0.25)["result"]
    assert out["shader"] == NODE and "warning" not in out
    assert out["values"] == {"color": [0.2, 0.4, 1.0], "luminosity": 0.3, "transparency": 0.25}
    assert stored(server, lw, "Color") == [0.2, 0.4, 1.0]
    assert stored(server, lw, "Luminous") == [0.3]
    assert lw.imports == 1
    after = lw.text.split("\n")
    assert len(before) == len(after) and sum(a != b for a, b in zip(before, after)) == 3


def test_the_crashing_ring_command_is_gone(server, ring):
    assert "set_surface" not in server._RING_WRITE_COMMANDS
    assert not hasattr(ring, "_set_surface")


@pytest.mark.parametrize("props,said", [
    ({}, "nothing to set"),
    ({"glossiness": 0.5, "color": [1, 0, 0]}, "no glossiness"),
    ({"smoothing": 181, "color": [1, 0, 0]}, "0 to 180"),
    ({"smoothing": "on"}, "0 to 180"),
    ({"color": [1, 0]}, "[r, g, b]"),
    ({"color": 1}, "[r, g, b]"),
    ({"luminosity": [1]}, "a number"),
    ({"luminosity": float("nan")}, "a number"),
])
def test_refusals_change_nothing(server, lw, props, said):
    assert said in call(server, **props)["error"] and lw.imports == 0


def test_an_animated_input_is_refused(server, lw):
    server.lw_set_node_envelope(NODE, "Color")
    imports = lw.imports
    out = call(server, color=[1, 0, 0], luminosity=0.5)
    assert "color is animated" in out["error"] and lw.imports == imports


def test_other_shaders_and_unwired_surfaces_are_refused(server, lw):
    wired = lw.text
    lw.text = wired.replace(NODE, "Delta (1)")
    assert "Delta (1)" in call(server, color=[1, 0, 0])["error"]
    lw.text = wired[:wired.index("{ Connections")]
    assert "no shader" in call(server, color=[1, 0, 0])["error"]
    assert lw.imports == 0


def test_a_wired_input_is_warned_about(server, lw):
    lw.text = lw.text.replace("{ Connections\n", "{ Connections\n" + "".join(
        '  %s "%s"\n' % pair for pair in (("NodeName", NODE), ("InputName", "Color"),
                                         ("InputNodeName", "Input"),
                                         ("InputOutputName", "Color"))))
    assert "a wire feeds color" in call(server, color=[1, 0, 0])["result"]["warning"]


def test_a_change_that_did_not_take_is_an_error(server, lw):
    lw.ignore_import = True
    out = call(server, color=[1, 0, 0])
    assert "did not keep color" in out["error"]


def test_an_unknown_surface(server, lw):
    assert "surface not found" in json.loads(server.lw_set_surface("nope", diffuse=1))["error"]


# --- smoothing ----------------------------------------------------------------

@pytest.fixture
def smooth(server, lw, monkeypatch):
    """The ring's two smoothing commands on top of the graph ones."""
    graph, state = server._query, {"angle": 0.0, "reply": None}

    def query(command, arg="", timeout=5.0):
        if command == "set_smoothing":
            state["angle"] = float(arg.rsplit("|", 1)[1])
            return state["reply"] or {"result": {"smoothing": state["angle"]}}
        if command == "get_surface_info":
            return {"result": {"name": arg, "smoothing": state["angle"]}}
        return graph(command, arg, timeout)
    monkeypatch.setattr(server, "_query", query)
    return state


def test_smoothing_alone_leaves_the_nodes_alone(server, lw, smooth):
    lw.text = "a shader this tool does not know"
    assert call(server, smoothing=90)["result"]["values"] == {"smoothing": 90}
    assert smooth["angle"] == pytest.approx(1.5707963) and lw.imports == 0
    read = json.loads(server.lw_get_surface_info("CONNECTOR"))["result"]
    assert (read["smoothing"], read["smoothing_unit"]) == (90, "degrees")


def test_smoothing_together_with_a_color(server, lw, smooth):
    out = call(server, smoothing=40, color=[1, 0, 0])["result"]
    assert out["values"] == {"color": [1, 0, 0], "smoothing": 40} and lw.imports == 1


@pytest.mark.parametrize("answer, said", [
    ({"error": "not a graph command: set_smoothing"}, "older lw_mcp_ring.py"),
    ({"error": "surface not found: x"}, "surface not found"),
    ({"result": {"smoothing": 0.1}}, "LightWave holds 0.1")])
def test_smoothing_that_did_not_take_is_an_error(server, lw, smooth, answer, said):
    smooth["reply"] = answer
    assert said in call(server, smoothing=40)["error"]
    both = call(server, smoothing=40, color=[1, 0, 0])
    assert said in both["error"] and "The rest was" in both["error"]
    assert both["values"] == {"color": [1, 0, 0]}


def test_a_surface_that_is_not_there_is_passed_on(server, fake_query):
    fake_query.replies["get_surface_info"] = {"result": {"error": "surface not found: x"}}
    assert "surface not found" in json.loads(server.lw_get_surface_info("x"))["result"]["error"]
