"""FX_MetaLink keeps the cloth's polygons by number in memory, so lw_calculate_fx takes it off
and puts it back first; and lw_set_morph switches the morph step on (PLAN.md "FX_MetaLink")."""
import json

import pytest

import lw_mcp_fx as fx


def scene(*plugins):
    lines = ["LWSC", "8", "LoadObjectLayer 1 10000000 cape.lwo", "Plugin DisplacementHandler 7 FX_MotionDrive",
             "ver 3", "EndPlugin", "LoadObjectLayer 1 10000001 strap.lwo"]
    for index, (name, body, *extra) in enumerate(plugins, 7):
        lines += ["Plugin DisplacementHandler %d %s" % (index, name)] + body + ["EndPlugin"] + extra
    return "\n".join(lines) + "\n"


META = ("FX_MetaLink", ["ver 1", "1 "])
MORPH = ("FX_MetaLink_Morph", ["ver 1", "2 "])


@pytest.fixture
def calculate(server, fake_layout, fake_query, monkeypatch):
    state = type("State", (), {"text": "", "back": [{"index": 7, "name": "FX_MetaLink"}]})()
    monkeypatch.setattr(server.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(fx, "window_titles", lambda: [])
    monkeypatch.setattr(server, "_host_is_local", lambda: True)
    monkeypatch.setattr(server, "_wait_for_fx", lambda seconds: None)
    monkeypatch.setattr(server, "_timing", lambda: {"first_frame": 0, "last_frame": 9, "frame": 0})
    monkeypatch.setattr(server, "_scene_text", lambda: (state.text, None))
    monkeypatch.setattr(server, "_plugins_on", lambda item, plugin_class: state.back)
    fake_query.replies["ping"] = {"result": "pong"}
    fake_query.replies["ids"] = {"cape": "10000000", "strap": "10000001"}

    def run(*plugins):
        state.text = scene(*plugins)
        del fake_layout.calls[:]
        out = json.loads(server.lw_calculate_fx())
        return out, [str(call) for call in fake_layout.calls]
    run.state = state
    return run


def test_it_is_put_back_before_the_calculation(calculate):
    out, sent = calculate(META)
    assert sent.index("GoToFrame 0") < sent.index("RemoveServerByItemID 10000001 DisplacementHandler 7") \
        < sent.index("ApplyServerByItemID 10000001 DisplacementHandler FX_MetaLink") \
        < sent.index("Generic_FX_Start")
    assert "old_metalinks" not in out["result"]


def test_its_morph_companion_may_come_after_it(calculate):
    out, sent = calculate(META, MORPH)
    assert any("RemoveServerByItemID" in call for call in sent) and "old_metalinks" not in out["result"]


@pytest.mark.parametrize("plugins", [
    [("FX_MetaLink", ["ver 1", "0 "])],                            # smoothing off would come back on
    [META, ("LW_Serpent", ["1"])],                                 # would change places
    [META + ("PluginUserDescLn my note",)],
])
def test_one_that_would_come_back_different_is_left_and_named(calculate, plugins):
    out, sent = calculate(*plugins)
    assert not any("ServerByItemID" in call for call in sent) and "Generic_FX_Start" in sent
    assert "strap" in out["result"]["old_metalinks"]


def test_a_switched_off_one_is_left_alone(calculate):
    out, sent = calculate(META + ("PluginEnabled 0",))
    assert not any("ServerByItemID" in call for call in sent) and "old_metalinks" not in out["result"]


def test_one_that_does_not_come_back_stops_it(calculate):
    calculate.state.back = [{"index": 6, "name": "_DisplacementMap"}]
    out, sent = calculate(META)
    assert "add it again" in out["error"] and "Generic_FX_Start" not in sent


def test_the_settings_have_names():
    assert fx.decode("metalink", ["ver 1", "1 "]) == {"smoothing": True}
    assert fx.encode("metalink", ["ver 1", "1 "], {"smoothing": False}) == ["ver 1", "0 "]
    assert fx.decode("metalink_morph", ["ver 1", "2 "]) == {"morph_mode": "every_time"}
    assert fx.encode("metalink_morph", ["ver 1", "2 "], {"morph_mode": "one_time"}) == ["ver 1", "1 "]


@pytest.mark.parametrize("states,switched,warned", [
    ([True, False], True, False), ([False], False, False), ([True, True], False, True), ([None], False, True)])
def test_a_morph_switches_its_step_on(server, fake_layout, fake_query, monkeypatch, states, switched, warned):
    fake_query.replies["ids"] = {"strap": "10000001", "tall": "10000003"}
    monkeypatch.setattr(server.time, "sleep", lambda seconds: None)
    left = list(states)

    def plugins(item, plugin_class):
        off = left.pop(0)
        return None if off is None else [{"index": 1, "name": "_Morphing", "flags": {"disabled": off}}]
    monkeypatch.setattr(server, "_plugins_on", plugins)
    out = json.loads(server.lw_set_morph("strap", "tall", 1.0))
    assert ("switched_on" in out, "warning" in out) == (switched, warned)
    assert ("EnableServerByItemID 10000001 DisplacementHandler 1 1" in map(str, fake_layout.calls)) == (len(states) == 2)
