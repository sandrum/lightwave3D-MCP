"""Named settings for wind, particles, soft and hard bodies (PLAN.md "Settings of
the other FX plug-ins"). The blocks are what Layout saves for a new plug-in."""
import json

import pytest

import lw_mcp_fx as fx


def group(value):
    return ["{ VariantParameter", "  3", "  0", "  { ParameterValue", "    %s" % value,
            "    0", "  }", "}"]


WIND = ["format 1", " windflag 0 1 1 0 0 0 ", " w0 0 1 0 0", " ts 1 1 1 0 0.5",
        " tv 1 0 0 0 0 0 8 8 8"]
PARTICLES = ["format 1", " s0 1 1 1 ", " p0 0 0 0 1000 100", " v0 0 0 0 1 1 0", " g0 0 0 0 1 ",
             " b0 0 100 1 1 1 60 0 0 1 0 0 0 0 0 0 0 1 0 0 1 0 1",
             " ve 1 1 0 0 0 0 0 0 0 0 1 0 1 1 0.1 0 0"]
HARD = (["ver 7", "<non>", "<default>", "1 0 1 0 0.01 0 0 0 "] + group("0 0 0") + group(0)
        + ["0 0 0 1 1 0 0 0 0 0 ", "0 0 0 1 1 0 0 ", "1 1 1 0 0 1 0 0 0 0 0 ",
           "1 1 0 0.1 0 0 1 0 ", "<all>"] + group(100) + group(0) + group(0))
SOFT = (["ver 4", "<default>"] + group(1) + group(1) + group(0)
        + ["<non>", "0 0 0 0 0 0 ", "<all>", "<non>", "0 0 1 3 0.5 1 3 0.5 0 0 ", "<non>"]
        + group(0) + ["<non>", "0 0 0 1 0 0 1 0 0 0 ", "<non>"] + group(0) + group(0)
        + ["<non>"] + group(10) + group(0) + ["<non>", "<non>"] + group(0.1) + group(5)
        + group(2) + ["<non>", "1 1 1 0 0 "] + group(0.5) + group(0))
BLOCKS = {"wind": WIND, "particles": PARTICLES, "hard": HARD, "soft": SOFT}
FIELDS = [(kind, name) for kind in BLOCKS for name in fx.KINDS[kind]["fields"]]


def other(kind, name):
    """A value the setting does not have in the new plug-in's block."""
    field, now = fx.KINDS[kind]["fields"][name], fx.decode(kind, BLOCKS[kind])[name]
    return {"number": 7.25, "whole": 12, "vector": [1.5, -2.5, 3.5], "name": "2 wheels",
            "flag": now is False,
            "choice": field.get("names", ("",))[-1]}[field["type"]]


def test_a_new_plugin_reads_as_its_panel_shows_it():
    wind, particles, hard, soft = (fx.decode(kind, BLOCKS[kind]) for kind in BLOCKS)
    assert wind == {
        "mode": "direction", "blend": "add", "size_effect": "wind", "falloff": "linear",
        "radius": 1, "power_percent": 100, "spiral_amount_percent": 0,
        "spiral_thickness_percent": 50, "wind": [0, 1, 0], "turbulence_size": [1, 1, 1],
        "turbulence_vector": [1, 0, 0]}
    assert (particles["birth_rate"], particles["generate_by"], particles["nozzle"]) == (
        100, "second", "sphere")
    assert particles["size_effect"] == "size_density_mass" and particles["key_effect"] == "none"
    assert particles["particle_limit"] == 1000 and particles["life_frames"] == 60
    assert particles["fixed_random"] is True and particles["output_size"] is False
    assert hard["piece_mode"] == "parts" and hard["resistance"] == 0.01
    assert hard["swing_spring"] == 100 and hard["impact_effect"] == "force"
    assert hard["resolution"] == 0.1 and hard["collision_node"] == "all"
    assert soft["motion_force_percent"] == 100 and soft["operator1_map"] == "all"
    assert (soft["cycle"], soft["wave_size"], soft["loop_cycle"], soft["loop_speed"]) == (
        10, 0.1, 5, 2)
    assert soft["operator_switch_percent"] == 50 and soft["operator2_wave_cycle"] == 3


@pytest.mark.parametrize("kind,name", FIELDS)
def test_each_setting_changes_only_itself(kind, name):
    value = other(kind, name)
    assert fx.check(kind, {name: value}) is None
    after = fx.encode(kind, BLOCKS[kind], {name: value})
    assert fx.decode(kind, after)[name] == value
    changed = {"start_frame": ["fixed_start", "start_frame"]}.get(name, [name])
    assert fx.differences(kind, BLOCKS[kind], after) == changed
    assert len(after) == len(BLOCKS[kind])


@pytest.mark.parametrize("kind", BLOCKS)
def test_no_two_settings_share_a_place(kind):
    places = []
    for field in fx.KINDS[kind]["fields"].values():
        first = field.get("word", 0)
        places += [(field["line"], first + n) for n in range(3 if field["type"] == "vector" else 1)]
    assert len(places) == len(set(places))


@pytest.mark.parametrize("kind,settings,why", [
    ("particles", {"particle_limit": 10.5}, "whole number"),
    ("particles", {"loop_frame": -1}, "0 or more"),
    ("particles", {"show_id": 1}, "true or false"),
    ("particles", {"nozzle": "disc"}, "nozzle must be one of: box, sphere"),
    ("soft", {"delay_frames": 0.25}, "whole number"),
    ("soft", {"keep_root": ""}, "point set or surface"),
    ("wind", {"radius": True}, "must be a number"),
])
def test_values_that_would_break_the_block_are_refused(kind, settings, why):
    assert why in fx.check(kind, settings)


def test_whole_numbers_and_checkboxes_are_written_without_decimals():
    after = fx.encode("particles", PARTICLES, {"particle_limit": 20.0, "show_id": True})
    assert after[2] == " p0 0 0 0 20 100"
    assert after[5].split()[18] == "1"


def test_a_start_frame_is_fixed_unless_told_otherwise():
    assert fx.decode("particles", fx.encode("particles", PARTICLES, {"start_frame": 9}))[
        "fixed_start"] is True
    free = fx.encode("particles", PARTICLES, {"start_frame": 9, "fixed_start": False})
    assert fx.decode("particles", free)["fixed_start"] is False


def test_a_name_line_with_a_number_keeps_it():
    lines = list(SOFT)
    lines[42] = "0.25 waist"
    assert fx.decode("soft", lines)["compress_bump_map"] == "waist"
    assert fx.encode("soft", lines, {"compress_bump_map": "2 wheels"})[42] == "0.25 2 wheels"
    assert fx.encode("soft", SOFT, {"compress_bump_map": "all"})[42] == "0 <all>"
    assert fx.encode("soft", lines, {"compress_bump_map": "none"})[42] == "<non>"
    assert fx.encode("soft", SOFT, {"keep_root": "waist"})[40] == "waist"


@pytest.mark.parametrize("kind", ["soft", "hard"])
def test_a_block_with_lines_added_by_an_envelope_is_left_alone(kind):
    lines = BLOCKS[kind][:10] + ["    Key 0 0"] + BLOCKS[kind][10:]
    with pytest.raises(ValueError, match="left alone"):
        fx.decode(kind, lines)


@pytest.fixture
def emitter(server, fake_query, monkeypatch):
    """An emitter, and a settings writer that answers with `reply(lines)`."""
    state = type("State", (), {"reply": None})()
    text = "\n".join(["LWSC", "5", "AddNullObject 10000000 smoke",
                      "Plugin CustomObjHandler 1 FX_Emitter"] + PARTICLES + ["EndPlugin", ""])
    fake_query.replies["ids"] = {"smoke": "10000000"}
    monkeypatch.setattr(server, "_scene_text", lambda: (text, None))
    monkeypatch.setattr(server, "lw_set_plugin_settings",
                        lambda plugin_class, index, lines, item="": json.dumps(state.reply(lines)))
    return state


def read_back(lines):
    return {"error": "loaded, but the block read back differently", "read_back": lines,
            "warning": "reloaded"}


def test_a_second_copy_of_a_setting_is_not_a_failure(server, emitter):
    def reply(lines):
        return read_back([line.replace("1000 100", "1000 50") for line in lines])

    emitter.reply = reply
    out = json.loads(server.lw_set_fx_settings("smoke", "particles", {"birth_rate": 50}))
    assert out["result"]["changed"] is True and out["result"]["settings"]["birth_rate"] == 50
    assert out["result"]["warning"] == "reloaded"


def test_lines_a_setting_brings_along_are_not_a_failure(server, emitter):
    emitter.reply = lambda lines: read_back(lines + [" random 0 0 0 0 0 0 1 1 1"])
    out = json.loads(server.lw_set_fx_settings("smoke", "particles", {"rotation": "random"}))
    assert out["result"]["settings"]["rotation"] == "random"


def test_a_setting_that_was_not_kept_is_named(server, emitter):
    emitter.reply = lambda lines: read_back(PARTICLES)
    out = json.loads(server.lw_set_fx_settings("smoke", "particles", {"weight": 3}))
    assert "did not keep: weight" in out["error"] and out["warning"] == "reloaded"
    assert out["settings"]["weight"] == 1


def test_a_block_that_cannot_be_read_back_passes_the_answer_on(server, emitter):
    emitter.reply = lambda lines: read_back(["format 9"])
    out = json.loads(server.lw_set_fx_settings("smoke", "particles", {"weight": 3}))
    assert out["error"] == "loaded, but the block read back differently"


def test_effects_are_listed_by_name(server, emitter):
    plugin = json.loads(server.lw_get_fx_settings("smoke"))["result"]["plugins"][0]
    assert plugin["kind"] == "particles" and plugin["settings"] == fx.decode(
        "particles", PARTICLES)
