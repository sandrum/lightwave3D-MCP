"""The FX tools (PLAN.md "FX plug-ins"): which number in a plug-in block is
which setting, and waiting for a calculation without talking to Layout, with
Layout replaced."""
import json

import pytest

import lw_mcp_fx as fx


def group(value):
    return ["{ VariantParameter", "  3", "  0", "  { ParameterValue", "    %s" % value,
            "    0", "  }", "}"]


def cloth_lines():
    """A FX_MotionDrive block as Layout saved it, cut to the parts that matter."""
    lines = ["ver 3", "<non>", "<default>", "0", "0 0 0 0.01 0 ", "1 100 1 1 0 0 ",
             "0 1 0 0 0 1 1 0 ", "0 0.5 1 1 0 1 ", "0.01 1 0 0 0 1 0 0 "]
    lines += group(1)
    lines += ["<non>"] * 13
    lines += ["<non>", "<non>"]                       # lines 30 and 31
    lines += group(1) + ["<non>"]
    for value in (1, 100, 1, 1, 0, 0):
        lines += group(value)
    return lines


COLLISION = ["format 2", " collision 0 0 2 3 0 0 0 ", " collision 0 1 0 0 0 0 0 0 ",
             " collision 0"]
GRAVITY = ["format 1", " windflag 0 1 1 2 0 ", " g0 0 -1 0"]


def test_cloth_settings_read_as_the_panel_shows_them():
    settings = fx.decode("cloth", cloth_lines())
    assert settings["weight"] == 1 and settings["spring"] == 100
    assert settings["resolution"] == 0.01 and settings["gravity"] == [0, 0, 0]
    assert settings["bound_percent"] == 100 and settings["collision_offset"] == 0.01
    assert settings["fix"] == "none" and settings["collision_detect"] == "none"


def test_cloth_settings_write_their_numbers_and_the_copies_of_them():
    before = cloth_lines()
    after = fx.encode("cloth", before, {
        "weight": 2.5, "hold_structure": 4.5, "gravity": [0.11, -0.22, 0.33],
        "friction_percent": 33, "fix": "pin edge", "collision_detect": "all"})
    assert after[4] == "0.11 -0.22 0.33 0.01 0 "
    assert after[5] == "2.5 100 1 1 0 4.5 "
    assert after[8] == "0.01 1 0.33 0 0 1 0 0 "
    assert after[30] == "pin edge" and after[31] == "<all>"
    changed = {i for i, (a, b) in enumerate(zip(before, after)) if a != b}
    copies = fx._value_lines(before)
    assert changed == {4, 5, 8, 30, 31, copies[0], copies[5]}
    assert after[copies[0]] == "    2.5" and after[copies[5]] == "    4.5"
    assert before == cloth_lines()


def test_collision_settings_both_ways():
    assert fx.decode("collision", COLLISION) == {
        "mode": "bounce", "radius": 0, "bounce_percent": 200, "type": "object",
        "friction_power": 0, "fix_power": 0, "roughness_percent": 0,
        "probability_percent": 100}
    after = fx.encode("collision", COLLISION, {
        "mode": "stick", "type": "sphere", "radius": 0.45, "bounce_percent": 155,
        "friction_power": 3.5, "fix_power": 4.5, "roughness_percent": 6,
        "probability_percent": 91})
    assert after == ["format 2", " collision 1 0.45 1.55 0 0 3.5 4.5 ",
                     " collision 0.06 0.91 0 0 0 0 0 0 ", " collision 0"]


def test_gravity_is_a_vector():
    assert fx.decode("gravity", GRAVITY) == {"gravity": [0, -1, 0]}
    assert fx.encode("gravity", GRAVITY, {"gravity": [0, -9.8, 0]})[2] == " g0 0 -9.8 0"


@pytest.mark.parametrize("kind,settings,why", [
    ("fur", {"weight": 1}, "kind must be"),
    ("cloth", {}, "non-empty"),
    ("cloth", {"colour": 1}, "no setting colour"),
    ("cloth", {"weight": "2"}, "must be a number"),
    ("cloth", {"weight": -1}, "0 or more"),
    ("cloth", {"weight": float("nan")}, "must be a number"),
    ("cloth", {"gravity": [0, 1]}, "3 numbers"),
    ("cloth", {"fix": "a\nb"}, "point set or surface"),
    ("collision", {"type": "cone"}, "type must be one of"),
])
def test_bad_settings_send_nothing(server, fake_layout, fake_query, kind, settings, why):
    out = json.loads(server.lw_set_fx_settings("cloth", kind, settings))
    assert why in out["error"]
    assert fake_layout.calls == [] and fake_query.asked == []


@pytest.mark.parametrize("kind,lines", [
    ("cloth", ["ver 4"] + cloth_lines()[1:]),
    ("cloth", cloth_lines()[:20]),
    ("collision", ["format 2", " wind 1", " collision 0 1"]),
    ("gravity", ["format 1", " windflag 0", " g1 0 0 0"]),
])
def test_a_block_in_another_layout_is_left_alone(kind, lines):
    with pytest.raises(ValueError, match="left alone"):
        fx.decode(kind, lines)


def test_a_cloth_whose_copied_values_differ_is_left_alone():
    lines = cloth_lines()
    lines[fx._value_lines(lines)[0]] = "    7"      # an envelope drives the weight
    with pytest.raises(ValueError, match="left alone"):
        fx.encode("cloth", lines, {"weight": 2})


def scene(*blocks):
    out = ["LWSC", "5", "LoadObjectLayer 1 10000000 Objects/sheet.lwo"]
    for file_class, name, body in blocks:
        out += ["Plugin %s 1 %s" % (file_class, name)] + body + ["EndPlugin"]
    return "\n".join(out) + "\n"


@pytest.fixture
def layout(server, fake_query, monkeypatch):
    """A scene with one cloth; `windows` lists what is on screen at each look."""
    state = type("State", (), {})()
    state.log, state.clock = [], 0.0
    state.text = scene(("MeshDeformerHandler", "FX_MotionDrive", cloth_lines()))
    state.windows = [[], [], [fx.BUSY_WINDOW], [fx.BUSY_WINDOW], []]
    fake_query.replies.update({
        "ids": {"sheet": "10000000"},
        "get_scene_timing": {"result": {"frame": 12, "first_frame": 0, "last_frame": 60}},
        "ping": {"result": "pong"}})

    class Layout:
        def _send_command(self, command, args=None):
            state.log.append(command)

        def __getattr__(self, name):
            return lambda *args: state.log.append(" ".join([name] + [str(a) for a in args]))

    def titles():
        found = state.windows.pop(0) if len(state.windows) > 1 else state.windows[0]
        state.log.append("look:" + ",".join(found))
        return found

    def sleep(seconds):
        state.clock += seconds

    asked = server._query

    def query(command, *args, **kwargs):
        state.log.append("ask " + command)
        return asked(command, *args, **kwargs)

    monkeypatch.setattr(server, "_query", query)
    monkeypatch.setattr(server, "_host_is_local", lambda: True)
    monkeypatch.setattr(server, "_layout", Layout)
    monkeypatch.setattr(server, "_scene_text", lambda: (state.text, None))
    monkeypatch.setattr(server.time, "sleep", sleep)
    monkeypatch.setattr(server.time, "monotonic", lambda: state.clock)
    monkeypatch.setattr(fx, "window_titles", titles)
    return state


def test_nothing_is_sent_while_it_calculates(server, layout):
    out = json.loads(server.lw_calculate_fx())["result"]
    assert out["frames"] == [0, 60]
    assert out["plugins"] == [{"item": "sheet", "plugin": "FX_MotionDrive"}]
    start = layout.log.index("Generic_FX_Start")
    assert layout.log[start - 1] == "GoToFrame 0"
    back = layout.log.index("GoToFrame 12")
    assert all(entry.startswith("look:") for entry in layout.log[start + 1:back])
    assert layout.log[start + 1:back].count("look:" + fx.BUSY_WINDOW) == 2
    assert layout.log.index("ask ping") > back


def test_the_playhead_visits_the_last_frame_first(server, layout):
    # LightWave calculates no further than the last frame it has been on.
    server.lw_calculate_fx()
    moves = [entry for entry in layout.log if entry.startswith("GoToFrame")]
    assert moves == ["GoToFrame 60", "GoToFrame 0", "GoToFrame 12"]
    assert layout.log.index("GoToFrame 0") < layout.log.index("Generic_FX_Start")


def test_a_calculation_too_quick_to_see_still_finishes(server, layout):
    layout.windows = [[]]
    assert "result" in json.loads(server.lw_calculate_fx())
    assert layout.clock >= server._FX_WINDOW_GRACE


def test_a_crash_is_reported_and_nothing_more_is_sent(server, layout):
    layout.windows = [[], [fx.BUSY_WINDOW], [fx.BUSY_WINDOW, fx.CRASH_WINDOW]]
    assert "crash reporter" in json.loads(server.lw_calculate_fx())["error"]
    after = layout.log[layout.log.index("Generic_FX_Start") + 1:]
    assert all(entry.startswith("look:") for entry in after)


def test_a_calculation_that_outlasts_the_wait(server, layout):
    layout.windows = [[], [fx.BUSY_WINDOW]]
    out = json.loads(server.lw_calculate_fx(timeout_seconds=30))
    assert "still calculating after 30" in out["error"]
    assert layout.log[-1].startswith("look:")


@pytest.mark.parametrize("windows,why", [
    ([[fx.CRASH_WINDOW]], "crash reporter"),
    ([[fx.BUSY_WINDOW]], "already running"),
])
def test_it_does_not_start_over_an_open_window(server, layout, windows, why):
    layout.windows = windows
    assert why in json.loads(server.lw_calculate_fx())["error"]
    assert "Generic_FX_Start" not in layout.log


def test_a_scene_without_fx_is_not_started(server, layout):
    layout.text = scene(("ItemMotionHandler", "LW_Jolt", ["1"]))
    assert "no FX plug-in" in json.loads(server.lw_calculate_fx())["error"]
    assert "Generic_FX_Start" not in layout.log


def test_settings_are_listed_by_name(server, layout):
    layout.text = scene(("MeshDeformerHandler", "FX_MotionDrive", cloth_lines()),
                        ("MeshDeformerHandler", "FX_Metaballs", ["ver 4"]))
    plugins = json.loads(server.lw_get_fx_settings("sheet"))["result"]["plugins"]
    assert plugins[0]["kind"] == "cloth" and plugins[0]["settings"]["spring"] == 100
    assert plugins[0]["class"] == "DisplacementHandler"
    assert "no named settings" in plugins[1]["note"]


def test_a_change_is_written_through_the_settings_writer(server, layout, monkeypatch):
    sent = {}

    def write(plugin_class, index, lines, item=""):
        sent.update(plugin_class=plugin_class, index=index, lines=lines, item=item)
        return json.dumps({"result": {"changed": True, "lines": lines, "warning": "reloaded"}})

    monkeypatch.setattr(server, "lw_set_plugin_settings", write)
    out = json.loads(server.lw_set_fx_settings("sheet", "cloth", {"weight": 3}))["result"]
    assert (sent["plugin_class"], sent["index"], sent["item"]) == (
        "DisplacementHandler", 1, "sheet")
    assert sent["lines"] == fx.encode("cloth", cloth_lines(), {"weight": 3})
    assert out["settings"]["weight"] == 3 and out["warning"] == "reloaded"
    assert "lw_calculate_fx" in out["note"]


@pytest.mark.parametrize("percent,warned", [(10, True), (99, True), (100, False), (200, False)])
def test_a_low_bounce_is_warned_about(server, layout, monkeypatch, percent, warned):
    layout.text = scene(("CustomObjHandler", "FX_Collision", COLLISION))
    monkeypatch.setattr(server, "lw_set_plugin_settings",
                        lambda plugin_class, index, lines, item="": json.dumps(
                            {"result": {"changed": True, "lines": lines, "warning": "reloaded"}}))
    out = json.loads(server.lw_set_fx_settings("sheet", "collision",
                                               {"bounce_percent": percent}))["result"]
    assert ("sinks into" in out.get("bounce_warning", "")) is warned


def test_a_missing_plugin_of_that_kind(server, layout):
    out = json.loads(server.lw_set_fx_settings("sheet", "gravity", {"gravity": [0, 0, 0]}))
    assert "no FX_Gravity" in out["error"]
