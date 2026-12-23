"""Animating surface node inputs. The tools edit the node graph text the ring
saves and load it back, so the tests use a graph LightWave really saved
(tests/data/principled_wired.txt). What LightWave does with the edited text was
confirmed live (PLAN.md "Surface node envelopes")."""
import json
import os
import types

import pytest

import lw_mcp_config

NODE = "Principled BSDF (1)"
GRAPH = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                     "data", "principled_wired.txt")


def reply(text):
    return json.loads(text)


@pytest.fixture
def lw(server, monkeypatch):
    """A stand-in for the ring's two graph commands, holding the graph text."""
    with open(GRAPH) as handle:
        state = types.SimpleNamespace(text=handle.read(), imports=0, ignore_import=False)

    def _query(command, arg="", timeout=5.0):
        surface, name, mode = arg.split("|")
        path = lw_mcp_config.exchange_path(name)
        assert mode == "ascii"
        if surface != "CONNECTOR":
            return {"result": {"error": "surface not found: %s" % surface}}
        if command == "export_node_graph":
            with open(path, "w") as handle:
                handle.write(state.text)
        else:
            assert command == "import_node_graph"
            state.imports += 1
            if not state.ignore_import:
                with open(path) as handle:
                    state.text = handle.read()
        return {"result": {"bytes": 1}}

    monkeypatch.setattr(server, "_query", _query)
    monkeypatch.setattr(server, "_timing", lambda: {"fps": 30.0})
    monkeypatch.setattr(server, "_host_is_local", lambda: True)
    return state


def envelope_of(server, lw, name):
    return server._find_node_input(lw.text.split("\n"), NODE, name)


def test_an_input_is_given_a_key_holding_its_present_value(server, lw):
    out = reply(server.lw_set_node_envelope(NODE, "Roughness"))["result"]
    assert out["keys"] == [{"frame": 0, "value": 0.1, "shape": "tcb"}]
    assert out["pre_behavior"] == out["post_behavior"] == "constant"
    found = envelope_of(server, lw, "Roughness")
    assert len(found["curves"]) == 1 and found["curves"][0]["keys"][0]["value"] == 0.1


def test_keys_are_sorted_converted_to_seconds_and_shaped(server, lw):
    out = reply(server.lw_set_node_envelope(NODE, "Roughness", [
        {"frame": 30, "value": 0.8, "shape": "linear"}, {"frame": 0, "value": 0.2}]))["result"]
    assert [(k["frame"], k["value"], k["shape"]) for k in out["keys"]] == \
        [(0, 0.2, "tcb"), (30, 0.8, "linear")]
    keys = envelope_of(server, lw, "Roughness")["curves"][0]["keys"]
    assert [(k["time"], k["shape"]) for k in keys] == [(0.0, 0), (1.0, 3)]


def test_a_colour_gets_one_envelope_per_part(server, lw):
    out = reply(server.lw_set_node_envelope(NODE, "Color", [
        {"frame": 0, "value": [1, 0, 0]}, {"frame": 30, "value": [0, 0, 1]}]))["result"]
    assert out["keys"][1] == {"frame": 30, "value": [0, 0, 1], "shape": "tcb"}
    curves = envelope_of(server, lw, "Color")["curves"]
    assert [[k["value"] for k in c["keys"]] for c in curves] == [[1, 0], [0, 0], [0, 1]]


def test_new_keys_replace_the_old_and_keep_the_behaviours(server, lw):
    server.lw_set_node_envelope(NODE, "Roughness", [{"frame": 0, "value": 0.2}],
                                pre_behavior="repeat", post_behavior="oscillate")
    out = reply(server.lw_set_node_envelope(NODE, "Roughness",
                                            [{"frame": 15, "value": 0.4}]))["result"]
    assert [k["frame"] for k in out["keys"]] == [15]
    assert (out["pre_behavior"], out["post_behavior"]) == ("repeat", "oscillate")
    assert len(envelope_of(server, lw, "Roughness")["curves"]) == 1


def test_behaviours_alone_keep_the_keys(server, lw):
    server.lw_set_node_envelope(NODE, "Roughness", [{"frame": 30, "value": 0.6}])
    out = reply(server.lw_set_node_envelope(NODE, "Roughness", post_behavior="repeat"))["result"]
    assert out["keys"] == [{"frame": 30, "value": 0.6, "shape": "tcb"}]
    assert out["post_behavior"] == "repeat"


def test_another_inputs_envelope_and_the_wiring_are_untouched(server, lw):
    server.lw_set_node_envelope(NODE, "Roughness", [{"frame": 0, "value": 0.3}])
    server.lw_set_node_envelope(NODE, "Specular", [{"frame": 0, "value": 0.7}])
    assert envelope_of(server, lw, "Roughness")["curves"][0]["keys"][0]["value"] == 0.3
    assert "InputNodeName \"Principled BSDF (1)\"" in lw.text


def test_an_envelope_is_removed_and_the_first_value_kept(server, lw):
    original = lw.text
    server.lw_set_node_envelope(NODE, "Roughness", [{"frame": 0, "value": 0.25},
                                                    {"frame": 30, "value": 0.9}])
    out = reply(server.lw_remove_node_envelope(NODE, "Roughness"))["result"]
    assert out["value"] == [0.25] and out["animated"] is False
    assert "{ Envelopes" not in lw.text
    assert len(lw.text.split("\n")) == len(original.split("\n"))


def test_removing_can_set_the_value(server, lw):
    server.lw_set_node_envelope(NODE, "Color")
    out = reply(server.lw_remove_node_envelope(NODE, "Color", value=[0.1, 0.2, 0.3]))["result"]
    assert out["value"] == [0.1, 0.2, 0.3]


@pytest.mark.parametrize("kwargs", [
    {"keys": []}, {"keys": "x"}, {"keys": [{"frame": 0}]}, {"keys": [{"value": 1}]},
    {"keys": [{"frame": 0, "value": "a"}]}, {"keys": [{"frame": 0, "value": 1, "tension": 1}]},
    {"keys": [{"frame": 0, "value": 1, "shape": "hermite"}]},
    {"keys": [{"frame": 0, "value": 1}, {"frame": 0.0, "value": 2}]},
    {"keys": [{"frame": 0, "value": [1, 2, 3]}]}, {"pre_behavior": "loop"},
])
def test_bad_keys_load_nothing(server, lw, kwargs):
    assert "error" in reply(server.lw_set_node_envelope(NODE, "Roughness", **kwargs))
    assert lw.imports == 0


@pytest.mark.parametrize("node,name,surface", [
    ("Missing", "Roughness", "CONNECTOR"), (NODE, "Missing", "CONNECTOR"),
    (NODE, "Roughness", "Nope"),
])
def test_an_unknown_target_loads_nothing(server, lw, node, name, surface):
    assert "error" in reply(server.lw_set_node_envelope(node, name, surface=surface))
    assert lw.imports == 0


def test_a_second_envelope_needs_keys(server, lw):
    server.lw_set_node_envelope(NODE, "Roughness")
    out = reply(server.lw_set_node_envelope(NODE, "Roughness"))
    assert "already has an envelope" in out["error"] and lw.imports == 1


def test_removing_what_is_not_animated_is_refused(server, lw):
    assert "has no envelope" in reply(server.lw_remove_node_envelope(NODE, "Roughness"))["error"]
    assert lw.imports == 0


def test_a_load_that_changes_nothing_is_an_error(server, lw):
    lw.ignore_import = True
    assert "error" in reply(server.lw_set_node_envelope(NODE, "Roughness"))


def test_no_file_is_left_behind(server, lw):
    server.lw_set_node_envelope(NODE, "Roughness")
    assert not os.path.exists(lw_mcp_config.exchange_path(server._GRAPH_FILE))


def test_loading_a_graph_counts_as_a_ring_write_for_undo(server):
    assert "import_node_graph" in server._RING_WRITE_COMMANDS


@pytest.mark.parametrize("name", ["", "..", "a/b.txt", "..\\b.txt", "C:\\x.txt"])
def test_the_ring_only_takes_a_bare_file_name(ring, name):
    out = ring._transfer_node_graph("CONNECTOR", name, "ascii", "export")
    assert "bare file name" in out["error"]
