"""Light Properties tools (lw_set_light_properties, lw_set_light_flag), run
against the recording stand-ins: which commands go out, in what order, what
is refused before sending, and how the read-back is compared. What
LightWave does with them was confirmed live (PLAN.md "Light properties")."""
import json
import math

import pytest


def reply(text):
    return json.loads(text)


def props(**over):
    base = {
        "name": "Lamp", "type": 2, "shadow_type": 1, "shadow_type_name": "raytrace",
        "shadow_color": [0.0, 0.0, 0.0], "cone_angles": [math.radians(30), math.radians(5)],
        "nodes_enabled": True,
        "flags": {"no_diffuse": False, "no_specular": False, "no_opengl": False,
                  "volumetric": True, "visible_to_camera": False, "cast_shadows": False,
                  "lens_flare": False},
    }
    base.update(over)
    return {"result": base}


@pytest.fixture
def lamp(fake_query):
    fake_query.replies["ids"] = {"Lamp": "20000003"}
    return fake_query


# --- lw_set_light_properties -------------------------------------------------

def test_shadow_type_colour_and_edge_are_sent_in_order(server, fake_layout, lamp):
    after = props(shadow_type=0, shadow_type_name="off", shadow_color=[0.1, 0.2, 0.3],
                  cone_angles=[math.radians(30), math.radians(10)])
    lamp.replies["get_light_properties"] = [props(), after]
    out = reply(server.lw_set_light_properties("Lamp", shadow_type="off",
                                               shadow_color=[0.1, 0.2, 0.3], edge_angle=10))["result"]
    assert fake_layout.calls == ["SelectItem 20000003", "ShadowType 0", "ShadowColor 0.1 0.2 0.3",
                                 "LightEdgeAngle 10"]
    assert out["mismatches"] == []
    assert round(out["read_back"]["edge_angle"], 3) == 10.0


def test_raytrace_is_shadow_type_one(server, fake_layout, lamp):
    lamp.replies["get_light_properties"] = props()
    server.lw_set_light_properties("Lamp", shadow_type="Raytrace")
    assert fake_layout.calls == ["SelectItem 20000003", "ShadowType 1"]


def test_a_value_that_did_not_take_is_a_mismatch(server, fake_layout, lamp):
    lamp.replies["get_light_properties"] = props()
    out = reply(server.lw_set_light_properties("Lamp", shadow_type="off", shadow_color=[1, 0, 0]))
    assert sorted(out["result"]["mismatches"]) == ["shadow_color", "shadow_type"]


def test_edge_angle_is_refused_unless_the_light_is_a_spot(server, fake_layout, lamp):
    for light_type in (0, 1, 3, 4):
        lamp.replies["get_light_properties"] = props(type=light_type)
        out = reply(server.lw_set_light_properties("Lamp", edge_angle=10))
        assert "spotlight" in out["error"]
    assert fake_layout.calls == []


@pytest.mark.parametrize("kwargs", [
    {}, {"shadow_type": "map"}, {"shadow_type": "soft"}, {"shadow_color": [1, 1]},
    {"shadow_color": [1, 1, -1]}, {"shadow_color": "red"}, {"edge_angle": -1},
    {"edge_angle": 200}, {"edge_angle": "wide"}, {"edge_angle": True},
])
def test_bad_values_are_refused_without_sending(server, fake_layout, lamp, kwargs):
    lamp.replies["get_light_properties"] = props()
    assert "error" in reply(server.lw_set_light_properties("Lamp", **kwargs))
    assert fake_layout.calls == []


def test_properties_refuse_ids_and_unreadable_lights(server, fake_layout, lamp):
    assert "error" in reply(server.lw_set_light_properties("20000003", shadow_type="off"))
    assert "error" in reply(server.lw_set_light_properties("Lamp", shadow_type="off"))
    lamp.replies["get_light_properties"] = {"result": {"error": "light not found: Lamp"}}
    assert "error" in reply(server.lw_set_light_properties("Lamp", shadow_type="off"))
    assert fake_layout.calls == []


# --- lw_set_light_flag -------------------------------------------------------

@pytest.mark.parametrize("flag,command,field", [
    ("volumetric", "VolumetricLighting", "volumetric"),
    ("visible_to_camera", "LightVisibleToCamera", "visible_to_camera"),
    ("cast_shadows", "LightCastsShadows", "cast_shadows"),
    ("lens_flare", "LensFlare", "lens_flare"),
])
def test_a_plain_flag_gets_one_toggle_when_it_differs(server, fake_layout, lamp, flag, command, field):
    start = props()
    start["result"]["flags"][field] = False
    after = props()
    after["result"]["flags"][field] = True
    lamp.replies["get_light_properties"] = [start, after]
    out = reply(server.lw_set_light_flag("Lamp", flag, True))["result"]
    assert fake_layout.calls == ["SelectItem 20000003", command]
    assert out["was"] is False and out["now"] is True


@pytest.mark.parametrize("flag,command,field", [
    ("affect_diffuse", "AffectDiffuse", "no_diffuse"),
    ("affect_specular", "AffectSpecular", "no_specular"),
    ("affect_opengl", "AffectOpenGL", "no_opengl"),
])
def test_affect_flags_are_the_opposite_of_the_no_flags(server, fake_layout, lamp, flag, command, field):
    # no_* False means the light DOES affect it
    lamp.replies["get_light_properties"] = props()
    out = reply(server.lw_set_light_flag("Lamp", flag, True))["result"]
    assert fake_layout.calls == [] and out["was"] is True and out["now"] is True
    after = props()
    after["result"]["flags"][field] = True
    lamp.replies["get_light_properties"] = [props(), after]
    out = reply(server.lw_set_light_flag("Lamp", flag, False))["result"]
    assert fake_layout.calls == ["SelectItem 20000003", command]
    assert out["was"] is True and out["now"] is False


def test_use_nodes_reads_the_top_level_field(server, fake_layout, lamp):
    lamp.replies["get_light_properties"] = [props(), props(nodes_enabled=False)]
    out = reply(server.lw_set_light_flag("Lamp", "use_nodes", False))["result"]
    assert fake_layout.calls == ["SelectItem 20000003", "LightUseNodes"]
    assert out["was"] is True and out["now"] is False


def test_a_flag_already_in_the_wanted_state_sends_nothing(server, fake_layout, lamp):
    lamp.replies["get_light_properties"] = props()
    out = reply(server.lw_set_light_flag("Lamp", "volumetric", True))["result"]
    assert fake_layout.calls == [] and out["sent"] is None


def test_flag_refuses_unknown_names_ids_and_unreadable_lights(server, fake_layout, lamp):
    lamp.replies["get_light_properties"] = props()
    assert "error" in reply(server.lw_set_light_flag("Lamp", "double_sided", True))
    assert "error" in reply(server.lw_set_light_flag("Lamp", "affect_caustics", True))
    assert "error" in reply(server.lw_set_light_flag("10000003", "double_sided", True))
    lamp.replies["get_light_properties"] = {"result": {"error": "light not found: Lamp"}}
    assert "error" in reply(server.lw_set_light_flag("Lamp", "volumetric", True))
    assert fake_layout.calls == []


# --- cone angles are set in degrees, so they read in degrees ------------------

def test_cone_angles_read_in_degrees(server, lamp):
    lamp.replies["get_light_properties"] = props(shadow_map_angle=0.5)
    out = reply(server.lw_get_light_properties("Lamp"))["result"]
    assert out["cone_angles"] == [30, 5] and out["cone_angle_unit"] == "degrees"
    assert out["shadow_map_angle"] == 0.5 and out["shadow_color"] == [0.0, 0.0, 0.0]


def test_the_edge_read_back_gives_both_cone_angles_in_degrees(server, fake_layout, lamp):
    lamp.replies["get_light_properties"] = [
        props(), props(cone_angles=[math.radians(30), math.radians(10)])]
    out = reply(server.lw_set_light_properties("Lamp", edge_angle=10))["result"]
    assert out["read_back"] == {"edge_angle": 10, "cone_angles": [30, 10]}


@pytest.mark.parametrize("answer", [{"error": "timed out"},
                                    {"result": {"error": "light not found: Lamp"}},
                                    {"result": {"cone_angles_error": "no"}}])
def test_a_light_read_without_cone_angles_is_passed_on(server, lamp, answer):
    lamp.replies["get_light_properties"] = answer
    assert reply(server.lw_get_light_properties("Lamp")) == answer
