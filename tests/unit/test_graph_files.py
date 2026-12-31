"""Node graphs as files: what LightWave would lose is refused, and the raw bytes
old shaders keep in the text come through. PLAN.md "Reference objects and raw bytes"."""

import pytest

import lw_mcp_config
import lw_mcp_nodevalues as nodevalues

NODE = "Principled BSDF (1)"
# As LightWave writes them: bytes that aren't UTF-8, a lone carriage return and the
# byte at which Windows' text mode ends a file.
RAW = '      "$!\udc90\x0e\r\x1a,!\udcff"'


def with_line(graph, line):
    """The graph with a line put into the shader's data."""
    lines = graph.split("\n")
    at = next(i for i, text in enumerate(lines[lines.index('    Name "%s"' % NODE):],
                                         lines.index('    Name "%s"' % NODE)) if "{ Data" in text)
    return "\n".join(lines[:at + 1] + [line] + lines[at + 1:])


EDITS = {
    "add": lambda ring: ring._add_node("s", "Image"),
    "wire": lambda ring: ring._rewire_nodes("s", "Surface", "Material", NODE, ""),
    "unwire": lambda ring: ring._rewire_nodes("s", "Surface", "Material", None, None),
    "move": lambda ring: ring._move_node("s", NODE, 5, 6),
    "remove": lambda ring: ring._remove_node("s", "Standard (1)"),
    "input": lambda ring: ring._set_node_input("s", NODE, "Roughness", [0.5])}


@pytest.mark.parametrize("edit", sorted(EDITS))
def test_a_reference_object_stops_the_edit(ring, fake_lwsdk_scene, template_graph, edit):
    text = with_line(template_graph, '      RefObject "Null (1)"')
    surface = fake_lwsdk_scene.add_surface("s", text)
    assert "reference object Null (1)" in EDITS[edit](ring)["error"]
    assert surface.loads == 0 and surface.text == text


@pytest.mark.parametrize("edit", sorted(EDITS))
def test_no_reference_object_is_no_obstacle(ring, fake_lwsdk_scene, template_graph, edit):
    surface = fake_lwsdk_scene.add_surface(
        "s", with_line(template_graph, '      RefObject "(none)"'))
    assert "error" not in EDITS[edit](ring) and surface.loads == 1


@pytest.mark.parametrize("edit", sorted(EDITS))
def test_raw_bytes_survive_the_edit(ring, fake_lwsdk_scene, template_graph, edit):
    surface = fake_lwsdk_scene.add_surface("s", with_line(template_graph, RAW))
    assert "error" not in EDITS[edit](ring)
    assert surface.loads == 1 and RAW in surface.text.split("\n")


def test_an_import_is_checked_in_the_plugin_too(ring, fake_lwsdk_scene, template_graph):
    surface = fake_lwsdk_scene.add_surface("s", template_graph)
    ring._write_graph(lw_mcp_config.exchange_path("g.txt"),
                      with_line(template_graph, '      RefObject "Null"'))
    assert "reference object Null" in ring._transfer_node_graph(
        "s", "g.txt", "ascii", "import")["error"]
    assert surface.loads == 0


# --- The server's side ------------------------------------------------------------

@pytest.fixture
def file_reply(server, monkeypatch):
    """Answers an export by leaving `bytes` in the exchange file, and keeps what an
    import wrote."""
    held = {"bytes": b"", "asked": []}

    def query(command, arg="", timeout=5.0):
        path = lw_mcp_config.exchange_path(server._GRAPH_FILE)
        held["asked"].append(command)
        if command == "export_node_graph":
            with open(path, "wb") as handle:
                handle.write(held["bytes"])
        else:
            with open(path, "rb") as handle:
                held["bytes"] = handle.read()
        return {"result": {"surface": "s"}}
    monkeypatch.setattr(server, "_query", query)
    return held


def test_the_server_keeps_every_byte(server, file_reply):
    raw = b'{ Nodes\r\n  "$!\x90\x0e\r\x1a,!\xff"\r\n}\r\n'
    file_reply["bytes"] = raw
    text, why = server._node_graph("s", "export")
    assert why is None and text.split("\n")[2] == "}"
    file_reply["bytes"] = b""
    assert server._node_graph("s", "import", text)[1] is None
    assert file_reply["bytes"] == raw


def test_the_server_does_not_send_a_graph_with_a_reference_object(server, file_reply):
    text, why = server._node_graph("s", "import", '{ Nodes\n  RefObject "Null (1)"\n}\n')
    assert text is None and "reference object Null (1)" in why
    assert file_reply["asked"] == []
    for name in ("(none)", ""):
        assert server._node_graph("s", "import", '  RefObject "%s"\n' % name)[1] is None


def test_an_old_standard_shader_is_not_a_simple_node():
    lines = ["{ Nodes", '  Server "Standard"', "  { Tag", '    RealName "Standard"',
             '    Name "Standard (1)"', "    { Data", "      { StandardAttributes",
             "        { Metadata", "          Version 1", "        }", "      }", "    }", "  }", "}"]
    assert nodevalues.values(lines, "Standard (1)") == []


def test_the_node_with_the_reference_object_can_be_removed(ring, fake_lwsdk_scene, template_graph):
    fake_lwsdk_scene.add_surface("s", with_line(template_graph, '      RefObject "Null (1)"'))
    assert ring._remove_node("s", NODE)["removed"] is True
