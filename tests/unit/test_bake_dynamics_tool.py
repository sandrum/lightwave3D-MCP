"""lw_bake_dynamics (PLAN.md "Baking dynamics"): the angle and motion-file
arithmetic, and the order of reading, writing and removing, with Layout
replaced."""
import json
import math

import pytest

PI = math.pi


def matrix(heading, pitch, bank):
    """LightWave's rotation: bank about Z, then pitch about X, then heading about Y."""
    def turn(axis, angle):
        c, s = math.cos(angle), math.sin(angle)
        i, j = [(1, 2), (2, 0), (0, 1)][axis]
        m = [[float(a == b) for b in range(3)] for a in range(3)]
        m[i][i] = m[j][j] = c
        m[i][j], m[j][i] = -s, s
        return m

    def times(a, b):
        return [[sum(a[r][k] * b[k][c] for k in range(3)) for c in range(3)] for r in range(3)]

    return times(times(turn(1, heading), turn(0, pitch)), turn(2, bank))


@pytest.mark.parametrize("angles,previous", [
    ((-3.1, 0.2, 0.0), (3.1, 0.2, 0.0)),            # heading wraps
    ((PI + 0.1, PI - 1.5, PI), (0.1, 1.5, 0.0)),    # the other form of the same pose
    ((0.3, -0.4, 6.4), (0.3, -0.4, 0.1)),           # bank a turn ahead
    ((1.0, 0.5, -0.5), (1.0, 0.5, -0.5)),
])
def test_nearest_angles_is_the_same_pose_and_no_long_way_round(server, angles, previous):
    near = server._nearest_angles(list(angles), list(previous))
    for row, other in zip(matrix(*near), matrix(*angles)):
        assert row == pytest.approx(other, abs=1e-9)
    assert max(abs(a - b) for a, b in zip(near, previous)) < 0.35


def envelope(number, keys):
    lines = ["Channel %d" % number, "{ Envelope", "  %d" % len(keys)]
    lines += ["  Key %r %r 0 0 0 0 0 0 0" % (value, seconds) for value, seconds in keys]
    return lines + ["  Behaviors 1 1", "}"]


def motion(*keys):
    lines = ["LWMO", "3", "", "NumChannels 9"]
    for number in range(9):
        lines += envelope(number, list(keys) or [(float(number), 0.0)])
    return "\n".join(lines) + "\n"


def test_baked_keys_replace_the_range_and_keep_what_follows(server):
    text = motion((1.0, 0.0), (2.0, 0.5), (3.0, 4.0))
    out = server._parse_motion(server._baked_motion(
        text, [(0.0, [1, 2, 3, 4, 5, 6]), (1.0, [7, 8, 9, 10, 11, 12])]))
    for number, name in enumerate(("X", "Y", "Z", "H", "P", "B")):
        keys = out[name]["keys"]
        assert [(k["value"], k["time"]) for k in keys] == [
            (number + 1, 0.0), (number + 7, 1.0), (3.0, 4.0)]
        assert [k["shape"] for k in keys] == [3, 3, 0]
    assert [k["value"] for k in out["SX"]["keys"]] == [1.0, 2.0, 3.0]


@pytest.fixture
def layout(server, fake_query, monkeypatch):
    """A rigid box that falls until frame 2, and a static floor."""
    state = type("State", (), {"frame": 0, "calls": [], "motion": {}, "dynamic": [],
                               "stuck": False, "world": {"Enabled": ["1"]}})()
    state.items = {"10000000": {"Type": ["1"]}, "10000001": {"Type": ["0"]}}
    fake_query.replies.update({"ids": {"floor": "10000000", "box": "10000001"},
                               "get_selection": {"result": {"selected": ["floor"]}}})

    class Layout:
        def GoToFrame(self, frame):
            state.calls.append(("GoToFrame", frame))
            if not state.stuck:
                state.frame = frame

        def LoadMotion(self, path):
            state.calls.append(("LoadMotion", path))
            with open(path, encoding="utf-8") as handle:
                state.motion["10000001"] = handle.read()

        def SelectItem(self, item_id):
            state.calls.append(("SelectItem", item_id))

    asked = server._query

    def query(command, arg="", timeout=5.0):
        if command != "get_transform":
            return asked(command, arg, timeout)
        return {"result": {"position": [0, 3 - min(state.frame, 2), 0],
                           "rotation": [0, 0, 0], "evaluated_at_time": state.frame / 30}}

    def change(item, kind):
        state.dynamic.append((item, kind))
        return json.dumps({"result": {}})

    monkeypatch.setattr(server, "_query", query)
    monkeypatch.setattr(server, "_layout", Layout)
    monkeypatch.setattr(server.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(server, "_host_is_local", lambda: True)
    monkeypatch.setattr(server, "_timing", lambda: {"fps": 30.0, "first_frame": 0,
                                                    "last_frame": 4, "frame": 1.0})
    monkeypatch.setattr(server, "_dynamics_scene",
                        lambda: ((state.world, state.items, []), None))
    monkeypatch.setattr(server, "_name_for_id", lambda sections, item_id: "box")
    monkeypatch.setattr(server, "_dynamics_send", lambda command, *a, **k: None)
    monkeypatch.setattr(server, "_motion_text",
                        lambda item_id, folder, tag: (state.motion.get(item_id, motion()), None))
    monkeypatch.setattr(server, "lw_set_dynamics_body", change)
    return state


def test_every_frame_is_read_keyed_and_the_body_made_kinematic(server, layout):
    out = json.loads(server.lw_bake_dynamics())["result"]
    assert out["bodies"] == [{"item": "box", "keys": 5, "end_position": [0, 1, 0],
                              "still_moving": False}]
    assert layout.dynamic == [("box", "kinematic")]
    keys = server._parse_motion(layout.motion["10000001"])["Y"]["keys"]
    assert [k["value"] for k in keys] == [3, 2, 1, 1, 1]
    kinds = [call[0] for call in layout.calls]
    assert max(i for i, k in enumerate(kinds[:-2]) if k == "GoToFrame") < kinds.index("LoadMotion")
    assert layout.calls[-2:] == [("GoToFrame", 1), ("SelectItem", "10000000")]   # put back


def test_a_step_keeps_the_last_frame_and_says_it_is_still_moving(server, layout):
    out = json.loads(server.lw_bake_dynamics(["box"], end=2, step=5, keep="none"))["result"]
    assert out["bodies"][0]["keys"] == 2 and out["bodies"][0]["still_moving"] is True
    assert layout.dynamic == [("box", "none")]


@pytest.mark.parametrize("kwargs", [
    {"items": ["floor"]}, {"items": ["missing"]}, {"items": []}, {"step": 0},
    {"end": 0}, {"end": 5000}, {"keep": "rigid"},
])
def test_a_bad_request_moves_nothing(server, layout, kwargs):
    assert "error" in json.loads(server.lw_bake_dynamics(**kwargs))
    assert layout.calls == [] and layout.dynamic == []


def test_a_world_that_is_off_is_refused(server, layout):
    layout.world["Enabled"] = ["0"]
    assert "turned off" in json.loads(server.lw_bake_dynamics())["error"]


def test_a_frame_that_never_arrives_changes_nothing(server, layout):
    layout.stuck = True
    out = json.loads(server.lw_bake_dynamics())
    assert "nothing was changed" in out["error"]
    assert layout.motion == {} and layout.dynamic == []


def test_keys_that_do_not_read_back_leave_the_simulation_alone(server, layout, monkeypatch):
    monkeypatch.setattr(server, "_motion_text", lambda *a: (motion(), None))
    out = json.loads(server.lw_bake_dynamics())
    assert "read back differently" in out["error"] and layout.dynamic == []
