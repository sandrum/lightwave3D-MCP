"""lw_mirror_item, lw_replace_item and lw_rename_layer against a small stand-in
scene. The mirror itself was checked live, point by point (PLAN.md "Mirroring,
replacing and layer names")."""
import json
import math
import types

import pytest

import lw_mcp_lwo


def reply(text):
    return json.loads(text)


def envelope(number, *keys):
    return "\n".join(["Channel %d" % number, "{ Envelope", "  %d" % len(keys)]
                     + ["  Key " + key for key in keys] + ["  Behaviors 1 1", "}"])


FLAT = "0 0 0 0 0 0 0 0 0"
MOTION = "\n".join([
    "LWMO", "3", "", "NumChannels 9",
    envelope(0, "2 0 0 0.5 0 0 0 0 0", "3 1 1 0 0 0 4 5 0"),
    envelope(1, "1 0 5 -0.1 7 0.2 8 0 0"),
    envelope(2, "0.5 0 0 0 0 0 0 0 0"),
    envelope(3, "0.25 0 0 0 0 0 0 0 0"), envelope(4, "0.5 0 0 0 0 0 0 0 0"),
    envelope(5, "0.75 0 0 0 0 0 0 0 0"),
    envelope(6, "1 0 0 0 0 0 0 0 0"), envelope(7, "1 0 0 0 0 0 0 0 0"),
    envelope(8, "1 0 0 0 0 0 0 0 0"), ""])


def first_values(server, text):
    return {name: data["keys"][0]["value"] for name, data in server._parse_motion(text).items()}


@pytest.fixture
def scene(server, monkeypatch, fake_layout):
    """An arm with a hand under it, and a light. Clone, ParentItem, LoadMotion
    and the replace commands act on `.items`, {id: [name, parent id, line]}."""
    box = types.SimpleNamespace(
        items={"10000000": ["arm", None, "LoadObjectLayer 1 10000000 C:x/arm.lwo"],
               "10000001": ["hand", "10000000", "LoadObjectLayer 2 10000001 C:x/arm.lwo"],
               "20000000": ["Light", None, "AddLight 20000000"]},
        motions={}, pivots={}, current=None, ignore=(), ignore_load=False)
    box.motions = {item_id: MOTION for item_id in box.items}
    original = fake_layout._send_command

    def names():
        plain = [row[0] for row in box.items.values()]
        seen, shown = {}, {}
        for item_id, row in box.items.items():
            seen[row[0]] = seen.get(row[0], 0) + 1
            shown[item_id] = ("%s (%d)" % (row[0], seen[row[0]]) if plain.count(row[0]) > 1
                              else row[0])
        return shown

    def send(command, args=()):
        original(command, args)
        if command in box.ignore:
            return
        if command == "SelectItem":
            box.current = str(args[0])
        elif command == "Clone":
            kind = box.current[0]
            new = "%s%07d" % (kind, sum(i[0] == kind for i in box.items))
            name, parent, line = box.items[box.current]
            box.items[new] = [name, parent, line.replace(box.current, new)]
            box.motions[new] = box.motions[box.current]
        elif command == "ParentItem":
            box.items[box.current][1] = str(args[0])
        elif command == "LoadMotion" and not box.ignore_load:
            with open(args[0], encoding="utf-8") as handle:
                box.motions[box.current] = handle.read()
        elif command == "PivotRotation":
            box.pivots[box.current] = list(args[0]) if len(args) == 1 else list(args)
        elif command == "ReplaceWithNull":
            box.items[box.current][0] = args[0]
            box.items[box.current][2] = "AddNullObject %s %s" % (box.current, args[0])
        elif command == "ReplaceObjectLayer":
            box.items[box.current][0] = "new"
            box.items[box.current][2] = "LoadObjectLayer %s %s %s" % (
                args[0], box.current, args[1])
        elif command == "RenameLayer":
            for row in box.items.values():
                if row[2].startswith("LoadObjectLayer %s " % args[0]):
                    row[0] = "arm:" + args[1]

    def text():
        out = []
        for item_id, row in box.items.items():
            out.append(row[2])
            if item_id in box.pivots:
                out.append("PivotRotation %g %g %g" % tuple(box.pivots[item_id]))
        return "\n".join(out), None

    def resolve(item, bones=False):
        found = [i for i, shown in names().items() if item in (i, shown)]
        return (found[0], {}) if found else (None, {"error": "item not found"})

    kinds = {"1": "OBJECT", "2": "LIGHT", "3": "CAMERA"}
    monkeypatch.setattr(fake_layout, "_send_command", send)
    monkeypatch.setattr(server.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(server, "_host_is_local", lambda: True)
    monkeypatch.setattr(server, "_scene_items", lambda: list(names().values()))
    monkeypatch.setattr(server, "_scene_text", text)
    monkeypatch.setattr(server, "_resolve_item_id", resolve)
    monkeypatch.setattr(server, "_motion_text",
                        lambda item_id, folder, tag: (box.motions[item_id], None))
    monkeypatch.setattr(server, "_hierarchy_rows", lambda: [
        {"name": shown, "type": kinds[i[0]], "parent": names().get(box.items[i][1])}
        for i, shown in names().items()])
    box.names = names
    return box


@pytest.fixture
def files(tmp_path):
    points, faces = lw_mcp_lwo.shape("box", (1, 1, 1))
    one = lw_mcp_lwo.build(points, faces, "skin")
    single = tmp_path / "one.lwo"
    single.write_bytes(one)
    # Layers 1 and 3: the same layer twice, the second renumbered.
    at = one.index(b"LAYR")
    end = one.index(b"SURF", one.index(b"PTAG") + 12)
    second = bytearray(one[at:end])
    second[8:10] = b"\x00\x02"
    body = one[8:end] + bytes(second) + one[end:]
    double = tmp_path / "two.lwo"
    double.write_bytes(b"FORM" + len(body).to_bytes(4, "big") + body)
    assert sorted(lw_mcp_lwo.layer_sizes(double.read_bytes())) == [1, 3]
    return types.SimpleNamespace(one=str(single), two=str(double))


# --- The mirrored motion -------------------------------------------------------

@pytest.mark.parametrize("axis, changed", [
    ("x", {"X": -2, "H": -0.25, "B": -0.75}),
    ("y", {"Y": -1, "P": -0.5, "B": math.pi - 0.75}),
    ("z", {"Z": -0.5, "H": math.pi - 0.25, "B": -0.75})])
def test_each_axis_changes_its_own_channels(server, axis, changed):
    before = first_values(server, MOTION)
    after = first_values(server, server._mirror_motion(MOTION, axis, False))
    assert after == pytest.approx(dict(before, **changed))


def test_flip_reverses_the_x_scale(server):
    assert first_values(server, server._mirror_motion(MOTION, "y", True))["SX"] == -1


def test_curve_settings_that_are_values_are_reversed_too(server):
    x = server._parse_motion(server._mirror_motion(MOTION, "x", False))["X"]["keys"]
    assert x[0]["params"][0] == 0.5                       # tension stays
    assert x[1]["params"][3:5] == [-4, -5]                # hermite tangents
    y = server._parse_motion(server._mirror_motion(MOTION, "y", False))["Y"]["keys"]
    assert y[0]["params"][:4] == [-0.1, -7, 0.2, -8]      # handles: time stays


@pytest.mark.parametrize("axis", ["x", "y", "z"])
def test_mirroring_twice_gives_the_same_direction(server, axis):
    once = server._mirror_motion(MOTION, axis, True)
    twice = first_values(server, server._mirror_motion(once, axis, True))
    assert twice == pytest.approx(first_values(server, MOTION))


# --- lw_mirror_item ------------------------------------------------------------

def test_a_flipped_copy_takes_its_children_along_unchanged(server, scene):
    result = reply(server.lw_mirror_item("arm"))["result"]
    assert result["flipped"] is True
    assert [(c["original"], c["copy"]) for c in result["copies"]] == [
        ("arm (1)", "arm (2)"), ("hand (1)", "hand (2)")]
    arm, hand = (c["id"] for c in result["copies"])
    assert scene.items[hand][1] == arm
    assert first_values(server, scene.motions[arm])["X"] == -2
    assert first_values(server, scene.motions[arm])["SX"] == -1
    assert first_values(server, scene.motions[hand]) == first_values(server, MOTION)
    assert scene.motions["10000000"] == MOTION


def test_without_flip_each_child_is_reflected_in_its_parent(server, scene):
    result = reply(server.lw_mirror_item("arm", axis="y", flip=False))["result"]
    arm, hand = (first_values(server, scene.motions[c["id"]]) for c in result["copies"])
    assert (arm["X"], arm["Y"], arm["SX"]) == (2, -1, 1)
    assert (hand["X"], hand["Y"], hand["SX"]) == (-2, 1, 1)


def test_children_can_be_left_out(server, scene):
    assert len(reply(server.lw_mirror_item("arm", children=False))["result"]["copies"]) == 1


def test_a_parented_item_stays_with_its_parent(server, scene):
    copy = reply(server.lw_mirror_item("hand"))["result"]["copies"][0]
    assert scene.items[copy["id"]][1] == "10000000"


def test_a_light_is_never_flipped(server, scene):
    result = reply(server.lw_mirror_item("Light"))["result"]
    assert result["flipped"] is False
    assert first_values(server, scene.motions["20000001"])["SX"] == 1


def test_a_turned_pivot_is_turned_the_other_way(server, scene):
    scene.pivots["10000000"] = [10.0, 20.0, 30.0]
    reply(server.lw_mirror_item("arm", children=False))
    assert scene.pivots == {"10000000": [10.0, 20.0, 30.0], "10000002": [-10.0, 20.0, -30.0]}


def test_a_motion_that_did_not_load_is_an_error(server, scene):
    scene.ignore_load = True
    result = reply(server.lw_mirror_item("arm"))
    assert "read back differently" in result["error"]
    assert result["copies_made"] == ["10000002"]


def test_a_clone_that_did_nothing_is_an_error(server, scene):
    scene.ignore = ("Clone",)
    result = reply(server.lw_mirror_item("arm"))
    assert "made 0 new items" in result["error"] and result["copies_made"] == []


def test_mirror_refuses_before_sending(server, scene, fake_layout):
    assert "axis must be" in reply(server.lw_mirror_item("arm", axis="w"))["error"]
    assert "could not resolve" in reply(server.lw_mirror_item("nobody"))["error"]
    assert fake_layout.calls == []


# --- lw_replace_item -----------------------------------------------------------

def test_replace_with_a_file_keeps_the_id_and_reports_the_name(server, scene, files):
    result = reply(server.lw_replace_item("arm", filename=files.one))["result"]
    assert result == {"id": "10000000", "name": "new", "filename": files.one, "layer": 1}


def test_replace_with_a_chosen_layer(server, scene, files):
    result = reply(server.lw_replace_item("arm", filename=files.two, layer=3))["result"]
    assert (result["layer"], result["layers_in_file"]) == (3, [1, 3])


def test_a_missing_layer_is_refused_since_it_would_delete_the_item(server, scene, files,
                                                                   fake_layout):
    error = reply(server.lw_replace_item("arm", filename=files.two, layer=2))["error"]
    assert "no layer 2" in error and "1, 3" in error
    assert fake_layout.calls == []


def test_replace_with_a_null(server, scene):
    assert reply(server.lw_replace_item("arm", null_name="spare"))["result"] == {
        "id": "10000000", "name": "spare"}


def test_a_replace_that_did_nothing_is_an_error(server, scene, files):
    scene.ignore = ("ReplaceWithNull", "ReplaceObjectLayer")
    assert "not replaced" in reply(server.lw_replace_item("arm", null_name="spare"))["error"]
    assert "not replaced" in reply(server.lw_replace_item("arm", filename=files.one))["error"]


@pytest.mark.parametrize("arguments, words", [
    ({}, "either filename or null_name"),
    ({"filename": "C:/a.lwo", "null_name": "x"}, "either filename or null_name"),
    ({"null_name": " "}, "empty"), ({"null_name": "x", "layer": 1}, "layer goes with"),
    ({"filename": "a.lwo"}, "absolute path"),
    ({"filename": "C:/no/such/file.lwo"}, "could not read")])
def test_replace_refuses_before_sending(server, scene, fake_layout, arguments, words):
    assert words in reply(server.lw_replace_item("arm", **arguments))["error"]
    assert fake_layout.calls == []


def test_only_objects_can_be_replaced(server, scene):
    assert "only objects" in reply(server.lw_replace_item("Light", null_name="x"))["error"]


# --- lw_rename_layer -----------------------------------------------------------

@pytest.fixture
def layered(scene, files):
    for item_id, layer in (("10000000", 1), ("10000001", 3)):
        scene.items[item_id][2] = "LoadObjectLayer %d %s %s" % (layer, item_id, files.two)
    return scene


def test_rename_layer_uses_the_items_own_layer(server, layered, fake_layout):
    result = reply(server.lw_rename_layer("hand", "glove"))["result"]
    assert (result["layer"], result["items"]) == (3, ["arm:glove"])
    assert "warning" not in result


def test_a_layer_outside_the_scene_is_marked_unchecked(server, layered):
    del layered.items["10000001"]
    result = reply(server.lw_rename_layer("arm", "glove", layer=3))["result"]
    assert result["items"] == [] and "can't be checked" in result["warning"]


def test_a_layer_name_that_did_not_change_is_an_error(server, layered):
    layered.ignore = ("RenameLayer",)
    assert "did not change" in reply(server.lw_rename_layer("arm", "glove"))["error"]


@pytest.mark.parametrize("name", ["", "two words", 'quo"te', "a:b"])
def test_names_lightwave_would_cut_are_refused(server, layered, fake_layout, name):
    assert "one word" in reply(server.lw_rename_layer("arm", name))["error"]
    assert fake_layout.calls == []


def test_rename_layer_refuses_what_opens_an_error_window(server, scene, files, fake_layout):
    scene.items["10000000"][2] = "LoadObjectLayer 1 10000000 " + files.one
    assert "has one layer" in reply(server.lw_rename_layer("arm", "x"))["error"]
    assert "not an object from a file" in reply(server.lw_rename_layer("Light", "x"))["error"]
    scene.items["10000000"][2] = "LoadObjectLayer 1 10000000 " + files.two
    assert "no layer 2" in reply(server.lw_rename_layer("arm", "x", layer=2))["error"]
    assert fake_layout.calls == []
