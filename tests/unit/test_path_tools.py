"""Path alignment and spline settings. The tools send native commands and check
them against the motion options read or a saved scene copy; what LightWave does
with the commands was confirmed live (PLAN.md "Motion path settings")."""
import json

import pytest


def reply(text):
    return json.loads(text)


def motion(position=(0, 0, 0), rotation=(0, 0, 0), look_ahead=0.033, steps=10):
    def part(codes):
        return {"controller": list(codes), "controller_codes": list(codes)}
    return {"result": {"position": part(position), "rotation": part(rotation),
                       "scale": part((0, 0, 0)), "look_ahead": look_ahead,
                       "max_look_steps": steps}}


def saved_scene(**values):
    """A scene with the curve, the rider and a light, each with its own lines."""
    lines = ["LoadObjectLayer 1 10000001 C:/x/curve.lwo", "PathAlignReliableDist 0.001",
             "SplineFlags %s" % values.get("flags", 0), "SplineFit 0",
             "AddNullObject 10000002 Rider",
             "PathAlignReliableDist %s" % values.get("distance", 0.001)]
    if values.get("spline"):
        lines.append("SplineItem %s" % values["spline"])
    lines += ["SplineFlags 0", "SplineFit %s" % values.get("fit", 0),
              "AddLight 20000000", "PathAlignReliableDist 9", "SplineFit 2"]
    return "\n".join(lines) + "\n"


@pytest.fixture
def scene(server, monkeypatch):
    state = {"text": saved_scene(), "why": None, "saves": 0}

    def _scene_text():
        state["saves"] += 1
        return state["text"], state["why"]

    monkeypatch.setattr(server, "_scene_text", _scene_text)
    return state


@pytest.fixture
def items(fake_query):
    fake_query.replies["ids"] = {"Rider": "10000002", "curve": "10000001", "Light": "20000000"}
    return fake_query


def reads(items, *answers):
    items.replies["get_motion_options"] = list(answers)


# --- controllers 6 and 7 ---------------------------------------------------

def test_the_motion_read_names_the_two_controllers_the_ring_does_not(server, items):
    reads(items, motion(position=(6, 7, 0)))
    out = reply(server.lw_get_motion_options("Rider"))["result"]
    assert out["position"]["controller"] == ["same_as_item", "spline", 0]
    assert out["position"]["controller_codes"] == [6, 7, 0]


@pytest.mark.parametrize("given", ["spline", "Spline", 7, "7"])
def test_the_spline_controller_is_sent_as_7(server, fake_layout, items, given):
    reads(items, motion(), motion(position=(7, 0, 0)))
    out = reply(server.lw_set_channel_controller("Rider", "X", given))["result"]
    assert fake_layout.calls == ["SelectItem 10000002", "XController 7"]
    assert out["controller"] == "spline"


@pytest.mark.parametrize("channel", ["H", "P", "B", "SX"])
def test_the_spline_controller_is_refused_off_position(server, fake_layout, items, channel):
    reads(items, motion())
    out = reply(server.lw_set_channel_controller("Rider", channel, "spline"))
    assert "X, Y and Z" in out["error"] and fake_layout.calls == []


# --- lw_set_path_alignment -------------------------------------------------

def test_path_settings_are_sent_and_read_back(server, fake_layout, items, scene):
    aligned = motion(rotation=(4, 0, 0))
    reads(items, aligned, motion(rotation=(4, 0, 0), look_ahead=0.25, steps=7))
    scene["text"] = saved_scene(distance=0.05)
    out = reply(server.lw_set_path_alignment("Rider", 0.25, 7, 0.05))["result"]
    assert fake_layout.calls == ["SelectItem 10000002", "PathAlignLookAhead 0.25",
                                 "PathAlignMaxLookSteps 7", "PathAlignReliableDist 0.05"]
    assert out == {"item": "Rider", "look_ahead": 0.25, "max_look_steps": 7,
                   "reliable_distance": 0.05}


def test_no_scene_is_saved_unless_the_distance_was_set(server, fake_layout, items, scene):
    reads(items, motion(rotation=(2, 0, 0)), motion(rotation=(2, 0, 0), look_ahead=0.5))
    server.lw_set_path_alignment("Rider", look_ahead=0.5)
    assert scene["saves"] == 0


@pytest.mark.parametrize("codes", [(0, 0, 0), (1, 3, 5)])
def test_path_settings_are_refused_when_nothing_is_aligned(server, fake_layout, items, codes):
    reads(items, motion(position=codes, rotation=codes))
    out = reply(server.lw_set_path_alignment("Rider", look_ahead=0.5))
    assert "align_to_path" in out["error"] and fake_layout.calls == []


@pytest.mark.parametrize("kwargs", [
    {}, {"look_ahead": "a"}, {"look_ahead": float("nan")}, {"max_look_steps": 0},
    {"max_look_steps": 2.5}, {"max_look_steps": True}, {"reliable_distance": -1},
    {"reliable_distance": "0"},
])
def test_bad_path_settings_send_nothing(server, fake_layout, items, kwargs):
    reads(items, motion(rotation=(4, 0, 0)))
    assert "error" in reply(server.lw_set_path_alignment("Rider", **kwargs))
    assert fake_layout.calls == []


def test_a_path_setting_that_did_not_stick_is_an_error(server, fake_layout, items, scene):
    reads(items, motion(rotation=(4, 0, 0)))
    out = reply(server.lw_set_path_alignment("Rider", look_ahead=0.5, reliable_distance=0.2))
    assert "look_ahead, reliable_distance" in out["error"]


# --- lw_set_spline ---------------------------------------------------------

def test_a_spline_is_assigned_by_id_and_checked_in_the_scene(server, fake_layout, items, scene):
    reads(items, motion())
    scene["text"] = saved_scene(spline="10000001")
    out = reply(server.lw_set_spline("Rider", "curve"))["result"]
    assert fake_layout.calls == ["SelectItem 10000002", "SplineItem 10000001"]
    assert out == {"item": "Rider", "spline": "curve"}


def test_none_removes_the_spline(server, fake_layout, items, scene):
    reads(items, motion())
    out = reply(server.lw_set_spline("Rider", "none"))["result"]
    assert fake_layout.calls[-1] == "SplineItem 0" and out["spline"] is None


def test_a_fit_needs_a_position_channel_on_the_spline(server, fake_layout, items, scene):
    reads(items, motion())
    out = reply(server.lw_set_spline("Rider", fit="spline_distance"))
    assert "spline controller" in out["error"] and fake_layout.calls == []


@pytest.mark.parametrize("fit,code", [("linear_distance", 0), ("spline_distance", 1),
                                      ("fit_to_spline", 2), (2, 2), ("1", 1)])
def test_a_fit_sends_its_code(server, fake_layout, items, scene, fit, code):
    reads(items, motion(position=(7, 7, 7)))
    scene["text"] = saved_scene(fit=code)
    out = reply(server.lw_set_spline("Rider", fit=fit))["result"]
    assert fake_layout.calls[-1] == "SplineFit %d" % code
    assert out["fit"] == server._SPLINE_FITS[code]


@pytest.mark.parametrize("kwargs", [
    {}, {"fit": 3}, {"fit": "loose"}, {"fit": True}, {"spline": "Light"},
    {"spline": "Rider"}, {"spline": "Ghost"},
])
def test_bad_spline_requests_send_nothing(server, fake_layout, items, scene, kwargs):
    reads(items, motion(position=(7, 7, 7)))
    assert "error" in reply(server.lw_set_spline("Rider", **kwargs))
    assert fake_layout.calls == []


def test_a_spline_the_scene_does_not_show_is_an_error(server, fake_layout, items, scene):
    reads(items, motion())
    out = reply(server.lw_set_spline("Rider", "curve"))
    assert "doesn't match" in out["error"] and out["read"]["spline"] is None


def test_an_unsaved_scene_copy_is_reported(server, fake_layout, items, scene):
    reads(items, motion())
    scene["text"], scene["why"] = None, "no file"
    assert "no file" in reply(server.lw_set_spline("Rider", "curve"))["error"]


# --- lw_set_spline_shape ---------------------------------------------------

@pytest.mark.parametrize("kwargs,flags,commands", [
    ({"closed": True}, 1, ["ClosedSpline 1"]),
    ({"closed": False}, 0, ["ClosedSpline 0"]),
    ({"sideways": True}, 2, ["FlipSideSpline 1"]),
    ({"closed": True, "sideways": True}, 3, ["ClosedSpline 1", "FlipSideSpline 1"]),
])
def test_the_curve_shape_is_set_explicitly_and_checked(server, fake_layout, items, scene, kwargs,
                                                       flags, commands):
    scene["text"] = saved_scene(flags=flags)
    out = reply(server.lw_set_spline_shape("curve", **kwargs))["result"]
    assert fake_layout.calls == ["SelectItem 10000001"] + commands
    assert out["closed"] == bool(flags & 1) and out["sideways"] == bool(flags & 2)


@pytest.mark.parametrize("kwargs", [{}, {"closed": 1}, {"sideways": "yes"}])
def test_a_bad_curve_shape_sends_nothing(server, fake_layout, items, scene, kwargs):
    assert "error" in reply(server.lw_set_spline_shape("curve", **kwargs))
    assert fake_layout.calls == []


def test_a_curve_shape_that_did_not_stick_is_an_error(server, fake_layout, items, scene):
    assert "doesn't match" in reply(server.lw_set_spline_shape("curve", closed=True))["error"]
