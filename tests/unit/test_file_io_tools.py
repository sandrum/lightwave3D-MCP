"""Scene and object file I/O tools, run against a stand-in Layout that
writes the file a save command names (the real thing was confirmed live:
PLAN.md "Scene and object file I/O"). Checks which commands go out, what is
refused before sending, and how the result on disk is reported."""
import json
import os
import posixpath
import time
import types

import pytest


def reply(text):
    return json.loads(text)


class WritingLayout(object):
    """Records commands like FakeLayout and, for the save commands, creates
    the file named by the last argument (what LightWave does)."""
    WRITERS = {"SaveSceneCopy": b"LWSC\n5\n", "SaveLWSC_4_0": b"LWSC\n1\n", "SaveLWSC_9_5": b"LWSC\n5\n",
               "SaveScene": b"LWSC\n5\n", "ExportLWO2": b"FORM\0\0\0\0LWO2",
               "SaveObjectCopy": b"FORM\0\0\0\0LWO3", "SaveTransformed": b"FORM\0\0\0\0LWO3",
               "SaveWavefrontObj": b"####\n#\n", "SaveTransformedWavefrontObj": b"#### x\n"}

    def __init__(self, scene_file=None, silent=False):
        self.calls, self.scene_file, self.silent = [], scene_file, silent

    def __getattr__(self, name):
        if name.startswith("_"):
            raise AttributeError(name)

        def method(*args):
            self.calls.append(" ".join([name] + [str(a) for a in args]))
            if self.silent:
                return
            target = args[-1] if args else self.scene_file
            if name in self.WRITERS and target:
                with open(target, "wb") as handle:
                    handle.write(self.WRITERS[name])
                stamp = time.time() + 10 + len(self.calls)   # always newer than what was there
                os.utime(target, (stamp, stamp))
        return method


@pytest.fixture
def local(server, monkeypatch):
    monkeypatch.setattr(server, "_host_is_local", lambda: True)
    monkeypatch.setattr(server.time, "sleep", lambda s: None)


def use(server, monkeypatch, layout):
    monkeypatch.setattr(server, "_layout", lambda: layout)
    return layout


# --- scene copies ------------------------------------------------------------

def test_scene_copy_writes_and_reports_the_file(server, local, monkeypatch, tmp_path):
    layout = use(server, monkeypatch, WritingLayout())
    target = str(tmp_path / "copy.lws")
    out = reply(server.lw_save_scene_copy(target))["result"]
    assert layout.calls == ["SaveSceneCopy " + target]
    assert out["file"]["written"] is True and out["file"]["size"] > 0


def test_existing_file_is_refused_unless_overwrite(server, local, monkeypatch, tmp_path):
    layout = use(server, monkeypatch, WritingLayout())
    target = tmp_path / "copy.lws"
    target.write_bytes(b"old")
    assert "already exists" in reply(server.lw_save_scene_copy(str(target)))["error"]
    assert layout.calls == []
    out = reply(server.lw_save_scene_copy(str(target), overwrite=True))["result"]
    # the overwrite prompt is answered around the save, then switched off again
    assert layout.calls == ["AutoConfirm 1", "SaveSceneCopy " + str(target), "AutoConfirm 0"]
    assert out["file"]["written"] is True


def test_a_new_file_does_not_touch_autoconfirm(server, local, monkeypatch, tmp_path):
    layout = use(server, monkeypatch, WritingLayout())
    server.lw_save_scene_copy(str(tmp_path / "new.lws"), overwrite=True)
    assert not any(c.startswith("AutoConfirm") for c in layout.calls)


def test_a_save_that_wrote_nothing_warns_about_a_dialog(server, local, monkeypatch, tmp_path):
    use(server, monkeypatch, WritingLayout(silent=True))
    out = reply(server.lw_save_scene_copy(str(tmp_path / "copy.lws")))["result"]
    assert out["file"]["written"] is False and "dialog" in out["file"]["warning"]


@pytest.mark.parametrize("name", ["", "   ", "relative.lws"])
def test_bad_filenames_are_refused(server, local, monkeypatch, name):
    layout = use(server, monkeypatch, WritingLayout())
    assert "error" in reply(server.lw_save_scene_copy(name))
    assert layout.calls == []


def test_a_missing_folder_is_refused(server, local, monkeypatch, tmp_path):
    layout = use(server, monkeypatch, WritingLayout())
    assert "folder does not exist" in reply(server.lw_save_scene_copy(str(tmp_path / "nope" / "a.lws")))["error"]
    assert layout.calls == []


def test_a_remote_host_sends_without_checking_the_disk(server, monkeypatch):
    layout = use(server, monkeypatch, WritingLayout(silent=True))
    monkeypatch.setattr(server, "_host_is_local", lambda: False)
    monkeypatch.setattr(server.time, "sleep", lambda s: None)
    out = reply(server.lw_save_scene_copy("C:\\Scenes\\a.lws"))["result"]
    assert layout.calls == ["SaveSceneCopy C:\\Scenes\\a.lws"] and out["file"]["checked"] is False


def test_legacy_versions_map_to_their_commands(server, local, monkeypatch, tmp_path):
    layout = use(server, monkeypatch, WritingLayout())
    server.lw_save_scene_legacy(str(tmp_path / "a.lws"), "4.0")
    server.lw_save_scene_legacy(str(tmp_path / "b.lws"), "9.5")
    assert layout.calls == ["SaveLWSC_4_0 " + str(tmp_path / "a.lws"), "SaveLWSC_9_5 " + str(tmp_path / "b.lws")]
    assert "error" in reply(server.lw_save_scene_legacy(str(tmp_path / "c.lws"), "7.0"))


# --- save and revert ---------------------------------------------------------

def test_save_scene_needs_a_named_scene(server, local, monkeypatch, fake_query):
    layout = use(server, monkeypatch, WritingLayout())
    fake_query.replies["get_scene_info"] = {"result": {"filename": "(unnamed)", "items": []}}
    assert "lw_save_scene_as" in reply(server.lw_save_scene())["error"]
    assert layout.calls == []


def test_save_scene_answers_the_overwrite_prompt(server, local, monkeypatch, fake_query, tmp_path):
    target = tmp_path / "scene.lws"
    target.write_bytes(b"old")
    os.utime(str(target), (1000, 1000))
    layout = use(server, monkeypatch, WritingLayout(scene_file=str(target)))
    fake_query.replies["get_scene_info"] = {"result": {"filename": str(target), "items": ["Light"]}}
    out = reply(server.lw_save_scene())["result"]
    assert layout.calls == ["AutoConfirm 1", "SaveScene", "AutoConfirm 0"] and out["file"]["written"] is True


def test_revert_needs_confirm_a_named_scene_and_a_scene_inside_the_content_path(server, local, monkeypatch,
                                                                                fake_query, tmp_path):
    layout = use(server, monkeypatch, WritingLayout())
    assert "confirm" in reply(server.lw_revert_scene())["error"]
    fake_query.replies["get_scene_info"] = {"result": {"filename": "(unnamed)", "items": []}}
    assert "no file" in reply(server.lw_revert_scene(confirm=True))["error"]
    inside = tmp_path / "proj" / "scene.lws"
    fake_query.replies["get_scene_info"] = {"result": {"filename": str(inside), "items": ["A", "B"]}}
    fake_query.replies["get_content_directories"] = {"result": {"directories": {"Content": str(tmp_path / "other")}}}
    assert "Content Directory" in reply(server.lw_revert_scene(confirm=True))["error"]
    assert layout.calls == []
    fake_query.replies["get_content_directories"] = {"result": {"directories": {"Content": str(tmp_path / "proj")}}}
    fake_query.replies["get_scene_info"] = [{"result": {"filename": str(inside), "items": ["A", "B"]}},
                                            {"result": {"filename": str(inside), "items": ["A"]}}]
    out = reply(server.lw_revert_scene(confirm=True))["result"]
    assert layout.calls == ["RevertScene"] and out["items_before"] == ["A", "B"] and out["items_after"] == ["A"]


# --- object exports ----------------------------------------------------------

@pytest.fixture
def box(fake_query):
    fake_query.replies["ids"] = {"box": "10000002"}
    fake_query.replies["get_object_properties"] = {"result": {"name": "box"}}
    return fake_query


@pytest.mark.parametrize("fmt, command, with_id", [
    ("lwo_copy", "SaveObjectCopy", False), ("lwo2", "ExportLWO2", False),
    ("lwo_transformed", "SaveTransformed", False), ("obj", "SaveWavefrontObj", True),
    ("obj_transformed", "SaveTransformedWavefrontObj", True),
])
def test_each_format_sends_its_command_and_checks_the_header(server, local, monkeypatch, box, tmp_path,
                                                             fmt, command, with_id):
    layout = use(server, monkeypatch, WritingLayout())
    target = str(tmp_path / "out.file")
    out = reply(server.lw_export_object("box", target, format=fmt))["result"]
    expected = ["SelectItem 10000002", ("%s 10000002 %s" if with_id else "%s%s") % (command, target) if with_id
                else command + " " + target]
    assert layout.calls == expected
    assert out["file"]["written"] is True and out["file"]["header_ok"] is True


def test_obj_paths_with_spaces_are_refused_but_lwo_paths_are_not(server, local, monkeypatch, box, tmp_path):
    layout = use(server, monkeypatch, WritingLayout())
    folder = tmp_path / "my folder"
    folder.mkdir()
    assert "spaces" in reply(server.lw_export_object("box", str(folder / "a.obj"), format="obj"))["error"]
    assert layout.calls == []
    out = reply(server.lw_export_object("box", str(folder / "a.lwo"), format="lwo2"))["result"]
    assert out["file"]["written"] is True


def test_export_refuses_overwrite_ids_non_objects_and_unknown_formats(server, local, monkeypatch, box, tmp_path):
    layout = use(server, monkeypatch, WritingLayout())
    existing = tmp_path / "a.lwo"
    existing.write_bytes(b"old")
    assert "already exists" in reply(server.lw_export_object("box", str(existing)))["error"]
    assert "ID" in reply(server.lw_export_object("10000002", str(tmp_path / "b.lwo")))["error"]
    assert "format" in reply(server.lw_export_object("box", str(tmp_path / "b.lwo"), format="frozen_lwo"))["error"]
    box.replies["ids"] = {"box": "20000001"}          # a light's id
    assert "not an object" in reply(server.lw_export_object("box", str(tmp_path / "b.lwo")))["error"]
    box.replies["ids"] = {}
    assert "could not resolve" in reply(server.lw_export_object("box", str(tmp_path / "b.lwo")))["error"]
    assert layout.calls == []


def test_a_wrong_header_is_reported(server, local, monkeypatch, box, tmp_path):
    use(server, monkeypatch, WritingLayout())
    WritingLayout.WRITERS["ExportLWO2"] = b"junk"
    try:
        out = reply(server.lw_export_object("box", str(tmp_path / "x.lwo"), format="lwo2"))["result"]
    finally:
        WritingLayout.WRITERS["ExportLWO2"] = b"FORM\0\0\0\0LWO2"
    assert out["file"]["header_ok"] is False


# --- OBJ options ---------------------------------------------------------------

def test_obj_scale_and_toggles(server, fake_layout):
    assert reply(server.lw_set_obj_export_scale(2))["result"] == "sent OBJExportScale 2"
    assert "error" in reply(server.lw_set_obj_export_scale(0))
    assert "error" in reply(server.lw_set_obj_export_scale("big"))
    server.lw_toggle_obj_export_option("write_normals")
    server.lw_toggle_obj_export_option("MERGE_POINTS")
    assert fake_layout.calls == ["OBJExportScale 2", "OBJWriteNormals", "OBJMergePoints"]
    assert "error" in reply(server.lw_toggle_obj_export_option("make_coffee"))


# --- paths are judged the same on any host OS -----------------------------------------
# Layout's paths are Windows or POSIX paths whatever this server runs on (LightWave
# also has a macOS version). posixpath stands in for a non-Windows host here.

@pytest.fixture
def linux_host(server, monkeypatch):
    shim = types.SimpleNamespace(**{name: getattr(os, name) for name in dir(os)})
    shim.path = posixpath                     # only the server's view of os changes
    monkeypatch.setattr(server, "os", shim)
    monkeypatch.setattr(server, "_host_is_local", lambda: False)


@pytest.mark.parametrize("path", ["C:\\Scenes\\a.lws", "c:/scenes/a.lws", "\\\\server\\share\\a.lws", "/home/me/a.lws"])
def test_absolute_paths_of_either_flavour_are_accepted(server, linux_host, path):
    assert server._is_abs_path(path)
    assert server._file_target_error(path, False) is None


@pytest.mark.parametrize("path", ["a.lws", "scenes\\a.lws", "../a.lws"])
def test_relative_paths_are_refused_on_any_host(server, linux_host, path):
    assert "absolute" in server._file_target_error(path, False)


def test_windows_paths_sent_from_a_linux_host_reach_layout_unchanged(server, linux_host, fake_layout):
    out = reply(server.lw_save_scene_copy("C:\\Scenes\\a.lws"))["result"]
    assert fake_layout.calls == ["SaveSceneCopy C:\\Scenes\\a.lws"] and out["file"]["checked"] is False


@pytest.mark.parametrize("path, root, inside", [
    ("C:\\Proj\\Scenes\\a.lws", "C:\\Proj", True),
    ("c:/proj/scenes/a.lws", "C:\\Proj\\", True),
    ("C:\\Projects\\a.lws", "C:\\Proj", False),          # a sibling that shares a prefix
    ("D:\\Proj\\a.lws", "C:\\Proj", False),
    ("/work/proj/a.lws", "/work/proj", True),
    ("/work/project/a.lws", "/work/proj", False),
])
def test_path_inside_follows_the_flavour_of_the_paths(server, linux_host, path, root, inside):
    assert server._path_inside(path, root) is inside
