"""A ring read waits for Layout to finish the last command: sent straight after
one it can crash Layout (PLAN.md "Crash after a write then a read")."""
import pytest


@pytest.fixture
def clock(server, monkeypatch):
    """A stand-in clock and socket: `now` is the time, `slept` the waits."""
    state = {"now": 100.0, "slept": [], "sent": []}

    def sleep(seconds):
        state["slept"].append(round(seconds, 3))
        state["now"] += seconds

    monkeypatch.setattr(server.time, "monotonic", lambda: state["now"])
    monkeypatch.setattr(server.time, "sleep", sleep)
    monkeypatch.setattr(server.Layout, "_send_command",
                        lambda self, command, args=None: state["sent"].append(command))
    monkeypatch.setitem(server._last_command, "at", None)
    return state


def test_no_wait_before_anything_was_sent(server, clock):
    server._settle()
    assert clock["slept"] == []


@pytest.mark.parametrize("elapsed,waits", [(0.0, [1.0]), (0.25, [0.75]), (1.0, []), (5.0, [])])
def test_a_read_waits_out_the_rest_of_the_pause(server, clock, elapsed, waits):
    server._layout().GoToFrame(0)
    assert clock["sent"] == ["GoToFrame"]
    clock["now"] += elapsed
    server._settle()
    assert clock["slept"] == waits


def test_a_read_itself_does_not_restart_the_pause(server, clock):
    server._layout().Ring("MCP", "ping")
    server._settle()
    assert clock["slept"] == []
