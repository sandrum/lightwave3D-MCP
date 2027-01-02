"""
server.py's MCP tools, with Layout replaced by a recorder (`fake_layout`)
and the read path by canned replies (`fake_query`).

Two kinds of check:
- refusals: input LightWave would answer with a modal error dialog (which
  blocks Layout until someone clicks OK) must be refused before anything is
  sent - so these assert fake_layout.calls stays empty;
- command sequences: the exact commands a tool sends, in the form Cmd
  History shows them, as confirmed live (see PLAN.md).
"""
import os
import asyncio
import inspect
import json

import pytest


def reply(result_json):
    return json.loads(result_json)


# --- registration ---------------------------------------------------------

def test_every_tool_function_is_registered(server):
    registered = {tool.name for tool in asyncio.run(server.mcp.list_tools())}
    defined = {name for name, obj in vars(server).items()
               if inspect.isfunction(obj) and obj.__module__ == "server"
               and (name.startswith("lw_") or name.startswith("modeler_"))}
    assert defined == registered


def test_no_tool_advertises_an_output_schema(server):
    # An output schema means the reply is also sent wrapped and escaped.
    tools = asyncio.run(server.mcp.list_tools())
    schemas = [getattr(tool, "output_schema", None) or getattr(tool, "outputSchema", None)
               for tool in tools]  # mcp 2.x and 1.x spellings
    assert tools and not any(schemas)


def test_a_reply_is_sent_once_as_plain_json(server, fake_layout, fake_query):
    result = asyncio.run(server.mcp.call_tool(
        "lw_set_channel_controller", {"item": "Box", "channel": "Q", "controller": 1}))
    content = getattr(result, "content", result)
    assert "channel must be" in json.loads(content[0].text)["error"]
    assert getattr(result, "structured_content", None) is None


def test_mtime_of_a_missing_file_is_none(server, tmp_path):
    # The reply file briefly doesn't exist while the plug-in replaces it.
    assert server._file_version(str(tmp_path / "nope.json")) is None


# --- bones ----------------------------------------------------------------

def test_set_bone_mode_selects_then_sets(server, fake_layout, fake_query):
    fake_query.replies["ids"] = {"WeightTest": "10000000"}
    fake_query.replies["get_bone_mode"] = {"result": {"bone_mode": "full_morphed_positions"}}
    result = reply(server.lw_set_bone_mode("WeightTest", "full_morphed_positions"))
    assert fake_layout.calls == ["SelectItem 10000000", "BoneMode 1"]
    assert result["state"]["bone_mode"] == "full_morphed_positions"


def test_set_bone_mode_refuses_unknown_mode(server, fake_layout, fake_query):
    assert "error" in reply(server.lw_set_bone_mode("WeightTest", "sideways"))
    assert fake_layout.calls == []


def test_set_bone_type(server, fake_layout, fake_query):
    server.lw_set_bone("40010000", bone_type="joint")
    assert fake_layout.calls == ["SelectItem 40010000", "BoneType 1"]


def test_set_bone_refuses_unknown_type(server, fake_layout, fake_query):
    assert "error" in reply(server.lw_set_bone("40010000", bone_type="elbow"))
    assert fake_layout.calls == []


# --- lights ---------------------------------------------------------------

@pytest.mark.parametrize("value", [2, -1])
def test_light_falloff_only_takes_0_or_1(server, fake_layout, fake_query, value):
    # LightWave 2019's Intensity Falloff is Off / Inv Distance^2 only.
    assert "error" in reply(server.lw_set_light("Light", falloff_type=value))
    assert fake_layout.calls == []


def test_light_falloff_is_sent_after_selecting_the_light(server, fake_layout, fake_query):
    fake_query.replies["ids"] = {"Light": "20000000"}
    server.lw_set_light("Light", falloff_type=1)
    assert fake_layout.calls == ["SelectItem 20000000", "LightFalloffType 1"]


# --- render settings ------------------------------------------------------

def test_gpu_noise_filter_is_refused(server, fake_layout, fake_query):
    # NoiseFilter 2 pops a modal "no supported GPU" dialog on machines
    # without one.
    assert "error" in reply(server.lw_set_render_options(noise_filter="gpu"))
    assert fake_layout.calls == []


def test_render_options_send_the_confirmed_commands(server, fake_layout, fake_query):
    server.lw_set_render_options(raytrace_reflection=False, polygon_intersection="watertight",
                                 noise_filter="cpu", ray_recursion_limit=12)
    assert fake_layout.calls == ["RayTraceReflection 0", "RayRecursionLimit 12",
                                 "RenderAlgorithm 1", "NoiseFilter 1"]


def test_antialiasing_toggles_adaptive_only_when_it_differs(server, fake_layout, fake_query):
    fake_query.replies["ids"] = {"Camera": "30000000"}
    fake_query.replies["get_antialiasing"] = {"result": {"adaptive_sampling": 1}}
    server.lw_set_antialiasing("Camera", adaptive_sampling=True, min_samples=2)
    assert fake_layout.calls == ["SelectItem 30000000", "MinAntialiasing 2"]

    fake_layout.calls[:] = []
    server.lw_set_antialiasing("Camera", adaptive_sampling=False)
    assert fake_layout.calls == ["SelectItem 30000000", "AdaptiveSampling"]


# --- colour space ---------------------------------------------------------

AVAILABLE = {"result": {"available": {"rgb": ["Linear", "sRGB", "rec709", "Cineon", "ciexyz"],
                                      "alpha": ["Linear", "sRGB", "rec709"]}}}


def test_colour_space_names_are_matched_case_insensitively(server, fake_layout, fake_query):
    fake_query.replies["get_color_space"] = AVAILABLE
    server.lw_set_color_space(final_render="srgb", auto_sense=True)
    assert fake_layout.calls == ["ColorSpaceOutput sRGB", "ColorSpaceAutoSense 1"]


def test_unknown_colour_space_is_refused(server, fake_layout, fake_query):
    fake_query.replies["get_color_space"] = AVAILABLE
    assert "error" in reply(server.lw_set_color_space(final_render="bogus"))
    assert fake_layout.calls == []


def test_alpha_slot_only_takes_alpha_spaces(server, fake_layout, fake_query):
    fake_query.replies["get_color_space"] = AVAILABLE
    assert "error" in reply(server.lw_set_color_space(alpha="Cineon"))
    assert fake_layout.calls == []


# --- per-object GI --------------------------------------------------------

def gi_state(enabled=True, mode="global"):
    return {"result": {"gi_enabled": enabled, "gi_mode_name": mode}}


def test_object_gi_refused_when_gi_is_off(server, fake_layout, fake_query):
    fake_query.replies["ids"] = {"connector_01": "10000001"}
    fake_query.replies["get_object_gi"] = gi_state(enabled=False)
    assert "error" in reply(server.lw_set_object_gi("connector_01", mode="interpolated",
                                                    angular_tolerance=40))
    assert fake_layout.calls == []


def test_object_gi_refused_in_the_wrong_mode(server, fake_layout, fake_query):
    fake_query.replies["ids"] = {"connector_01": "10000001"}
    fake_query.replies["get_object_gi"] = gi_state(mode="global")
    assert "error" in reply(server.lw_set_object_gi("connector_01", angular_tolerance=40))
    assert "error" in reply(server.lw_set_object_gi("connector_01", mode="interpolated",
                                                    brute_force_rays=4))
    assert fake_layout.calls == []


def test_object_gi_sends_degrees_unconverted(server, fake_layout, fake_query):
    # Cmd History logs 1 - cos(angle), but the command takes plain degrees.
    fake_query.replies["ids"] = {"connector_01": "10000001"}
    fake_query.replies["get_object_gi"] = gi_state()
    server.lw_set_object_gi("connector_01", mode="interpolated", angular_tolerance=35,
                            primary_rays=200)
    assert fake_layout.calls == ["SelectItem 10000001", "ObjGIUseGlobal 2",
                                 "ObjGIRadiosityTolerance 35", "ObjGIRaysPerEvaluation 200"]


# --- node tools: argument packing -----------------------------------------

def test_connect_nodes_passes_names_to_the_plug_in(server, fake_query):
    server.lw_connect_nodes(from_node="Standard (1)", input_name="Material")
    assert fake_query.asked[-1] == ("connect_nodes",
                                    "CONNECTOR|Standard (1)|Surface|Material|")


def test_set_node_input_encodes_lists_as_json(server, fake_query):
    server.lw_set_node_input("Principled BSDF (1)", "Color", [1, 0, 0])
    assert fake_query.asked[-1] == ("set_node_input",
                                    "CONNECTOR|Principled BSDF (1)|Color|[1, 0, 0]")


def test_node_key_tools_pass_their_arguments_to_the_plug_in(server, fake_query):
    server.lw_set_node_key("Principled BSDF (1)", "Roughness", 30, 0.7)
    assert fake_query.asked[-1] == ("set_node_key", "CONNECTOR|Principled BSDF (1)|Roughness|30|0.7")
    server.lw_delete_node_key("Principled BSDF (1)", "Roughness", 15)
    assert fake_query.asked[-1] == ("delete_node_key", "CONNECTOR|Principled BSDF (1)|Roughness|15")



# --- content type directories ---------------------------------------------

def test_content_type_panel_labels_are_translated(server, fake_layout, fake_query):
    fake_query.replies["get_content_directories"] = {"result": {"directories": {"VertCache": "C:/x"}}}
    result = reply(server.lw_set_content_type_directory("Vertex Cache", "C:/x"))
    assert fake_layout.calls == ["ContentTypeDirectory VertCache C:/x"]
    assert result["now"] == "C:/x"


@pytest.mark.parametrize("content_type", ["Output Directory", "Image Cache", "Animations",
                                          "Hierarchies"])
def test_unsettable_content_types_are_refused(server, fake_layout, fake_query, content_type):
    # LightWave ignores these, or (Image Cache) pops a modal dialog - refuse before sending.
    assert "can't be set by command" in reply(
        server.lw_set_content_type_directory(content_type, "C:/x"))["error"]
    assert fake_layout.calls == []


@pytest.mark.parametrize("folder,sent", [
    (r"D:\My Projects\Scenes", '"D:\\My Projects\\Scenes"'),
    ("D:\\My Projects\\", '"D:\\My Projects\\\\"'),      # the last backslash is doubled
    (r"sub folder", '"sub folder"'),
    ("D:\\NoSpaces\\", "D:\\NoSpaces\\"),
])
def test_a_folder_with_spaces_is_quoted(server, fake_layout, fake_query, folder, sent):
    fake_query.replies["get_content_directories"] = {"result": {"directories": {"Scenes": folder}}}
    result = reply(server.lw_set_content_type_directory("Scenes", folder))
    assert fake_layout.calls == ["ContentTypeDirectory Scenes " + sent]
    assert result["now"] == folder


def test_a_folder_that_reads_back_differently_is_an_error(server, fake_layout, fake_query):
    fake_query.replies["get_content_directories"] = {"result": {"directories": {"Scenes": "D:/My"}}}
    result = reply(server.lw_set_content_type_directory("Scenes", "D:/My Projects"))
    assert "did not take" in result["error"] and result["now"] == "D:/My"


@pytest.mark.parametrize("folder", ["", "  ", 'D:/a "b"', "D:/a\nQuit"])
def test_a_folder_that_cannot_be_sent(server, fake_layout, fake_query, folder):
    assert "dirname must be" in reply(server.lw_set_content_type_directory("Scenes", folder))["error"]
    assert fake_layout.calls == []


def test_unknown_content_type_is_refused(server, fake_layout, fake_query):
    assert "unknown content type" in reply(server.lw_set_content_type_directory("Bogus", "C:/x"))["error"]
    assert fake_layout.calls == []



# --- dialog handling ------------------------------------------------------

def test_alert_level_names_map_to_confirmed_numbers(server, fake_layout):
    for name, number in (("high", 0), ("medium", 1), ("Low", 2)):
        fake_layout.calls[:] = []
        server.lw_set_dialog_handling(alert_level=name)
        assert fake_layout.calls == ["AlertLevel %d" % number]


def test_auto_confirm_sends_one_or_zero(server, fake_layout):
    server.lw_set_dialog_handling(auto_confirm=True)
    server.lw_set_dialog_handling(auto_confirm=False)
    assert fake_layout.calls == ["AutoConfirm 1", "AutoConfirm 0"]


def test_both_settings_are_sent_in_order(server, fake_layout):
    server.lw_set_dialog_handling(alert_level="low", auto_confirm=True)
    assert fake_layout.calls == ["AlertLevel 2", "AutoConfirm 1"]


def test_bad_alert_level_or_nothing_sends_nothing(server, fake_layout):
    assert "error" in reply(server.lw_set_dialog_handling(alert_level="loud"))
    assert "error" in reply(server.lw_set_dialog_handling())
    assert fake_layout.calls == []


def test_an_answer_within_the_same_clock_tick_is_seen(server, fake_layout, monkeypatch, tmp_path):
    """Two answers can carry the same time; each is a new file."""
    path = tmp_path / "answer.json"
    path.write_text("1")
    os.utime(path, ns=(10 ** 18, 10 ** 18))
    monkeypatch.setattr(server, "RESPONSE_PATH", str(path))

    def ring(topic, command):
        new = tmp_path / "answer.tmp"
        new.write_text("2")
        os.utime(new, ns=(10 ** 18, 10 ** 18))
        os.replace(new, path)
    monkeypatch.setattr(server, "_layout", lambda: type("L", (), {"Ring": staticmethod(ring)}))
    assert server._ask_ring("ping", timeout=0.5) == 2


def test_node_changes_keep_their_slower_pace(server, monkeypatch, tmp_path):
    monkeypatch.setattr(server, "RESPONSE_PATH", str(tmp_path / "never.json"))
    monkeypatch.setattr(server, "GRAPH_REQUEST_PATH", str(tmp_path / "request.json"))
    quiet = {"Ring": staticmethod(lambda *a: None), "_send_command": staticmethod(lambda *a: None)}
    monkeypatch.setattr(server, "_layout", lambda: type("L", (), quiet))
    monkeypatch.setitem(server._undo_hazard, "ring_write", False)
    monkeypatch.setitem(server._last_command, "at", None)
    ask = server._ask_ring
    monkeypatch.setattr(server, "_ask_ring", lambda *a, **k: {"result": True})     # graph_ready
    for command, pace in (("ping", 0.005), ("import_node_graph", 0.1)):
        pauses = []
        monkeypatch.setattr(server.time, "sleep", pauses.append)
        ask(command, timeout=0.01)
        assert set(pauses) == {pace}


@pytest.fixture
def layout_with_ring(server, monkeypatch, tmp_path):
    """A Layout whose ring and graph plug-in answer through the real files."""
    class Layout(object):
        ready, asked, sent, works = {"result": True}, [], [], True

        def answer(self, payload):
            new = tmp_path / "answer.tmp"
            new.write_text(json.dumps(payload))
            os.replace(new, tmp_path / "answer.json")

        def Ring(self, topic, command):
            self.asked.append(command)
            if self.ready is not None:
                self.answer(self.ready)

        def _send_command(self, command, args):
            self.sent.append((command, args))
            if self.works:
                with open(server.GRAPH_REQUEST_PATH, encoding="utf-8") as handle:
                    self.answer({"result": json.load(handle)})
    layout = Layout()
    layout.asked, layout.sent = [], []
    monkeypatch.setattr(server, "RESPONSE_PATH", str(tmp_path / "answer.json"))
    monkeypatch.setattr(server, "GRAPH_REQUEST_PATH", str(tmp_path / "request.json"))
    monkeypatch.setattr(server, "_layout", lambda: layout)
    monkeypatch.setitem(server._undo_hazard, "ring_write", False)
    return layout


def test_graph_changes_go_to_the_plug_in_that_announces_them(server, layout_with_ring):
    arg = "Lack \u00e9|Image (1)|10|20"
    assert server._ask_ring("move_node", arg) == {"result": {"command": "move_node", "arg": arg}}
    assert layout_with_ring.asked == ["graph_ready"]
    assert layout_with_ring.sent == [("Generic_LW_MCP_Graph", [])]
    assert server._undo_hazard["ring_write"] is True


@pytest.mark.parametrize("ready, words", [
    ({"error": "unknown command: graph_ready"}, "older lw_mcp_ring.py"), (None, "loaded AND activated")])
def test_nothing_is_sent_without_that_plug_in(server, layout_with_ring, monkeypatch, ready, words):
    """Layout opens an Error window at a command it doesn't know."""
    layout_with_ring.ready = ready
    clock = iter(range(1000))
    monkeypatch.setattr(server.time, "time", lambda: next(clock))
    assert words in server._ask_ring("import_node_graph", "s|f|ascii")["error"]
    assert layout_with_ring.sent == [] and server._undo_hazard["ring_write"] is False


def test_a_request_nobody_took_is_removed(server, layout_with_ring):
    layout_with_ring.works = False
    assert "did not finish" in server._ask_ring("add_node", "s|Scalar|0|0", timeout=0.05)["error"]
    assert not os.path.exists(server.GRAPH_REQUEST_PATH)
