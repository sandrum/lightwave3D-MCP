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


# They once refused after a surface or node change, for a crash that had another cause.
@pytest.mark.parametrize("tool,command", [("lw_undo", "Undo"), ("lw_redo", "Redo")])
def test_they_work_after_a_node_change(server, fake_layout, alive, monkeypatch, tmp_path,
                                       tool, command):
    monkeypatch.setattr(server, "GRAPH_REQUEST_PATH", str(tmp_path / "request.json"))
    ask = server._ask_ring
    monkeypatch.setattr(server, "_ask_ring", lambda *a, **k: {"result": True})     # graph_ready
    ask("import_node_graph", "x", timeout=0)
    fake_layout.calls.clear()
    assert reply(getattr(server, tool)())["result"]["ring_alive"] is True
    assert fake_layout.calls == [command]
