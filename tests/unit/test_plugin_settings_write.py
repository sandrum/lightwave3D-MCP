"""Writing a plug-in's saved settings: edit its block in a scene copy and load
the copy (PLAN.md "Plug-in settings"). The save, load and read-back are
replaced here; what is checked is the edit, the order of commands and the
refusals."""
import json
import os

import pytest

SCENE = """LWSC
5
AddNullObject 10000000 Box
ChangeObject 0
Plugin ItemMotionHandler 1 LW_Oscillator
Channels 0 0 0.00 4.00
 1.0 1.0 0.0 0.0 0.0
EndPlugin
Plugin DisplacementHandler 7 LW_Deform::Bend
Version 2
1
EndPlugin
LoadObjectLayer 1 10000001 C:Users/me/Other.lwo
Plugin DisplacementHandler 7 LW_Deform::Twist
Version 9
EndPlugin
AddCamera 30000000
CameraName Camera
Plugin VolumetricHandler 1 LW_GroundFog
3
-4
EndPlugin
Plugin ImageFilterHandler 1 LW_PyNegative
PCore C:Program Files/x/negative.py
EndPlugin
"""


def reply(text):
    return json.loads(text)


OSC = ["Channels 0 0 0.00 4.00", " 1.0 1.0 0.0 0.0 0.0"]
OSC_NEW = ["Channels 0 0 0.00 4.00", " 9.0 1.0 0.0 0.0 0.0"]


@pytest.fixture
def flow(server, fake_query, monkeypatch):
    """A scene whose copy is SCENE; `loaded` collects the edited text handed to the
    loader and `after` is what the read-back sees (default: the edit took)."""
    fake_query.replies["ids"] = {"Box": "10000000", "Other": "10000001"}
    state = type(
        "State", (), {"loaded": [], "load_result": None, "after": None, "folders": []})()

    def write(path, overwrite, action):
        state.folders.append(os.path.dirname(path))
        with open(path, "w", encoding="utf-8", newline="") as handle:
            handle.write(SCENE)
        return {"path": path, "written": True, "size": len(SCENE)}

    def load(path):
        with open(path, encoding="utf-8", newline="") as handle:
            state.loaded.append(handle.read())
        return state.load_result

    def read_back():
        if state.after is not None:
            return state.after, None
        return state.loaded[-1], None

    monkeypatch.setattr(server, "_host_is_local", lambda: True)
    monkeypatch.setattr(server, "_write_file", write)
    monkeypatch.setattr(server, "_load_edited_scene", load)
    monkeypatch.setattr(server, "_copy_scene_objects", lambda text, folder, only=None: ({}, None))
    monkeypatch.setattr(server, "_scene_text", read_back)
    return state


def test_only_the_named_blocks_body_changes(server, flow):
    out = reply(server.lw_set_plugin_settings("ItemMotionHandler", 1, OSC_NEW, "Box"))["result"]
    assert out["changed"] is True and out["lines"] == OSC_NEW and out["name"] == "LW_Oscillator"
    assert flow.loaded[0] == SCENE.replace(" 1.0 1.0 0.0 0.0 0.0", " 9.0 1.0 0.0 0.0 0.0")


def test_the_same_number_on_another_item_is_left_alone(server, flow):
    new = ["Version 2", "5"]
    reply(server.lw_set_plugin_settings("DisplacementHandler", 7, new, "Box"))
    assert "Version 2\n5\nEndPlugin" in flow.loaded[0]
    assert "Version 9\nEndPlugin" in flow.loaded[0]


def test_scene_wide_plugins_need_no_item(server, flow):
    out = reply(server.lw_set_plugin_settings("VolumetricHandler", 1, ["3", "-9"]))["result"]
    assert out["lines"] == ["3", "-9"] and out["item"] is None
    assert "3\n-9\nEndPlugin" in flow.loaded[0]


def test_crlf_files_keep_their_line_endings(server, flow, monkeypatch):
    crlf = SCENE.replace("\n", "\r\n")

    def write(path, overwrite, action):
        with open(path, "w", encoding="utf-8", newline="") as handle:
            handle.write(crlf)
        return {"path": path, "written": True, "size": len(crlf)}

    monkeypatch.setattr(server, "_write_file", write)
    reply(server.lw_set_plugin_settings("ItemMotionHandler", 1, OSC_NEW, "Box"))
    assert flow.loaded[0] == crlf.replace(" 1.0 1.0 0.0 0.0 0.0", " 9.0 1.0 0.0 0.0 0.0")


def test_the_warning_tells_the_user_the_scene_filename_changed(server, flow):
    out = reply(server.lw_set_plugin_settings("ItemMotionHandler", 1, OSC_NEW, "Box"))["result"]
    assert "lw_save_scene_as" in out["warning"]


def test_identical_lines_load_nothing(server, flow):
    out = reply(server.lw_set_plugin_settings("ItemMotionHandler", 1, OSC, "Box"))["result"]
    assert out["changed"] is False and flow.loaded == []


def test_a_different_line_count_is_refused_with_the_current_lines(server, flow):
    out = reply(server.lw_set_plugin_settings("ItemMotionHandler", 1, OSC[:1], "Box"))
    assert "2 entries" in out["error"] and out["current"] == OSC and flow.loaded == []


@pytest.mark.parametrize("lines", [[], "text", None, [1, 2], ["a\nb", "c"], ["a", "b\r"]])
def test_lines_must_be_single_line_strings(server, flow, lines):
    assert "lines must be" in reply(
        server.lw_set_plugin_settings("ItemMotionHandler", 1, lines, "Box"))["error"]
    assert flow.loaded == [] and flow.folders == []


@pytest.mark.parametrize("args", [
    ("Nope", 1, "Box"), ("ItemMotionHandler", 0, "Box"), ("ItemMotionHandler", True, "Box"),
    ("ItemMotionHandler", 1, ""), ("ImageFilterHandler", 1, "Box"),
    ("ItemMotionHandler", 1, "Ghost")])
def test_a_bad_request_is_refused_before_saving_anything(server, flow, args):
    out = reply(server.lw_set_plugin_settings(args[0], args[1], OSC, args[2]))
    assert "error" in out and flow.folders == [] and flow.loaded == []


def test_a_missing_plugin_is_reported(server, flow):
    out = reply(server.lw_set_plugin_settings("ItemMotionHandler", 5, OSC, "Box"))
    assert "no ItemMotionHandler plug-in number 5" in out["error"] and flow.loaded == []


def test_a_load_failure_is_returned(server, flow):
    flow.load_result = "LightWave did not load the edited scene within 20 seconds"
    out = reply(server.lw_set_plugin_settings("ItemMotionHandler", 1, OSC_NEW, "Box"))
    assert "did not load" in out["error"]


def test_a_plugin_that_rewrites_the_value_is_caught_by_the_read_back(server, flow):
    flow.after = SCENE          # the plug-in refused the edit: the old body comes back
    out = reply(server.lw_set_plugin_settings("ItemMotionHandler", 1, OSC_NEW, "Box"))
    assert "read back differently" in out["error"] and out["read_back"] == OSC


def test_lightwave_rewriting_a_number_is_not_a_difference(server, flow):
    flow.after = SCENE.replace(" 1.0 1.0 0.0 0.0 0.0",
                               "  9.0000000 1.0000000 0.0000000 0.0000000 0.0000000")
    out = reply(server.lw_set_plugin_settings("ItemMotionHandler", 1, OSC_NEW, "Box"))["result"]
    assert out["changed"] is True and out["lines"][1].startswith("  9.0000000")


def test_the_same_values_written_differently_load_nothing(server, flow):
    same = [OSC[0], " 1 1.0000000 0.00 0 0.0"]
    out = reply(server.lw_set_plugin_settings("ItemMotionHandler", 1, same, "Box"))["result"]
    assert out["changed"] is False and flow.loaded == []


@pytest.mark.parametrize("a,b,same", [
    ("2.5", "2.5000000", True),
    (" 2.5  1", "2.5 1", True),
    ("2", "2.0000000", True),
    ("0.001", "1.0e-3", True),
    ("2.1", "2.0999999", True),                 # single precision
    ("2.5", "2.5001", False),
    ("1000000", "1000001", False),              # whole numbers are exact
    ("10000e00", "10000000", False),            # an item id is not a number
    ("Version 2", "Version 3", False),
    ("1 2", "1 2 3", False),
    ('"two  words" 1.0', '"two words" 1.0', False),
    ('"name" 1.0', '"name" 1.0', True),
    ("nan", "nan", True),
])
def test_comparing_settings_lines(server, a, b, same):
    assert server._same_settings([a], [b]) is same
    assert server._same_settings([a], [b, b]) is False


def test_the_temporary_folder_is_removed_even_when_the_load_fails(server, flow):
    flow.load_result = "nope"
    server.lw_set_plugin_settings("ItemMotionHandler", 1, OSC_NEW, "Box")
    assert flow.folders and not any(os.path.exists(f) for f in flow.folders)


def test_a_remote_layout_is_refused(server, flow, monkeypatch):
    monkeypatch.setattr(server, "_host_is_local", lambda: False)
    out = reply(server.lw_set_plugin_settings("ItemMotionHandler", 1, OSC_NEW, "Box"))
    assert "same machine" in out["error"] and flow.folders == []


def test_a_scene_copy_that_never_appears_is_reported(server, flow, monkeypatch):
    monkeypatch.setattr(server, "_write_file",
                        lambda p, o, a: {"path": p, "written": False, "warning": "no file appeared"})
    out = reply(server.lw_set_plugin_settings("ItemMotionHandler", 1, OSC_NEW, "Box"))
    assert out == {"error": "no file appeared"}


# --- the load itself -------------------------------------------------------

LOADED = os.path.join(os.path.abspath(os.sep), "tmp", "lwmcp_x", "scene.lws")
CONTENT = os.path.join(os.path.abspath(os.sep), "Projects", "my content")


def test_the_load_answers_the_prompt_and_puts_the_content_directory_back(
        server, fake_layout, fake_query):
    fake_query.replies["get_content_directories"] = {
        "result": {"directories": {"Content": CONTENT}}}
    fake_query.replies["get_scene_info"] = {"result": {"filename": LOADED}}
    assert server._load_edited_scene(LOADED) is None
    assert fake_layout.calls == [
        "ContentDirectory " + os.path.dirname(LOADED), "AutoConfirm 1", "LoadScene " + LOADED,
        "AutoConfirm 0", "ContentDirectory " + CONTENT]


def test_the_load_waits_until_the_scene_reports_the_new_file(server, fake_layout, fake_query):
    fake_query.replies["get_content_directories"] = {
        "result": {"directories": {"Content": CONTENT}}}
    fake_query.replies["get_scene_info"] = [
        {"result": {"filename": "(unnamed)"}}, {"error": "timed out"},
        {"result": {"filename": LOADED}}]
    assert server._load_edited_scene(LOADED) is None
    assert [c for c, _ in fake_query.asked].count("get_scene_info") == 3


def test_a_scene_that_never_loads_is_reported_and_everything_is_put_back(
        server, fake_layout, fake_query):
    fake_query.replies["get_content_directories"] = {
        "result": {"directories": {"Content": CONTENT}}}
    fake_query.replies["get_scene_info"] = {"result": {"filename": "(unnamed)"}}
    assert "did not load" in server._load_edited_scene(LOADED)
    assert fake_layout.calls[-2:] == ["AutoConfirm 0", "ContentDirectory " + CONTENT]


def test_no_readable_content_directory_means_nothing_is_sent(server, fake_layout, fake_query):
    fake_query.replies["get_content_directories"] = {"result": {"directories": {"Content": None}}}
    assert "Content Directory" in server._load_edited_scene(LOADED)
    assert fake_layout.calls == []


def test_a_failing_send_still_restores_the_settings(server, fake_layout, fake_query, monkeypatch):
    fake_query.replies["get_content_directories"] = {
        "result": {"directories": {"Content": CONTENT}}}

    def boom(command, args=None):
        if command == "LoadScene":
            raise OSError("socket closed")
        fake_layout.calls.append(" ".join([command] + [str(a) for a in args or []]))

    monkeypatch.setattr(fake_layout, "_send_command", boom, raising=False)
    with pytest.raises(OSError):
        server._load_edited_scene(LOADED)
    assert fake_layout.calls[-2:] == ["AutoConfirm 0", "ContentDirectory " + CONTENT]
