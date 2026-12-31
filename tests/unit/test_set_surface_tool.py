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
    ({"smoothing": 0.5, "color": [1, 0, 0]}, "smoothing"),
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
