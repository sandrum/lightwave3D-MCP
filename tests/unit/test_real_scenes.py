"""What a real scene showed (PLAN.md "Trial on real scenes"): items that share a name,
"not found" answers, scene loading that would have stopped at a window, surface names."""
import json
import os
import struct

import pytest

import lw_mcp_lwo
import lw_mcp_scenefile as scenefile
import lw_mcp_snapshot as snapshot

FULL = "LWSC\n8\nLoadObjectLayer 1 10000000 %s\nAddLight 20000000\nLightName Light\nAddCamera 30000000\nCameraName Camera\n"


def reply(text):
    return json.loads(text)


def test_shared_names_are_numbered_as_layout_shows_them():
    assert snapshot.numbered(["Light", "Sun", "Light"]) == ["Light (1)", "Sun", "Light (2)"]
    lines = []
    for number, size in enumerate((100, 200, 300)):
        lines += ["AddCamera 3000000%d" % number, "CameraName %s" % ("Top" if number == 1 else "Camera"),
                  "FrameSize %d 50" % size]
    assert [(c["name"], c["width"]) for c in snapshot._cameras(lines)] == [
        ("Camera (1)", 100), ("Top", 200), ("Camera (2)", 300)]


def test_a_flare_is_read_from_the_right_light(server):
    text = "".join("AddLight 2000000%d\nLightName Light\nFlareIntensity 0.%d\n" % (n, n) for n in (1, 2))
    assert server._flare_block(text, "Light (2)") == ["LightName Light", "FlareIntensity 0.2"]
    assert server._flare_block(text, "Light") is None


@pytest.mark.parametrize("error, names", [
    ("light not found: Light", ["Key"]), ("item not found: Box", ["Null", "Key"])])
def test_not_found_lists_what_there_is(server, monkeypatch, error, names):
    rows = [{"name": "Null", "type": "OBJECT"}, {"name": "Key", "type": "LIGHT"}]
    monkeypatch.setattr(server, "_content_record", lambda: None)
    monkeypatch.setattr(server, "_ask_ring", lambda command, *rest: {"result": (
        {"items": rows} if command == "get_hierarchy" else {"error": error})})
    assert server._query("get_light_info", "Light") == {"result": {"error": error, "available": names}}


def test_a_long_list_of_names_is_cut_and_other_answers_stay(server, monkeypatch):
    rows = [{"name": "n%d" % n, "type": "OBJECT"} for n in range(60)]
    monkeypatch.setattr(server, "_ask_ring", lambda command, *rest: {"result": {"items": rows}})
    found = server._with_known_names({"result": {"error": "object not found: x"}})["result"]["available"]
    assert len(found) == 41 and found[-1] == "... 20 more"
    for answer in ({"error": "timed out"}, {"result": "pong"}, {"result": {"error": "node not found: x"}}):
        assert server._with_known_names(dict(answer)) == answer
    assert "lw_list_surfaces" in server._with_known_names(
        {"result": {"error": "surface not found: x"}})["result"]["error"]


@pytest.fixture
def lw(server, monkeypatch, tmp_path):
    """Loads recorded, nothing sent; `content` is the Content Directory."""
    class State:
        content, loads = str(tmp_path / "elsewhere"), []
    state = State()
    state.loads = []
    monkeypatch.setattr(server, "_host_is_local", lambda: True)
    monkeypatch.setattr(server, "_content_directory", lambda: state.content)
    monkeypatch.setattr(server, "_scene_items", lambda: ["body", "Light", "Camera"])
    monkeypatch.setattr(server, "_load_edited_scene",
                        lambda path, folder, keep, seconds: state.loads.append((folder, keep)))
    (tmp_path / "Objects").mkdir()
    (tmp_path / "Scenes").mkdir()
    (tmp_path / "Objects" / "body.lwo").write_bytes(b"x")
    return state


def scene(tmp_path, name, version=8):
    path = tmp_path / "Scenes" / "a.lws"
    path.write_text((FULL % name).replace("LWSC\n8", "LWSC\n%d" % version))
    return str(path)


def test_a_scene_with_full_paths_keeps_the_content_directory(server, lw, tmp_path):
    path = scene(tmp_path, tmp_path / "Objects" / "body.lwo")
    assert reply(server.lw_load_scene(path))["result"] == {
        "loaded": path, "items": ["body", "Light", "Camera"]}
    assert lw.loads == [(str(tmp_path), False)]


def test_a_project_folder_is_named_and_switched_to_only_when_asked(server, lw, tmp_path):
    path = scene(tmp_path, "Objects/body.lwo")
    error = reply(server.lw_load_scene(path))["error"]
    assert str(tmp_path) in error and "change_content_directory" in error and lw.loads == []
    assert "result" in reply(server.lw_load_scene(path, change_content_directory=True))
    lw.content = str(tmp_path)
    assert "result" in reply(server.lw_load_scene(path))
    assert lw.loads == [(str(tmp_path), True)] * 2


@pytest.mark.parametrize("name", ["Objects/gone.lwo", "C:/nowhere/gone.lwo"])
def test_missing_files_are_listed_and_nothing_is_loaded(server, lw, tmp_path, name):
    error = reply(server.lw_load_scene(scene(tmp_path, name), change_content_directory=True))["error"]
    assert "missing" in error and name in error and lw.loads == []


def test_files_found_only_through_a_folder_the_scene_is_not_in(server, lw, tmp_path):
    other = tmp_path / "elsewhere"
    (other / "Things").mkdir(parents=True)
    (other / "Things" / "b.lwo").write_bytes(b"x")
    error = reply(server.lw_load_scene(scene(tmp_path, "Things/b.lwo")))["error"]
    assert str(other) in error and "would not find" in error and lw.loads == []


def test_a_scene_outside_a_scenes_folder_is_told_what_lightwave_would_do(server, lw, tmp_path):
    (tmp_path / "shots").mkdir()
    path = tmp_path / "shots" / "a.lws"
    path.write_text(FULL % "Objects/body.lwo")
    for lw.content in (str(tmp_path), str(tmp_path / "elsewhere")):
        error = reply(server.lw_load_scene(str(path), change_content_directory=True))["error"]
        assert str(tmp_path / "shots") in error and "folder named Scenes" in error and lw.loads == []


@pytest.mark.parametrize("scene_file, folder", [
    ("C:/p/Scenes/a.lws", "C:/p"), ("C:/p/scenes/shots/a.lws", "C:/p"), ("C:/p/other/a.lws", "C:/p/other"),
    ("C:/p/Scenes/x/Scenes/a.lws", "C:/p/Scenes/x"), ("C:/a.lws", "C:/")])
def test_the_folder_lightwave_switches_to(scene_file, folder):
    assert scenefile.project_of(scene_file) == os.path.normpath(folder)


def test_an_older_scene_needs_someone_at_the_screen(server, lw, tmp_path):
    path = scene(tmp_path, "Objects/body.lwo", version=5)
    assert "attended" in reply(server.lw_load_scene(path))["error"] and lw.loads == []


def test_an_attended_load_waits_for_the_scene(server, lw, fake_layout, fake_query, tmp_path, monkeypatch):
    monkeypatch.setattr(server.time, "sleep", lambda seconds: None)
    path = scene(tmp_path, "Objects/gone.lwo", version=5)
    fake_query.replies["get_scene_info"] = [
        {"result": {"filename": ""}}, {"result": {"filename": path, "items": ["body"]}}]
    lw.content = str(tmp_path)
    assert reply(server.lw_load_scene(path, attended=True))["result"] == {"loaded": path, "items": ["body"]}
    fake_query.replies["get_scene_info"] = {"result": {"filename": ""}}
    assert "window" in reply(server.lw_load_scene(path, attended=True, timeout_seconds=0))["error"]
    assert lw.loads == []


@pytest.mark.parametrize("relative", [True, False])
def test_an_attended_load_uses_the_scenes_project(server, lw, fake_layout, fake_query, tmp_path, monkeypatch, relative):
    monkeypatch.setattr(server.time, "sleep", lambda seconds: None)
    titles = iter([["File Not Found"], ["Loading Scene"]])
    monkeypatch.setattr(server.lw_mcp_fx, "window_titles", lambda: next(titles, []))
    path = scene(tmp_path, "Objects/gone.lwo" if relative else "C:/nowhere/gone.lwo")
    fake_query.replies["get_scene_info"] = {"result": {"filename": path, "items": ["gone"]}}
    result = reply(server.lw_load_scene(path, attended=True))["result"]
    assert next(titles, None) is None                       # waited for both windows
    sent = [str(call) for call in fake_layout.calls]
    at = [n for n, call in enumerate(sent) if "ContentDirectory" in call]
    assert at[0] < next(n for n, call in enumerate(sent) if "LoadScene" in call)
    assert ("content_directory" in result) == relative and len(at) == (1 if relative else 2)


def test_an_attended_load_names_the_safe_copy_lightwave_opened(server, lw, fake_layout, fake_query, tmp_path, monkeypatch):
    monkeypatch.setattr(server.time, "sleep", lambda seconds: None)
    path = scene(tmp_path, "Objects/body.lwo", version=5)
    (tmp_path / "copy").mkdir()
    old, copy = tmp_path / "old.lws", tmp_path / "copy" / "a.lws"
    for file in (old, copy):
        file.write_text("LWSC\n8\n")
    fake_query.replies["get_scene_info"] = [
        {"result": {"filename": str(old)}}, {"result": {"filename": str(old)}},
        {"result": {"filename": str(copy), "items": ["body"]}}]
    result = reply(server.lw_load_scene(path, attended=True))["result"]
    assert result["loaded"] == str(copy) and "instead" in result["warning"]


@pytest.mark.parametrize("version, sent", [(3, False), (5, False), (8, True)])
def test_saving_over_an_older_scene_needs_leave(server, fake_layout, fake_query, tmp_path, monkeypatch, version, sent):
    monkeypatch.setattr(server.time, "sleep", lambda seconds: None)
    path = scene_file(tmp_path, version)
    fake_query.replies["get_scene_info"] = {"result": {"filename": path}}
    monkeypatch.setattr(server, "_write_file", lambda path, overwrite, action: fake_layout.calls.append("saved") or {})
    answer = reply(server.lw_save_scene())
    assert ("result" in answer) == sent == ("saved" in fake_layout.calls)
    assert sent or "replace_older" in answer["error"]
    assert "result" in reply(server.lw_save_scene(replace_older=True))


def scene_file(tmp_path, version):
    path = tmp_path / "mine.lws"
    path.write_text("LWSC\n%d\n\nAddLight 20000000\n" % version)
    return str(path)


def surfaces(path, *names):
    body = b"LWO3"
    for name in names:
        data = name.encode() + (b"\0" if len(name) % 2 else b"\0\0")
        body += lw_mcp_lwo._chunk(b"FORM", b"SURF    " + struct.pack(">I", len(data)) + data)
    path.write_bytes(b"FORM" + struct.pack(">I", len(body)) + body)


def test_surfaces_are_listed_per_object(server, lw, fake_query, tmp_path, monkeypatch):
    lw.content = str(tmp_path)
    surfaces(tmp_path / "Objects" / "body.lwo", "Skin", "Glass")
    surfaces(tmp_path / "Objects" / "two.lwo", "Glass")
    text = "".join("LoadObjectLayer 1 1000000%d Objects/%s.lwo\n" % pair
                   for pair in enumerate(("body", "two", "gone")))
    monkeypatch.setattr(server, "_scene_text", lambda: (text, None))
    result = reply(server.lw_list_surfaces())["result"]
    assert [row["surfaces"] for row in result["objects"]] == [["Skin", "Glass"], ["Glass"], None]
    assert result["objects"][2]["note"] == "file not found"
    assert result["also_in"] == {"Glass": ["Objects/body.lwo", "Objects/two.lwo"]}


def test_a_scene_that_changes_the_folder_for_good(server, fake_layout, monkeypatch):
    monkeypatch.setattr(server.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(server, "_content_directory", lambda: "C:/old")
    monkeypatch.setattr(server, "_query", lambda *a, **k: {"result": {"filename": "C:/new/Scenes/a.lws"}})
    assert server._load_edited_scene("C:/new/Scenes/a.lws", "C:/new", True) is None
    sent = [str(call) for call in fake_layout.calls if "ContentDirectory" in str(call)]
    assert len(sent) == 2 and not any("C:/old" in call for call in sent)


@pytest.mark.parametrize("codes, warned", [([3, 3, 0], ["rotation H (ik)", "rotation P (ik)"]), ([0, 0, 0], None)])
def test_a_key_on_a_driven_channel_is_pointed_out(server, fake_layout, fake_query, monkeypatch, codes, warned):
    monkeypatch.setattr(server.time, "sleep", lambda seconds: None)
    names = {0: "keyframes", 3: "ik"}
    part = {"controller_codes": [0, 0, 0], "controller": ["keyframes"] * 3}
    fake_query.replies.update(ids={"Bone (13)": "400C0002"}, get_scene_timing={"result": {"fps": 30.0}},
                              get_motion_options={"result": {
                                  "position": dict(part, controller=["ik"] * 3), "scale": part,
                                  "rotation": {"controller_codes": codes, "controller": [names[c] for c in codes]}}})
    answer = reply(server.lw_set_keyframe("Bone (13)", 30, rotation=[0, 40, 0]))
    assert "keyframed" in answer["result"]
    if warned:
        assert ", ".join(warned) in answer["warning"] and "position" not in answer["warning"]
    else:
        assert "warning" not in answer


def test_particles_of_a_light_name_the_light(server, fake_layout, fake_query, monkeypatch):
    fake_query.replies["ids"] = {"Key": "20000000"}
    monkeypatch.setattr(server, "_read_particles", lambda item_id, limit: (None, "object not found: " + item_id))
    assert reply(server.lw_get_particles("Key"))["error"] == "Key is not an object"


@pytest.mark.parametrize("text, wanted", [
    ("10000000", True), ("1000001a", True), ("400C0002", True), ("box", False), ("5", False),
    ("1000001", False), ("9000001a", False), ("1000001a ", False)])
def test_ids_are_hexadecimal(server, text, wanted):
    assert server._is_id(text) is wanted


def test_the_eleventh_object_can_be_given_by_id(server, fake_layout, fake_query):
    assert server._resolve_item_id("1000000a")[0] == "1000000a"
    assert fake_query.asked == []


class Loading:
    """Layout during a load: the new name is there at once, the items come one by one."""

    def __init__(self, path, counts, titles):
        self.path, self.counts, self.titles, self.asked = path, list(counts), list(titles), 0

    def query(self, command, arg="", timeout=5.0):
        self.asked += 1
        count = self.counts.pop(0) if len(self.counts) > 1 else self.counts[0]
        return {"result": {"filename": self.path, "items": ["x"] * count}}

    def window_titles(self):
        return [self.titles.pop(0)] if self.titles else []


@pytest.fixture
def loading(server, monkeypatch, tmp_path):
    path = str(tmp_path / "a.lws")
    with open(path, "w") as handle:
        handle.write(FULL % "a.lwo")                       # three items
    monkeypatch.setattr(server.time, "sleep", lambda seconds: None)

    def start(counts, titles=()):
        layout = Loading(path, counts, titles)
        monkeypatch.setattr(server, "_query", layout.query)
        monkeypatch.setattr(server.lw_mcp_fx, "window_titles", layout.window_titles)
        return layout, server._wait_until_loaded(path, 5)
    return start


def test_a_load_is_over_when_every_item_is_there(loading):
    layout, why = loading([1, 2, 3])
    assert why is None and layout.asked == 3


def test_the_loading_window_is_waited_out_however_long(loading):
    layout, why = loading([3], ["Loading Scene"] * 200)
    assert why is None and layout.asked == 1


def test_a_scene_that_stays_short_of_items_counts_as_loaded(loading):
    layout, why = loading([1, 2])
    assert why is None and layout.asked == 4


def test_a_question_during_the_load_is_reported(loading):
    _, why = loading([1], ["Loading Scene", "File Not Found"])
    assert "File Not Found" in why and "No to All" in why


def test_a_load_that_never_starts(server, loading):
    layout, why = loading([3], [])
    assert why is None
    layout.path = "C:/other.lws"
    assert "did not load" in server._wait_until_loaded("C:/gone.lws", 3)


def test_udim_pictures_count_as_pictures():
    name = b"Textures/neck.1001.png\0\0"
    clip = b"CLIP    " + b"\0\0\0\4\0\0\0\1" + lw_mcp_lwo._chunk(
        b"FORM", b"\0\0\0\x20" + b"UDIM    " + struct.pack(">I", len(name)) + name)
    body = b"LWO3" + lw_mcp_lwo._chunk(b"FORM", clip)
    assert scenefile.pictures(b"FORM" + struct.pack(">I", len(body)) + body) == ["Textures/neck.1001.png"]


def test_relative_names():
    assert scenefile.is_relative("Objects/a.lwo")
    assert not any(scenefile.is_relative(name) for name in ("C:a/b.lwo", "C:/a.lwo", "/a.lwo", "\\\\pc\\a"))
