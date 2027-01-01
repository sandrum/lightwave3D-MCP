"""Lens flare tools, run against the recording stand-in. Flare settings are
read from a saved scene copy, so these tests feed `_scene_text` scene text
built from a small model that follows the commands sent. That Layout writes
these lines (and keeps elements and the element shape scene-wide) was checked
live (PLAN.md "Lens flares")."""
import json

import pytest

DEFAULT = {"LensFlare": "1", "FlareIntensity": "0.5", "FlareDissolve": "0", "LensFlareFade": "4",
           "LensFlareOptions": "11", "FlareRingColor": "0.3137 0.0784 0.0392",
           "FlareRingSize": "0.22", "FlareRandStreakInt": "0.03", "FlareRandStreakDens": "50",
           "FlareRandStreakSharp": "6"}
ELEMENTS = [["0", "1.0", "0.1", "0.1", "0.1", "0.1"] for _ in range(16)]
VALUE_LINES = {"SetFlareIntensity": "FlareIntensity", "FlareDissolve": "FlareDissolve",
               "FlareFadeNominalDistance": "FlareNominalDistance",
               "FlareAnamorphicDistortionAmount": "FlareDistortFactor",
               "FlareRingSize": "FlareRingSize", "FlareStreaksRotation": "FlareRotationAngle",
               "FlareStreaksIntensity": "FlareRandStreakInt",
               "FlareStreaksDensity": "FlareRandStreakDens",
               "FlareStreaksSharpness": "FlareRandStreakSharp"}
TOGGLES = {"FlareCentralGlow": ("LensFlareOptions", 1), "FlareCentralRing": ("LensFlareOptions", 2),
           "FlareStreaksRandom": ("LensFlareOptions", 8),
           "FlareLensReflections": ("LensFlareOptions", 16),
           "FlareRedOuterGlow": ("LensFlareOptions", 32),
           "FlareAnamorphicDistortion": ("LensFlareOptions", 64),
           "FlareStreaksAnamorphic": ("LensFlareOptions", 128),
           "FlareStreaksOffScreen": ("LensFlareOptions", 256),
           "FlareGlowBehindObject": ("LensFlareOptions", 512),
           "FlareFadeWithDistance": ("LensFlareFade", 2), "FlareFadeOffScreen": ("LensFlareFade", 4),
           "FlareFadeBehindObjects": ("LensFlareFade", 8), "FlareFadeInFog": ("LensFlareFade", 16)}
ELEMENT_COMMANDS = {"FlareLensElementType": (0, 1), "FlareLensElementPosition": (1, 2),
                    "FlareLensElementSize": (2, 3), "FlareLensElementColor": (3, 6)}


def reply(text):
    return json.loads(text)


def scene_of(lights, elements=None, shape=0, extra=""):
    text = "LWSC\n5\n"
    for name, fields in lights.items():
        text += "AddLight 20000000\nLightName %s\n" % name
        text += "".join("%s %s\n" % pair for pair in fields.items()) + "ShadowType 1\n"
    if shape:
        text += "\nPolygonalElementShape %d\n" % shape
    if elements:
        text += "\nReflectionElements 16\n"
        text += "".join("ElementDefinition %s\n" % " ".join(e) for e in elements)
    return text + "AddCamera 30000000\nCameraName Camera\n" + extra


class Model:
    def __init__(self):
        self.lights = {"Light": dict(DEFAULT), "Fill": dict(DEFAULT, LensFlare="0")}
        self.elements = [list(e) for e in ELEMENTS]
        self.shape = 0
        self.globals = {}
        self.current = "Light"
        self.sent = []

    def apply(self, command, args):
        self.sent.append(" ".join([command] + [str(a) for a in args]))
        fields = self.lights[self.current]
        if command in VALUE_LINES:
            fields[VALUE_LINES[command]] = str(args[0])
        elif command in TOGGLES:
            key, bit = TOGGLES[command]
            fields[key] = str(int(fields.get(key, 0)) ^ bit)
        elif command == "FlareRingColor":
            fields["FlareRingColor"] = " ".join(str(a) for a in args)
        elif command == "FlareStreaksStarFilter":
            fields["FlareStarFilter"] = str(args[0])
        elif command in ELEMENT_COMMANDS:
            index, values = int(args[0]), [str(a) for a in args[1:]]
            start, end = ELEMENT_COMMANDS[command]
            self.elements[index][start:end] = values
        elif command == "FlareLensElementShape":
            self.shape = int(args[0])
        elif command == "EnableLensFlares":
            self.globals["EnableLensFlares"] = str(args[0])
        elif command == "GlobalLensFlareIntensity":
            self.globals["GlobalFlareIntensity"] = str(args[0])

    def text(self):
        extra = "".join("%s %s\n" % pair for pair in self.globals.items())
        return scene_of(self.lights, self.elements, self.shape, extra), None


@pytest.fixture
def model(server, monkeypatch, fake_layout):
    state = Model()
    original = fake_layout._send_command

    def record(command, args=()):
        if command == "SelectItem":
            state.current = {"1": "Light", "2": "Fill"}[str(args[0])]
        else:
            state.apply(command, list(args))
        original(command, args)

    monkeypatch.setattr(fake_layout, "_send_command", record)
    monkeypatch.setattr(server, "_scene_text", state.text)
    monkeypatch.setattr(server, "_resolve_item_id",
                        lambda name, kind=None: ({"Light": "1", "Fill": "2"}.get(name), {}))
    return state


# reading

def test_a_light_is_read_with_the_scene_settings(server, model):
    out = reply(server.lw_get_lens_flare("Light"))["result"]
    assert out["enabled"] is True and out["intensity"] == 0.5
    assert out["switches"]["central_glow"] and out["switches"]["central_ring"]
    assert out["switches"]["random_streaks"] and not out["switches"]["reflections"]
    assert out["switches"]["fade_off_screen"] and not out["switches"]["fade_in_fog"]
    assert out["nominal_distance"] is None and out["streak_rotation"] == 0.0
    assert len(out["scene"]["elements"]) == 16 and out["scene"]["element_shape"] == 0


def test_only_the_named_lights_block_is_read(server, model):
    model.lights["Fill"]["FlareIntensity"] = "3"
    assert reply(server.lw_get_lens_flare("Fill"))["result"]["intensity"] == 3.0
    assert reply(server.lw_get_lens_flare("Light"))["result"]["intensity"] == 0.5


def test_elements_are_found_even_after_the_last_lights_block(server, model):
    out = reply(server.lw_get_lens_flare("Light"))["result"]
    assert out["scene"]["elements"][0] == {"element": 0, "type": 0, "position": 1.0,
                                           "size": 0.1, "color": [0.1, 0.1, 0.1]}


def test_no_edited_elements_reads_as_none(server):
    assert server._parse_flare_scene(scene_of({"Light": DEFAULT}))["elements"] is None


@pytest.mark.parametrize("light,words", [("Nope", "no light"), ("20000009", "not found"),
                                         ("10000000", "not the ID of any light")])
def test_reading_refuses_a_bad_light(server, model, light, words):
    assert words in reply(server.lw_get_lens_flare(light))["error"]


# setting a light

def test_values_and_switches_are_sent_and_confirmed(server, model):
    out = reply(server.lw_set_lens_flare(
        "Light", intensity=0.9, dissolve=0.2, ring_color=[0.1, 0.2, 0.3], star_filter=5,
        streak_rotation=45, switches={"fade_in_fog": True}))["result"]
    assert out["verified"] is True
    assert model.sent == ["FlareFadeInFog", "SetFlareIntensity 0.9", "FlareDissolve 0.2",
                          "FlareStreaksRotation 45", "FlareRingColor 0.1 0.2 0.3",
                          "FlareStreaksStarFilter 5"]


def test_a_switch_already_in_that_state_is_not_toggled(server, model):
    server.lw_set_lens_flare("Light", switches={"central_glow": True})
    assert model.sent == []


def test_a_switch_given_in_the_same_call_unlocks_its_values(server, model):
    out = reply(server.lw_set_lens_flare("Light", switches={"fade_with_distance": True},
                                         nominal_distance=12))["result"]
    assert model.sent == ["FlareFadeWithDistance", "FlareFadeNominalDistance 12"]
    assert out["flare"]["nominal_distance"] == 12.0


@pytest.mark.parametrize("kwargs,switch", [
    ({"nominal_distance": 5}, "fade_with_distance"),
    ({"distortion_amount": 2}, "anamorphic_distortion"),
])
def test_values_whose_switch_is_off_are_refused(server, model, kwargs, switch):
    out = reply(server.lw_set_lens_flare("Light", **kwargs))
    assert switch in out["error"]
    assert model.sent == []


def test_turning_a_switch_off_refuses_its_values_too(server, model):
    out = reply(server.lw_set_lens_flare("Light", switches={"central_ring": False}, ring_size=1))
    assert "central_ring" in out["error"] and model.sent == []


def test_a_value_the_scene_does_not_show_is_an_error(server, model, monkeypatch):
    original = model.apply
    monkeypatch.setattr(model, "apply", lambda c, a: None if c == "SetFlareIntensity"
                        else original(c, a))
    out = reply(server.lw_set_lens_flare("Light", intensity=2))
    assert "intensity" in out["error"]


@pytest.mark.parametrize("kwargs,words", [
    ({}, "nothing"),
    ({"switches": {"sparkle": True}}, "switches must be"),
    ({"switches": {"central_glow": 1}}, "true or false"),
    ({"dissolve": 1.5}, "0 to 1"),
    ({"intensity": -1}, "0 or more"),
    ({"ring_color": [1, 2]}, "three numbers"),
    ({"star_filter": -1}, "whole number"),
    ({"streak_rotation": "x"}, "a number"),
])
def test_bad_input_sends_nothing(server, model, kwargs, words):
    out = reply(server.lw_set_lens_flare("Light", **kwargs))
    assert words in out["error"]
    assert model.sent == []


def test_each_switch_toggles_its_own_bit(server, model):
    for name, (command, line, bit) in server._FLARE_SWITCHES.items():
        assert TOGGLES[command] == (line, bit), name


# elements: scene-wide

def test_an_element_needs_no_light_and_is_confirmed(server, model):
    out = reply(server.lw_set_lens_flare_element(3, element_type=4, position=-0.5, size=0.2,
                                                 color=[0.1, 0.9, 0.5]))["result"]
    assert out["verified"] is True
    assert model.sent == ["FlareLensElementType 3 4", "FlareLensElementPosition 3 -0.5",
                          "FlareLensElementSize 3 0.2", "FlareLensElementColor 3 0.1 0.9 0.5"]


@pytest.mark.parametrize("args,kwargs,words", [
    ((16,), {"size": 1}, "0 to 15"),
    ((-1,), {"size": 1}, "0 to 15"),
    ((0,), {}, "nothing"),
    ((0,), {"element_type": 9}, "0 to 8"),
    ((0,), {"size": -1}, "0 or more"),
    ((0,), {"color": [2, 0, 0]}, "three numbers"),
])
def test_bad_element_input_sends_nothing(server, model, args, kwargs, words):
    out = reply(server.lw_set_lens_flare_element(*args, **kwargs))
    assert words in out["error"]
    assert model.sent == []


# scene-wide switches

def test_the_scene_settings_are_sent_and_confirmed(server, model):
    out = reply(server.lw_set_global_lens_flares(enabled=False, intensity=2, element_shape=6))
    assert out["result"]["now"] == {"enabled": False, "intensity": 2.0, "element_shape": 6}
    assert model.sent == ["EnableLensFlares 0", "GlobalLensFlareIntensity 2",
                          "FlareLensElementShape 6"]


def test_missing_lines_mean_the_defaults(server, model):
    out = reply(server.lw_set_global_lens_flares(element_shape=0))["result"]["now"]
    assert out == {"enabled": True, "intensity": 1.0, "element_shape": 0}


@pytest.mark.parametrize("kwargs,words", [
    ({}, "give"),
    ({"enabled": 1}, "true or false"),
    ({"intensity": -1}, "0 or more"),
    ({"element_shape": 3}, "5, 6, 7 or 8"),
])
def test_bad_scene_input_sends_nothing(server, model, kwargs, words):
    out = reply(server.lw_set_global_lens_flares(**kwargs))
    assert words in out["error"]
    assert model.sent == []
