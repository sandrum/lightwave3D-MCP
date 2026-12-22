"""Scene output (Multi-Layer, unpremultiply alpha) and custom buffer tools,
run against the recording stand-in. That the commands change the saved scene
and the buffer list was checked live (PLAN.md "Render saving")."""
import json
import types

import pytest

SCENE = ("OutputFilenameFormat 1\nSaveRGB 1\nMultiLayerEnabled 0\n"
         "MultiLayerUseOutputPath 1\nMultiLayerPath \nMultiLayerFilename \n")

KEYS = {"MultilayerEnabled": "MultiLayerEnabled",
        "MultilayerUseOutputPath": "MultiLayerUseOutputPath",
        "MultilayerPath": "MultiLayerPath",
        "MultilayerFilename": "MultiLayerFilename",
        "UnPreMultiplyAlpha": "AlphaMode"}


def reply(text):
    return json.loads(text)


@pytest.fixture
def scene(server, monkeypatch, fake_layout):
    """A scene whose lines follow the commands sent."""
    box = types.SimpleNamespace(
        lines=dict(line.partition(" ")[::2] for line in SCENE.splitlines()),
        ignore=set())

    def text():
        return "".join("%s %s\n" % pair for pair in box.lines.items()), None

    original = fake_layout._send_command

    def record(command, args=()):
        if command in KEYS and command not in box.ignore:
            if command == "UnPreMultiplyAlpha" and str(args[0]) == "0":
                box.lines.pop("AlphaMode", None)      # LightWave drops the line
            else:
                box.lines[KEYS[command]] = str(args[0])
        original(command, args)

    monkeypatch.setattr(fake_layout, "_send_command", record)
    monkeypatch.setattr(server, "_scene_text", text)
    return box


def test_missing_and_empty_lines_read_as_off(server):
    assert server._parse_scene_output(SCENE) == {
        "multilayer_enabled": False, "use_output_path": True, "multilayer_path": "",
        "multilayer_filename": "", "unpremultiply_alpha": False}


def test_a_failed_scene_read_is_reported(server, monkeypatch):
    monkeypatch.setattr(server, "_scene_text", lambda: (None, "needs LightWave here"))
    assert "needs LightWave" in reply(server.lw_get_scene_output())["error"]


def test_set_sends_each_command_and_verifies(server, scene, fake_layout):
    result = reply(server.lw_set_scene_output(
        multilayer_enabled=True, use_output_path=False, multilayer_path="D:/out dir",
        multilayer_filename="shot a", unpremultiply_alpha=True))["result"]
    assert fake_layout.calls == [
        "MultilayerEnabled 1", "MultilayerUseOutputPath 0", "MultilayerPath D:/out dir",
        "MultilayerFilename shot a", "UnPreMultiplyAlpha 1"]
    assert result["verified"] is True
    assert result["now"]["multilayer_filename"] == "shot a"


def test_turning_unpremultiply_off_verifies_when_the_line_goes(server, scene):
    scene.lines["AlphaMode"] = "1"
    result = reply(server.lw_set_scene_output(unpremultiply_alpha=False))["result"]
    assert result["now"]["unpremultiply_alpha"] is False


def test_a_change_the_scene_does_not_show_is_an_error(server, scene):
    scene.ignore.add("MultilayerEnabled")
    assert "multilayer_enabled" in reply(
        server.lw_set_scene_output(multilayer_enabled=True))["error"]


def test_an_unreadable_scene_leaves_the_result_unverified(server, monkeypatch, fake_layout):
    monkeypatch.setattr(server, "_scene_text", lambda: (None, "needs LightWave here"))
    result = reply(server.lw_set_scene_output(multilayer_enabled=True))["result"]
    assert result["verified"] is False


@pytest.mark.parametrize("kwargs", [
    {},
    {"multilayer_enabled": 1},
    {"multilayer_filename": ""},
    {"multilayer_filename": "a\nQuit"},
    {"multilayer_path": "relative/folder"},
])
def test_bad_values_send_nothing(server, scene, fake_layout, kwargs):
    assert "error" in reply(server.lw_set_scene_output(**kwargs))
    assert fake_layout.calls == []


def buffers(*names):
    return {"result": {"buffers": [{"name": n} for n in names]}}


def test_adding_a_buffer_is_confirmed_in_the_list(server, fake_layout, fake_query):
    fake_query.replies["get_render_outputs"] = [buffers("Alpha"), buffers("Alpha", "my buf")]
    assert reply(server.lw_add_custom_buffer("my buf"))["result"]["buffers"] == 2
    assert fake_layout.calls == ["AddCustomBuffer my buf"]


def test_a_name_in_use_is_not_added_again(server, fake_layout, fake_query):
    fake_query.replies["get_render_outputs"] = buffers("Alpha")
    assert "already" in reply(server.lw_add_custom_buffer("Alpha"))["error"]
    assert fake_layout.calls == []


def test_removing_a_buffer_is_confirmed_in_the_list(server, fake_layout, fake_query):
    fake_query.replies["get_render_outputs"] = [buffers("Alpha", "my buf"), buffers("Alpha")]
    assert reply(server.lw_remove_custom_buffer("my buf"))["result"]["verified"] is True
    assert fake_layout.calls == ["RemoveCustomBuffer my buf"]


def test_removing_a_missing_buffer_sends_nothing(server, fake_layout, fake_query):
    fake_query.replies["get_render_outputs"] = buffers("Alpha")
    assert "no buffer" in reply(server.lw_remove_custom_buffer("nope"))["error"]
    assert fake_layout.calls == []


def test_a_built_in_buffer_that_stays_is_reported(server, fake_layout, fake_query):
    fake_query.replies["get_render_outputs"] = buffers("Alpha")
    assert "did not change" in reply(server.lw_remove_custom_buffer("Alpha"))["error"]


def test_no_buffer_list_means_nothing_is_sent(server, fake_layout, fake_query):
    assert "error" in reply(server.lw_add_custom_buffer("my buf"))
    assert fake_layout.calls == []
