"""lw_set_backdrop: only the flat colour or the gradient is drawn, by the
Gradient Backdrop checkbox, so setting the other kind has to be pointed out
(PLAN.md "Backdrop warning and cone angles")."""
import json

import pytest


def reply(text):
    return json.loads(text)


def showing(kind):
    return {"result": {"backdrop": {"type": kind}}}


RED = [1, 0, 0]


@pytest.mark.parametrize("kind,colors,said", [
    (1, {"color": RED}, "Gradient Backdrop is on"),
    (0, {"sky_color": RED}, "Gradient Backdrop is off"),
    (1, {"color": RED, "sky_color": RED}, "Gradient Backdrop is on"),
    (0, {"color": RED, "nadir_color": RED}, "Gradient Backdrop is off"),
    (0, {"color": RED}, None),
    (1, {"zenith_color": RED, "ground_color": RED}, None),
])
def test_a_colour_that_is_not_drawn_is_pointed_out(server, fake_layout, fake_query, kind, colors,
                                                   said):
    fake_query.replies["get_render_globals"] = showing(kind)
    out = reply(server.lw_set_backdrop(**colors))
    assert len(fake_layout.calls) == len(colors)  # still sent, and the checkbox left alone
    assert "GradientBackdrop" not in fake_layout.calls
    assert (said in out["warning"]) if said else "warning" not in out


@pytest.mark.parametrize("answer", [{"error": "timed out"}, {"result": {"backdrop": {}}},
                                    {"result": {"backdrop": {"type_error": "no"}}}])
def test_an_unreadable_checkbox_is_said_not_guessed(server, fake_layout, fake_query, answer):
    fake_query.replies["get_render_globals"] = answer
    out = reply(server.lw_set_backdrop(color=RED))
    assert fake_layout.calls == ["BackdropColor 1 0 0"]
    assert "could not read" in out["warning"] and "error" not in out


def test_nothing_to_set_reads_nothing(server, fake_layout, fake_query):
    reply(server.lw_set_backdrop())
    assert fake_layout.calls == [] and fake_query.asked == []
