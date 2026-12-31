"""lw_render_selected, and holding commands back while a render window is open
(PLAN.md "Rendering selected objects")."""
import json

import pytest


@pytest.fixture
def titles(server, monkeypatch):
    held = []
    monkeypatch.setattr(server, "_host_is_local", lambda: True)
    monkeypatch.setattr(server.lw_mcp_fx, "window_titles", lambda: list(held))
    return held


@pytest.fixture
def scene(fake_query, titles, fake_layout):
    fake_query.replies["ids"] = {"red": "10000000", "green": "10000001", "Light": "20000000"}
    fake_query.replies["get_selection"] = {"result": {"items": [
        {"name": "red", "type": "OBJECT", "selected": True},
        {"name": "green", "type": "OBJECT", "selected": True},
        {"name": "Light", "type": "LIGHT", "selected": True}]}}
    return fake_query


def test_the_objects_are_selected_and_rendered(server, scene, titles, fake_layout):
    titles.append("Render Status - (unnamed)")
    result = json.loads(server.lw_render_selected(["red", "green", "red"], frame=5))["result"]
    assert fake_layout.calls == ["GoToFrame 5", "SelectItem 10000000",
                                 "AddToSelection 10000001", "RenderSelected"]
    assert result["objects"] == ["green", "red"]
    assert result["window"] == "Render Status - (unnamed)" and "clicks Continue" in result["note"]


def test_a_question_is_told_apart_from_a_render(server, scene, titles):
    titles.append("Render Selected Objects")
    result = json.loads(server.lw_render_selected(["red", "green"]))["result"]
    assert "nothing is rendered yet" in result["note"]


def test_a_different_selection_is_not_rendered(server, scene, fake_layout):
    assert "not what was asked" in json.loads(server.lw_render_selected(["red"]))["error"]
    assert "RenderSelected" not in fake_layout.calls


@pytest.mark.parametrize("arguments", [
    {"objects": []}, {"objects": ["Light"]}, {"objects": ["nobody"]},
    {"objects": ["red"], "frame": 1.5}])
def test_bad_arguments_send_nothing(server, scene, fake_layout, arguments):
    assert "error" in json.loads(server.lw_render_selected(**arguments))
    assert fake_layout.calls == []


@pytest.fixture
def port(server, monkeypatch):
    sent = []
    monkeypatch.setattr(server.Layout, "_send_command",
                        lambda self, command, args=None: sent.append(command))
    return server._SettlingLayout(address="127.0.0.1", port=1), sent


@pytest.mark.parametrize("title", ["Render Status - scene.lws", "Render Selected Objects"])
def test_commands_are_held_back_while_a_render_window_waits(port, titles, title):
    layout, sent = port
    titles.append(title)
    with pytest.raises(RuntimeError, match="nothing was sent"):
        layout._send_command("Position", [0, 0, 0])
    layout._send_command("AbortRender")
    layout._send_command("{MCP} ping")
    assert sent == ["AbortRender", "{MCP} ping"]


def test_commands_go_out_otherwise(server, port, titles, monkeypatch):
    layout, sent = port
    titles.append("Notes about Render Status")
    layout._send_command("Position", [0, 0, 0])
    titles.append("Render Status - x")
    monkeypatch.setattr(server, "_host_is_local", lambda: False)     # windows of another machine
    layout._send_command("Refresh")
    assert sent == ["Position", "Refresh"]
