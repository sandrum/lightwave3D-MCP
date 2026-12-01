"""Animation and motion tools: playhead, scene timing, key deletion and Auto
Key, run against the recording stand-ins. They check which commands go out,
in what order and with what numbers; what LightWave does with them was
confirmed live (PLAN.md "Animation and motion")."""
import json

import pytest


def reply(text):
    return json.loads(text)


def timing(frame=0.0, first=0, last=120, step=1, fps=30.0):
    return {"result": {"fps": fps, "first_frame": first, "last_frame": last,
                       "frame_step": step, "time": frame / fps, "frame": frame}}


# --- lw_go_to_frame --------------------------------------------------------

@pytest.mark.parametrize("target,command", [
    ("first", "GoToFirstFrame"), ("LAST", "GoToLastFrame"), ("next", "NextFrame"),
    ("previous", "PreviousFrame"), ("next_key", "NextKey"), ("previous_key", "PreviousKey"),
])
def test_named_targets_send_their_command(server, fake_layout, fake_query, target, command):
    fake_query.replies["get_scene_timing"] = timing(7.0)
    out = reply(server.lw_go_to_frame(target))["result"]
    assert fake_layout.calls == [command]
    assert out["frame"] == 7.0


@pytest.mark.parametrize("target,sent", [(30, "GoToFrame 30"), ("45", "GoToFrame 45"),
                                         (12.5, "GoToFrame 12.5"), (30.0, "GoToFrame 30")])
def test_a_frame_number_sends_gotoframe(server, fake_layout, fake_query, target, sent):
    server.lw_go_to_frame(target)
    assert fake_layout.calls == [sent]


@pytest.mark.parametrize("target", ["somewhere", "", None, "nan", 1e12])
def test_a_bad_target_sends_nothing(server, fake_layout, fake_query, target):
    assert "error" in reply(server.lw_go_to_frame(target))
    assert fake_layout.calls == []


# --- lw_set_scene_timing ---------------------------------------------------

def test_timing_sends_each_setting_that_was_given(server, fake_layout, fake_query):
    fake_query.replies["get_scene_timing"] = timing()
    server.lw_set_scene_timing(fps=24, first_frame=10, last_frame=90, frame_step=2)
    assert fake_layout.calls == ["FramesPerSecond 24", "FirstFrame 10", "LastFrame 90",
                                 "FrameStep 2"]


def test_timing_moving_the_range_past_the_old_end_sets_last_first(server, fake_layout, fake_query):
    fake_query.replies["get_scene_timing"] = timing(first=0, last=120)
    server.lw_set_scene_timing(first_frame=200, last_frame=300)
    assert fake_layout.calls == ["LastFrame 300", "FirstFrame 200"]


def test_timing_leaves_out_what_was_not_given(server, fake_layout, fake_query):
    fake_query.replies["get_scene_timing"] = timing()
    server.lw_set_scene_timing(last_frame=60)
    assert fake_layout.calls == ["LastFrame 60"]


def test_timing_refuses_a_range_that_ends_up_backwards(server, fake_layout, fake_query):
    fake_query.replies["get_scene_timing"] = timing(first=0, last=120)
    assert "error" in reply(server.lw_set_scene_timing(first_frame=130))
    assert "error" in reply(server.lw_set_scene_timing(last_frame=-5))
    assert fake_layout.calls == []


@pytest.mark.parametrize("kwargs", [{}, {"frame_step": 0}, {"frame_step": 1.5},
                                    {"fps": 0}, {"fps": -24}, {"first_frame": 1.5},
                                    {"last_frame": True}])
def test_timing_refuses_bad_values(server, fake_layout, fake_query, kwargs):
    fake_query.replies["get_scene_timing"] = timing()
    assert "error" in reply(server.lw_set_scene_timing(**kwargs))
    assert fake_layout.calls == []


def test_timing_without_a_readable_scene_sends_nothing(server, fake_layout, fake_query):
    assert "error" in reply(server.lw_set_scene_timing(fps=24))
    assert fake_layout.calls == []


# --- lw_delete_key ---------------------------------------------------------

def test_delete_key_converts_the_frame_to_seconds(server, fake_layout, fake_query):
    fake_query.replies["get_scene_timing"] = timing(fps=30.0)
    fake_query.replies["ids"] = {"Box": "10000003"}
    server.lw_delete_key("Box", 30)
    assert fake_layout.calls == ["SelectItem 10000003", "DeleteKey 1.0"]


def test_delete_key_uses_the_scene_frame_rate(server, fake_layout, fake_query):
    fake_query.replies["get_scene_timing"] = timing(fps=24.0)
    fake_query.replies["ids"] = {"Box": "10000003"}
    server.lw_delete_key("Box", 12)
    assert fake_layout.calls[1] == "DeleteKey 0.5"


def test_delete_key_reports_the_frames_that_still_have_keys(server, fake_layout, fake_query):
    fake_query.replies["get_scene_timing"] = timing()
    fake_query.replies["ids"] = {"Box": "10000003"}
    fake_query.replies["get_channels"] = {"result": {"channels": [
        {"name": "Position.X", "keys": [{"frame": 0.0}, {"frame": 20.0}]},
        {"name": "Position.Y", "keys": [{"frame": 0.0}]}]}}
    out = reply(server.lw_delete_key("Box", 30))["result"]
    assert out["frames_with_keys"] == [0.0, 20.0]


def test_delete_key_by_numeric_id_skips_the_read_back(server, fake_layout, fake_query):
    fake_query.replies["get_scene_timing"] = timing()
    out = reply(server.lw_delete_key("40000002", 10))["result"]
    assert fake_layout.calls[0] == "SelectItem 40000002"
    assert "frames_with_keys" not in out


def test_delete_key_refuses_when_it_cannot_resolve_or_read_the_rate(server, fake_layout, fake_query):
    assert "error" in reply(server.lw_delete_key("Box", 30))
    fake_query.replies["get_scene_timing"] = timing()
    assert "error" in reply(server.lw_delete_key("Nope", 30))
    assert fake_layout.calls == []


# --- lw_set_auto_key -------------------------------------------------------

def test_auto_key_sends_one_or_zero(server, fake_layout):
    server.lw_set_auto_key(True)
    server.lw_set_auto_key(False)
    assert fake_layout.calls == ["AutoKey 1", "AutoKey 0"]
