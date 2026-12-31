"""Per-channel motion options: limits, controllers, joint stiffness and the
pivot, plus the ring read behind them. The tools read the item, send native
commands and read it again, so the tests feed a "before" and an "after" read
and check the commands in between. What LightWave does with the commands
was confirmed live (PLAN.md "Per-channel motion options")."""
import json
import math

import pytest


def reply(text):
    return json.loads(text)


def part(controller=("keyframes",) * 3, limited=(False,) * 3, low=(-1.0,) * 3,
         high=(1.0,) * 3, mul=(1.0,) * 3, add=(0.0,) * 3):
    codes = {"keyframes": 0, "targeting": 1, "align_to_velocity": 2, "ik": 3,
             "align_to_path": 4, "pole": 5}
    return {"controller": list(controller), "controller_codes": [codes[c] for c in controller],
            "limited": list(limited), "limit_min": list(low), "limit_max": list(high),
            "limit_flags": sum(1 << i for i, on in enumerate(limited) if on),
            "multiplier": list(mul), "offset": list(add), "axis_locks": 0}


def motion(position=None, rotation=None, scale=None, pivot=(0.0, 0.0, 0.0),
           pivot_rotation=(0.0, 0.0, 0.0)):
    return {"result": {"item": "Box", "position": position or part(),
                       "rotation": rotation or part(low=(-math.pi,) * 3, high=(math.pi,) * 3),
                       "scale": scale or part(low=(0.0,) * 3),
                       "pivot_position": list(pivot), "pivot_rotation": list(pivot_rotation),
                       "look_ahead": 0.033, "max_look_steps": 10}}


@pytest.fixture
def box(fake_query):
    fake_query.replies["ids"] = {"Box": "10000003"}
    return fake_query


def reads(box, *answers):
    box.replies["get_motion_options"] = list(answers)


# --- lw_set_channel_limits -------------------------------------------------

def test_a_range_on_an_unlimited_channel_switches_the_limit_on_then_sets_it(server, fake_layout, box):
    reads(box, motion(), motion(position=part(limited=(True, False, False),
                                              low=(-5.0, -1.0, -1.0), high=(5.0, 1.0, 1.0))))
    out = reply(server.lw_set_channel_limits("Box", "x", -5, 5))["result"]
    assert fake_layout.calls == ["SelectItem 10000003", "LimitX", "XLimits -5 5"]
    assert out["limited"] is True and out["minimum"] == -5.0 and out["maximum"] == 5.0


def test_a_range_on_a_limited_channel_does_not_toggle_it_back_off(server, fake_layout, box):
    on = part(limited=(True, False, False), low=(-5.0, -1.0, -1.0), high=(5.0, 1.0, 1.0))
    reads(box, motion(position=on), motion(position=part(limited=(True, False, False),
                                                         low=(-2.5, -1.0, -1.0),
                                                         high=(3.0, 1.0, 1.0))))
    server.lw_set_channel_limits("Box", "X", -2.5, 3)
    assert fake_layout.calls == ["SelectItem 10000003", "XLimits -2.5 3"]


def test_one_side_keeps_the_other_from_the_current_range(server, fake_layout, box):
    on = part(limited=(False, True, False), low=(-1.0, -4.0, -1.0), high=(1.0, 6.0, 1.0))
    reads(box, motion(position=on), motion(position=part(limited=(False, True, False),
                                                         low=(-1.0, -2.0, -1.0),
                                                         high=(1.0, 6.0, 1.0))))
    server.lw_set_channel_limits("Box", "y", minimum=-2)
    assert fake_layout.calls[-1] == "YLimits -2 6.0"


def test_rotation_limits_go_in_as_degrees_and_come_back_as_degrees(server, fake_layout, box):
    after = part(limited=(True, False, False), low=(math.radians(-90), -math.pi, -math.pi),
                 high=(math.radians(45), math.pi, math.pi))
    reads(box, motion(), motion(rotation=after))
    out = reply(server.lw_set_channel_limits("Box", "H", -90, 45))["result"]
    assert fake_layout.calls == ["SelectItem 10000003", "LimitH", "HLimits -90 45"]
    assert out["unit"] == "degrees"
    assert out["minimum"] == pytest.approx(-90) and out["maximum"] == pytest.approx(45)


def test_scale_channels_use_the_two_letter_names(server, fake_layout, box):
    after = part(limited=(False, False, True), low=(0.0, 0.0, 0.5), high=(1.0, 1.0, 2.0))
    reads(box, motion(), motion(scale=after))
    server.lw_set_channel_limits("Box", "sz", 0.5, 2)
    assert fake_layout.calls == ["SelectItem 10000003", "LimitSZ", "SZLimits 0.5 2"]


def test_enabled_false_switches_an_active_limit_off_and_sends_no_range(server, fake_layout, box):
    on = part(limited=(True, False, False))
    reads(box, motion(position=on), motion())
    out = reply(server.lw_set_channel_limits("Box", "X", enabled=False))["result"]
    assert fake_layout.calls == ["SelectItem 10000003", "LimitX"]
    assert out["limited"] is False


def test_enabled_false_on_an_unlimited_channel_sends_nothing_to_toggle(server, fake_layout, box):
    reads(box, motion(), motion())
    server.lw_set_channel_limits("Box", "X", enabled=False)
    assert fake_layout.calls == ["SelectItem 10000003"]


def test_enabled_true_alone_switches_on_with_the_current_range(server, fake_layout, box):
    reads(box, motion(), motion(position=part(limited=(True, False, False))))
    server.lw_set_channel_limits("Box", "X", enabled=True)
    assert fake_layout.calls == ["SelectItem 10000003", "LimitX"]


@pytest.mark.parametrize("kwargs", [
    {"channel": "W", "minimum": 1}, {"channel": "", "minimum": 1}, {"channel": "X"},
    {"channel": "X", "minimum": "a"}, {"channel": "X", "minimum": True},
    {"channel": "X", "minimum": float("nan")}, {"channel": "X", "minimum": 5, "maximum": 1},
    {"channel": "X", "minimum": 1, "enabled": False},
])
def test_bad_limit_requests_send_nothing(server, fake_layout, box, kwargs):
    reads(box, motion())
    assert "error" in reply(server.lw_set_channel_limits("Box", **kwargs))
    assert fake_layout.calls == []


def test_a_minimum_above_the_kept_maximum_is_refused(server, fake_layout, box):
    reads(box, motion())
    out = reply(server.lw_set_channel_limits("Box", "X", minimum=5))
    assert "above maximum" in out["error"] and fake_layout.calls == []


def test_an_unreadable_item_sends_nothing(server, fake_layout, box):
    assert "could not read" in reply(server.lw_set_channel_limits("Ghost", "X", 0, 1))["error"]
    assert fake_layout.calls == []


def test_a_read_back_that_differs_is_an_error(server, fake_layout, box):
    reads(box, motion(), motion())
    out = reply(server.lw_set_channel_limits("Box", "X", -5, 5))
    assert "doesn't match" in out["error"] and out["read"]["limited"] is False


# --- lw_set_channel_controller ---------------------------------------------

@pytest.mark.parametrize("given,code", [("keyframes", 0), ("Targeting", 1), ("align_to_velocity", 2),
                                        ("ik", 3), ("align_to_path", 4), ("pole", 5), (3, 3), ("4", 4)])
def test_a_controller_name_or_code_sends_its_code(server, fake_layout, box, given, code):
    names = ["keyframes", "targeting", "align_to_velocity", "ik", "align_to_path", "pole"]
    reads(box, motion(), motion(position=part(controller=(names[code], "keyframes", "keyframes"))))
    out = reply(server.lw_set_channel_controller("Box", "X", given))["result"]
    assert fake_layout.calls == ["SelectItem 10000003", "XController %d" % code]
    assert out["code"] == code and out["controller"] == names[code]


@pytest.mark.parametrize("channel,command,group", [("H", "HController", "rotation"),
                                                   ("SY", "SYController", "scale")])
def test_the_channel_picks_the_command_and_the_read_group(server, fake_layout, box, channel,
                                                          command, group):
    after = {group: part(controller=("keyframes", "targeting", "keyframes"))}
    if channel == "H":
        after = {group: part(controller=("targeting", "keyframes", "keyframes"))}
    reads(box, motion(), motion(**after))
    out = reply(server.lw_set_channel_controller("Box", channel, "targeting"))
    assert fake_layout.calls[-1] == command + " 1"
    assert out["result"]["controller"] == "targeting"


@pytest.mark.parametrize("controller", [9, -1, 8, "8", "banana", "", None, True, 1.5, False])
def test_an_invalid_controller_is_refused_because_the_command_stores_it(server, fake_layout, box,
                                                                       controller):
    reads(box, motion())
    assert "error" in reply(server.lw_set_channel_controller("Box", "X", controller))
    assert fake_layout.calls == []


def test_a_bad_channel_for_a_controller_is_refused(server, fake_layout, box):
    assert "channel must be" in reply(server.lw_set_channel_controller("Box", "Q", 1))["error"]
    assert fake_layout.calls == []


def test_a_controller_read_back_that_differs_is_an_error(server, fake_layout, box):
    reads(box, motion(), motion())
    assert "doesn't match" in reply(server.lw_set_channel_controller("Box", "X", "ik"))["error"]


# --- lw_set_target ---------------------------------------------------------
# TargetItem alone records the target without turning the item (seen live); it
# turns once H and P are on targeting, as Layout's own Target Item field sets.

def rotation(*controllers):
    return motion(rotation=part(controller=controllers))


@pytest.fixture
def aimed(box):
    box.replies["ids"]["Aim"] = "10000004"
    return box


TARGETED = ["SelectItem 10000003", "TargetItem 10000004"]


def test_a_target_also_puts_heading_and_pitch_on_targeting(server, fake_layout, aimed):
    reads(aimed, motion(), rotation("targeting", "targeting", "keyframes"))
    out = reply(server.lw_set_target("Box", "Aim"))["result"]
    assert fake_layout.calls == TARGETED + ["SelectItem 10000003", "HController 1", "PController 1"]
    assert out["aiming"] == ["H", "P"] and "left_alone" not in out


def test_channels_already_targeting_are_not_sent_again(server, fake_layout, aimed):
    reads(aimed, rotation("targeting", "targeting", "keyframes"))
    out = reply(server.lw_set_target("Box", "Aim"))["result"]
    assert fake_layout.calls == TARGETED
    assert out["aiming"] == ["H", "P"]


def test_another_controller_is_left_alone(server, fake_layout, aimed):
    reads(aimed, rotation("keyframes", "align_to_path", "keyframes"),
          rotation("targeting", "align_to_path", "keyframes"))
    out = reply(server.lw_set_target("Box", "Aim"))["result"]
    assert fake_layout.calls == TARGETED + ["SelectItem 10000003", "HController 1"]
    assert out["aiming"] == ["H"] and out["left_alone"] == {"P": "align_to_path"}


def test_a_bone_gets_its_target_but_no_controller_change(server, fake_layout, aimed):
    # The read finds items by name only, so a bone given by ID can't be checked.
    out = reply(server.lw_set_target("40000000", "Aim"))["result"]
    assert fake_layout.calls == ["SelectItem 40000000", "TargetItem 10000004"]
    assert "were not changed" in out["note"] and "aiming" not in out


def test_an_item_that_does_not_take_the_controller_is_an_error(server, fake_layout, aimed):
    reads(aimed, motion(), motion())
    out = reply(server.lw_set_target("Box", "Aim"))
    assert "did not take" in out["error"] and out["read"]["aiming"] == []


def test_an_unknown_target_sends_nothing(server, fake_layout, aimed):
    assert "Ghost" in reply(server.lw_set_target("Box", "Ghost"))["error"]
    assert fake_layout.calls == []


# --- lw_set_channel_stiffness ----------------------------------------------

def test_stiffness_is_sent_when_the_channel_is_on_ik(server, fake_layout, box):
    reads(box, motion(position=part(controller=("ik", "keyframes", "keyframes"))))
    out = reply(server.lw_set_channel_stiffness("Box", "X", 50))
    assert fake_layout.calls == ["SelectItem 10000003", "XStiffness 50"]
    assert "can't be read back" in out["result"]


@pytest.mark.parametrize("controller", ["keyframes", "targeting", "align_to_velocity",
                                        "align_to_path", "pole"])
def test_stiffness_is_refused_on_any_other_controller(server, fake_layout, box, controller):
    reads(box, motion(position=part(controller=(controller, "keyframes", "keyframes"))))
    assert "only applies to ik" in reply(server.lw_set_channel_stiffness("Box", "X", 50))["error"]
    assert fake_layout.calls == []


@pytest.mark.parametrize("value", [-1, "5", None, True, float("inf")])
def test_a_bad_stiffness_is_refused(server, fake_layout, box, value):
    reads(box, motion(position=part(controller=("ik", "keyframes", "keyframes"))))
    assert "error" in reply(server.lw_set_channel_stiffness("Box", "X", value))
    assert fake_layout.calls == []


# --- lw_set_pivot ----------------------------------------------------------

def test_pivot_position_and_rotation_are_sent_and_read_back(server, fake_layout, box):
    reads(box, motion(), motion(pivot=(1.0, 2.0, 3.0),
                                pivot_rotation=tuple(math.radians(v) for v in (10, 20, 30))))
    out = reply(server.lw_set_pivot("Box", [1, 2, 3], [10, 20, 30]))["result"]
    assert fake_layout.calls == ["SelectItem 10000003", "PivotPosition 1 2 3",
                                 "PivotRotation 10 20 30"]
    assert out["position"] == [1.0, 2.0, 3.0]
    assert out["rotation_degrees"] == pytest.approx([10, 20, 30])


def test_pivot_position_alone_sends_only_that(server, fake_layout, box):
    reads(box, motion(), motion(pivot=(1.0, 2.0, 3.0)))
    server.lw_set_pivot("Box", position=[1, 2, 3])
    assert fake_layout.calls == ["SelectItem 10000003", "PivotPosition 1 2 3"]


@pytest.mark.parametrize("kwargs", [{}, {"position": [1, 2]}, {"position": [1, 2, "x"]},
                                    {"rotation": "no"}, {"position": [True, 0, 0]},
                                    {"rotation": [1, 2, float("nan")]}])
def test_bad_pivot_requests_send_nothing(server, fake_layout, box, kwargs):
    reads(box, motion())
    assert "error" in reply(server.lw_set_pivot("Box", **kwargs))
    assert fake_layout.calls == []


def test_a_pivot_read_back_that_differs_is_an_error(server, fake_layout, box):
    reads(box, motion(), motion())
    assert "doesn't match" in reply(server.lw_set_pivot("Box", [1, 2, 3]))["error"]


def test_an_unreadable_pivot_item_sends_nothing(server, fake_layout, box):
    assert "could not read" in reply(server.lw_set_pivot("Ghost", [1, 2, 3]))["error"]
    assert fake_layout.calls == []


# --- the read tool and the ring read ---------------------------------------

def test_the_read_tool_asks_the_ring(server, fake_query):
    fake_query.replies["get_motion_options"] = motion()
    out = reply(server.lw_get_motion_options("Box"))
    assert fake_query.asked == [("get_motion_options", "Box")]
    assert out["result"]["position"]["controller"] == ["keyframes"] * 3


@pytest.fixture
def sdk_motion(ring, monkeypatch):
    sdk = ring.lwsdk
    for name, value in (("LWITEM_NULL", None), ("LWI_OBJECT", 1), ("LWI_LIGHT", 2), ("LWI_CAMERA", 3),
                        ("LWI_BONE", 4), ("LWIP_POSITION", 10), ("LWIP_ROTATION", 11), ("LWIP_SCALING", 12),
                        ("LWIP_PIVOT", 13), ("LWIP_PIVOT_ROT", 14), ("LWMOTCTL_KEYFRAMES", 0),
                        ("LWMOTCTL_TARGETING", 1), ("LWMOTCTL_ALIGN_TO_VELOCITY", 2),
                        ("LWMOTCTL_IK", 3), ("LWMOTCTL_ALIGN_TO_PATH", 4), ("LWMOTCTL_POLE", 5)):
        monkeypatch.setattr(sdk, name, value, raising=False)

    class ItemInfo(object):
        broken = set()

        def first(self, kind, parent):
            return "box" if kind == 1 else None

        def next(self, item):
            return None

        def name(self, item):
            return item

        def controller(self, item, kind):
            return (3, 0, 0) if kind == 10 else (0, 0, 0)

        def controllerTrans(self, item, kind):
            return (2.0, 1.0, 1.0), (0.0, 0.5, 0.0)

        def limits(self, item, kind):
            if "limits" in self.broken:
                raise RuntimeError("no limits")
            return 5, (-1.0, -1.0, -1.0), (1.0, 1.0, 1.0)

        def axisLocks(self, item, kind):
            return 2

        def param(self, item, kind, time):
            return (1.0, 2.0, 3.0) if kind == 13 else (0.1, 0.2, 0.3)

        def lookAhead(self, item):
            return 0.033

        def maxLookSteps(self, item):
            return 10

    monkeypatch.setattr(sdk, "LWItemInfo", ItemInfo, raising=False)
    monkeypatch.setattr(sdk, "LWTimeInfo", lambda: type("T", (), {"time": 0.0})(), raising=False)
    monkeypatch.setattr(ring, "_current_time", lambda: 0.0)
    return ItemInfo


def test_ring_reads_controllers_by_name_and_limit_flags_per_channel(ring, sdk_motion):
    out = ring._get_motion_options("box")
    assert out["position"]["controller"] == ["ik", "keyframes", "keyframes"]
    assert out["position"]["controller_codes"] == [3, 0, 0]
    assert out["position"]["limited"] == [True, False, True]
    assert out["position"]["multiplier"] == [2.0, 1.0, 1.0] and out["position"]["offset"][1] == 0.5
    assert out["scale"]["axis_locks"] == 2
    assert out["pivot_position"] == [1.0, 2.0, 3.0]
    assert out["pivot_rotation"] == pytest.approx([0.1, 0.2, 0.3])
    assert out["look_ahead"] == pytest.approx(0.033) and out["max_look_steps"] == 10


def test_ring_keeps_reading_when_one_part_fails(ring, sdk_motion):
    sdk_motion.broken.add("limits")
    out = ring._get_motion_options("box")
    assert "limits_error" in out["position"] and out["position"]["controller"][0] == "ik"
    sdk_motion.broken.clear()


def test_ring_reports_an_unknown_item(ring, sdk_motion):
    assert "not found" in ring._get_motion_options("ghost")["error"]
