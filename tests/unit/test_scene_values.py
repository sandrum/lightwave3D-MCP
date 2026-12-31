"""Fog, radiosity intensity and dynamic range limits (PLAN.md "Scene-wide settings").
The tools rewrite the saved scene and load it; what LightWave makes of the text was
confirmed live."""
import json

import pytest


def attr(name, kind, numbers):
    if kind == "int":
        value = ['          "int"', "          %s" % numbers]
    else:
        value = ['          "%s"' % kind, "          { Value"] + \
            ["            %s" % n for n in numbers] + ["          }"]
    return ["      { Attr", '        Name "%s"' % name, "        Flags 0", "        { Value"] + value + \
        ["        }", "      }"]


def plugin(head, attrs):
    return ["Plugin " + head, "{ Attributes", "  { Metadata", "    Version 1", "    { AttributeData"] + \
        [line for a in attrs for line in attr(*a)] + ["    }", "  }", "}", "EndPlugin"]


SCENE = (["LWSC", "8", "FramesPerSecond 30"]
         + plugin("GlobalIlluminationHandler 1 MonteCarlo", [
             ("Intensity", "vparam", ["1", "1"]), ("Caustics", "int", 0)])
         + plugin("GlobalIlluminationHandler 2 MonteCarlo", [("Intensity", "vparam", ["1", "9"])])
         + plugin("VolumeIntegratorHandler 1 VolumeIntegrator", [
             ("Fog Type", "int", 0), ("Min Distance", "vparam", ["1", "0"]),
             ("Max Distance", "vparam", ["1", "1"]), ("Min Amount", "vparam", ["1", "0"]),
             ("Max Amount", "vparam", ["1", "1"]), ("Fog Color", "vparam3", ["3", "1 1 1"]),
             ("Use Backdrop Color", "int", 0)])
         + ["EnableVolumetric 1", "RadiosityEnable0 0", "FogMaxDistance 1", "DynamicRangeMin 0",
            "DynamicRangeLimit 1", ""])


@pytest.fixture
def scene(server, monkeypatch):
    class State(object):
        text, loads, refuse = "\r\n".join(SCENE), 0, False
    state = State()

    def reload(edit):
        new, answer = edit(state.text)
        if new is None:
            return answer, None
        state.loads += 1
        if not state.refuse:
            state.text = new
        return None, "reloaded"
    monkeypatch.setattr(server, "_reload_edited_copy", reload)
    monkeypatch.setattr(server, "_scene_text", lambda: (state.text, None))
    monkeypatch.setattr(server, "_host_is_local", lambda: True)
    return state


def keys(first, last, shape="linear"):
    return [{"frame": 30, "value": last, "shape": shape}, {"frame": 0, "value": first}]


def values(server):
    return json.loads(server.lw_get_scene_values())["result"]["values"]


def test_the_settings_are_read(server, scene):
    result = json.loads(server.lw_get_scene_values())["result"]
    assert result["values"] == {
        "fog_type": "off", "fog_min_distance": 0, "fog_max_distance": 1, "fog_min_amount": 0,
        "fog_max_amount": 1, "fog_color": [1, 1, 1], "fog_use_backdrop_color": False,
        "radiosity_intensity": 1, "caustics": False, "dynamic_range_min": 0, "dynamic_range_max": 1}
    assert result["switches"] == {"volumetrics": True, "global_illumination": False,
                                  "limit_dynamic_range": False}


def test_plain_fog_is_set_with_one_reload_and_the_rest_stays(server, scene):
    out = json.loads(server.lw_set_fog(type="linear", max_distance=8, color=[0, 0, 1],
                                       use_backdrop_color=True))["result"]
    assert out["values"]["fog_type"] == "linear" and "not_visible" not in out and scene.loads == 1
    changed = [(a, b) for a, b in zip(SCENE, scene.text.split("\r\n")) if a != b]
    assert changed == [("          0", "          1"), ("            1", "            8"),
                       ("            1 1 1", "            0 0 1"), ("          0", "          1")]


def test_keys_are_written_sorted_and_a_plain_value_removes_them(server, scene):
    server.lw_set_fog(type="linear", max_distance=keys(20, 8), color=keys([0, 0, 1], [0, 1, 0], "stepped"))
    now = values(server)
    assert now["fog_max_distance"] == {"keys": [{"frame": 0, "value": 20, "shape": "tcb"},
                                                {"frame": 30, "value": 8, "shape": "linear"}]}
    assert [key["value"] for key in now["fog_color"]["keys"]] == [[0, 0, 1], [0, 1, 0]]
    assert "Key 8.0 1.0 3 0 0 0 0 0 0" in scene.text
    server.lw_set_fog(type="off", max_distance=1, color=[1, 1, 1])
    assert scene.text.split("\r\n") == SCENE


def test_radiosity_and_the_dynamic_range_say_when_they_do_nothing(server, scene):
    out = json.loads(server.lw_set_scene_values(radiosity_intensity=keys(0, .5),
                                                dynamic_range_max=keys(1, .3)))["result"]
    assert len(out["not_visible"]) == 2
    assert "            9" in scene.text                       # the second set is left alone
    assert "DynamicRangeLimit (envelope)\r\n{ Envelope\r\n  2\r\n  Key 1.0 0.0 0" in scene.text
    server.lw_set_scene_values(radiosity_intensity=1, dynamic_range_max=1)
    assert values(server)["dynamic_range_max"] == 1 and "Envelope" not in scene.text


def test_fog_that_will_not_show_is_reported(server, scene):
    assert "type is off" in json.loads(server.lw_set_fog(max_distance=5))["result"]["not_visible"][0]
    scene.text = scene.text.replace("EnableVolumetric 1", "EnableVolumetric 0")
    assert "Volumetrics" in json.loads(server.lw_set_fog(type="linear"))["result"]["not_visible"][0]


def test_nothing_is_loaded_when_it_is_already_so(server, scene):
    assert json.loads(server.lw_set_fog(type="off", max_distance=1))["result"]["changed"] is False
    assert scene.loads == 0


@pytest.mark.parametrize("given, why", [
    ({}, "at least one"), ({"type": "mist"}, "type must be"), ({"max_amount": 2}, "from 0 to 1"),
    ({"min_distance": -1}, "0 or more"), ({"color": 0.5}, "[r, g, b]"), ({"color": [1, 1]}, "[r, g, b]"),
    ({"max_distance": [1, 2, 3]}, "a number"), ({"max_distance": []}, "a number"),
    ({"use_backdrop_color": 1}, "true or false"), ({"max_distance": [{"frame": 0}]}, "each key needs"),
    ({"max_amount": [{"frame": 0, "value": 3}]}, "from 0 to 1")])
def test_bad_values_are_refused_before_anything_is_loaded(server, scene, given, why):
    assert why in json.loads(server.lw_set_fog(**given))["error"] and scene.loads == 0


def test_a_change_that_did_not_take_is_an_error(server, scene):
    scene.refuse = True
    assert "read back differently: fog_type" in json.loads(server.lw_set_fog(type="linear"))["error"]


def test_a_scene_without_the_settings_is_left_alone(server, scene):
    scene.text = "LWSC\n8\nFramesPerSecond 30\n"
    assert "nothing was changed" in json.loads(server.lw_set_fog(type="linear"))["error"]
    assert values(server) == {}


# --- The foreground image's dissolve, and caustics ----------------------------------

def with_image(state, dissolve=()):
    """A foreground image. LightWave leaves the dissolve out while it is 0."""
    lines = state.text.split("\r\n")
    state.text = "\r\n".join(lines[:-1] + ["FGImage"] + list(dissolve) + ["ForegroundKey 0", ""])


def test_the_dissolve_needs_a_foreground_image(server, scene):
    assert "foreground_dissolve" not in values(server)
    out = json.loads(server.lw_set_scene_values(foreground_dissolve=0.5))
    assert "no foreground image" in out["error"] and scene.loads == 0


def test_a_missing_dissolve_reads_as_0_and_can_be_animated(server, scene):
    with_image(scene)
    assert values(server)["foreground_dissolve"] == 0
    before = scene.text.split("\r\n")
    out = json.loads(server.lw_set_scene_values(foreground_dissolve=keys(0, 1)))["result"]
    assert [key["value"] for key in out["values"]["foreground_dissolve"]["keys"]] == [0, 1]
    lines = scene.text.split("\r\n")
    at = lines.index("FGDissolve (envelope)")
    assert lines[at - 1] == "FGImage" and lines[at + 7] == "ForegroundKey 0"
    assert lines[:at] + lines[at + 7:] == before


def test_a_plain_dissolve_removes_the_keys(server, scene):
    with_image(scene, ["FGDissolve (envelope)", "{ Envelope", "  1", "  Key 0.5 0 0 0 0 0 0 0 0",
                       "  Behaviors 1 1", "}"])
    assert values(server)["foreground_dissolve"] == {
        "keys": [{"frame": 0, "value": 0.5, "shape": "tcb"}]}
    json.loads(server.lw_set_scene_values(foreground_dissolve=0.25))["result"]
    assert "FGDissolve 0.25\r\nForegroundKey 0" in scene.text and "{ Envelope" not in scene.text


def test_the_dissolve_is_a_fraction(server, scene):
    with_image(scene)
    for value in (1.5, -0.1, keys(0, 40)):
        assert "from 0 to 1" in json.loads(
            server.lw_set_scene_values(foreground_dissolve=value))["error"]
    assert scene.loads == 0


def test_caustics_are_a_switch_that_needs_global_illumination(server, scene):
    out = json.loads(server.lw_set_scene_values(caustics=True))["result"]
    assert out["values"] == {"caustics": True}
    assert "caustics do nothing while global illumination is off" in out["not_visible"][0]
    scene.text = scene.text.replace("RadiosityEnable0 0", "RadiosityEnable0 1")
    assert "not_visible" not in json.loads(server.lw_set_scene_values(caustics=False))["result"]
    assert "true or false" in json.loads(server.lw_set_scene_values(caustics=keys(0, 1)))["error"]
