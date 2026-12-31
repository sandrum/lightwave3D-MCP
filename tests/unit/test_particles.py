"""Particles in lw_snapshot and lw_preview_animation, and lw_get_particles
(PLAN.md "Particles in snapshots"), with Layout and the renderer replaced."""
import json
import math
import os
import struct

import pytest

import lw_mcp_lwo as lwo
import lw_mcp_snapshot as snapshot
import test_snapshot_tool
from test_fx_effects import PARTICLES
from test_snapshot_tool import SCENE, flow  # noqa: F401

EMITTER = "\n".join(["AddNullObject 10000005 smoke", "Plugin CustomObjHandler 1 FX_Emitter"]
                    + PARTICLES + ["EndPlugin", ""])
SMOKY = SCENE.replace("AddCamera", EMITTER + "AddCamera", 1)


def answer(positions, sizes=None, alive=None, systems=1):
    return {"result": {"item": "smoke", "frame": 12, "systems": systems, "count": len(positions),
                       "alive": len(positions) if alive is None else alive,
                       "positions": positions, "sizes": sizes or [1.0] * len(positions)}}


@pytest.fixture
def smoky(server, flow, fake_query, monkeypatch):  # noqa: F811
    """A scene with an emitter; `flow.files` gets the mesh and cache rendered."""
    flow.files = {}
    fake_query.replies["ids"]["smoke"] = "10000005"
    monkeypatch.setattr(test_snapshot_tool, "SCENE", SMOKY)
    fake_query.replies.update({
        "get_scene_timing": {"result": {"first_frame": 0, "last_frame": 20, "frame": 12,
                                        "fps": 30.0, "frame_step": 1}},
        "get_transform": {"result": {"world_position": [0, 0, -10]}},
        "get_camera_info": {"result": {"fov_angles_h_v": [math.pi / 2, 1.0]}},
        "get_particles": answer([[0, 0, 0], [1, 2, 3]])})
    run = server.subprocess.run

    def render(command, **kwargs):
        for name in ("particles.lwo", "particles.mdd"):
            path = os.path.join(os.path.dirname(command[4]), name)
            if os.path.exists(path):
                with open(path, "rb") as handle:
                    flow.files[name] = handle.read()
        return run(command, **kwargs)
    monkeypatch.setattr(server.subprocess, "run", render)
    return flow


def points_of(cache):
    """[[point, ...] per frame] of a point cache."""
    frames, count = struct.unpack_from(">ii", cache)
    flat = struct.unpack_from(">%df" % (frames * count * 3), cache, 8 + 4 * frames)
    points = [flat[n:n + 3] for n in range(0, len(flat), 3)]
    return [points[n * count:(n + 1) * count] for n in range(frames)]


def radius(ball):
    middle = [sum(axis) / len(ball) for axis in zip(*ball)]
    return max(math.dist(point, middle) for point in ball), middle


BALL = len(lwo.shape("sphere", (2, 2, 2), 12)[0])


def test_the_particles_are_drawn_as_balls_where_layout_has_them(server, smoky):
    info = json.loads(server.lw_snapshot(frame=5)[0])["result"]
    assert info["particles"] == {"smoke": 2} and "plain white balls" in info["particles_note"]
    scene = smoky.runs[0][1]
    added = scene[scene.index("LoadObjectLayer 1 1000FFFF"):]
    assert added.index("MD_Plug") < added.index("AddCamera")
    (points,) = points_of(smoky.files["particles.mdd"])
    assert len(points) == 2 * BALL
    size, middle = radius(points[BALL:])
    assert middle == pytest.approx([1, 2, 3], abs=1e-4)
    # 0.7% of the picture's width, 2 * distance * tan(45 degrees), at their middle.
    assert size == pytest.approx(0.007 * 2 * math.dist((0, 0, -10), (.5, 1, 1.5)), rel=1e-3)
    assert [call for call in smoky.calls if call[0] == "GoToFrame"] == [
        ("GoToFrame", 5), ("GoToFrame", 12)]


def test_an_emitter_that_gives_sizes_gets_them(server, smoky, fake_query, monkeypatch):
    monkeypatch.setattr(server.lw_mcp_fx, "decode", lambda kind, lines: {"output_size": True})
    fake_query.replies["get_particles"] = answer([[0, 0, 0], [1, 2, 3]], [0.25, 0.5])
    info = json.loads(server.lw_snapshot()[0])["result"]
    (points,) = points_of(smoky.files["particles.mdd"])
    assert radius(points[:BALL])[0] == pytest.approx(0.25)
    assert radius(points[BALL:])[0] == pytest.approx(0.5)
    assert "radius" not in info["particles_note"]


def test_a_preview_follows_a_changing_number(server, smoky, fake_query, tmp_path):
    fake_query.replies["get_particles"] = [
        answer([]), answer([[1, 0, 0]]), answer([[2, 0, 0], [3, 0, 0]])]
    info = json.loads(server.lw_preview_animation(str(tmp_path / "p.html"), first=0, last=20,
                                                  step=10)[0])["result"]
    none, one, two = points_of(smoky.files["particles.mdd"])
    assert info["particles"] == {"smoke": 2}
    assert radius(none)[0] == 0 and radius(one[BALL:])[0] == 0 < radius(one[:BALL])[0]
    assert radius(two[BALL:])[1] == pytest.approx([3, 0, 0], abs=1e-4)


def test_no_particles_yet_adds_nothing(server, smoky, fake_query):
    fake_query.replies["get_particles"] = answer([])
    info = json.loads(server.lw_snapshot()[0])["result"]
    assert info["particles"] == {"smoke": 0} and "particles_note" not in info
    assert "MD_Plug" not in smoky.runs[0][1] and smoky.files == {}


def test_too_many_particles_are_thinned_and_it_says_so(server, smoky, fake_query, monkeypatch):
    monkeypatch.setattr(server, "_PARTICLES_DRAWN", 2)
    fake_query.replies["get_particles"] = answer([[0, 0, 0], [1, 2, 3]], alive=900)
    info = json.loads(server.lw_snapshot()[0])["result"]
    assert info["particles"] == {"smoke": 900} and "only 2 of" in info["particles_note"]
    assert ("get_particles", "10000005|2") in fake_query.asked


def test_an_older_ring_is_named_and_the_playhead_is_put_back(server, smoky, fake_query):
    fake_query.replies["get_particles"] = {"error": "unknown command: get_particles"}
    assert "load it again" in json.loads(server.lw_snapshot(frame=3))["error"]
    assert smoky.runs == [] and smoky.calls[-1] == ("GoToFrame", 12)


def test_objects_drawn_alone_leave_the_particles_out(server, smoky, fake_query):
    fake_query.replies["ids"]["box"] = "10000000"
    info = json.loads(server.lw_snapshot(only=["box"])[0])["result"]
    assert "particles" not in info and "1000FFFF" not in smoky.runs[0][1]


def test_a_switched_off_emitter_and_a_scene_without_one(server):
    off = SMOKY.replace("EndPlugin\nAddCamera", "EndPlugin\nPluginEnabled 0\nAddCamera", 1)
    assert off != SMOKY
    assert server._emitters(SMOKY) == [("10000005", False)]
    assert server._emitters(off) == [] and server._emitters(SCENE) == []


def test_the_added_object_takes_a_free_id():
    text, item = snapshot.add_cached_object(
        "LoadObjectLayer 1 1000FFFF a.lwo\nAddCamera 30000000", "C:\\t\\p.lwo", "C:\\t\\p.mdd")
    assert item == "1000FFFE"
    assert "LoadObjectLayer 1 1000FFFE C:/t/p.lwo" in text
    assert text.endswith("EndPlugin\nAddCamera 30000000")


# --- lw_get_particles -------------------------------------------------------

@pytest.fixture
def asked(server, fake_query, fake_layout):
    fake_query.replies["ids"] = {"smoke": "10000005"}
    fake_query.replies["get_particles"] = answer([[0, 0, 0], [1, 4, -2], [2, 2, 2], [3, 0, 0]])
    return fake_query


def test_where_the_particles_are(server, asked):
    out = json.loads(server.lw_get_particles("smoke", limit=2))["result"]
    assert out["alive"] == 4 and out["frame"] == 12
    assert out["bounds"] == {"min": [0, 0, -2], "max": [3, 4, 2]} and out["center"] == [1.5, 1.5, 0]
    assert out["positions"] == [[0, 0, 0], [2, 2, 2]]


def test_a_frame_is_gone_to_first(server, asked, fake_layout):
    server.lw_get_particles("smoke", frame=7)
    assert any("GoToFrame" in call and "7" in call for call in fake_layout.calls)


def test_nothing_alive_no_emitter_and_wrong_names(server, asked):
    asked.replies["get_particles"] = answer([])
    out = json.loads(server.lw_get_particles("smoke"))["result"]
    assert out["alive"] == 0 and "bounds" not in out
    asked.replies["get_particles"] = answer([], systems=0)
    assert "no particles" in json.loads(server.lw_get_particles("smoke"))["error"]
    assert "error" in json.loads(server.lw_get_particles("gone"))


@pytest.mark.parametrize("limit", [-1, 1001, 2.5, True])
def test_a_bad_limit_asks_nothing(server, asked, limit):
    assert "limit" in json.loads(server.lw_get_particles("smoke", limit=limit))["error"]
    assert asked.asked == []
