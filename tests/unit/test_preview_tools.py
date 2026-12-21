"""Preview range tools, run against the recording stand-in. The range is
read from a saved scene copy, so these tests feed `_scene_text` canned
scene text; that Layout writes the lines was checked live (PLAN.md
"Previews")."""
import json
import types

import pytest

SCENE = "LWSC\n5\n\nFirstFrame 0\nLastFrame 120\nPreviewFirstFrame 0\nPreviewLastFrame 120\n" \
        "PreviewFrameStep 1\nFrameStep 1\nCurrentFrame 0\n"


def reply(text):
    return json.loads(text)


@pytest.fixture
def scene(server, monkeypatch, fake_layout):
    """A scene whose Preview lines follow the commands sent; `.sent` lists them."""
    box = types.SimpleNamespace(sent=[])
    keys = {"PreviewFirstFrame": "first", "PreviewLastFrame": "last", "PreviewFrameStep": "step"}

    def text():
        state = {"first": 0, "last": 120, "step": 1}
        for call in box.sent:
            name, _, value = call.partition(" ")
            if name in keys:
                state[keys[name]] = int(value)
        return ("FirstFrame 0\nPreviewFirstFrame %(first)d\nPreviewLastFrame %(last)d\n"
                "PreviewFrameStep %(step)d\nCurrentFrame 0\n" % state), None

    original = fake_layout._send_command

    def record(command, args=()):
        box.sent.append(" ".join([command] + [str(a) for a in args]))
        original(command, args)

    monkeypatch.setattr(fake_layout, "_send_command", record)
    monkeypatch.setattr(server, "_scene_text", text)
    return box


def test_the_range_is_read_from_the_scene_text(server, monkeypatch):
    monkeypatch.setattr(server, "_scene_text", lambda: (SCENE, None))
    assert reply(server.lw_get_preview_range())["result"] == {
        "first_frame": 0, "last_frame": 120, "frame_step": 1}


def test_a_missing_line_reads_as_none(server):
    assert server._preview_range("LWSC\n5\nFirstFrame 0\n") == {
        "first_frame": None, "last_frame": None, "frame_step": None}


def test_other_frame_lines_are_not_mistaken_for_the_preview_ones(server):
    # FirstFrame / LastFrame / FrameStep without the Preview prefix are the scene's own
    assert server._preview_range("FirstFrame 5\nLastFrame 9\nFrameStep 2\n")["first_frame"] is None


def test_a_reading_failure_is_reported(server, monkeypatch):
    monkeypatch.setattr(server, "_scene_text", lambda: (None, "needs LightWave on this machine"))
    assert "needs LightWave" in reply(server.lw_get_preview_range())["error"]


def test_all_three_are_sent_and_confirmed(server, scene):
    out = reply(server.lw_set_preview_range(2, 30, 3))["result"]
    assert scene.sent == ["PreviewFirstFrame 2", "PreviewLastFrame 30", "PreviewFrameStep 3"]
    assert out["verified"] is True
    assert out["range"] == {"first_frame": 2, "last_frame": 30, "frame_step": 3}


def test_only_the_given_values_are_sent(server, scene):
    server.lw_set_preview_range(last_frame=40)
    assert scene.sent == ["PreviewLastFrame 40"]


def test_a_value_the_scene_does_not_show_is_an_error(server, fake_layout, monkeypatch):
    monkeypatch.setattr(server, "_scene_text", lambda: (SCENE, None))
    out = reply(server.lw_set_preview_range(first_frame=7))
    assert "error" in out and out["range"]["first_frame"] == 0


def test_an_unreadable_scene_means_sent_but_not_verified(server, fake_layout, monkeypatch):
    monkeypatch.setattr(server, "_scene_text", lambda: (None, "no local LightWave"))
    out = reply(server.lw_set_preview_range(first_frame=7))["result"]
    assert out["verified"] is False and out["sent"] == {"first_frame": 7}
    assert fake_layout.calls == ["PreviewFirstFrame 7"]


@pytest.mark.parametrize("kwargs,words", [
    ({}, "give"),
    ({"frame_step": 0}, "at least 1"),
    ({"frame_step": -2}, "at least 1"),
    ({"first_frame": 10, "last_frame": 5}, "before"),
    ({"first_frame": 1.5}, "whole number"),
    ({"last_frame": "9"}, "whole number"),
    ({"frame_step": True}, "whole number"),
])
def test_bad_values_send_nothing(server, fake_layout, kwargs, words):
    out = reply(server.lw_set_preview_range(**kwargs))
    assert words in out["error"]
    assert fake_layout.calls == []
