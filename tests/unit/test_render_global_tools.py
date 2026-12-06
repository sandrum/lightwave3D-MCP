"""Global render setting tools (lw_set_global_render_settings,
lw_set_render_flag) and the lw_get_render_globals read behind them, run
against the recording stand-ins: which commands go out, what is refused
before sending, and how the read-back is compared. What LightWave does with
the commands was confirmed live (PLAN.md "Global render settings")."""
import copy
import json

import pytest


def reply(text):
    return json.loads(text)


def globals_(flags=None, **over):
    base = {
        "ray_cutoff": 0.01, "light_samples": 8, "z_min": 0.0, "z_max": 1000000.0,
        "dynamic_range_min": 0.0, "dynamic_range_max": 1.0, "use_z_min_max": 1,
        "pixel_filters_multithreaded": 0,
        "flags": {"raytrace_transparency": True, "raytrace_occlusion": False,
                  "limit_dynamic_range": False, "zbuffer_aa": False},
        "backdrop": {"type": 1, "sky_squeeze": 6.0, "ground_squeeze": 6.0},
    }
    base.update(over)
    base["flags"] = dict(base["flags"], **(flags or {}))
    return {"result": base}


def changed(before, **changes):
    out = copy.deepcopy(before)
    for key, value in changes.items():
        if key in out["result"]["flags"]:
            out["result"]["flags"][key] = value
        elif key in out["result"]["backdrop"]:
            out["result"]["backdrop"][key] = value
        else:
            out["result"][key] = value
    return out


# --- lw_set_global_render_settings -------------------------------------------

def test_values_are_sent_in_order_and_read_back(server, fake_layout, fake_query):
    before = globals_()
    fake_query.replies["get_render_globals"] = changed(
        before, ray_cutoff=0.02, light_samples=4, z_min=1.0, z_max=500.0, dynamic_range_min=0.1,
        dynamic_range_max=2.0, sky_squeeze=2.0, ground_squeeze=3.0)
    out = reply(server.lw_set_global_render_settings(
        ray_cutoff=0.02, light_samples=4, z_min=1, z_max=500, dynamic_range_min=0.1,
        dynamic_range_max=2, sky_squeeze=2, ground_squeeze=3))["result"]
    assert fake_layout.calls == ["RayCutoff 0.02", "LightSamples 4", "ZBufferMinimum 1",
                                 "ZBufferMaximum 500", "LimitDynamicRangeMin 0.1",
                                 "LimitDynamicRangeMax 2", "SkySqueezeColor 2", "GroundSqueezeColor 3"]
    assert out["mismatches"] == [] and out["read_back"]["ground_squeeze"] == 3.0


def test_squeeze_is_sent_as_one_number_not_a_colour(server, fake_layout, fake_query):
    fake_query.replies["get_render_globals"] = globals_()
    server.lw_set_global_render_settings(ground_squeeze=4)
    assert fake_layout.calls == ["GroundSqueezeColor 4"]


def test_a_value_that_did_not_take_is_a_mismatch(server, fake_layout, fake_query):
    fake_query.replies["get_render_globals"] = globals_()
    out = reply(server.lw_set_global_render_settings(light_samples=4, ray_cutoff=0.02))
    assert sorted(out["result"]["mismatches"]) == ["light_samples", "ray_cutoff"]


@pytest.mark.parametrize("kwargs", [
    {}, {"ray_cutoff": -1}, {"ray_cutoff": 2}, {"light_samples": 0}, {"light_samples": 2.5},
    {"light_samples": 1000}, {"z_min": -1}, {"z_min": 10, "z_max": 5}, {"dynamic_range_min": 3,
    "dynamic_range_max": 2}, {"sky_squeeze": -1}, {"ground_squeeze": 500}, {"ray_cutoff": "low"},
    {"ray_cutoff": True},
])
def test_bad_values_are_refused_without_sending(server, fake_layout, fake_query, kwargs):
    fake_query.replies["get_render_globals"] = globals_()
    assert "error" in reply(server.lw_set_global_render_settings(**kwargs))
    assert fake_layout.calls == []


def test_a_failed_read_back_is_a_warning_not_an_error(server, fake_layout, fake_query):
    fake_query.replies["get_render_globals"] = {"error": "ring not answering"}
    out = reply(server.lw_set_global_render_settings(light_samples=4))["result"]
    assert fake_layout.calls == ["LightSamples 4"] and "warning" in out


# --- lw_set_render_flag ------------------------------------------------------

@pytest.mark.parametrize("flag, command, key", [
    ("raytrace_occlusion", "RayTraceOcclusion", "raytrace_occlusion"),
    ("limit_dynamic_range", "LimitDynamicRange", "limit_dynamic_range"),
])
def test_toggle_flags_send_bare_only_when_the_state_differs(server, fake_layout, fake_query, flag, command, key):
    fake_query.replies["get_render_globals"] = [globals_(), globals_(flags={key: True})]
    out = reply(server.lw_set_render_flag(flag, True))["result"]
    assert fake_layout.calls == [command] and out["was"] is False and out["now"] is True
    fake_layout.calls.clear()
    fake_query.replies["get_render_globals"] = globals_(flags={key: True})
    assert reply(server.lw_set_render_flag(flag, True))["result"]["sent"] is None
    assert fake_layout.calls == []


def test_raytrace_transparency_starts_on_and_toggles_off(server, fake_layout, fake_query):
    fake_query.replies["get_render_globals"] = [globals_(), globals_(flags={"raytrace_transparency": False})]
    out = reply(server.lw_set_render_flag("raytrace_transparency", False))["result"]
    assert fake_layout.calls == ["RayTraceTransparency"] and out["now"] is False


@pytest.mark.parametrize("flag, command, change", [
    ("use_z_min_max", "UseZMinimumMaximum", {"use_z_min_max": 0}),
    ("depth_buffer_aa", "DepthBufferAA", {"zbuffer_aa": True}),
    ("pixel_filters_multithreaded", "PixelFiltersMT", {"pixel_filters_multithreaded": 1}),
])
def test_argument_flags_are_set_directly(server, fake_layout, fake_query, flag, command, change):
    start = globals_()
    flipped = changed(start, **change)
    on_now = bool(next(iter(change.values())))
    # use_z_min_max starts on, so turning it OFF is the change; the others turn on
    wanted = on_now
    fake_query.replies["get_render_globals"] = [start, flipped]
    out = reply(server.lw_set_render_flag(flag, wanted))["result"]
    assert fake_layout.calls == ["%s %d" % (command, 1 if wanted else 0)]
    assert out["now"] is wanted


def test_flag_tool_refuses_unknown_flags(server, fake_layout, fake_query):
    fake_query.replies["get_render_globals"] = globals_()
    assert "error" in reply(server.lw_set_render_flag("ambient_occlusion", True))
    assert fake_layout.calls == []


# --- the ring read -----------------------------------------------------------

def test_ring_read_names_the_backdrop_values_and_decodes_the_flags(ring):
    out = ring._get_render_globals()
    assert out["backdrop"]["type"] == 1
    assert out["backdrop"]["zenith_color"] == [0.6, 0.7, 0.9]
    assert out["backdrop"]["nadir_color"] == [0.4, 0.4, 0.4]
    assert out["backdrop"]["sky_squeeze"] == 6.0 and out["backdrop"]["ground_squeeze"] == 0.5
