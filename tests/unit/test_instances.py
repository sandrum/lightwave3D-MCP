"""Instances: the built-in instancer's block in a scene file, and the tools that add, change,
read and remove one by loading an edited scene copy (PLAN.md "Instances")."""
import json

import pytest

import lw_mcp_instances as instances
import lw_mcp_lwo

ROCK, CONE = {"id": "10000001", "name": "rock"}, {"id": "10000002", "name": "cone"}


def source(name, **settings):
    return dict({"rock": ROCK, "cone": CONE}[name], **settings)


def first(body):
    return instances.read(body)["sources"][0]


# --- The text ---------------------------------------------------------------------

@pytest.mark.parametrize("kind, settings", [
    ("grid", {"counts": [4, 1, 3], "spacing": [0.8, 1, 1.5]}),
    ("ring", {"count": 12, "radius": 2.6, "axis": "z", "start": 0, "end": 180, "rise": 1.5}),
    ("surface", {"count": 80, "even": True, "relax": 20, "surfaces": ["sand", "red clay"]}),
    ("points", {"count": 7}), ("polygons", {"count": "all"}),
    ("path", {"count": 9, "seconds": 0.25, "along": "fixed", "start_frame": 0, "end_frame": 60}),
])
def test_every_kind_reads_back_as_it_was_asked_for(kind, settings):
    found = instances.read(instances.build(kind, [source("rock")], dict(settings, seed=5)))
    assert found["kind"] == kind and found["seed"] == 5
    for key, value in settings.items():
        assert found[key] == pytest.approx(value) if key != "surfaces" else found[key] == value


def test_a_source_has_one_value_or_a_random_range():
    body = instances.build("grid", [source(
        "rock", weight=0.3, scale=[0.5, 1.5], stretch=[1, 3, 1],
        rotation=[[0, 0, 0], [360, 0, 0]], offset=[0, 1, 0], align="normal",
        own_transform=True, display="solid", active=False)], {})
    assert first(body) == {
        "item": "rock", "id": "10000001", "active": False, "weight": 0.3, "scale": [0.5, 1.5],
        "stretch": [1, 3, 1], "rotation": [[0, 0, 0], [360, 0, 0]], "offset": [0, 1, 0],
        "align": "normal", "own_transform": True, "display": "solid"}
    text = "\n".join(body)
    assert "ScaleMode 1" in text and "RotationMode 1" in text and "OffsetMode 0" in text
    assert "0 2 0" in text        # a stretch of 3 is stored as 2 more


def test_points_and_polygons_take_all_unless_a_count_is_given():
    assert instances.read(instances.build("points", [ROCK], {}))["count"] == "all"
    fewer = instances.build("polygons", [ROCK], {"count": 5})
    assert instances.read(fewer)["count"] == 5
    assert instances.read(instances.change(fewer, {"count": "all"}))["count"] == "all"


def test_several_surface_names_share_a_line():
    """A line for each name hung LightWave."""
    body = instances.build("surface", [ROCK], {"count": 5, "surfaces": ["sand", "clay"]})
    assert '  SurfaceName "sand" "clay"' in body and "  SurfaceCount 2" in body
    one = instances.change(body, {"surfaces": ["clay"]})
    assert '  SurfaceName "clay"' in one and "  SurfaceCount 1" in one
    assert not any("SurfaceName" in line or "SurfaceCount" in line
                   for line in instances.change(one, {"surfaces": []}))


def test_names_in_a_block_are_read_and_replaced_too():
    body = instances.build("surface", [ROCK], {"count": 5, "surfaces": ["sand"]})
    at = body.index('  SurfaceName "sand"')
    body[at:at + 1] = ["  { SurfaceName", '    "sand"', '    "clay"', "  }"]
    assert instances.read(body)["surfaces"] == ["sand", "clay"]
    assert instances.read(instances.change(body, {"surfaces": ["mud"]}))["surfaces"] == ["mud"]


def test_more_copies_than_the_viewport_likes_are_not_drawn():
    def shown(count, **settings):
        return first(instances.build("surface", [source("rock", **settings)],
                                     {"count": count}))["display"]
    assert (shown(100), shown(50000), shown(50000, display="point")) == ("box", "none", "point")


def test_a_change_touches_only_what_was_asked():
    body = instances.build("ring", [source("rock", scale=2)], {"count": 5})
    after = instances.change(body, {"radius": 3})
    assert len([1 for a, b in zip(body, after) if a != b]) == 1 and len(after) == len(body)
    assert instances.change(body) == body


def test_a_source_that_stays_keeps_its_settings_and_a_new_one_has_the_usual():
    body = instances.build("grid", [source("rock", scale=2, weight=0.5)], {})
    after = instances.change(body, None, [CONE, source("rock", weight=0.7)])
    cone, rock = instances.read(after)["sources"]
    assert (cone["item"], cone["scale"]) == ("cone", 1)
    assert (rock["item"], rock["scale"], rock["weight"]) == ("rock", 2, 0.7)
    assert [s["item"] for s in instances.read(instances.change(after, None, [CONE]))["sources"]] \
        == ["cone"]


def test_the_same_object_twice_keeps_both_settings():
    """Found in a real scene: one stone at two sizes."""
    body = instances.build("grid", [source("rock", scale=1), source("rock", scale=5)], {})
    after = instances.change(body, {"seed": 2}, [ROCK, ROCK])
    assert [s["scale"] for s in instances.read(after)["sources"]] == [1, 5]


def test_animated_settings_are_told_and_not_overwritten():
    body = instances.build("ring", [ROCK], {"count": 5})
    row = body.index("  { RadialRadius") + 6
    assert body[row] == "        0"
    body[row:row + 1] = ["        1", "        { Envelope", "          1", "          Key 1 0 0 0 0 0 0 0 0",
                         "          Behaviors 1 1", "        }"]
    assert instances.read(body)["animated"] == ["RadialRadius"]
    with pytest.raises(ValueError, match="animated"):
        instances.change(body, {"radius": 2})
    assert instances.read(instances.change(body, {"count": 6}))["count"] == 6


@pytest.mark.parametrize("kind, sources, settings, words", [
    ("spline", [ROCK], {}, "kind must be"), ("surface", [ROCK], {}, "needs a count"),
    ("grid", [ROCK], {"radius": 2}, "no radius"), ("grid", [ROCK], {"counts": [1, 2]}, "three"),
    ("grid", [ROCK], {"counts": [0, 1, 1]}, "from 1"), ("ring", [ROCK], {"count": True}, "whole"),
    ("ring", [ROCK], {"count": 3, "axis": "up"}, "x, y or z"),
    ("path", [ROCK], {"count": 3, "seconds": 0}, "above 0"),
    ("surface", [ROCK], {"count": 3, "surfaces": ['a"b']}, "surface names"),
    ("grid", [source("rock", scale="big")], {}, "scale must be"),
    ("grid", [source("rock", rotation=[1, 2])], {}, "rotation must be"),
    ("grid", [source("rock", size=2)], {}, "no size"),
    ("grid", [source("rock", display="nice")], {}, "display must be"),
    ("grid", [source("rock", align="up")], {}, "align must be"),
    ("grid", [source("rock", active=1)], {}, "true or false"),
])
def test_what_it_cannot_do_is_refused(kind, sources, settings, words):
    with pytest.raises(ValueError, match=words):
        instances.build(kind, sources, settings)


def test_differences_names_what_was_not_kept():
    body = instances.build("ring", [source("rock", scale=2)], {"count": 5, "radius": 1.1})
    rounded = [line.replace("1.1", "1.1000001") for line in body]
    assert instances.differences(body, rounded) == []
    other = instances.change(body, {"count": 6}, [source("rock", scale=3)])
    assert instances.differences(body, other) == ["count", "rock.scale"]


# --- The tools --------------------------------------------------------------------

def item(line, *extra):
    return [line, "ChangeObject 0", "ShowObject 7 -1 0 0 0", "NumLimitedBones 4", *extra,
            "UseObjGI 0", "ShadowOptions 7"]


@pytest.fixture
def scene(server, fake_query, fake_layout, monkeypatch, tmp_path):
    """A ground (two surfaces), a rock, a cone and a null. `text` is the scene; a load
    replaces it, and `loads` counts them."""
    ground = tmp_path / "ground.lwo"
    data = lw_mcp_lwo.build([(0, 0, 0), (0, 0, 1), (1, 0, 1)], [(0, 1, 2)], "grass")
    extra = lw_mcp_lwo._chunk(b"SURF", lw_mcp_lwo._name("sand") + lw_mcp_lwo._name(""))
    ground.write_bytes(data + extra)
    lines = ["LWSC", "8"] + item("LoadObjectLayer 1 10000000 %s" % ground.as_posix())
    lines += item("LoadObjectLayer 1 10000001 C:/x/rock.lwo")
    lines += item("LoadObjectLayer 2 10000002 C:/x/rock.lwo")
    lines += item("AddNullObject 10000003 Base") + ["AddCamera 30000000", "CameraName Camera", ""]
    state = type("State", (), {"text": "\r\n".join(lines), "loads": 0, "keep": True})()
    fake_query.replies["ids"] = {"ground": "10000000", "rock": "10000001", "cone": "10000002",
                                 "Base": "10000003", "Camera": "30000000"}
    fake_query.replies["get_hierarchy"] = {"result": {"items": [
        {"id": i, "name": n, "type": "CAMERA" if n == "Camera" else "OBJECT"} for n, i in fake_query.replies["ids"].items()]}}

    def write(path, overwrite, action):
        with open(path, "w", encoding="utf-8", newline="") as handle:
            handle.write(state.text)
        return {"path": path, "written": True, "size": len(state.text)}

    def load(path):
        state.loads += 1
        if state.keep:
            with open(path, encoding="utf-8", newline="") as handle:
                state.text = handle.read()

    monkeypatch.setattr(server, "_host_is_local", lambda: True)
    monkeypatch.setattr(server, "_write_file", write)
    monkeypatch.setattr(server, "_load_edited_scene", load)
    monkeypatch.setattr(server, "_copy_scene_objects", lambda text, folder, only=None: ({}, None))
    monkeypatch.setattr(server, "_scene_text", lambda: (state.text, None))
    monkeypatch.setattr(server.time, "sleep", lambda seconds: None)
    return state


def reply(text):
    return json.loads(text)


def add(server, *args, **kwargs):
    return reply(server.lw_add_instancer(*args, **kwargs))


def test_a_new_instancer_goes_into_its_objects_section(server, scene):
    before = scene.text
    out = add(server, "ground", "surface", ["rock", {"item": "cone", "scale": [0.5, 2]}],
              {"count": 40})["result"]
    assert out["instancer"]["index"] == 1 and out["instancer"]["count"] == 40
    assert [s["item"] for s in out["instancer"]["sources"]] == ["rock", "cone"]
    at = scene.text.index("Plugin InstancerHandler 1 InstanceGenerator")
    end = scene.text.index("EndPlugin\r\n") + len("EndPlugin\r\n")
    assert scene.text[:at].endswith("NumLimitedBones 4\r\n")
    assert scene.text[:at] + scene.text[end:] == before
    assert "\n" not in scene.text.replace("\r\n", "")


def test_a_second_one_gets_the_next_number_and_both_are_listed(server, scene):
    add(server, "ground", "grid", ["rock"])
    assert add(server, "ground", "ring", ["cone"], {"count": 3})["result"]["instancer"]["index"] == 2
    add(server, "Base", "grid", ["cone"])
    every = reply(server.lw_get_instancers())["result"]
    assert [(i["on"], i["index"], i["kind"]) for i in every["instancers"]] == [
        ("ground", 1, "grid"), ("ground", 2, "ring"), ("Base", 1, "grid")]
    assert reply(server.lw_get_instancers("Base"))["result"]["count"] == 1


@pytest.mark.parametrize("args, words", [
    (("tree", "grid", ["rock"]), "no object is called tree"),
    (("ground", "grid", ["tree"]), "no object is called tree"),
    (("ground", "grid", ["Camera"]), "no object"), (("ground", "grid", []), "at least one"),
    (("ground", "grid", [5]), "each source"), (("ground", "grid", ["ground"]), "copies of itself"),
    (("Base", "points", ["rock"]), "is a null"),
    (("ground", "surface", ["rock"], {"count": 5, "surfaces": ["mud"]}), "no surface called mud"),
])
def test_refusals_load_nothing(server, scene, args, words):
    assert words in add(server, *args)["error"] and scene.loads == 0


def test_a_circle_through_another_object_is_refused(server, scene):
    add(server, "rock", "grid", ["cone"])
    assert "copies of itself" in add(server, "cone", "grid", ["rock"])["error"]


def test_known_surfaces_are_accepted(server, scene):
    out = add(server, "ground", "surface", ["rock"], {"count": 5, "surfaces": ["grass", "sand"]})
    assert out["result"]["instancer"]["surfaces"] == ["grass", "sand"]


def test_what_did_not_arrive_is_an_error(server, scene):
    scene.keep = False
    assert "not there" in add(server, "ground", "grid", ["rock"])["error"]


def test_originals_are_switched_off_when_asked(server, scene, monkeypatch):
    asked = []
    monkeypatch.setattr(server, "lw_set_item_state", lambda name, active: asked.append(
        (name, active)) or json.dumps({"result": {}} if name == "rock" else {"error": "no"}))
    out = add(server, "ground", "grid", ["rock", "rock", "cone"], hide_sources=True)["result"]
    assert asked == [("rock", False), ("cone", False)]
    assert out["hidden"] is False and out["still_shown"] == ["cone"]


def test_changing_one_leaves_the_others_alone(server, scene):
    add(server, "ground", "grid", ["rock"])
    add(server, "ground", "ring", [{"item": "rock", "scale": 3}], {"count": 4})
    grid = reply(server.lw_get_instancers())["result"]["instancers"][0]
    out = reply(server.lw_set_instancer("ground", 2, {"count": 9}, ["cone", "rock"]))["result"]
    assert out["changed"] and out["instancer"]["count"] == 9
    assert [(s["item"], s["scale"]) for s in out["instancer"]["sources"]] == [("cone", 1), ("rock", 3)]
    assert reply(server.lw_get_instancers())["result"]["instancers"][0] == grid


def test_the_same_settings_load_nothing(server, scene):
    add(server, "ground", "ring", ["rock"], {"count": 4})
    assert reply(server.lw_set_instancer("ground", 1, {"count": 4}))["result"]["changed"] is False
    assert scene.loads == 1


@pytest.mark.parametrize("args, words", [
    ((1,), "nothing to change"), ((1, {"radius": 2}), "no radius"), ((4, {"seed": 2}), "number 4"),
    ((1, None, ["ground"]), "copies of itself"), ((1, {"surfaces": ["mud"]}), "no surface"),
])
def test_bad_changes_load_nothing(server, scene, args, words):
    add(server, "ground", "surface", ["rock"], {"count": 4})
    assert words in reply(server.lw_set_instancer("ground", *args))["error"] and scene.loads == 1


def test_removing_sends_the_command_and_reads_back(server, scene, fake_layout):
    add(server, "ground", "grid", ["rock"])
    assert "still there" in reply(server.lw_remove_instancer("ground", 1))["error"]
    assert "RemoveServerByItemID 10000000 InstancerHandler 1" in fake_layout.calls
    assert "no instancer number 2" in reply(server.lw_remove_instancer("ground", 2))["error"]


def test_an_instancer_after_bones_belongs_to_the_object(server):
    text = "\n".join(["LoadObjectLayer 1 10000000 a.lwo", "AddBone 40000000", "BoneName b",
                      "Plugin InstancerHandler 1 InstanceGenerator", "Version 3", "EndPlugin"])
    assert server._instancers(text)[0]["item_id"] == "10000000"
