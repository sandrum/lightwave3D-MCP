"""Surface changes that aren't saved to the object file, across the scene
reload of lw_set_plugin_settings and its relatives (PLAN.md "Unsaved surface
changes"). Layout is replaced by a few objects that a load reads back from
"disk", as the real one does. A graph is bytes here, with a texture layer's
picture as <name>: the binary form has its number in the scene's list, which is
another one after a load, and the text form its name."""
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
    state.pictures = ["wrong.png", "a.png", "b.png"]

    def to_binary(graph):
        return re.sub(rb"<(.*?)>", lambda m: b"IMAG\0\2" + bytes(
            [0, state.pictures.index(m.group(1).decode()) + 1 if m.group(1) else 0]), graph)

    def from_binary(data):
        def name(match):
            number = int.from_bytes(match.group(1), "big") or 1         # 0 loads as a picture
            return b"<%s>" % (state.pictures[number - 1].encode()
                              if number <= len(state.pictures) else b"")
        return re.sub(rb"IMAG\x00\x02(..)", name, data, flags=re.S)

    def to_text(graph):
        return re.sub(rb"<(.*?)>", lambda m: b'{ Image { Clip { Still "%s"' % m.group(1)
                      if m.group(1) else b"{ Image }", graph).replace(b"animated ", b"")

    def from_text(data):
        return re.sub(rb'\{ Image (?:\}|\{ Clip \{ Still "(.*?)")',
                      lambda m: b"<%s>" % (m.group(1) or b""), data)
    codec = {"binary": (to_binary, from_binary), "ascii": (to_text, from_text)}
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
        state.pictures.reverse()
        return state.load_result

    asked = server._query

    def query(command, arg="", **kwargs):
        match = re.fullmatch(r"(export|import)_node_graph", command)
        if not match:
            return asked(command, arg)
        surface, name, mode = arg.split("|")
        save, read = codec[mode]
        state.log.append("%s %s %s" % (match.group(1), mode, surface))
        path = str(tmp_path / name)
        owner = next(found for found in state.live.values() if surface in found)
        if match.group(1) == "export":
            with open(path, "wb") as handle:
                handle.write(save(owner[surface]))
        elif surface not in state.broken:
            with open(path, "rb") as handle:
                owner[surface] = read(handle.read())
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
    state.imports = lambda: [entry for entry in state.log if entry.startswith("import")]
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
    assert scene.imports() == ["import binary skin"]        # the text leaves the envelopes out
    assert scene.kept() == []


def test_nothing_is_said_or_imported_when_nothing_was_unsaved(scene):
    stopped, warning = scene.reload()
    assert stopped is None and "Unsaved surface" not in warning and "LOST" not in warning
    assert scene.imports() == []


def test_only_the_surfaces_that_changed_are_loaded_again(scene):
    for found in (scene.disk, scene.live):
        found["ball"]["eye"] = b"blue"
    scene.live["ball"]["skin"] = b"red"
    _, warning = scene.reload()
    assert "ball.lwo were put back" in warning and scene.imports() == ["import binary skin"]


def test_pictures_keep_their_names_when_their_numbers_change(scene):
    scene.live["ball"]["skin"] = b"animated <a.png> over <b.png> over <>"
    _, warning = scene.reload()
    assert scene.live["ball"]["skin"] == b"animated <a.png> over <b.png> over <>"
    assert "put back" in warning and "LOST" not in warning
    assert scene.imports() == ["import ascii skin", "import binary skin"]


def test_a_layer_without_a_picture_stays_without(scene):
    scene.live["ball"]["skin"] = b"red <>"
    _, warning = scene.reload()
    assert scene.live["ball"]["skin"] == b"red <>" and "LOST" not in warning
    assert scene.imports() == ["import binary skin"]


def test_pictures_renumbered_without_a_change_are_no_loss(scene):
    for found in (scene.disk, scene.live):
        found["ball"]["skin"] = b"<a.png>"
    _, warning = scene.reload()
    assert "put back" not in warning and "LOST" not in warning and scene.imports() == []


def test_objects_are_compared_by_content():
    def lwo3(clips, surfaces, points=b"\0" * 12):
        body = b"LWO3" + lwo._chunk(b"PNTS", points)
        for clip in clips:
            body += lwo._chunk(b"FORM", b"CLIP    " + clip)
        for name, plain, graph in surfaces:
            data = b"".join(lwo._chunk(tag, value) for tag, value in plain)
            body += lwo._chunk(b"FORM", b"SURF    " + (2).to_bytes(4, "big") + name + b"\0" + data
                               + lwo._chunk(b"FORM", b"NODS" + graph))
        return b"FORM" + len(body).to_bytes(4, "big") + body
    smooth, colour = (b"SMAN", b"\1\1"), (b"VCOL", b"\2\2")
    before = lwo3([b"one."], [(b"s", [smooth], b"1234")])
    more = lwo3([b"two.", b"one."], [(b"s", [colour, smooth], b"5678")])
    assert lwo.same_besides_graphs(before, more, ["s"])
    assert not lwo.same_besides_graphs(before, more, [])
    assert not lwo.same_besides_graphs(before, lwo3([], [(b"s", [colour], b"1234")]), ["s"])
    assert not lwo.same_besides_graphs(before, lwo3([], [(b"s", [smooth], b"1234")], b"\1" * 12), ["s"])
    old, new = (lwo3([], [(b"s", [smooth, (b"COLR", value)], b"1234")]) for value in (b"\3\3", b"\4\4"))
    assert lwo.same_besides_graphs(old, new, ["s"]) and lwo.same_besides_graphs(old, before, ["s"])
    assert not lwo.same_besides_graphs(old, new, [])


@pytest.fixture
def saved(scene, server, monkeypatch, tmp_path):
    """The object files are really there, holding what the scene has now."""
    os.makedirs(tmp_path / "Objects")
    for name, found in scene.disk.items():
        (tmp_path / "Objects" / (name + ".lwo")).write_bytes(mesh(3, surfaces=sorted(found.items())))
    monkeypatch.setattr(server, "_content_directory", lambda: str(tmp_path))
    monkeypatch.setattr(server, "_files_from_content", lambda text, content: [])
    scene.copied = []
    copy = server._copy_scene_objects

    def record(text, folder, only=None):
        copies, why = copy(text, folder, only)
        scene.copied.append(sorted(copies or ()))
        return copies, why
    monkeypatch.setattr(server, "_copy_scene_objects", record)
    return scene


def test_an_object_as_its_file_says_is_copied_once(saved):
    saved.live["ball"]["skin"] = b"red"
    _, warning = saved.reload()
    assert saved.live["ball"]["skin"] == b"red" and "ball.lwo were put back" in warning
    ball, floor = "Objects/ball.lwo", "Objects/floor.lwo"
    assert saved.copied == [[ball, floor], [ball], [ball]]
    assert not [entry for entry in saved.log if entry.endswith("wood")]


def test_nothing_unsaved_at_all_is_one_round_of_copies(saved):
    stopped, warning = saved.reload()
    assert stopped is None and "Unsaved" not in warning and "LOST" not in warning
    assert len(saved.copied[0]) == 2 and not any(saved.copied[1:])
    assert saved.log == ["load"]


def test_a_name_shared_with_an_unchanged_object_is_still_not_guessed(saved, tmp_path):
    for found in (saved.disk, saved.live):
        found["floor"] = {"skin": b"brown"}
    (tmp_path / "Objects" / "floor.lwo").write_bytes(mesh(3, surfaces=[("skin", b"brown")]))
    saved.live["ball"]["skin"] = b"red"
    _, warning = saved.reload()
    assert "CHANGES LOST" in warning and "ball.lwo" in warning and "floor.lwo" not in warning
    assert saved.imports() == []


def test_same_as_file():
    def lwo3(*parts):
        body = b"LWO3" + b"".join(lwo._chunk(tag, value) for tag, value in parts)
        return b"FORM" + len(body).to_bytes(4, "big") + body
    points, one, two = (b"PNTS", b"\0" * 12), (b"FORM", b"CLIP    one."), (b"FORM", b"CLIP    two.")
    level = [(b"VMAD", b"APSL\0\1APS.Level\0" + value) for value in (b"\2", b"\3")]
    saved = lwo3(points, one, two, level[0])
    assert lwo.same_as_file(saved, lwo3(points, one, two, level[1]))
    assert not lwo.same_as_file(saved, lwo3(points, two, one, level[0]))
    assert not lwo.same_as_file(saved, lwo3((b"PNTS", b"\1" * 12), one, two, level[0]))
    assert not lwo.same_as_file(saved, lwo3(points, one, two, (b"VMAD", b"TXUV\0\1uv")))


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


@pytest.mark.parametrize("why", [None, "no reply"])
def test_smoothing_is_put_back_too(scene, server, monkeypatch, why):
    """It is not in the node graph. Here it is what follows the @."""
    def put(name, angle):
        if why is None:
            scene.live["ball"][name] = b"grey@%g" % angle
        return why
    scene.disk["ball"]["skin"], scene.live["ball"]["skin"] = b"grey@0", b"grey@0.5"
    monkeypatch.setattr(server, "_same_graph", lambda a, b: True)
    monkeypatch.setattr(lwo, "smoothing", lambda data, name: 0.5 if b"@0.5" in data else 0.0)
    monkeypatch.setattr(server, "_set_smoothing", put)
    _, warning = scene.reload()
    assert scene.imports() == []
    if why is None:
        assert scene.live["ball"]["skin"] == b"grey@0.5"
        assert "ball.lwo were put back" in warning and "LOST" not in warning
    else:
        assert "CHANGES LOST: unsaved changes in ball.lwo" in warning


def test_smoothing_in_an_object():
    surface = lwo._chunk(b"FORM", b"SURF    \0\0\0\2s\0" + lwo._chunk(b"SIDE", b"\0\3")
                         + lwo._chunk(b"SMAN", b"\x3f\0\0\0"))
    data = b"FORM" + (4 + len(surface)).to_bytes(4, "big") + b"LWO3" + surface
    assert lwo.smoothing(data, "s") == 0.5 and lwo.smoothing(data, "other") == 0.0
