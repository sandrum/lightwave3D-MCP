"""Surface changes that aren't saved to the object file, across the scene
reload of lw_set_plugin_settings and its relatives (PLAN.md "Unsaved surface
changes"). Layout is replaced by a few objects that a load reads back from
"disk", as the real one does."""
import os
import re

import pytest

import lw_mcp_lwo as lwo
from test_snapshot_tool import mesh

SCENE = "\n".join(["LWSC", "5", "LoadObjectLayer 1 10000000 Objects/ball.lwo",
                   "LoadObjectLayer 1 10000001 Objects/floor.lwo", ""])


@pytest.fixture
def scene(server, fake_query, monkeypatch, tmp_path):
    """`disk` and `live` hold {object: {surface: settings}}; `broken` names
    surfaces whose node graph import does nothing."""
    state = type("State", (), {})()
    state.disk = {"ball": {"skin": b"grey"}, "floor": {"wood": b"brown"}}
    state.live = {name: dict(found) for name, found in state.disk.items()}
    state.broken, state.load_result, state.silent, state.log = set(), None, False, []
    ids = {"10000000": "ball", "10000001": "floor"}
    fake_query.replies["get_selection"] = {"result": {"selected": []}}

    class Layout:
        current = None

        def SelectItem(self, item_id):
            type(self).current = ids[item_id]

        def SaveObjectCopy(self, path):
            if not state.silent:
                with open(path, "wb") as handle:
                    handle.write(mesh(3, surfaces=sorted(state.live[self.current].items())))

    def write(path, overwrite, action):
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(SCENE)
        return {"written": True}

    def load(path):
        state.log.append("load")
        state.live = {name: dict(found) for name, found in state.disk.items()}
        return state.load_result

    asked = server._query

    def query(command, arg="", **kwargs):
        match = re.fullmatch(r"(export|import)_node_graph", command)
        if not match:
            return asked(command, arg)
        surface, name, mode = arg.split("|")
        assert mode == "binary"         # text leaves the envelopes out
        state.log.append("%s %s" % (match.group(1), surface))
        path = str(tmp_path / name)
        owner = next(found for found in state.live.values() if surface in found)
        if match.group(1) == "export":
            with open(path, "wb") as handle:
                handle.write(owner[surface])
        elif surface not in state.broken:
            with open(path, "rb") as handle:
                owner[surface] = handle.read()
        return {"result": {"surface": surface}}

    monkeypatch.setattr(server.lw_mcp_config, "exchange_path", lambda name: str(tmp_path / name))
    monkeypatch.setattr(server, "_query", query)
    monkeypatch.setattr(server, "_layout", Layout)
    monkeypatch.setattr(server, "_write_file", write)
    monkeypatch.setattr(server, "_load_edited_scene", load)
    monkeypatch.setattr(server, "_content_directory", lambda: None)
    monkeypatch.setattr(server, "_SHAPE_SECONDS", 0)
    monkeypatch.setattr(server.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(server.tempfile, "tempdir", str(tmp_path))
    state.reload = lambda: server._reload_edited_copy(lambda text: (text, None))
    state.kept = lambda: [os.path.join(folder, name)
                          for folder, _, names in os.walk(tmp_path) for name in names]
    return state


def test_surface_names_in_both_object_formats():
    assert lwo.surface_names(mesh(1, surfaces=[("skin", b""), ("two words", b"")])) == [
        "skin", "two words"]
    old = b"LWO2SURF" + (6).to_bytes(4, "big") + b"skin\0\0"
    assert lwo.surface_names(b"FORM" + len(old).to_bytes(4, "big") + old) == ["skin"]


def test_unsaved_changes_come_back(scene):
    scene.live["ball"]["skin"] = b"animated red"
    stopped, warning = scene.reload()
    assert stopped is None and scene.live["ball"]["skin"] == b"animated red"
    assert "ball.lwo were put back" in warning and "LOST" not in warning
    assert scene.log == ["export skin", "export wood", "load", "import skin"]
    assert scene.kept() == []


def test_nothing_is_said_or_imported_when_nothing_was_unsaved(scene):
    stopped, warning = scene.reload()
    assert stopped is None and "Unsaved surface" not in warning and "LOST" not in warning
    assert not [entry for entry in scene.log if entry.startswith("import")]


def test_what_cannot_be_put_back_is_kept_and_named(scene):
    scene.live["ball"]["skin"], scene.live["floor"]["wood"] = b"red", b"green"
    scene.broken.add("skin")
    _, warning = scene.reload()
    assert "floor.lwo were put back" in warning
    assert "CHANGES LOST: unsaved changes in ball.lwo" in warning
    (kept,) = scene.kept()
    assert os.path.dirname(kept) in warning
    with open(kept, "rb") as handle:
        assert b"red" in handle.read()


def test_a_surface_name_two_objects_share_is_not_guessed(scene):
    for found in (scene.disk, scene.live):
        found["floor"] = {"skin": b"brown"}
    scene.live["floor"] = {"skin": b"green"}
    _, warning = scene.reload()
    assert "CHANGES LOST" in warning and "floor.lwo" in warning
    assert scene.log == ["load"]


def test_nothing_is_loaded_when_the_objects_cannot_be_copied(scene):
    scene.silent = True
    stopped, _ = scene.reload()
    assert stopped["error"].startswith("nothing was loaded") and scene.log == []


def test_layout_going_quiet_after_the_load_keeps_the_copies(scene, server, monkeypatch):
    def load(path):
        scene.silent = True

    monkeypatch.setattr(server, "_load_edited_scene", load)
    _, warning = scene.reload()
    assert "CHANGES LOST" in warning and len(scene.kept()) == 2


def test_a_failed_load_says_where_the_objects_are(scene):
    scene.load_result = "LightWave did not load the edited scene"
    stopped, _ = scene.reload()
    assert "objects as they were" in stopped["error"] and len(scene.kept()) == 2
