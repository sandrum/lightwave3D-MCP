"""Bullet dynamics tools, run against a stand-in that keeps the bodies the way
Layout did live (PLAN.md "Dynamics") and writes them as scene text."""
import json
import os

import pytest

_TYPES = {"Rigid": 0, "Static": 1, "Kinematic": 2, "Parts": 3, "Deforming": 4,
          "GeneralField": 5, "Vortex": 6, "Explosion": 7, "PointToPointConstraint": 8,
          "HingeConstraint": 9, "SliderConstraint": 10, "ConeTwistConstraint": 11,
          "SpringConstraint": 12, "6DofConstraint": 13}
_ANIMATABLE = ("GivenMass", "Density", "Friction", "Bounciness", "Strength", "Vector",
               "Gravity", "TimeScale", "LowerLimit")


def reply(text):
    return json.loads(text)


def block(root, plain, values):
    lines = ["{ %s" % root, "  Version 2"] + ["  %s %s" % pair for pair in plain]
    for key, value in values.items():
        if key in _ANIMATABLE:
            lines += ["  { %s" % key, "    { VariantParameter", "      3", "      0",
                      "      { ParameterValue", "        %s" % value, "        0", "      }",
                      "    }", "  }"]
        else:
            lines += ["  { %s" % key, "    %s" % value, "  }"]
    return lines + ["}"]


def body_values():
    return {"Enabled": "1", "Shape": "5", "Size": "1 1 1", "MeshFilter": '""',
            "InitialActivation": "0", "MassSpecification": "1", "GivenMass": "999.99982",
            "Density": "1000", "Friction": "0.5", "Bounciness": "0.30000001",
            "FieldType": "1", "Strength": "1", "Vector": "0 1 0", "LowerLimit": "-3.1415927",
            "ParentRigidBody": "0"}


class Bullet(object):
    """Items by id, which of them are bodies, and the world."""

    def __init__(self):
        self.names = {"10000000": "floor", "10000001": "two words", "10000002": "box",
                      "10000003": "box", "10000004": "World"}
        self.bodies, self.world, self.selected, self.calls = {}, None, None, []
        self.ignore = ()

    def shown(self, item_id):
        name = self.names[item_id]
        same = sorted(k for k, v in self.names.items() if v == name)
        return "%s (%d)" % (name, same.index(item_id) + 1) if len(same) > 1 else name

    def ids(self):
        return {self.shown(k): k for k in self.names}

    def _send_command(self, command, args=None):
        args = [str(a) for a in (args or [])]
        self.calls.append(" ".join([command] + args))
        if command in self.ignore:
            return
        if command == "SelectItem":
            self.selected = args[0]
        elif command == "Generic_DynamicsRemove":
            self.bodies.pop(self.selected, None)
        elif command.startswith("Generic_DynamicsMake"):
            kind = _TYPES[command[len("Generic_DynamicsMake"):]]
            self.bodies.setdefault(self.selected, {"values": body_values()})["type"] = kind
            if self.world is None:
                self.world = {"Enabled": "1", "StepsPerSecond": "180", "StartTime": "0",
                              "TimeScale": "1", "Gravity": "0 -9.8000002 0"}
        elif command == "Generic_DynamicsSetParam":
            text = " ".join(args)
            if text.startswith('"'):
                name, _, rest = text[1:].partition('" ')
            else:
                name, _, rest = text.partition(" ")
            key, _, value = rest.partition(" ")
            if name == "World":
                self.world[key] = value
            elif name in self.ids():
                self.bodies[self.ids()[name]]["values"][key] = value

    def text(self):
        lines = ["LWSC", "5"]
        if self.world is not None:
            lines += ["Plugin MasterHandler 1 .DynamicsMaster"]
            lines += block("DynamicsMaster", [], self.world) + ["EndPlugin"]
        for item_id, name in sorted(self.names.items()):
            lines.append("LoadObjectLayer 1 %s Objects/%s.lwo" % (item_id, name))
            body = self.bodies.get(item_id)
            if body is None:
                continue
            kind = body["type"]
            plugin = ("ItemMotionHandler 1 DynamicsMotion" if kind < 3 else
                      "MeshDeformerHandler 1 DynamicsMeshDeformer" if kind < 5 else
                      "CustomObjHandler 1 DynamicsForce" if kind < 8 else
                      "CustomObjHandler 1 DynamicsConstraint")
            lines.append("Plugin " + plugin)
            lines += block("DynamicsItem", [("Type", kind)], body["values"]) + ["EndPlugin"]
        return "\n".join(lines) + "\n"


@pytest.fixture
def lw(server, fake_query, monkeypatch):
    bullet = Bullet()
    monkeypatch.setattr(server, "_layout", lambda: bullet)
    monkeypatch.setattr(server.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(server, "_scene_text", lambda: (bullet.text(), None))
    fake_query.replies["ids"] = bullet.ids()
    return bullet


def writes(lw):
    return [c for c in lw.calls if not c.startswith("SelectItem")]


def test_an_item_is_made_a_body_then_the_simulation_reset(server, lw):
    out = reply(server.lw_set_dynamics_body("floor", "static"))["result"]
    assert out == {"item": "floor", "kind": "static", "changed": True}
    assert lw.calls == ["SelectItem 10000000", "Generic_DynamicsMakeStatic",
                        "Generic_DynamicsReset"]


def test_the_same_family_keeps_the_settings(server, lw):
    server.lw_set_dynamics_body("floor", "static")
    server.lw_set_dynamics("floor", {"friction": 0.9})
    del lw.calls[:]
    server.lw_set_dynamics_body("floor", "kinematic")
    assert "Generic_DynamicsRemove" not in lw.calls
    assert lw.bodies["10000000"]["values"]["Friction"] == "0.9"


def test_another_family_removes_the_old_one_first(server, lw):
    server.lw_set_dynamics_body("floor", "rigid")
    del lw.calls[:]
    assert reply(server.lw_set_dynamics_body("floor", "hinge"))["result"]["changed"]
    assert writes(lw)[:2] == ["Generic_DynamicsRemove", "Generic_DynamicsMakeHingeConstraint"]


def test_none_removes_and_nothing_to_do_sends_nothing(server, lw):
    assert reply(server.lw_set_dynamics_body("floor", "none"))["result"]["changed"] is False
    server.lw_set_dynamics_body("floor", "rigid")
    assert reply(server.lw_set_dynamics_body("floor", "rigid"))["result"]["changed"] is False
    assert reply(server.lw_set_dynamics_body("floor", "none"))["result"]["changed"] is True
    assert lw.bodies == {}


@pytest.mark.parametrize("item,kind", [("floor", "liquid"), ("missing", "rigid")])
def test_a_bad_body_request_sends_nothing(server, lw, item, kind):
    assert "error" in reply(server.lw_set_dynamics_body(item, kind))
    assert lw.calls == []


def test_a_body_that_does_not_appear_is_an_error(server, lw):
    lw.ignore = ("Generic_DynamicsMakeRigid",)
    assert "not rigid" in reply(server.lw_set_dynamics_body("floor", "rigid"))["error"]


def test_settings_are_sent_by_quoted_name_and_read_back(server, lw):
    server.lw_set_dynamics_body("two words", "rigid")
    del lw.calls[:]
    out = reply(server.lw_set_dynamics("two words", {"Bounciness": 0.8, "shape": "sphere",
                                                     "enabled": False}))["result"]
    assert out["changed"] == {"Bounciness": 0.8, "Shape": "sphere", "Enabled": 0}
    assert 'Generic_DynamicsSetParam "two words" Shape 1' in lw.calls
    assert lw.calls[-1] == "Generic_DynamicsReset"


@pytest.mark.parametrize("name,key,mode", [("mass", "GivenMass", "given_mass"),
                                           ("density", "Density", "density")])
def test_mass_and_density_also_choose_the_mode(server, lw, name, key, mode):
    server.lw_set_dynamics_body("floor", "rigid")
    out = reply(server.lw_set_dynamics("floor", {name: 5}))["result"]["changed"]
    assert out == {"MassSpecification": mode, key: 5}


def test_a_three_part_value(server, lw):
    server.lw_set_dynamics_body("floor", "force")
    out = reply(server.lw_set_dynamics("floor", {"vector": [1, 0, 0],
                                                 "field_type": "force"}))["result"]
    assert out["changed"] == {"Vector": [1, 0, 0], "FieldType": "force"}


def test_one_of_two_items_sharing_a_name(server, lw):
    server.lw_set_dynamics_body("box (2)", "rigid")
    server.lw_set_dynamics("box (2)", {"friction": 0.1})
    assert lw.bodies["10000003"]["values"]["Friction"] == "0.1"
    assert reply(server.lw_get_dynamics())["result"]["items"] == [{"item": "box (2)",
                                                                   "kind": "rigid"}]


@pytest.mark.parametrize("settings", [
    {}, {"nonsense": 1}, {"type": 2}, {"shape": "cube"}, {"shape": 9}, {"size": 2},
    {"friction": "slippery"}, {"mesh_filter": 1}, {"parent_rigid_body": 1},
    {"mass": 1, "density": 2},
])
def test_bad_settings_send_nothing(server, lw, settings):
    server.lw_set_dynamics_body("floor", "rigid")
    del lw.calls[:]
    assert "error" in reply(server.lw_set_dynamics("floor", settings))
    assert lw.calls == []


def test_settings_need_a_body_and_an_addressable_name(server, lw):
    assert "not a dynamics item" in reply(server.lw_set_dynamics("floor", {"mass": 1}))["error"]
    server.lw_set_dynamics_body("World", "rigid")
    assert "rename it" in reply(server.lw_set_dynamics("World", {"mass": 1}))["error"]


def test_a_setting_that_does_not_stick_is_an_error(server, lw):
    server.lw_set_dynamics_body("floor", "rigid")
    lw.ignore = ("Generic_DynamicsSetParam",)
    assert "Friction" in reply(server.lw_set_dynamics("floor", {"friction": 0.9}))["error"]


def test_the_world_is_set_and_read_back(server, lw):
    server.lw_set_dynamics_body("floor", "rigid")
    out = reply(server.lw_set_dynamics_world(gravity=[0, -2, 0], enabled=False,
                                             steps_per_second=120))["result"]
    assert out == {"Gravity": [0, -2, 0], "Enabled": 0, "StepsPerSecond": 120}
    assert "Generic_DynamicsSetParam World Gravity 0 -2 0" in lw.calls
    assert lw.calls[-1] == "Generic_DynamicsReset"


@pytest.mark.parametrize("kwargs", [{}, {"gravity": [0, 1]}, {"steps_per_second": 0},
                                    {"time_scale": "slow"}, {"enabled": 1}])
def test_bad_world_settings_send_nothing(server, lw, kwargs):
    assert "error" in reply(server.lw_set_dynamics_world(**kwargs))
    assert lw.calls == []


def test_a_scene_without_dynamics(server, lw):
    assert "no dynamics" in reply(server.lw_set_dynamics_world(enabled=True))["error"]
    assert reply(server.lw_get_dynamics())["result"] == {"world": None, "items": []}
    assert reply(server.lw_get_dynamics("floor"))["result"]["kind"] == "none"


def test_reading_one_item(server, lw):
    server.lw_set_dynamics_body("floor", "rigid")
    out = reply(server.lw_get_dynamics("floor"))["result"]
    assert out["kind"] == "rigid" and out["world"]["Gravity"] == [0, -9.8, 0]
    assert out["settings"]["Shape"] == "mesh" and out["settings"]["MeshFilter"] == ""
    assert out["settings"]["GivenMass"] == 999.99982


def test_the_bodies_a_constraint_joins_are_named(server, lw):
    server.lw_set_dynamics_body("floor", "hinge")
    lw.bodies["10000000"]["values"].update(ParentRigidBody="10000003", ChildRigidBody="0")
    out = reply(server.lw_get_dynamics("floor"))["result"]["settings"]
    assert out["ParentRigidBody"] == "box (2)" and out["ChildRigidBody"] is None


@pytest.fixture
def reload(server, lw, monkeypatch):
    """Saving a copy and loading the edited one: the stand-in takes its
    constraint's bodies from the loaded text."""
    loaded = []

    def write(path, overwrite, action):
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(lw.text())
        return {"path": path, "written": True}

    def load(path):
        with open(path, encoding="utf-8") as handle:
            loaded.append(handle.read())
        for found in server._parse_scene_plugins(loaded[-1]):
            if found["name"] == "DynamicsConstraint":
                values = server._dynamics_block(found["body"])
                for key in ("ParentRigidBody", "ChildRigidBody"):
                    if key in values:
                        lw.bodies[found["item_id"]]["values"][key] = values[key][0]

    monkeypatch.setattr(server, "_host_is_local", lambda: True)
    monkeypatch.setattr(server, "_write_file", write)
    monkeypatch.setattr(server, "_load_edited_scene", load)
    monkeypatch.setattr(server, "_copy_scene_objects", lambda text, folder, only=None: ({}, None))
    return loaded


def joint(server, lw):
    server.lw_set_dynamics_body("floor", "static")
    server.lw_set_dynamics_body("box (1)", "rigid")
    server.lw_set_dynamics_body("two words", "hinge")
    for body in lw.bodies.values():
        body["values"]["ChildRigidBody"] = "0"


def test_a_constraint_is_attached_by_loading_an_edited_scene(server, lw, reload):
    joint(server, lw)
    before = lw.text()
    out = reply(server.lw_set_constraint_bodies("two words", "box (1)", "floor"))["result"]
    assert out["changed"] and "lw_save_scene_as" in out["warning"]
    assert (out["ParentRigidBody"], out["ChildRigidBody"]) == ("box (1)", "floor")
    values = lw.bodies["10000001"]["values"]
    assert (values["ParentRigidBody"], values["ChildRigidBody"]) == ("10000002", "10000000")
    # Only the constraint's two links differ; the other bodies hold the same keys.
    assert len([1 for a, b in zip(before.split("\n"), reload[0].split("\n")) if a != b]) == 2
    assert lw.calls[-1] == "Generic_DynamicsReset"


def test_one_end_can_be_detached_and_no_change_loads_nothing(server, lw, reload):
    joint(server, lw)
    server.lw_set_constraint_bodies("two words", "box (1)", "floor")
    out = reply(server.lw_set_constraint_bodies("two words", body2="none"))["result"]
    assert (out["ParentRigidBody"], out["ChildRigidBody"]) == ("box (1)", None)
    assert reply(server.lw_set_constraint_bodies("two words", "box (1)"))["result"][
        "changed"] is False
    assert len(reload) == 2


@pytest.mark.parametrize("item,bodies,why", [
    ("floor", {"body1": "box (1)"}, "not a constraint"),
    ("two words", {"body1": "World"}, "not a rigid"),
    ("two words", {"body1": "two words"}, "not a rigid"),
    ("two words", {"body1": "floor", "body2": "floor"}, "to itself"),
    ("two words", {"body1": "missing"}, "could not resolve"),
    ("two words", {}, "body1, body2"),
])
def test_a_bad_attachment_loads_nothing(server, lw, reload, item, bodies, why):
    joint(server, lw)
    assert why in reply(server.lw_set_constraint_bodies(item, **bodies))["error"]
    assert reload == []


@pytest.fixture
def loaded_from(server, reload, monkeypatch):
    """The paths handed to the loader."""
    paths, load = [], server._load_edited_scene

    def note(path):
        paths.append(path)
        return load(path)

    monkeypatch.setattr(server, "_load_edited_scene", note)
    return paths


@pytest.mark.parametrize("inside", ["object", "image"])
def test_a_scene_using_content_files_is_reloaded_from_the_content_directory(
        server, lw, reload, loaded_from, fake_query, tmp_path, inside):
    # The stand-in's objects are relative paths, as in a real project.
    joint(server, lw)
    fake_query.replies["get_content_directories"] = {"result": {"directories":
                                                               {"Content": str(tmp_path)}}}
    images = [{"filename": str(tmp_path / "Images" / "a.png")}] if inside == "image" else []
    fake_query.replies["get_images"] = {"result": {"images": images}}
    if inside == "image":
        lw.text = lambda old=lw.text: old().replace(" Objects/", " C:/elsewhere/")
    out = reply(server.lw_set_constraint_bodies("two words", "box (1)"))["result"]
    assert out["changed"] and "written there" in out["warning"]
    assert os.path.dirname(loaded_from[0]) == str(tmp_path)
    assert os.listdir(tmp_path) == []               # the copy is gone again


def test_a_failed_load_leaves_nothing_in_the_content_directory(server, lw, reload, fake_query,
                                                               tmp_path, monkeypatch):
    joint(server, lw)
    fake_query.replies["get_content_directories"] = {"result": {"directories":
                                                               {"Content": str(tmp_path)}}}
    fake_query.replies["get_images"] = {"result": {"images": []}}
    monkeypatch.setattr(server, "_load_edited_scene", lambda path: "did not load")
    out = reply(server.lw_set_constraint_bodies("two words", "box (1)"))
    assert out["error"] == "did not load" and os.listdir(tmp_path) == []


def test_a_copy_that_cannot_be_deleted_is_named(server, lw, reload, loaded_from, fake_query,
                                                tmp_path, monkeypatch):
    joint(server, lw)
    fake_query.replies["get_content_directories"] = {"result": {"directories":
                                                               {"Content": str(tmp_path)}}}
    fake_query.replies["get_images"] = {"result": {"images": []}}
    monkeypatch.setattr(server, "_delete_file", lambda path: False)
    out = reply(server.lw_set_constraint_bodies("two words", "box (1)"))["result"]
    assert loaded_from[0] in out["warning"]


def test_bytes_that_are_not_utf8_come_through_unchanged(server, lw, reload, fake_query,
                                                       monkeypatch):
    joint(server, lw)
    name = b"caf\xe9.lwo"                            # a Windows-1252 file name
    text = lw.text()

    def write(path, overwrite, action):
        with open(path, "wb") as handle:
            handle.write(text.encode("utf-8") + b"// " + name + b"\n")
        return {"path": path, "written": True}

    seen = []
    monkeypatch.setattr(server, "_write_file", write)
    monkeypatch.setattr(server, "_load_edited_scene",
                        lambda path: seen.append(open(path, "rb").read()) or "stop here")
    server.lw_set_constraint_bodies("two words", "box (1)")
    assert name in seen[0]


@pytest.mark.parametrize("image", [None, "inside"])
def test_full_paths_without_the_slash(server, lw, reload, loaded_from, fake_query, tmp_path,
                                      image):
    # "C:folder/file" is how LightWave writes a full path after loading a scene.
    joint(server, lw)
    content = tmp_path / "content"
    content.mkdir()
    fake_query.replies["get_content_directories"] = {"result": {"directories":
                                                               {"Content": str(content)}}}
    short = str(content).replace("\\", "/").replace(":/", ":", 1)
    fake_query.replies["get_images"] = {"result": {"images": [
        {"filename": short + "/Images/a.png"}] if image else []}}
    lw.text = lambda old=lw.text: old().replace(" Objects/", " C:elsewhere/")
    out = reply(server.lw_set_constraint_bodies("two words", "box (1)"))
    assert "result" in out
    assert (os.path.dirname(loaded_from[0]) == str(content)) is bool(image)


def test_a_content_directory_that_cannot_be_written_loads_nothing(server, lw, reload, fake_query,
                                                                  tmp_path):
    joint(server, lw)
    fake_query.replies["get_content_directories"] = {"result": {"directories":
                                                               {"Content": str(tmp_path / "no")}}}
    fake_query.replies["get_images"] = {"result": {"images": []}}
    out = reply(server.lw_set_constraint_bodies("two words", "box (1)"))
    assert "nothing was loaded" in out["error"] and reload == []


def test_reset(server, lw):
    assert "result" in reply(server.lw_reset_dynamics())
    assert lw.calls == ["Generic_DynamicsReset"]
