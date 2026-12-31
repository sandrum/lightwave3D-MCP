"""lw_preview_animation (PLAN.md "Animated preview"): one offline render of a
frame range, written as a web page that plays it. Layout and the renderer are
replaced; the render itself was confirmed live."""
import base64
import json
import os
import re
import subprocess

import pytest

import lw_mcp_snapshot as snapshot
from test_snapshot_tool import flow  # noqa: F401 - the same stand-ins


def error(result):
    return json.loads(result)["error"]


@pytest.fixture
def movie(server, flow, fake_query, monkeypatch):  # noqa: F811
    """A 30 fps scene of frames 0 to 60 whose renderer writes what it is asked."""
    fake_query.replies["get_scene_timing"] = {"result": {
        "first_frame": 0, "last_frame": 60, "fps": 30.0, "frame": 12, "frame_step": 1, "time": 0.4}}
    flow.skip = ()

    def run(command, **kwargs):
        first, last, step = map(int, command[5:])
        flow.runs.append(command)
        for number in range(first, last + 1, step):
            if number not in flow.skip:
                name = "snap_%03d.png" % number
                with open(os.path.join(os.path.dirname(command[4]), "out", name), "wb") as out:
                    out.write(b"PNG %d" % number)
        return subprocess.CompletedProcess(command, 0, b"")

    monkeypatch.setattr(server.subprocess, "run", run)
    return flow


def page_parts(path):
    page = path.read_text(encoding="utf-8")
    frames, rate, pictures = re.search(r"const frames=(\[.*?\]),rate=(.*?),pictures=(\[.*?\])\.map",
                                       page).groups()
    return page, json.loads(frames), float(rate), [base64.b64decode(p) for p in json.loads(pictures)]


def test_the_scenes_range_becomes_a_page_that_plays_at_its_speed(server, movie, tmp_path):
    target = tmp_path / "my film.html"
    text, *shown = server.lw_preview_animation(str(target))
    info = json.loads(text)["result"]
    assert [command[5:] for command in movie.runs] == [["0", "60", "1"]]  # the scene loads once
    page, frames, rate, pictures = page_parts(target)
    assert frames == list(range(61)) and rate == 30.0
    assert pictures[0] == b"PNG 0" and pictures[60] == b"PNG 60"
    assert "<title>my film.html</title>" in page and not re.search(r"@[A-Z]+@", page)
    assert info["frames"] == 61 and info["size"] == target.stat().st_size
    assert info["shown"] == [0, 15, 30, 45, 60]
    assert [image.data for image in shown] == [b"PNG %d" % n for n in info["shown"]]
    assert "missing_frames" not in info


def test_a_step_keeps_the_playing_time(server, movie, tmp_path):
    info = json.loads(server.lw_preview_animation(str(tmp_path / "a.html"), first=10, last=20,
                                                  step=5)[0])["result"]
    assert movie.runs[0][5:] == ["10", "20", "5"]
    assert info["pictures_per_second"] == 6.0 and info["shown"] == [10, 15, 20]


@pytest.mark.parametrize("last,step", [(60, 1), (61, 2), (120, 2), (600, 10), (0, 1)])
def test_a_long_range_is_thinned_unless_a_step_is_given(server, movie, tmp_path, last, step):
    info = json.loads(server.lw_preview_animation(str(tmp_path / "a.html"), last=last)[0])["result"]
    assert info["step"] == step and info["frames"] <= 61


def test_frames_past_999_stay_in_order(server, movie, tmp_path):
    target = tmp_path / "a.html"
    server.lw_preview_animation(str(target), first=998, last=1001)
    assert page_parts(target)[1] == [998, 999, 1000, 1001]


def test_frames_the_renderer_left_out_are_named(server, movie, tmp_path):
    movie.skip = (3,)
    info = json.loads(server.lw_preview_animation(str(tmp_path / "a.html"), last=5)[0])["result"]
    assert info["missing_frames"] == [3] and info["frames"] == 5


@pytest.mark.parametrize("name,kwargs,why", [
    ("a.gif", {}, "end in .html"), ("a.html", {"first": 5, "last": 2}, "before first"),
    ("a.html", {"step": 0}, "1 or more"), ("a.html", {"step": 1.5}, "whole number"),
    ("a.html", {"last": True}, "whole number"), ("a.html", {"last": 900, "step": 1}, "at most 300"),
    ("a.html", {"width": 4}, "width"), ("none/a.html", {}, "folder does not exist")])
def test_a_request_that_cannot_work_renders_nothing(server, movie, tmp_path, name, kwargs, why):
    assert why in error(server.lw_preview_animation(str(tmp_path / name), **kwargs))
    assert movie.runs == [] and movie.calls == []


def test_an_existing_page_is_replaced_only_on_request(server, movie, tmp_path):
    target = tmp_path / "a.html"
    target.write_text("mine")
    assert "already exists" in error(server.lw_preview_animation(str(target)))
    assert target.read_text() == "mine" and movie.runs == []
    server.lw_preview_animation(str(target), last=2, overwrite=True)
    assert page_parts(target)[1] == [0, 1, 2]


def test_a_render_that_runs_out_of_time_says_how_far_it_got(server, movie, monkeypatch, tmp_path):
    finish = server.subprocess.run

    def run(command, **kwargs):
        movie.skip = range(4, 100)
        finish(command, **kwargs)
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(server.subprocess, "run", run)
    said = error(server.lw_preview_animation(str(tmp_path / "a.html"), timeout_seconds=9))
    assert "9 seconds (4 of 61 frames were done)" in said
    assert not (tmp_path / "a.html").exists() and not os.path.exists(os.path.dirname(movie.runs[0][4]))


def test_the_page_title_is_escaped():
    page = snapshot.player({0: b"x"}, 30, "<b>&@RATE@", 4, 3)
    assert "<title>&lt;b&gt;&amp;@RATE@</title>" in page


@pytest.mark.parametrize("count,picked", [(1, [0]), (5, [0, 1, 2, 3, 4]), (9, [0, 2, 4, 6, 8]),
                                          (61, [0, 15, 30, 45, 60])])
def test_shown_frames_are_spread_from_first_to_last(count, picked):
    assert snapshot.spread(list(range(count)), 5) == picked


def test_the_scenes_sound_goes_into_the_page(server, movie, tmp_path, monkeypatch):
    asked = []
    monkeypatch.setattr(server, "_scene_audio", lambda: (r"C:\s.wav", 0.5, 30.0, None))
    monkeypatch.setattr(server.lw_mcp_audio, "wav_info", lambda path: {"path": path})
    monkeypatch.setattr(server.lw_mcp_audio, "excerpt",
                        lambda path, info, begin, seconds: asked.append((begin, seconds)) or b"RIFFdata")
    target = tmp_path / "a.html"
    info = json.loads(server.lw_preview_animation(str(target), first=30, last=58, step=2)[0])["result"]
    assert asked == [(0.5, 1.0)] and info["sound"] == {"file": r"C:\s.wav"}
    page = target.read_text(encoding="utf-8")
    assert "data:audio/wav;base64," + base64.b64encode(b"RIFFdata").decode() in page
    info = json.loads(server.lw_preview_animation(str(target), overwrite=True, sound=False)[0])["result"]
    assert "sound" not in info and "wave=null" in target.read_text(encoding="utf-8")


def test_a_sound_that_cannot_be_read_does_not_stop_the_preview(server, movie, tmp_path, monkeypatch):
    monkeypatch.setattr(server, "_scene_audio", lambda: (str(tmp_path / "gone.wav"), 0.0, 30.0, None))
    info = json.loads(server.lw_preview_animation(str(tmp_path / "a.html"))[0])["result"]
    assert info["frames"] == 61 and "could not be read" in info["sound"]["warning"]
