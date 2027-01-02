"""lw_locate_in_view, lw_place_in_view and lw_fit_camera (PLAN.md "Placing by view")."""
import json
import math

import pytest

import lw_mcp_contact as contact
import lw_mcp_lwo
import lw_mcp_ring as ring
import lw_mcp_view as view

PLAIN = [[1, 0, 0], [0, 1, 0], [0, 0, 1]]
LENS = [2 * math.atan(.5), 2 * math.atan(.25)]      # 1 m wide and .5 m high, 1 m ahead
BOX = [(x, y, z) for x in (-1, 1) for y in (0, 1) for z in (-1, 1)]


def camera(eye=(0, 0, 0), axes=PLAIN):
    return view.view({"world_position": list(eye), "axes": axes}, LENS)


def test_a_spot_and_its_point_belong_together():
    eye = camera((1, 2, 3))
    assert view.spot(eye, [1, 2, 13]) == (.5, .5, 10)
    assert view.spot(eye, [6, 2, 13])[0] == pytest.approx(1)
    assert view.spot(eye, [1, 4.5, 13])[1] == pytest.approx(0)
    assert view.spot(eye, view.at_depth(eye, .2, .9, 7)) == pytest.approx((.2, .9, 7))
    assert view.spot(eye, [1, 2, 0]) == (None, None, -3)


def test_the_ground_is_seen_below_the_horizon_only():
    eye = camera((0, 2, 0))
    point = view.on_height(eye, .3, .9, 0)
    assert point[1] == pytest.approx(0) and view.spot(eye, point)[:2] == pytest.approx((.3, .9))
    assert view.on_height(eye, .5, .5, 0) is None and view.on_height(eye, .5, .2, 0) is None
    assert view.on_height(eye, .5, .2, 5)[1] == pytest.approx(5)


def test_skewed_axes_are_squared_up_from_up_and_ahead():
    found = camera(axes=[[2, .5, 0], [0, 3, 3], [0, 0, 2]])
    assert found["ahead"] == [0, 0, 1] and found["right"] == [1, 0, 0] and found["up"] == [0, 1, 0]
    with pytest.raises(ValueError):
        camera(axes=[[1, 0, 0], [0, 1, 0], [0, 0, 0]])


def test_moves_are_turned_into_the_parents_axes():
    axes = [[2, 0, 0], [1, 1, 0], [0, 0, .5]]
    a, b, c = view.into(axes, [5, 3, 2])
    assert view.along([0, 0, 0], *zip(axes, (a, b, c))) == pytest.approx([5, 3, 2])
    with pytest.raises(ValueError):
        view.into([[1, 0, 0], [2, 0, 0], [0, 0, 1]], [1, 1, 1])


@pytest.mark.parametrize("margin", [0, .1, .45])
def test_a_fit_touches_two_edges_and_centres_the_other_way(margin):
    eye = camera((3, 4, -9))
    for points in (BOX, [(0, 0, 0), (0, 5, 0), (.1, 0, 2)], [(0, 0, 0), (7, .5, 3)]):
        there = dict(eye, eye=view.fit(eye, points, margin))
        out = view.outline(there, points)
        assert out["where"] == "inside"
        wide = [out["left"], 1 - out["right"]], [out["top"], 1 - out["bottom"]]
        tight = [pair for pair in wide if pair == pytest.approx([margin, margin], abs=2e-4)]
        assert tight and all(free >= margin - 2e-4 for pair in wide for free in pair)


def test_a_straight_fit_keeps_the_line_and_nothing_fits_a_point():
    eye = camera((3, 0, -9))
    there = view.fit(eye, BOX, .05, straight=True)
    assert there[:2] == [3, 0]
    assert view.outline(dict(eye, eye=there), BOX)["left"] == pytest.approx(.05, abs=2e-4)
    with pytest.raises(ValueError):
        view.fit(eye, [(1, 1, 1)])
    deep = view.fit(eye, [(0, 0, 0), (0, 0, 4)])
    assert deep[2] < 0          # a line seen end on still has to be ahead


def test_outlines_say_where_things_are():
    eye = camera()
    assert view.outline(eye, [(0, 0, -5)]) == {"where": "behind the camera"}
    assert view.outline(eye, [(9, 0, 5), (10, 0, 5)])["where"] == "outside"
    assert view.outline(eye, [(0, 0, 5), (10, 0, 5)])["where"] == "partly outside"
    found = view.outline(eye, [(0, 0, 5), (0, 0, -1)])
    assert found["part_behind_camera"] and found["where"] == "partly outside"


# --- the tools ---------------------------------------------------------------------

def block(left, right, bottom, top, near=-1, far=1):
    corners = [(x, y, z) for z in (near, far) for y in (bottom, top) for x in (left, right)]
    return [[corners[n] for n in face] for face in (
        (0, 2, 3, 1), (4, 5, 7, 6), (0, 1, 5, 4), (2, 6, 7, 3), (0, 4, 6, 2), (1, 3, 7, 5))]


class Scene(object):
    """A camera, a box, a null that carries the box, and the null "lone". Positions are in
    the parent, which is twice as big as the world."""

    def __init__(self):
        self.frame, self.calls, self.stuck, self.type = 0, [], False, "Perspective"
        self.at = {"cam": [0, 1, -10], "box": [1, 0, 0], "root": [0, 0, 4], "lone": [0, 0, 2],
                   "stairs": [0, 0, 0]}
        self.keys = {name: [[0, None]] for name in self.at}
        self.solids = {"box": block(-1, 1, 0, 1), "stairs": [
            face for n in range(4) for face in block(-5, 5, 0, n + 1, 2 * n - 4, 2 * n - 2)]}
        self.angles = {name: [0, 0, 0] for name in self.at}
        self.drift = {}         # item: world metres per frame
        self.controllers = {}

    def world(self, name):
        at = [v * 2 + r for v, r in zip(self.at["box"], self.world("root"))] if name == "box" \
            else self.at[name]
        return [a + d * self.frame for a, d in zip(at, self.drift.get(name, [0, 0, 0]))]

    def placement(self, ref):
        ref = ref or "cam"
        if ref not in self.at:
            return {"error": "item not found: %s" % ref}
        big = [[2 * v for v in axis] for axis in PLAIN]
        found = {"name": ref, "id": ref, "kind": "object", "world_position": self.world(ref),
                 "position": list(self.at[ref]), "axes": PLAIN, "parents": [], "parent_axes": PLAIN,
                 "family": [[ref, 8 if ref in self.solids else 0]]}
        if ref == "box":
            found.update(parents=["root"], parent_axes=big)
        found["axes"] = view.own_axes(self.angles[ref])
        if ref == "root":
            found["family"].append(["box", 8])
        if ref == "cam":
            found.update(kind="camera", fov=LENS, camera_type=self.type)
        return found


@pytest.fixture
def scene(server, monkeypatch):
    state = Scene()

    def query(command, arg="", timeout=5.0):
        if command == "get_placement":
            return {"result": state.placement(arg)}
        if command == "get_channels":
            own = state.keys[arg]
            return {"result": {"channels": [{"name": "Position." + axis, "keys": [
                {"frame": frame, "value": state.at[arg][n] if value is None else value}
                for frame, value in own]} for n, axis in enumerate("XYZ")]}}
        if command == "get_transform":
            return {"result": {"rotation": state.angles[arg]}}
        if command == "get_hierarchy":
            return {"result": {"items": [{"id": "cam", "target": "lone"}]}}
        return {"result": {"selected": ["lone"]}}

    def shapes(ids, frames, deadline, also=(), read=None):
        found, places = {}, {}
        for frame in frames:
            state.frame = frame
            faces = read is server.lw_mcp_lwo.faces
            found[frame] = {part: server._moved(state.solids[part], state.world(part)) if faces else
                            [[c + w for c, w in zip(corner, state.world(part))] for corner in BOX]
                            for part in ids}
            places[frame] = {item: state.placement(item) for item in also}
        return found, places, None

    def key(item, frame, position, rotation=None):
        state.calls.append((item, frame))
        if not state.stuck:
            state.at[item] = list(position)
            if rotation:
                state.angles[item] = [math.radians(v) for v in rotation]
        return json.dumps({"result": "ok"})

    def go(frame):
        state.frame = frame
        return True

    monkeypatch.setattr(server, "_query", query)
    monkeypatch.setattr(server, "_host_is_local", lambda: True)
    monkeypatch.setattr(server, "_timing", lambda: {"frame": state.frame, "fps": 30})
    monkeypatch.setattr(server, "_shapes_at", shapes)
    monkeypatch.setattr(server, "lw_set_keyframe", key)
    monkeypatch.setattr(server, "_to_frame", go)
    monkeypatch.setattr(server, "_read_motion", lambda item: {
        kind: {"controller": state.controllers.get((item, kind), ["keyframes"] * 3)}
        for kind in ("position", "rotation")})
    monkeypatch.setattr(server, "_restore_selection", lambda names: state.calls.append(("select", names)))
    return state


def result(text):
    return json.loads(text)["result"]


def test_places_by_distance_and_on_the_ground(server, scene):
    out = result(server.lw_place_in_view("box", .25, .5, distance=8))
    assert scene.world("box") == pytest.approx([-2, .5, -2]) and out["keyed_frames"] == [0]
    assert out["anchor"] == "center" and out["in_picture"]["where"] == "inside"
    out = result(server.lw_place_in_view("box", .5, .7, ground=0))
    assert scene.world("box") == pytest.approx([0, 0, 0]) and out["anchor"] == "base"
    out = result(server.lw_place_in_view("box", .5, .5, anchor="pivot"))
    assert scene.world("box") == pytest.approx([0, 1, 0])       # as far away as it was
    assert scene.calls[-1] == ("select", ["lone"])


def test_a_null_takes_what_it_carries_along(server, scene):
    out = result(server.lw_place_in_view("root", .5, .7, ground=0))
    assert scene.world("box") == pytest.approx([0, 0, 0]) and "note" not in out
    result(server.lw_place_in_view("root", .5, .7, ground=0, children=False))
    assert scene.world("root") == pytest.approx([0, 0, 0])


def test_still_items_stay_still_and_moving_ones_get_a_key(server, scene):
    scene.keys["lone"] = [[0, None], [20, None]]
    assert result(server.lw_place_in_view("lone", .5, .5, distance=3, frame=7))["keyed_frames"] == [0, 20]
    assert scene.frame == 0
    scene.keys["lone"] = [[0, 1.0], [20, 2.0]]
    out = result(server.lw_place_in_view("lone", .5, .5, distance=4, frame=7))
    assert out["keyed_frames"] == [7] and "only at frame 7" in out["note"]


@pytest.mark.parametrize("options, words", [
    ({"distance": 1, "ground": 0}, "only one of"), ({"distance": 0}, "in front"), ({"ground": "a"}, "height"),
    ({"x": None}, "numbers"), ({"anchor": "top"}, "anchor"), ({"y": .1, "ground": 0}, "horizon"),
    ({"item": "cam"}, "carries the camera"), ({"item": "nobody"}, "not found"),
    ({"camera": "box"}, "not a camera"), ({"frame": "x"}, "frame must")])
def test_placing_refusals_change_nothing(server, scene, options, words):
    call = dict({"item": "box", "x": .5, "y": .5}, **options)
    assert words in json.loads(server.lw_place_in_view(**call))["error"]
    assert not [one for one in scene.calls if one[0] != "select"]


def test_driven_and_stuck_items_are_told(server, scene):
    scene.controllers[("box", "position")] = ["ik", "keyframes", "keyframes"]
    assert "ik" in json.loads(server.lw_place_in_view("box", .5, .5, distance=5))["error"]
    scene.controllers, scene.stuck = {}, True
    assert "something else" in json.loads(server.lw_place_in_view("box", .5, .5, distance=5))["error"]


def test_other_kinds_of_camera_are_refused(server, scene):
    scene.type = "Orthographic"
    for text in (server.lw_locate_in_view(["box"]), server.lw_fit_camera(["box"]),
                 server.lw_place_in_view("box", .5, .5)):
        assert "Orthographic" in json.loads(text)["error"]


def test_locating(server, scene):
    out = result(server.lw_locate_in_view(["box", "lone"]))["items"]
    assert [one["item"] for one in out] == ["box", "lone"] and out[0]["nearest"] == 13
    assert out[1]["left"] == out[1]["right"] == .5
    assert "list" in json.loads(server.lw_locate_in_view("box"))["error"]


def test_a_fit_over_frames_covers_the_movement(server, scene):
    scene.drift["root"] = [.5, 0, 0]
    alone = result(server.lw_fit_camera(["root"], margin=0))
    assert scene.at["cam"][0] == pytest.approx(2) and alone["frames"] == [0]
    both = result(server.lw_fit_camera(["root"], frames=[0, 20], margin=0, samples=3))
    assert both["frames"] == [0, 10, 20] and scene.at["cam"][0] == pytest.approx(7)
    assert both["in_picture"]["left"] == pytest.approx(0, abs=1e-3) and both["keyed_frames"] == [0]
    assert result(server.lw_fit_camera(["root"], frames=[3, 4]))["frames"] == [3, 4]
    assert scene.frame == 0


def test_fitting_refusals(server, scene):
    for options, words in (({"margin": .5}, "margin"), ({"frames": [5]}, "first, last"), ({"items": []}, "list"),
                           ({"frames": [0, 9], "samples": 1}, "samples"), ({"items": ["lone"]}, "single point"),
                           ({"items": ["cam", "box"]}, "is one of them")):
        assert words in json.loads(server.lw_fit_camera(**dict({"items": ["box"]}, **options)))["error"]
    scene.drift["cam"] = [0, .1, 0]
    assert "moves" in json.loads(server.lw_fit_camera(["box"], frames=[0, 10]))["error"]
    assert not [one for one in scene.calls if one[0] != "select"]


def test_a_camera_that_moves_elsewhere_is_keyed_at_both_ends(server, scene):
    scene.keys["cam"] = [[0, None], [5, None], [90, 50.0]]
    out = result(server.lw_fit_camera(["box"], frames=[2, 10]))
    assert out["keyed_frames"] == [2, 5, 10] and "frames 2 to 10" in out["note"] and "warning" not in out


def test_shapes_go_through_the_frames_once(server, fake_query, monkeypatch, tmp_path):
    went, sent = [], []
    layout = type("L", (), {"SelectItem": lambda self, item: sent.append(item),
                            "SaveTransformed": lambda self, path: open(path, "wb").close()})()
    monkeypatch.setattr(server, "_layout", lambda: layout)
    monkeypatch.setattr(server, "_to_frame", lambda frame: went.append(frame) or True)
    monkeypatch.setattr(server.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(server, "_written_object", lambda path, until: b"data")
    fake_query.replies["get_placement"] = {"result": {"name": "cam"}}
    found, places, why = server._shapes_at(["a"], [1, 2, 3], 1e12, ["cam"],
                                              lambda data: [(1, 2, 3)])
    assert why is None and went == [1, 2, 3] and sent == ["a"] and found[2] == {"a": [(1, 2, 3)]}
    assert places[3] == {"cam": {"name": "cam"}}
    monkeypatch.setattr(server, "_written_object", lambda path, until: None)
    assert "timeout_seconds" in server._shapes_at(["a"], [1], 1e12)[2]


def test_an_aiming_camera_stays_on_its_line_and_before_its_target(server, scene):
    scene.controllers[("cam", "rotation")] = ["targeting", "targeting", "keyframes"]
    result(server.lw_fit_camera(["box"]))
    assert scene.at["cam"][:2] == [0, 1]
    scene.at["lone"] = [0, 1, -30]
    assert "turn round" in json.loads(server.lw_fit_camera(["box"]))["error"]


def test_an_old_ring_is_told(server, monkeypatch):
    monkeypatch.setattr(server, "_query", lambda *a, **k: {"error": "unknown command: get_placement"})
    assert server._placement("x")[1] == server._OLD_RING


def test_the_ring_gives_axes_parents_and_family(monkeypatch):
    parents = {"bone": "root", "box": "bone", "root": None, "cam": None}
    kinds = [("object", "root"), ("object", "box"), ("camera", "cam")]

    class Items(object):
        def param(self, item, what, time):
            return [what, item, time]

        def name(self, item):
            return item

        def parent(self, item):
            return parents[item]

        def server(self, item, kind, number):
            return "Perspective"
    fake = type("Sdk", (), dict({"LWIP_" + n: n for n in (
        "RIGHT", "UP", "FORWARD", "W_POSITION", "POSITION")}, LWITEM_NULL=None, LWItemInfo=Items,
        itemid_to_str=staticmethod(str),
        LWSceneInfo=lambda: type("S", (), {"renderCamera": lambda self, t: "cam"})(),
        LWObjectInfo=lambda: type("O", (), {"numPoints": lambda self, i: 8})(),
        LWCameraInfo=lambda: type("C", (), {"fovAngles": lambda self, i, t: (1, 2)})()))
    monkeypatch.setattr(ring, "lwsdk", fake)
    monkeypatch.setattr(ring, "_current_time", lambda: 0.5)
    monkeypatch.setattr(ring, "_each_item", lambda wanted: kinds)
    monkeypatch.setattr(ring, "_vec_to_list", list)
    monkeypatch.setattr(ring, "_find_item_or_bone", lambda name: name if name in parents else None)
    box = ring._get_placement("box")
    assert box["parents"] == ["bone", "root"] and box["parent_axes"][0] == ["RIGHT", "bone", .5]
    assert box["kind"] == "object" and box["family"] == [["box", 8]]
    assert ring._get_placement("root")["family"] == [["root", 8], ["box", 8]]
    seen = ring._get_placement("")
    assert seen["name"] == "cam" and seen["fov"] == [1, 2] and seen["family"] == [["cam", 0]]
    assert "error" in ring._get_placement("nobody")


# --- standing on objects -------------------------------------------------------------

def test_the_first_face_seen_from_the_front_is_hit():
    solid = block(-1, 1, 0, 1)
    assert contact.hit(solid, [0, .5, -9], [0, 0, 2]) == (pytest.approx([0, .5, -1]), 90)
    assert contact.hit(solid, [0, .5, 0], [0, 1, 0])[0][1] == 1         # only from behind
    assert contact.hit(solid, [0, 5, 0], [0, -1, 0]) == ([0, 1, 0], 0)
    assert contact.hit(solid, [5, 5, 0], [0, -1, 0]) is None
    room = block(-5, 5, 0, 9, -5, 5)
    assert contact.hit(room + solid, [0, .5, -9], [0, 0, 1])[0][2] == -5


@pytest.mark.parametrize("low, ground, up, at", [
    (3, block(-9, 9, 0, 1, -9, 9), -2, None),                           # flat on flat
    (3, [[(0, 2, 0), (.1, 0, .1), (.1, 0, -.1)]], -1, [0, 2, 0]),         # on a tip
    (3, [[(-9, 2, 0), (9, 2, 0), (9, 0, 3)]], -1, None),                  # an edge across it
    (3, [[(0, 2, -9), (9, 0, -9), (9, 0, 9), (0, 2, 9)]], -1, None),
    (.5, block(-9, 9, 0, 1, -9, 9), .5, None),                          # partly inside
    (3, block(1, 9, 0, 2), None, None),                                 # right beside it
    (3, block(5, 9, 0, 2), None, None),
])
def test_things_come_to_rest_where_they_touch_first(low, ground, up, at):
    found = contact.rest(block(-1, 1, low, low + 1), ground, 99)
    assert found is None if up is None else found[0] == pytest.approx(up, abs=1e-3)
    assert at is None or found[1] == pytest.approx(at, abs=1e-3)


def test_what_is_higher_than_the_ceiling_is_left_out():
    table, lamp = block(-9, 9, 0, 1, -9, 9), block(-1, 1, 6, 7)
    assert contact.rest(block(-1, 1, 3, 4), table + lamp, 4)[0] == pytest.approx(-2)
    assert contact.rest(block(-1, 1, 3, 4), table + lamp, math.inf)[0] == pytest.approx(4)


def test_legs_reach_past_a_bump():
    legs = [face for x in (-3, 2) for face in block(x, x + 1, 2, 5)] + block(-3, 3, 5, 6)
    assert contact.rest(legs, block(-9, 9, 0, .5) + block(-1, 1, 0, 2), 9)[0] == pytest.approx(-1.5)


def test_faces_of_an_object_file():
    data = lw_mcp_lwo.build([(0, 0, 0), (0, 0, 1), (1, 0, 0), (1, 1, 1)], [[0, 1, 2], [0, 1, 3, 2]], "s")
    assert lw_mcp_lwo.faces(data) == [[(0, 0, 0), (0, 0, 1), (1, 0, 0)],
                                      [(0, 0, 0), (0, 0, 1), (1, 1, 1), (1, 0, 0)]]


def test_standing_on_the_step_seen_at_a_spot(server, scene):
    scene.at["cam"] = [0, 6, -10]
    eye = camera((0, 6, -10))
    x, y, _ = view.spot(eye, [1, 2, -1])          # the middle of the second step
    out = result(server.lw_place_in_view("box", x, y, on="stairs"))
    assert scene.world("box") == pytest.approx([1, 2, -1], abs=1e-3)
    assert out["stands"]["slope"] == 0 and out["stands"]["raised"] == pytest.approx(0, abs=1e-3)
    x, y, _ = view.spot(eye, [1, 2, -.5])         # half over the next one
    out = result(server.lw_place_in_view("box", x, y, on=["stairs"]))
    assert out["stands"]["raised"] == pytest.approx(1, abs=1e-3)
    result(server.lw_place_in_view("box", x, y, on="stairs", anchor="base"))
    assert scene.world("box") == pytest.approx([1, 2, -.5], abs=1e-3)
    x, y, _ = view.spot(eye, [1, 1.5, -2])
    assert "steep" in result(server.lw_place_in_view("box", x, y, on="stairs"))["warning"]


def test_setting_down(server, scene):
    scene.at["root"] = [0, 7, -3]                 # the box it carries is at x 2
    out = result(server.lw_stand_on("root", "stairs"))
    assert out["moved"] == pytest.approx([0, -6, 0], abs=1e-3) and out["contact"][1] == pytest.approx(1)
    out = result(server.lw_stand_on("box", "stairs", x=0, z=3))
    assert scene.world("box") == pytest.approx([0, 4, 3], abs=1e-3) and out["keyed_frames"] == [0]
    result(server.lw_stand_on("box", "stairs", x=0, z=-3, below=2.5))
    assert scene.world("box") == pytest.approx([0, 1, -3], abs=1e-3)
    out = result(server.lw_stand_on("lone", "stairs", x=1, z=-1))
    assert scene.world("lone") == pytest.approx([1, 2, -1], abs=1e-3)


def test_refusals_of_standing(server, scene):
    for options, words in (({"on": "nobody"}, "not found"), ({"on": "box"}, "itself"), ({"on": []}, "list"),
                           ({"on": "lone"}, "no polygons"), ({"x": 50}, "nothing of stairs"),
                           ({"x": "a"}, "numbers")):
        assert words in json.loads(server.lw_stand_on(**dict({"item": "box", "on": "stairs"}, **options)))["error"]
    scene.at["root"] = [0, -9, 0]
    assert "lower than height -8" in json.loads(server.lw_stand_on("box", "stairs"))["error"]
    assert "not seen" in json.loads(server.lw_place_in_view("box", .5, .99, on="stairs"))["error"]
    assert not [one for one in scene.calls if one[0] != "select"]


def test_what_it_stands_on_may_carry_it(server, scene, monkeypatch):
    scene.solids["root"] = block(-9, 9, -1, 0, -9, 9)
    scene.at["box"] = [0, 3, 0]
    plain = scene.placement
    monkeypatch.setattr(scene, "placement", lambda ref: dict(
        plain(ref), family=[["root", 8], ["box", 8]]) if ref == "root" else plain(ref))
    assert result(server.lw_stand_on("box", "root"))["moved"] == pytest.approx([0, -6, 0], abs=1e-3)


# --- tilting ------------------------------------------------------------------------

def ramp(degrees, size=20):
    rise = math.tan(math.radians(degrees)) * size
    return [[(-size, -rise, -size), (-size, -rise, size), (size, rise, size), (size, rise, -size)]]


def settled(shape, ground):
    """(tilt in degrees, gap left, how many contacts, why not)"""
    low = min(point[1] for polygon in shape for point in polygon)
    turn, up, _, why = contact.settle(shape, ground, 99, [0, low, 0])
    now = [[[v + up * (k == 1) for k, v in enumerate(contact.turned(turn, point, (0, low, 0)))]
            for point in polygon] for polygon in shape]
    near = contact.touches(now, ground, 99, 1e-3)
    return math.degrees(math.acos(min(1, turn[1][1]))), max(one[0] for one in near), \
        len({(round(at[0], 1), round(at[2], 1)) for _, at, _ in near}), why


def test_a_crate_leans_with_a_ramp():
    tilt, gap, contacts, why = settled(block(-1, 1, 5, 6), ramp(25))
    assert tilt == pytest.approx(25) and gap == pytest.approx(0, abs=1e-6) and contacts >= 4 and not why
    assert settled(block(-1, 1, 5, 6), ramp(0))[0] == 0


def test_uneven_ground_is_touched_in_three_places():
    bumps = [[(x, h, z), (x + .5, 0, z), (x, 0, z + .5)] for x, h, z in
             ((-.8, .2, -.7), (.7, .5, -.6), (.1, .3, .8), (-.3, .1, .1))]
    tilt, gap, contacts, why = settled(block(-1, 1, 5, 6), bumps)
    assert tilt > 5 and gap == pytest.approx(0, abs=1e-6) and contacts >= 3 and not why


def test_it_settles_everywhere_in_hills_and_valleys():
    waves = [[(x, .8 * math.sin(x) + .5 * math.cos(z), z) for x, z in (
        (a, b), (a, b + .5), (a + .5, b + .5), (a + .5, b))] for a in (n / 2 - 7 for n in range(28))
        for b in (n / 2 - 3 for n in range(12))]
    for n in range(21):
        body = [[(x + n * .35 - 4.1, y, z) for x, y, z in polygon] for polygon in block(-.5, .5, 5, 5.6, -.9, .9)]
        turn, up, spots, why = contact.settle(body, waves, 99, [n * .35 - 4.1, 5, 0])
        assert why is None and spots
        near = [[contact.turned(turn, point, (n * .35 - 4.1, 5, 0)) for point in polygon] for polygon in body]
        assert contact.rest(near, waves, 99)[0] == pytest.approx(up, abs=1e-6)


def test_over_an_edge_it_stays_level():
    tilt, gap, _, why = settled(block(-1, 1, 5, 6), block(.3, 9, 0, 1, -9, 9))
    assert tilt == 0 and gap == pytest.approx(0, abs=1e-6) and "edge" in why


@pytest.mark.parametrize("angles", [(0, 0, 0), (.5, .3, -.4), (-2, 1.2, 3), (4, -.7, .2), (.3, 2, 0),
                                    (.6, math.pi / 2, .5)])
def test_angles_and_axes_belong_together(angles):
    found = view.own_angles(view.own_axes(angles), angles)
    assert sum(view.own_axes(found), []) == pytest.approx(sum(view.own_axes(angles), []), abs=1e-6)
    if abs(angles[1]) != math.pi / 2:
        assert found == pytest.approx(angles)


def test_turning_inside_a_turned_parent():
    parent = [[2 * v for v in axis] for axis in view.own_axes((1, .4, .2))]
    lean = contact._upright_to(view.unit([.3, 1, -.2]))
    pivot = (.4, -.3, .6)
    found = view.turned_angles((.5, .1, 0), parent, lambda way: contact.turned(lean, way), pivot)

    def world(angles):
        between = [view.along([0, 0, 0], *zip(parent, axis)) for axis in view.own_axes(pivot)]
        return [view.along([0, 0, 0], *zip(between, axis)) for axis in view.own_axes(angles)]
    for now, then in zip(world(found), world((.5, .1, 0))):
        assert now == pytest.approx(contact.turned(lean, then))
    with pytest.raises(ValueError):
        view.turned_angles((0, 0, 0), [[1, 0, 0], [0, 2, 0], [0, 0, 1]], lambda way: way)


def test_the_tools_tilt(server, scene):
    scene.solids["stairs"] = ramp(20)
    scene.at["box"] = [0, 3, -2]
    out = result(server.lw_stand_on("box", "stairs", tilt=True))
    assert out["tilted"] == pytest.approx(20, abs=.01) and "not_tilted" not in out
    assert sorted(map(abs, out["rotation"])) == pytest.approx([0, 0, 20], abs=.01) and len(out["contact"]) == 4
    scene.angles["box"] = [0, 0, 0]
    out = result(server.lw_place_in_view("box", .5, .6, on="stairs", tilt=True))
    assert out["stands"]["tilted"] == pytest.approx(20, abs=.01)
    assert scene.world("box") == pytest.approx(out["stands"]["spot"], abs=1e-3)
    for text in (server.lw_place_in_view("box", .5, .6, ground=0, tilt=True),
                 server.lw_place_in_view("box", .5, .6, on="stairs", tilt=True, anchor="base")):
        assert "tilt goes with on" in json.loads(text)["error"]


def test_tilting_what_cannot_be_turned(server, scene):
    scene.solids["stairs"] = ramp(20)
    scene.at["box"] = [0, 3, -2]
    scene.controllers[("box", "rotation")] = ["targeting", "keyframes", "keyframes"]
    assert "targeting" in json.loads(server.lw_stand_on("box", "stairs", tilt=True))["error"]
    assert "tilted" not in result(server.lw_stand_on("box", "stairs"))
