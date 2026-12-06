"""Camera Properties tools (lw_set_camera_properties, lw_set_camera_flag),
run against the recording stand-ins: which commands go out, in what order,
what is refused before sending (a missing precondition would otherwise raise
a dialog that blocks Layout), and how the read-back is compared. What
LightWave does with the commands was confirmed live (PLAN.md "Camera
properties")."""
import copy
import json
import math

import pytest


def reply(text):
    return json.loads(text)


def props(flags=None, **over):
    base = {
        "name": "Camera", "zoom_factor": 3.2, "focal_distance": 1.0, "f_stop": 4.0,
        "blur_length": 0.5, "pixel_aspect": 1.0, "film_size": [0.02, 0.015],
        "resolution": [800, 600], "region_limits": [0, 0, 799, 599],
        "motion_blur_mode": 0, "motion_blur_passes": 20, "field_rendering": 0,
        "antialiasing": 1, "oversampling": 0.5, "diaphragm": [0, 0.0],
        "eye_separation": 0.07, "convergence_point": 1.0, "convergence_toe_in": 1.0,
        "using_convergence_point": False,
        "flags": {"stereo": False, "limited_region": False, "depth_of_field": False,
                  "particle_blur": False},
    }
    base.update(over)
    base["flags"] = dict(base["flags"], **(flags or {}))
    return {"result": base}


@pytest.fixture
def cam(fake_query):
    fake_query.replies["ids"] = {"Camera": "30000000"}
    return fake_query


def after(before, **changes):
    out = copy.deepcopy(before)
    out["result"].update(changes)
    return out


# --- lw_set_camera_properties ------------------------------------------------

def test_ungated_values_are_sent_in_order_and_read_back(server, fake_layout, cam):
    before = props()
    cam.replies["get_camera_properties"] = [before, after(
        before, pixel_aspect=1.2, film_size=[0.02, 0.03], motion_blur_passes=8, antialiasing=2,
        oversampling=0.7, field_rendering=1)]
    out = reply(server.lw_set_camera_properties(
        "Camera", pixel_aspect=1.2, film_height=0.03, motion_blur_passes=8, antialiasing=2,
        oversampling=0.7, field_rendering="even"))["result"]
    assert fake_layout.calls == ["SelectItem 30000000", "PixelAspect 1.2", "FilmHeight 0.03",
                                 "MotionBlurSubFrames 8", "Antialiasing 2", "Oversampling 0.7",
                                 "FieldRendering 1"]
    assert out["mismatches"] == []


def test_depth_of_field_values_need_depth_of_field_on(server, fake_layout, cam):
    cam.replies["get_camera_properties"] = props()
    for kwargs in ({"focal_distance": 3}, {"diaphragm_sides": 5}, {"diaphragm_rotation": 20}):
        assert "depth_of_field" in reply(server.lw_set_camera_properties("Camera", **kwargs))["error"]
    assert fake_layout.calls == []


def test_depth_of_field_values_are_sent_when_it_is_on(server, fake_layout, cam):
    before = props(flags={"depth_of_field": True})
    cam.replies["get_camera_properties"] = [before, after(
        before, focal_distance=3.0, diaphragm=[5, math.radians(20)])]
    out = reply(server.lw_set_camera_properties(
        "Camera", focal_distance=3, diaphragm_sides=5, diaphragm_rotation=20))["result"]
    assert fake_layout.calls == ["SelectItem 30000000", "FocalDistance 3", "DiaphragmSides 5",
                                 "DiaphragmRotation 20"]
    assert out["mismatches"] == [] and round(out["read_back"]["diaphragm_rotation"], 3) == 20.0


def test_blur_length_needs_particle_or_motion_blur(server, fake_layout, cam):
    cam.replies["get_camera_properties"] = props()
    assert "blur" in reply(server.lw_set_camera_properties("Camera", blur_length=0.7))["error"]
    assert fake_layout.calls == []
    for on in ({"flags": {"particle_blur": True}}, {"motion_blur_mode": 3}):
        fake_layout.calls.clear()
        before = props(**on)
        cam.replies["get_camera_properties"] = [before, after(before, blur_length=0.7)]
        out = reply(server.lw_set_camera_properties("Camera", blur_length=0.7))
        assert fake_layout.calls == ["SelectItem 30000000", "BlurLength 0.7"]
        assert out["result"]["mismatches"] == []


def test_stereo_values_need_stereo_and_convergence_needs_use_convergence(server, fake_layout, cam):
    cam.replies["get_camera_properties"] = props()
    assert "stereo" in reply(server.lw_set_camera_properties("Camera", eye_separation=0.1))["error"]
    cam.replies["get_camera_properties"] = props(flags={"stereo": True})
    assert "stereo" not in reply(server.lw_set_camera_properties("Camera", eye_separation=0.1)).get("error", "")
    fake_layout.calls.clear()
    out = reply(server.lw_set_camera_properties("Camera", convergence_point=2))
    assert "use_convergence_point" in out["error"] and fake_layout.calls == []
    before = props(flags={"stereo": True}, using_convergence_point=True)
    cam.replies["get_camera_properties"] = [before, after(before, convergence_point=2.0,
                                                          convergence_toe_in=0.5)]
    out = reply(server.lw_set_camera_properties("Camera", convergence_point=2, convergence_toe_in=0.5))
    assert out["result"]["mismatches"] == []
    assert fake_layout.calls[-2:] == ["ConvergencePoint 2", "ConvergenceToeIn 0.5"]


def test_region_needs_limited_region_and_compares_the_corners(server, fake_layout, cam):
    cam.replies["get_camera_properties"] = props()
    assert "limited_region" in reply(server.lw_set_camera_properties("Camera", region=[1, 2, 3, 4]))["error"]
    before = props(flags={"limited_region": True})
    cam.replies["get_camera_properties"] = [before, after(before, region_limits=[100, 50, 499, 349])]
    out = reply(server.lw_set_camera_properties("Camera", region=[100, 50, 400, 300]))["result"]
    assert fake_layout.calls == ["SelectItem 30000000", "RegionPosition 100 50 400 300"]
    assert out["mismatches"] == []
    cam.replies["get_camera_properties"] = [before, before]
    assert reply(server.lw_set_camera_properties("Camera", region=[100, 50, 400, 300]))["result"]["mismatches"] == ["region"]


def test_overscan_turns_the_mode_on_first_and_zero_turns_it_off(server, fake_layout, cam):
    cam.replies["get_camera_properties"] = props()
    server.lw_set_camera_properties("Camera", overscan=[40, 20])
    assert fake_layout.calls == ["SelectItem 30000000", "OverscanMode 1", "OverscanSize 40 20"]
    fake_layout.calls.clear()
    server.lw_set_camera_properties("Camera", overscan=[0, 0])
    assert fake_layout.calls == ["SelectItem 30000000", "OverscanSize 0 0", "OverscanMode 0"]


def test_scene_size_commands_go_out_before_the_other_values(server, fake_layout, cam):
    cam.replies["get_camera_properties"] = props()
    server.lw_set_camera_properties("Camera", pixel_aspect=1.5, resolution_multiplier=2,
                                    resolution_preset=2, overscan=[10, 10])
    assert fake_layout.calls == ["SelectItem 30000000", "ResolutionPreset 2", "ResolutionMultiplier 2",
                                 "OverscanMode 1", "OverscanSize 10 10", "PixelAspect 1.5"]


def test_a_value_that_did_not_take_is_a_mismatch(server, fake_layout, cam):
    cam.replies["get_camera_properties"] = props()
    out = reply(server.lw_set_camera_properties("Camera", antialiasing=3, oversampling=0.9))
    assert sorted(out["result"]["mismatches"]) == ["antialiasing", "oversampling"]


@pytest.mark.parametrize("kwargs", [
    {}, {"focal_distance": -1}, {"diaphragm_sides": 2.5}, {"diaphragm_sides": 100},
    {"diaphragm_rotation": 400}, {"pixel_aspect": 0}, {"film_height": 0}, {"blur_length": 11},
    {"motion_blur_passes": 0}, {"antialiasing": 9}, {"oversampling": "high"}, {"oversampling": True},
    {"field_rendering": "both"}, {"field_rendering": 3}, {"resolution_preset": -1},
    {"resolution_preset": 1.5}, {"resolution_multiplier": 0}, {"overscan": [1]}, {"overscan": [1, -1]},
    {"overscan": "big"}, {"region": [0, 0, 0, 10]}, {"region": [0, 0, 10]}, {"region": [0.5, 0, 10, 10]},
])
def test_bad_values_are_refused_without_sending(server, fake_layout, cam, kwargs):
    cam.replies["get_camera_properties"] = props(flags={"depth_of_field": True, "stereo": True,
                                                        "limited_region": True})
    assert "error" in reply(server.lw_set_camera_properties("Camera", **kwargs))
    assert fake_layout.calls == []


def test_field_rendering_accepts_names_and_numbers(server, fake_layout, cam):
    cam.replies["get_camera_properties"] = props()
    for given, sent in (("off", 0), ("EVEN", 1), ("odd", 2), (1, 1), ("2", 2)):
        fake_layout.calls.clear()
        server.lw_set_camera_properties("Camera", field_rendering=given)
        assert fake_layout.calls == ["SelectItem 30000000", "FieldRendering %d" % sent]


def test_properties_refuse_ids_and_unreadable_cameras(server, fake_layout, cam):
    assert "error" in reply(server.lw_set_camera_properties("30000000", pixel_aspect=1.2))
    cam.replies["get_camera_properties"] = {"result": {"error": "camera not found: Camera"}}
    assert "error" in reply(server.lw_set_camera_properties("Camera", pixel_aspect=1.2))
    assert fake_layout.calls == []


def test_a_motion_blur_passes_command_is_never_sent_bare(server, fake_layout, cam):
    cam.replies["get_camera_properties"] = props()
    server.lw_set_camera_properties("Camera", motion_blur_passes=12)
    assert fake_layout.calls == ["SelectItem 30000000", "MotionBlurSubFrames 12"]


# --- lw_set_camera_flag ------------------------------------------------------

@pytest.mark.parametrize("flag, command, key", [
    ("depth_of_field", "DepthOfField", ("flags", "depth_of_field")),
    ("particle_blur", "ParticleBlur", ("flags", "particle_blur")),
    ("stereo", "Stereoscopic", ("flags", "stereo")),
])
def test_toggle_flags_send_the_bare_toggle_only_when_the_state_differs(server, fake_layout, cam, flag, command, key):
    cam.replies["get_camera_properties"] = [props(), props(flags={key[1]: True})]
    out = reply(server.lw_set_camera_flag("Camera", flag, True))["result"]
    assert fake_layout.calls == ["SelectItem 30000000", command]
    assert out["was"] is False and out["now"] is True
    fake_layout.calls.clear()
    cam.replies["get_camera_properties"] = props(flags={key[1]: True})
    assert reply(server.lw_set_camera_flag("Camera", flag, True))["result"]["sent"] is None
    assert fake_layout.calls == []


def test_limited_region_and_motion_blur_take_an_argument(server, fake_layout, cam):
    cam.replies["get_camera_properties"] = [props(), props(flags={"limited_region": True})]
    server.lw_set_camera_flag("Camera", "limited_region", True)
    assert fake_layout.calls == ["SelectItem 30000000", "LimitedRegion 1"]
    fake_layout.calls.clear()
    cam.replies["get_camera_properties"] = [props(motion_blur_mode=3), props()]
    out = reply(server.lw_set_camera_flag("Camera", "motion_blur", False))["result"]
    assert fake_layout.calls == ["SelectItem 30000000", "MotionBlur 0"]
    assert out["was"] is True and out["now"] is False
    fake_layout.calls.clear()
    cam.replies["get_camera_properties"] = [props(), props(motion_blur_mode=3)]
    server.lw_set_camera_flag("Camera", "motion_blur", True)
    assert fake_layout.calls == ["SelectItem 30000000", "MotionBlur 1"]


def test_use_convergence_point_is_refused_without_stereo(server, fake_layout, cam):
    cam.replies["get_camera_properties"] = props()
    assert "stereo" in reply(server.lw_set_camera_flag("Camera", "use_convergence_point", True))["error"]
    assert fake_layout.calls == []
    cam.replies["get_camera_properties"] = [props(flags={"stereo": True}),
                                            props(flags={"stereo": True}, using_convergence_point=True)]
    out = reply(server.lw_set_camera_flag("Camera", "use_convergence_point", True))["result"]
    assert fake_layout.calls == ["SelectItem 30000000", "UseConvergencePoint"] and out["now"] is True


def test_flag_tool_refuses_unknown_flags_and_ids(server, fake_layout, cam):
    cam.replies["get_camera_properties"] = props()
    assert "error" in reply(server.lw_set_camera_flag("Camera", "dolly", True))
    assert "error" in reply(server.lw_set_camera_flag("30000000", "stereo", True))
    assert fake_layout.calls == []
