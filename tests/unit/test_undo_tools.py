"""Undo and Redo, run against the recording stand-in. They check which
commands go out, how many, and that a dead read path is reported; what
Layout's undo stack holds was checked live (PLAN.md "Undo and Redo")."""
import json

import pytest


def reply(text):
    return json.loads(text)


@pytest.fixture
def alive(fake_query):
    fake_query.replies["ping"] = {"result": "pong"}
    return fake_query


@pytest.mark.parametrize("tool,command", [("lw_undo", "Undo"), ("lw_redo", "Redo")])
def test_one_step_sends_the_command_once(server, fake_layout, alive, tool, command):
    out = reply(getattr(server, tool)())["result"]
    assert fake_layout.calls == [command]
    assert out == {"sent": command + " x1", "ring_alive": True}


@pytest.mark.parametrize("tool,command", [("lw_undo", "Undo"), ("lw_redo", "Redo")])
def test_several_steps_send_it_that_many_times(server, fake_layout, alive, tool, command):
    getattr(server, tool)(3)
    assert fake_layout.calls == [command] * 3


@pytest.mark.parametrize("tool", ["lw_undo", "lw_redo"])
@pytest.mark.parametrize("steps", [0, -1, 51, 1.5, "2", None, True])
def test_a_bad_step_count_sends_nothing(server, fake_layout, alive, tool, steps):
    assert "error" in reply(getattr(server, tool)(steps))
    assert fake_layout.calls == []
    assert alive.asked == []


def test_the_limits_are_accepted(server, fake_layout, alive):
    server.lw_undo(1)
    server.lw_undo(50)
    assert fake_layout.calls == ["Undo"] * 51


@pytest.mark.parametrize("tool", ["lw_undo", "lw_redo"])
def test_a_dead_ring_after_the_command_is_reported(server, fake_layout, fake_query, tool):
    out = reply(getattr(server, tool)())["result"]
    assert out["ring_alive"] is False
    assert "LW MCP Ring4" in out["warning"]


def test_the_ring_is_pinged_after_the_command_not_before(server, fake_layout, alive):
    server.lw_undo(2)
    assert fake_layout.calls == ["Undo", "Undo"]
    assert alive.asked == [("ping", "")]


def test_a_send_failure_is_reported(server, monkeypatch):
    def broken():
        raise OSError("no route")
    monkeypatch.setattr(server, "_layout", broken)
    assert "no route" in reply(server.lw_undo())["error"]


# An Undo after lw_add_node has crashed Layout, so it is refused after a
# node-graph write (lw_set_surface is one: it imports a graph) unless forced.

@pytest.fixture
def clean_hazard(server, monkeypatch):
    monkeypatch.setitem(server._undo_hazard, "ring_write", False)


@pytest.mark.parametrize("command", sorted(["import_node_graph", "add_node", "connect_nodes",
                                            "disconnect_nodes", "remove_node", "move_node",
                                            "set_node_input"]))
def test_a_ring_write_marks_undo_as_hazardous(server, fake_layout, clean_hazard, command,
                                              monkeypatch, tmp_path):
    monkeypatch.setattr(server, "GRAPH_REQUEST_PATH", str(tmp_path / "request.json"))
    ask = server._ask_ring
    monkeypatch.setattr(server, "_ask_ring", lambda *a, **k: {"result": True})     # graph_ready
    ask(command, "x", timeout=0)
    assert server._undo_hazard["ring_write"] is True


@pytest.mark.parametrize("command", ["ping", "get_scene_info", "get_surface_nodes",
                                     "set_node_key"])
def test_other_queries_leave_undo_alone(server, fake_layout, clean_hazard, command):
    server._query(command, "x", timeout=0)
    assert server._undo_hazard["ring_write"] is False


@pytest.mark.parametrize("tool", ["lw_undo", "lw_redo"])
def test_undo_and_redo_refuse_after_a_ring_write(server, fake_layout, alive, clean_hazard, tool):
    server._undo_hazard["ring_write"] = True
    out = reply(getattr(server, tool)())
    assert "refused" in out["error"] and "force" in out["error"]
    assert fake_layout.calls == []


@pytest.mark.parametrize("tool,command", [("lw_undo", "Undo"), ("lw_redo", "Redo")])
def test_force_goes_ahead_after_a_ring_write(server, fake_layout, alive, clean_hazard,
                                             tool, command):
    server._undo_hazard["ring_write"] = True
    out = reply(getattr(server, tool)(1, True))["result"]
    assert fake_layout.calls == [command]
    assert out["ring_alive"] is True
