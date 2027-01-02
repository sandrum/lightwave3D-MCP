"""lw_follow_ground (PLAN.md "Following the ground"), and the length a message may have."""
import json
import math

import pytest

import lw_mcp_contact as contact
import lw_mcp_ring as ring
import lw_mcp_view as view

PLAIN = [[1, 0, 0], [0, 1, 0], [0, 0, 1]]
FPS = 30.0


def block(left, right, bottom, top, near=-1, far=1):
    corners = [(x, y, z) for z in (near, far) for y in (bottom, top) for x in (left, right)]
    return [[corners[n] for n in face] for face in (
        (0, 2, 3, 1), (4, 5, 7, 6), (0, 1, 5, 4), (2, 6, 7, 3), (0, 4, 6, 2), (1, 3, 7, 5))]


def motion(channels):
    """A motion file's text: {channel: [(frame, value)]}"""
    lines = ["LWMO", "3", "", "NumChannels %d" % len(channels)]
    for number, name in enumerate("XYZHPB"):
        keys = channels[name]
        lines += ["Channel %d" % number, "{ Envelope", "  %d" % len(keys)] + [
            "  Key %r %r 0 0 0 0 0 0 0" % (value, frame / FPS) for frame, value in keys] + ["  Behaviors 1 1", "}"]
    return "\n".join(lines)


class World(object):
    """A box that moves by its keys, in straight lines between them, over some ground."""

    def __init__(self, server):
        self.server, self.stuck, self.loads, self.controllers = server, False, 0, {}
        self.text = motion(dict({name: [(0, 0.0)] for name in "YHPB"}, X=[(0, -6.0), (20, 6.0), (40, 0.0)],
                                Z=[(0, 0.0)]))
        self.body, self.ground = block(-.5, .5, 0, 1, -.5, .5), block(-9, 9, -3, 2, -9, 9)
        self.parent = PLAIN
        self.ground_drift = 0.0

    def channels(self):
        return {name: [(key["time"] * FPS, key["value"]) for key in data["keys"]]
                for name, data in self.server._parse_motion(self.text).items()}

    def value(self, keys, frame):
        if frame <= keys[0][0]:
            return keys[0][1]
        for (a, v), (b, w) in zip(keys, keys[1:]):
            if frame <= b:
                return v + (w - v) * (frame - a) / (b - a)
        return keys[-1][1]

    def place(self, frame):
        now = [self.value(keys, frame) for keys in self.channels().values()]
        position, rotation = now[:3], now[3:]
        return {"position": position, "rotation": rotation, "parent_axes": self.parent,
                "world_position": view.along([0, 0, 0], *zip(self.parent, position)),
                "axes": [view.along([0, 0, 0], *zip(self.parent, axis)) for axis in view.own_axes(rotation)]}


@pytest.fixture
def world(server, monkeypatch):
    state = World(server)

    def query(command, arg="", timeout=5.0):
        if command == "get_placement":
            if arg not in ("car", "land", "empty"):
                return {"error": "item not found: %s" % arg}
            return {"result": dict(state.place(0), name=arg, id=arg, parents=[],
                                   family=[[arg, 0 if arg == "empty" else 8]])}
        if command == "get_path":
            item, _, frames = arg.partition("|")
            assert len(arg) < 230
            return {"result": {"places": [state.place(float(frame)) for frame in frames.split(",")]}}
        if command == "get_channels":
            names = ["%s.%s" % (kind, axis) for kind, axes in (("Position", "XYZ"), ("Rotation", "HPB")) for axis in axes]
            return {"result": {"channels": [{"name": name, "keys": [{"frame": frame, "value": value}
                                                                    for frame, value in keys]}
                                            for name, keys in zip(names, state.channels().values())]}}
        return {"result": {"selected": []}}

    def shapes(ids, frames, deadline, also=(), read=None):
        return ({frame: {"car": server._outside(state.body, state.place(frame)),
                         "land": [[[x, y + state.ground_drift * frame, z] for x, y, z in polygon]
                                  for polygon in state.ground]} for frame in frames},
                {frame: {item: dict(state.place(frame)) for item in also} for frame in frames}, None)

    class Layout(object):
        def SelectItem(self, item):
            pass

        def LoadMotion(self, path):
            state.loads += 1
            if not state.stuck or state.loads > 1:
                with open(path, encoding="utf-8") as handle:
                    state.text = handle.read()
    monkeypatch.setattr(server, "_query", query)
    monkeypatch.setattr(server, "_layout", lambda: Layout())
    monkeypatch.setattr(server, "_host_is_local", lambda: True)
    monkeypatch.setattr(server, "_timing", lambda: {"frame": 0, "fps": FPS})
    monkeypatch.setattr(server, "_shapes_at", shapes)
    monkeypatch.setattr(server, "_restore_selection", lambda names: None)
    monkeypatch.setattr(server, "_motion_text", lambda item, folder, tag: (state.text, None))
    monkeypatch.setattr(server.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(server, "_read_motion", lambda item: {
        kind: {"controller": state.controllers.get(kind, ["keyframes"] * 3)} for kind in ("position", "rotation")})
    return state


def call(server, **options):
    return json.loads(server.lw_follow_ground(**dict({"item": "car", "on": "land", "frames": [0, 20]}, **options)))


def ramp(slope=.5):
    return [[(-9, -9 * slope, -9), (-9, -9 * slope, 9), (9, 9 * slope, 9), (9, 9 * slope, -9)]]


def test_only_the_height_is_keyed_on_level_ground(server, world):
    before = world.channels()
    out = call(server, step=10)["result"]
    now = world.channels()
    assert out["channels"] == ["Y"] and out["keys"] == 3
    assert [value for _, value in now["Y"]] == pytest.approx([2, 2, 2])
    assert all(now[name] == before[name] for name in "XZHPB")
    assert out["between_keys"]["sunk"] == 0 and out["between_keys"]["floating"] == 0
    assert "already" in call(server, step=10)["result"]["note"] and world.loads == 1


def test_steps_are_climbed_and_the_gaps_told(server, world):
    world.ground = [face for n in range(6) for face in block(2 * n - 6, 2 * n - 4, -1, n, -9, 9)]
    out = call(server, step=4)["result"]
    for frame, value in world.channels()["Y"]:
        x = world.place(frame)["world_position"][0]
        assert value == pytest.approx(min(5, max(0, math.floor((x + .5 - 1e-3 + 6) / 2))), abs=1e-3)
    assert out["between_keys"]["floating"] + out["between_keys"]["sunk"] > .1


def test_keys_outside_the_range_stay(server, world):
    call(server, frames=[5, 15], step=5)
    assert [round(frame) for frame, _ in world.channels()["Y"]] == [0, 5, 10, 15]
    call(server, frames=[10, 40], step=30)
    assert [round(frame) for frame, _ in world.channels()["Y"]] == [0, 5, 10, 40]


def test_a_car_leans_and_keeps_its_heading(server, world):
    world.ground = ramp()
    world.text = world.text.replace("Channel 3\n{ Envelope\n  1\n  Key 0.0", "Channel 3\n{ Envelope\n  1\n  Key 0.7")
    out = call(server, tilt=True)["result"]
    assert "H" not in out["channels"] and {"P", "B", "Y"} <= set(out["channels"])
    up = world.place(10)["axes"][1]
    assert up == pytest.approx(view.unit([-.5, 1, 0]), abs=1e-4)
    for frame in (0, 10, 12.5, 20):
        found = contact.rest(server._outside(world.body, world.place(frame)), world.ground, 99)
        assert found[0] == pytest.approx(0, abs=2e-3)
    assert out["between_keys"]["sunk"] < 2e-3 and "not_tilted" not in out


@pytest.mark.parametrize("angles", [(.7, 0, 0), (.3, -math.pi / 2, 0)])
def test_a_second_run_ends_where_the_first_did(server, world, angles):
    world.text = motion({"X": [(0, -4.0), (20, 4.0)], "Y": [(0, 9.0)], "Z": [(0, 0.3)],
                         "H": [(0, angles[0])], "P": [(0, angles[1])], "B": [(0, angles[2])]})
    world.body = block(-.2, .9, 0, .6, -.4, 1.5)     # not in the middle of its pivot
    world.ground = [[(x, .8 * math.sin(x) + .5 * math.cos(z), z) for x, z in (
        (a, b), (a, b + .5), (a + .5, b + .5), (a + .5, b))] for a in (n / 2 - 8 for n in range(32))
        for b in (n / 2 - 4 for n in range(16))]
    first = call(server, tilt=True)["result"]
    assert "P" in first["channels"] and "not_tilted" not in first
    for frame in (0, 5, 20):
        assert contact.rest(server._outside(world.body, world.place(frame)), world.ground, 99)[0] == (
            pytest.approx(0, abs=1e-3))
    before = world.channels()
    call(server, tilt=True)
    for name, keys in world.channels().items():
        assert [value for _, value in keys] == pytest.approx([value for _, value in before[name]], abs=.01)


def test_the_base_stays_the_same_spot_of_a_leaning_item(server, world):
    spots = []
    for lean in (0, .2, .6):
        world.text = motion(dict({name: [(0, 0.0)] for name in "XYZHB"}, P=[(0, lean)]))
        place = world.place(0)
        base = server._base(server._outside(world.body, place), place, True)
        spots.append(view.into(place["axes"], base))
    assert spots[1] == pytest.approx(spots[0]) and spots[2] == pytest.approx(spots[0])


def test_inside_a_turned_parent(server, world):
    world.parent = [[2 * v for v in axis] for axis in view.own_axes((.4, .2, -.3))]
    world.ground = [[(x * 9, y * 9 - 3, z * 9) for x, y, z in polygon] for polygon in ramp(.1)]
    call(server, tilt=True)
    for frame in (0, 5, 20):
        found = contact.rest(server._outside(world.body, world.place(frame)), world.ground, 99)
        assert found[0] == pytest.approx(0, abs=1e-3)


def test_height_below_and_moving_ground(server, world):
    call(server, height=.5)
    assert world.channels()["Y"][0][1] == pytest.approx(2.5)
    world.ground = world.ground + block(-9, 9, 6, 7, -9, 9)
    call(server, below=5)
    assert world.channels()["Y"][0][1] == pytest.approx(2)
    world.ground_drift = .1
    out = call(server, below=5)["result"]
    assert world.channels()["Y"][-1][1] == pytest.approx(4) and "between_keys" not in out


def test_frames_without_ground_are_told_and_left(server, world):
    world.ground = block(-9, 0, 0, 2, -9, 9)
    out = call(server)["result"]
    assert out["off_ground"] == [15, 20]
    assert world.channels()["Y"][-1][1] == 0 and world.channels()["Y"][0][1] == pytest.approx(2)


@pytest.mark.parametrize("options, words", [
    ({"frames": [5, 5]}, "first, last"), ({"frames": [0, 1.5]}, "first, last"), ({"step": 0}, "step"),
    ({"frames": [0, 9999], "step": 1}, "1000 keys"), ({"on": "car"}, "itself"), ({"on": "nobody"}, "not found"),
    ({"on": "empty"}, "no polygons"), ({"height": None}, "numbers"), ({"below": -50}, "nothing of land")])
def test_refusals_change_nothing(server, world, options, words):
    assert words in call(server, **options)["error"] and world.loads == 0


def test_driven_channels_and_motions_that_do_not_take(server, world):
    world.controllers["rotation"] = ["align to path"] * 3
    assert "result" in call(server)             # only its height is needed
    world.text = world.text.replace("Key 2.0", "Key 0.0")
    world.ground, world.loads = ramp(), 0
    assert "align to path" in call(server, tilt=True)["error"] and world.loads == 0
    world.controllers, world.stuck = {}, True
    before = world.text
    assert "put back" in call(server, tilt=True)["error"]
    assert world.loads == 2 and world.text == before


def test_messages_that_are_too_long_are_not_sent(server, monkeypatch):
    sent = []
    monkeypatch.setattr(server, "_render_window", lambda: None)
    monkeypatch.setattr(server.Layout, "_send_command", lambda self, command, args=None: sent.append(command))
    layout = server._SettlingLayout(address="127.0.0.1", port=9735)
    for command, args in (("{MCP}", ["x" * 250]), ("LoadScene", ["x" * 1000])):
        with pytest.raises(ValueError, match="nothing was sent"):
            layout._send_command(command, args)
    assert "nothing was sent" in server._ask_ring("get_path", "x" * 300)["error"] and not sent
    layout._send_command("{MCP}", ["x" * 249])
    layout._send_command("LoadScene", ["x" * 900])
    assert len(sent) == 2


def test_the_ring_reads_a_path(monkeypatch):
    class Items(object):
        def param(self, item, what, time):
            return [what, item, time]

        def name(self, item):
            return item

        def parent(self, item):
            return None if item == "par" else "par"
    fake = type("Sdk", (), dict({"LWIP_" + n: n for n in (
        "RIGHT", "UP", "FORWARD", "W_POSITION", "POSITION", "ROTATION")}, LWITEM_NULL=None, LWItemInfo=Items,
        LWSceneInfo=lambda: type("S", (), {"framesPerSecond": 10.0})()))
    monkeypatch.setattr(ring, "lwsdk", fake)
    monkeypatch.setattr(ring, "_vec_to_list", list)
    monkeypatch.setattr(ring, "_find_item_or_bone", lambda name: name if name in ("car", "par") else None)
    found = ring._get_path("car", [0.0, 5.0])["places"]
    assert found[1]["rotation"] == ["ROTATION", "car", .5] and found[1]["parent_axes"][0] == ["RIGHT", "par", .5]
    assert ring._get_path("par", [1.0])["places"][0]["parent_axes"] == PLAIN
    assert "error" in ring._get_path("nobody", [1.0])
