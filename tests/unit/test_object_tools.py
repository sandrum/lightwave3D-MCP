"""Object Properties tools (lw_set_object_properties, lw_set_object_flag),
run against the recording stand-ins: which commands go out, in what order,
which are refused before sending, and how the read-back is compared. What
LightWave does with them was confirmed live (PLAN.md "Object properties")."""
import json

import pytest


def reply(text):
    return json.loads(text)


def props(**over):
    base = {
        "name": "Box", "dissolve": 0.0, "fog_level": 1.0, "shadow_offset": 0.0,
        "bump_distance": 0.0, "max_dissolve_distance": 1.0, "edge_z_scale": 1.0,
        "shrink_edges_nominal_distance": 1.0, "matte_color": [0.0, 0.0, 0.0],
        "edge_color": [0.0, 0.0, 0.0], "patch_level": [3, 3], "metaball_resolution": [10.0, 10.0],
        "flags": {"matte": False, "distance_dissolve": False, "bump_enable": False,
                  "unseen_by_camera": False, "unseen_by_rays": False,
                  "unseen_by_radiosity": False, "unaffected_by_fog": False},
        "shadow_options": {"self": True, "cast": True, "receive": True},
        "edge_options": {"silhouette": False, "unshared": False, "crease": False,
                         "surface": False, "other": False, "patch": False,
                         "intersection": False, "shrink_with_distance": False},
        "thickness": {"silhouette": 1.0, "unshared": 1.0, "crease": 1.0, "surface": 1.0,
                      "other": 1.0, "patch": 1.0, "intersection": 1.0, "line": 1.0,
                      "particle_head": 1.0, "particle_tail": 1.0},
    }
    base.update(over)
    return {"result": base}


@pytest.fixture
def box(fake_query):
    fake_query.replies["ids"] = {"Box": "10000003"}
    return fake_query


# --- lw_set_object_properties ----------------------------------------------

def test_plain_values_go_to_their_commands_after_selecting_by_id(server, fake_layout, box):
    box.replies["get_object_properties"] = [props(), props(dissolve=0.5, fog_level=0.25,
                                                           shadow_offset=0.1, bump_distance=0.2)]
    out = reply(server.lw_set_object_properties("Box", dissolve=0.5, fog_level=0.25,
                                                shadow_offset=0.1, bump_distance=0.2))["result"]
    assert fake_layout.calls == ["SelectItem 10000003", "ObjectDissolve 0.5", "FogLevel 0.25",
                                 "ShadowOffset 0.1", "BumpDisplacementDistance 0.2"]
    assert out["mismatches"] == []


def test_a_value_that_did_not_take_is_reported_as_a_mismatch(server, fake_layout, box):
    box.replies["get_object_properties"] = [props(), props(dissolve=0.0)]
    out = reply(server.lw_set_object_properties("Box", dissolve=0.5))["result"]
    assert out["mismatches"] == ["dissolve"]


def test_edge_thickness_particle_line_and_levels(server, fake_layout, box):
    after = props(patch_level="(4, 5)", metaball_resolution=[8.0, 9.0])
    after["result"]["thickness"].update({"silhouette": 1, "unshared": 2, "crease": 3, "surface": 4,
                                         "other": 5, "patch": 6, "intersection": 7,
                                         "particle_head": 3.0, "line": 4.0})
    box.replies["get_object_properties"] = [props(), after]
    out = reply(server.lw_set_object_properties(
        "Box", edge_thickness=[1, 2, 3, 4, 5, 6, 7], particle_thickness=3, line_thickness=4,
        patch_level=[4, 5], metaball_resolution=[8, 9]))["result"]
    assert fake_layout.calls == ["SelectItem 10000003", "LineThickness 4", "ParticleThickness 3",
                                 "PolygonEdgeThickness 1 2 3 4 5 6 7", "SubPatchLevel 4 5",
                                 "MetaballResolution 8 9"]
    assert out["mismatches"] == []
    assert out["read_back"]["patch_level"] == [4.0, 5.0]


def test_edge_options_become_a_bitmask_that_keeps_the_other_bits(server, fake_layout, box):
    start = props()
    start["result"]["edge_options"]["silhouette"] = True
    after = props()
    after["result"]["edge_options"].update({"silhouette": True, "crease": True})
    box.replies["get_object_properties"] = [start, after]
    out = reply(server.lw_set_object_properties("Box", edge_options={"crease": True}))["result"]
    assert fake_layout.calls == ["SelectItem 10000003", "PolygonEdgeFlags 5"]
    assert out["mismatches"] == []


def test_turning_every_edge_option_off_sends_zero(server, fake_layout, box):
    start = props()
    start["result"]["edge_options"]["silhouette"] = True
    box.replies["get_object_properties"] = [start, props()]
    server.lw_set_object_properties("Box", edge_options={"silhouette": False})
    assert fake_layout.calls[-1] == "PolygonEdgeFlags 0"


@pytest.mark.parametrize("kwargs,reason", [
    ({"matte_color": [1, 0.5, 0.25]}, "matte"),
    ({"max_dissolve_distance": 5}, "distance_dissolve"),
    ({"shrink_edges_nominal_distance": 3}, "shrink"),
    ({"edge_color": [0.2, 0.4, 0.6]}, "edge option"),
    ({"edge_z_scale": 0.5}, "edge option"),
])
def test_settings_that_need_something_on_are_refused_without_sending(server, fake_layout, box,
                                                                     kwargs, reason):
    box.replies["get_object_properties"] = props()
    out = reply(server.lw_set_object_properties("Box", **kwargs))
    assert reason in out["error"]
    assert fake_layout.calls == []


def test_edge_color_is_allowed_when_the_same_call_turns_an_edge_on(server, fake_layout, box):
    after = props(edge_color=[0.2, 0.4, 0.6])
    after["result"]["edge_options"]["crease"] = True
    box.replies["get_object_properties"] = [props(), after]
    out = reply(server.lw_set_object_properties("Box", edge_options={"crease": True},
                                                edge_color=[0.2, 0.4, 0.6]))["result"]
    assert fake_layout.calls == ["SelectItem 10000003", "PolygonEdgeFlags 4",
                                 "PolygonEdgeColor 0.2 0.4 0.6"]
    assert out["mismatches"] == []


def test_edge_flags_are_sent_before_the_settings_that_need_an_edge(server, fake_layout, box):
    after = props(edge_z_scale=0.5, edge_color=[0.2, 0.4, 0.6])
    after["result"]["edge_options"]["silhouette"] = True
    box.replies["get_object_properties"] = [props(), after]
    server.lw_set_object_properties("Box", edge_z_scale=0.5, edge_color=[0.2, 0.4, 0.6],
                                    edge_options={"silhouette": True})
    assert fake_layout.calls == ["SelectItem 10000003", "PolygonEdgeFlags 1",
                                 "PolygonEdgeZScale 0.5", "PolygonEdgeColor 0.2 0.4 0.6"]


@pytest.mark.parametrize("kwargs", [
    {}, {"dissolve": 1.5}, {"dissolve": -0.1}, {"fog_level": "half"}, {"edge_z_scale": 2},
    {"edge_thickness": [1, 2, 3]}, {"edge_color": [1, 2]}, {"patch_level": [3]},
    {"matte_color": [1, 1, -1]}, {"edge_options": {"sparkly": True}},
    {"edge_options": {"crease": "yes"}}, {"edge_options": {}}, {"shadow_offset": True},
    {"line_thickness": float("nan")},
])
def test_bad_values_are_refused_without_sending(server, fake_layout, box, kwargs):
    box.replies["get_object_properties"] = props()
    assert "error" in reply(server.lw_set_object_properties("Box", **kwargs))
    assert fake_layout.calls == []


def test_an_id_or_unreadable_object_is_refused(server, fake_layout, box):
    assert "error" in reply(server.lw_set_object_properties("10000003", dissolve=0.5))
    assert "error" in reply(server.lw_set_object_properties("Box", dissolve=0.5))
    box.replies["get_object_properties"] = {"result": {"error": "object not found: Box"}}
    assert "error" in reply(server.lw_set_object_properties("Box", dissolve=0.5))
    assert fake_layout.calls == []


# --- lw_set_object_flag ----------------------------------------------------

@pytest.mark.parametrize("flag,command,group,field", [
    ("matte", "MatteObject", "flags", "matte"),
    ("distance_dissolve", "DistanceDissolve", "flags", "distance_dissolve"),
    ("bump_enable", "BumpDisplacement", "flags", "bump_enable"),
    ("unseen_by_camera", "UnseenByCamera", "flags", "unseen_by_camera"),
    ("unseen_by_rays", "UnseenByRays", "flags", "unseen_by_rays"),
    ("unseen_by_radiosity", "UnseenByRadiosity", "flags", "unseen_by_radiosity"),
    ("unaffected_by_fog", "UnaffectedByFog", "flags", "unaffected_by_fog"),
    ("shrink_edges_with_distance", "ShrinkEdgesWithDistance", "edge_options", "shrink_with_distance"),
])
def test_a_flag_that_is_off_gets_one_toggle(server, fake_layout, box, flag, command, group, field):
    after = props()
    after["result"][group][field] = True
    box.replies["get_object_properties"] = [props(), after]
    out = reply(server.lw_set_object_flag("Box", flag, True))["result"]
    assert fake_layout.calls == ["SelectItem 10000003", command]
    assert out["was"] is False and out["now"] is True


def test_a_shadow_flag_turns_off_with_one_toggle(server, fake_layout, box):
    after = props()
    after["result"]["shadow_options"]["cast"] = False
    box.replies["get_object_properties"] = [props(), after]
    out = reply(server.lw_set_object_flag("Box", "cast_shadow", False))["result"]
    assert fake_layout.calls == ["SelectItem 10000003", "CastShadow"]
    assert out["now"] is False


def test_a_flag_already_in_the_wanted_state_sends_nothing(server, fake_layout, box):
    box.replies["get_object_properties"] = props()
    out = reply(server.lw_set_object_flag("Box", "self_shadow", True))["result"]
    assert fake_layout.calls == [] and out["sent"] is None and out["now"] is True
    out = reply(server.lw_set_object_flag("Box", "matte", False))["result"]
    assert fake_layout.calls == [] and out["now"] is False


def test_flag_refuses_unknown_names_ids_and_unreadable_objects(server, fake_layout, box):
    box.replies["get_object_properties"] = props()
    assert "error" in reply(server.lw_set_object_flag("Box", "morph_surfaces", True))
    assert "error" in reply(server.lw_set_object_flag("10000003", "matte", True))
    box.replies["get_object_properties"] = {"result": {"error": "object not found: Box"}}
    assert "error" in reply(server.lw_set_object_flag("Box", "matte", True))
    assert fake_layout.calls == []
