"""The "Same As Item" controller. The tool sends native commands and checks them
against a saved scene copy; what LightWave does with the commands was confirmed
live (PLAN.md "Same As Item")."""
import json

import pytest

COPY, LEADER, THIRD = "10000002", "10000001", "10000003"


def reply(text):
    return json.loads(text)


def motion(position=(0, 0, 0), rotation=(0, 0, 0), scale=(0, 0, 0)):
    def part(codes):
        return {"controller": list(codes), "controller_codes": list(codes)}
    return {"result": {"position": part(position), "rotation": part(rotation),
                       "scale": part(scale)}}


def saved_scene(copy=(), leader=(), third=()):
    lines = []
    for item_id, name, extra in ((LEADER, "Leader", leader), (COPY, "Copy", copy),
                                 (THIRD, "Third", third)):
        lines.append("AddNullObject %s %s" % (item_id, name))
        if not any(line.startswith("CtrlPosItemBlend") for line in extra):
            lines.append("CtrlPosItemBlend 1")
        lines += list(extra)
    return "\n".join(lines) + "\n"


@pytest.fixture
def scene(server, monkeypatch):
    """Successive saved copies; the last one repeats."""
    state = {"texts": [saved_scene()], "why": None, "saves": 0}

    def _scene_text():
        state["saves"] += 1
        texts = state["texts"]
        return (texts.pop(0) if len(texts) > 1 else texts[0]), state["why"]

    monkeypatch.setattr(server, "_scene_text", _scene_text)
    return state


@pytest.fixture
def items(fake_query):
    fake_query.replies["ids"] = {"Copy": COPY, "Leader": LEADER, "Third": THIRD}
    fake_query.replies["get_motion_options"] = motion(position=(6, 6, 0))
    return fake_query


def set_(server, *args, **kwargs):
    return reply(server.lw_set_same_as_item("Copy", *args, **kwargs))


def test_a_source_and_its_options_are_sent_then_checked(server, fake_layout, items, scene):
    scene["texts"] = [saved_scene(), saved_scene(copy=[
        "CtrlPosItemBlend 0.5", "PositionItem %s" % LEADER, "PositionItemFlags 129"])]
    out = set_(server, "position", "Leader", blend=0.5, method="Compensate", world=True)["result"]
    assert fake_layout.calls == ["SelectItem %s" % COPY, "PositionItem %s" % LEADER,
                                 "PositionItemBlendMethod 1", "PositionItemWorld 1",
                                 "PositionItemBlend 0.5"]
    assert out == {"item": "Copy", "transform": "position", "source": "Leader",
                   "channels": ["X", "Y"], "blend": 0.5, "method": "compensate", "world": True}


@pytest.mark.parametrize("transform,stem,key", [("rotation", "RotationItem", "CtrlRotItemBlend"),
                                                ("scale", "ScaleItem", "CtrlScaleItemBlend")])
def test_each_transform_has_its_own_commands(server, fake_layout, items, scene, transform, stem,
                                             key):
    scene["texts"] = [saved_scene(), saved_scene(copy=[
        "%s 0.25" % key, "%s %s" % (stem, LEADER), "%sFlags 0" % stem])]
    out = set_(server, transform, "Leader", blend=0.25)["result"]
    assert fake_layout.calls[1:] == ["%s %s" % (stem, LEADER), "%sBlend 0.25" % stem]
    assert out["blend"] == 0.25 and out["method"] == "interpolate"


def test_none_removes_the_source(server, fake_layout, items, scene):
    scene["texts"] = [saved_scene(copy=["PositionItem %s" % LEADER, "PositionItemFlags 0"]),
                      saved_scene()]
    out = set_(server, "position", "none")["result"]
    assert fake_layout.calls[-1] == "PositionItem 0" and out["source"] is None


def test_with_nothing_to_set_it_reports_and_sends_nothing(server, fake_layout, items, scene):
    scene["texts"] = [saved_scene(copy=["PositionItem %s" % LEADER, "PositionItemFlags 128"])]
    out = set_(server, "position")["result"]
    assert fake_layout.calls == []
    assert out["source"] == "Leader" and out["world"] is True and out["blend"] == 1.0


def test_a_source_whose_scene_name_does_not_resolve_is_given_as_its_id(server, fake_layout, items,
                                                                       scene):
    scene["texts"] = [saved_scene(copy=["PositionItem %s" % LEADER, "PositionItemFlags 0"])]
    del items.replies["ids"]["Leader"]
    assert set_(server, "position")["result"]["source"] == LEADER


def test_an_option_alone_uses_the_source_already_there(server, fake_layout, items, scene):
    there = ["PositionItem %s" % LEADER, "PositionItemFlags 0"]
    scene["texts"] = [saved_scene(copy=there),
                      saved_scene(copy=[there[0], "PositionItemFlags 1"])]
    assert set_(server, "position", method="compensate")["result"]["method"] == "compensate"
    assert fake_layout.calls[-1] == "PositionItemBlendMethod 1"


@pytest.mark.parametrize("kwargs", [{"method": "compensate"}, {"world": True},
                                    {"source": "none", "world": True}])
def test_method_and_world_need_a_source(server, fake_layout, items, scene, kwargs):
    assert "need a source" in set_(server, "position", **kwargs)["error"]
    assert fake_layout.calls == []


def test_a_plain_blend_is_refused_while_it_has_an_envelope(server, fake_layout, items, scene):
    scene["texts"] = [saved_scene(copy=["CtrlPosItemBlend (envelope)"])]
    out = set_(server, "position", blend=0.5)
    assert "Ctrl.PosItemBlend" in out["error"] and fake_layout.calls == []


def test_an_animated_blend_is_reported_as_such(server, fake_layout, items, scene):
    scene["texts"] = [saved_scene(copy=["CtrlPosItemBlend (envelope)"])]
    assert set_(server, "position")["result"]["blend"] == "animated"


@pytest.mark.parametrize("leader,third", [
    (["PositionItem %s" % COPY], []),
    (["PositionItem %s" % THIRD], ["PositionItem %s" % COPY]),
])
def test_a_loop_is_refused(server, fake_layout, items, scene, leader, third):
    scene["texts"] = [saved_scene(leader=leader, third=third)]
    assert "loop" in set_(server, "position", "Leader")["error"]
    assert fake_layout.calls == []


def test_a_loop_in_another_transform_is_not_one(server, fake_layout, items, scene):
    scene["texts"] = [saved_scene(leader=["RotationItem %s" % COPY]),
                      saved_scene(copy=["PositionItem %s" % LEADER])]
    assert "result" in set_(server, "position", "Leader")


@pytest.mark.parametrize("args,kwargs", [
    (("place",), {}), (("position", "Copy"), {}), (("position", "Ghost"), {}),
    (("position",), {"blend": "half"}), (("position",), {"method": "add"}),
    (("position",), {"world": 1}), (("scale",), {"world": True}),
])
def test_bad_requests_send_nothing(server, fake_layout, items, scene, args, kwargs):
    assert "error" in set_(server, *args, **kwargs)
    assert fake_layout.calls == []


def test_a_source_the_scene_does_not_show_is_an_error(server, fake_layout, items, scene):
    out = set_(server, "position", "Leader")
    assert "doesn't match" in out["error"] and out["read"]["source"] is None


def test_an_unsaved_scene_copy_sends_nothing(server, fake_layout, items, scene):
    scene["texts"], scene["why"] = [None], "no file"
    assert set_(server, "position", "Leader")["error"] == "no file"
    assert fake_layout.calls == []


@pytest.mark.parametrize("given", ["same_as_item", 6, "6"])
def test_the_controller_can_now_be_chosen_on_any_channel(server, fake_layout, items, given):
    items.replies["get_motion_options"] = [motion(), motion(scale=(6, 0, 0))]
    out = reply(server.lw_set_channel_controller("Copy", "SX", given))["result"]
    assert fake_layout.calls[-1] == "SXController 6" and out["controller"] == "same_as_item"
