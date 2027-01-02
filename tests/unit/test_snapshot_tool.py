"""lw_snapshot (PLAN.md "Snapshot"): the scene rewrite that keeps a render from
writing anywhere but its temporary folder, and the tool's flow with Layout and
the renderer replaced."""
import asyncio
import base64
import json
import os
import struct
import subprocess

import pytest

import lw_mcp_snapshot as snapshot

PNG = b"\x89PNG fake picture"


def mesh(count, layer=0, height=0.0, surfaces=()):
    """An object file with `count` points and [(surface name, settings)]."""
    points = b"".join(struct.pack(">fff", n, height, 0) for n in range(count))
    parts = [(b"LAYR", struct.pack(">HH", layer, 0) + b"\0" * 14), (b"PNTS", points)]
    for name, settings in surfaces:
        name = name.encode() + (b"\0" if len(name) % 2 else b"\0\0")
        parts.append((b"FORM", b"SURF    " + struct.pack(">I", len(name)) + name + settings))
    body = b"LWO3"
    for tag, data in parts:
        body += tag + struct.pack(">I", len(data)) + data + b"\0" * (len(data) % 2)
    return b"FORM" + struct.pack(">I", len(body)) + body


def buffer(name, fmt, path, filename, flags):
    return ["    { List", '      "%s"' % name, '      ""', '      "%s"' % fmt, '      ""',
            '      "%s"' % path, '      "%s"' % filename, "      %d" % flags, "      3", "    }"]


def camera(number, name, width, height):
    return ["AddCamera 3000000%d" % number, "CameraName %s" % name,
            "ResolutionMultiplier 0.5", "FrameSize %d %d" % (width, height)]


SCENE = "\n".join(
    ["LWSC", "5", "CurrentFrame 12",
     "Plugin MasterHandler 1 LW_MCP_Ring4", "ring settings", "EndPlugin",
     "Plugin MasterHandler 2 .DynamicsMaster", "dynamics", "EndPlugin",
     "BufferList", "{ BufferList", "  { Group", '    "root"']
    + buffer("Final_Render", "LW_TGA(.tga)", "D:/project/renders", "beauty", 8 | 4 | 32)
    + buffer("Alpha", "LW_PNG24(.png)", "D:/project/alpha", "a", 3)
    + ["  }", "}",
       "LoadObjectLayer 1 10000000 Objects/two words.lwo",
       "LoadObjectLayer 2 10000001 Objects/two words.lwo",
       "LoadObjectLayer 1 10000002 C:elsewhere/box.lwo"]
    + camera(0, "Camera", 1920, 1080) + camera(1, "Top view", 400, 400)
    + ["CurrentCamera 0", "RadiosityCacheFilePath D:/project/rad.cache",
       "VertCacheDir D:/project/VertCache", "SaveRGB 1",
       "SaveRGBImagesPrefix D:/project/old_", "SaveAlpha 1",
       "SaveAnimationName D:/project/movie.avi", "MultiLayerEnabled 1", ""])


def test_a_draft_leaves_out_radiosity_and_most_samples():
    text = "MinimumSamples 24\nMaximumSamples 36\nMinimumSamples 1\nMaximumSamples 2\nRadiosityEnable0 1\nRadiosityType 1\n"
    assert snapshot.draft(text) == (
        "MinimumSamples 1\nMaximumSamples 4\nMinimumSamples 1\nMaximumSamples 2\nRadiosityEnable0 0\nRadiosityType 1\n")


def edit(**kwargs):
    text, info, why = snapshot.edit_scene(kwargs.pop("text", SCENE), "C:\\tmp\\out",
                                          kwargs.pop("width", 480), **kwargs)
    assert why is None, why
    return text.split("\n"), info


def test_nothing_is_written_outside_the_temporary_folder():
    lines, _ = edit()
    assert not [line for line in lines if "D:/project" in line]
    for wanted in ("SaveRGB 0", "SaveAlpha 0", "MultiLayerEnabled 0",
                   "RadiosityCacheFilePath C:/tmp/out/radiosity.cache",
                   "VertCacheDir C:/tmp/out"):
        assert wanted in lines


def test_only_the_final_render_is_saved_as_png():
    lines, _ = edit()
    final = lines.index('      "Final_Render"')
    assert lines[final + 2] == '      "LW_PNG24(.png)"'
    assert lines[final + 4:final + 7] == ['      "C:/tmp/out"', '      "snap_%###%"',
                                          "      35"]     # render, save, adaptive
    alpha = lines.index('      "Alpha"')
    assert lines[alpha + 6] == "      1"                  # still rendered, not saved


def test_the_picture_takes_the_cameras_shape():
    lines, info = edit(width=320)
    assert info == {"camera": "Camera", "width": 320, "height": 180, "current_frame": 12}
    assert "FrameSize 320 180" in lines and "FrameSize 320 320" in lines
    assert "ResolutionMultiplier 0.5" not in lines


def test_another_camera_by_name():
    lines, info = edit(camera="Top view", width=100)
    assert info["camera"] == "Top view" and info["height"] == 100
    assert "CurrentCamera 1" in lines


def test_the_connectors_own_plugins_stay_out():
    lines, _ = edit()
    assert "ring settings" not in lines and "dynamics" in lines


def test_objects_are_repointed_to_their_copies():
    assert snapshot.object_files(SCENE) == [("10000000", "Objects/two words.lwo"),
                                            ("10000002", "C:elsewhere/box.lwo")]
    lines, _ = edit(objects={"Objects/two words.lwo": "C:\\tmp\\0\\two words.lwo"})
    assert "LoadObjectLayer 1 10000000 C:/tmp/0/two words.lwo" in lines
    assert "LoadObjectLayer 2 10000001 C:/tmp/0/two words.lwo" in lines
    assert "LoadObjectLayer 1 10000002 C:elsewhere/box.lwo" in lines


@pytest.mark.parametrize("text,camera_name,why", [
    ("LWSC\n5\n", None, "Final_Render"),
    (SCENE, "nope", "Camera, Top view"),
])
def test_a_scene_that_cannot_be_used(text, camera_name, why):
    assert why in snapshot.edit_scene(text, "out", 480, camera_name)[2]


def test_the_renderer_and_config_can_be_named(tmp_path, monkeypatch):
    renderer, config = tmp_path / "lwsn.exe", tmp_path / "LW.CFG"
    for path in (renderer, config, tmp_path / "LWEXT2019.CFG"):
        path.write_text("x")
    monkeypatch.setenv("LW_MCP_LWSN", str(renderer))
    monkeypatch.setenv("LW_MCP_LWSN_CONFIG", str(config))
    assert snapshot.find_renderer() == (
        (str(renderer), str(config), [str(tmp_path / "LWEXT2019.CFG")]), None)
    monkeypatch.setenv("LW_MCP_LWSN_CONFIG", str(tmp_path / "none.CFG"))
    assert "LW_MCP_LWSN_CONFIG" in snapshot.find_renderer()[1]


@pytest.fixture
def flow(server, fake_query, monkeypatch, tmp_path):
    """Layout and the renderer replaced; records what each was asked to do."""
    config = tmp_path / "LW2019.CFG"
    config.write_text("user config")
    state = type("State", (), {"calls": [], "runs": [], "picture": True, "folders": []})()
    fake_query.replies.update({
        "get_content_directories": {"result": {"directories": {"Content": "D:/project"}}},
        "get_selection": {"result": {"selected": ["box", "floor"]}},
        "ids": {"box": "10000002", "floor": "10000000"}})

    class Layout:
        def __getattr__(self, name):
            return lambda *args: state.calls.append((name,) + args)

        def SaveObjectCopy(self, path):
            state.calls.append(("SaveObjectCopy", path))
            with open(path, "wb") as handle:
                handle.write(mesh(4))

    def write(path, overwrite, action):
        action(Layout())
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(SCENE)
        return {"written": True}

    def run(command, **kwargs):
        config_arg, scene = command[2][2:], command[4]
        with open(scene, encoding="utf-8") as handle:
            state.runs.append((command, handle.read(), config_arg, kwargs))
        state.folders.append(os.path.dirname(scene))
        if state.picture:
            with open(os.path.join(os.path.dirname(scene), "out", "snap_012.png"), "wb") as out:
                out.write(PNG)
        return subprocess.CompletedProcess(command, 0, b"Finished frame\nCan't find image x\n")

    monkeypatch.setattr(server, "_host_is_local", lambda: True)
    monkeypatch.setattr(server, "_layout", Layout)
    monkeypatch.setattr(server, "_write_file", write)
    monkeypatch.setattr(server.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(server.subprocess, "run", run)
    monkeypatch.setattr(snapshot, "find_renderer",
                        lambda: (("lwsn.exe", str(config), []), None))
    return state


def test_a_render_without_an_output_cannot_reach_the_users_folder(tmp_path):
    config, extra, folder = tmp_path / "LW.CFG", tmp_path / "LWEXT.CFG", tmp_path / "config"
    folder.mkdir()
    before = b"Golden 0\r\nOutputDirectory D:\\mine\\Renders\r\nContentDirectory D:\\mine\r\n"
    config.write_bytes(before)
    extra.write_bytes(b"plug-ins")
    copy = snapshot.copy_config(str(config), [str(extra)], str(folder), str(tmp_path / "out"))
    lines = open(copy, "rb").read().split(b"\r\n")
    assert [line for line in lines if line.startswith(b"OutputDirectory")] == [
        b"OutputDirectory " + str(tmp_path / "out").encode()]
    assert lines[0] == b"Golden 0" and b"ContentDirectory D:\\mine" in lines
    assert (folder / "LWEXT.CFG").read_bytes() == b"plug-ins"
    assert config.read_bytes() == before


def test_a_configuration_without_an_output_folder_gets_one(tmp_path):
    (tmp_path / "config").mkdir()
    (tmp_path / "LW.CFG").write_bytes(b"Golden 0\r\n")
    copy = snapshot.copy_config(str(tmp_path / "LW.CFG"), [], str(tmp_path / "config"), "C:/out")
    assert open(copy, "rb").read().count(b"OutputDirectory ") == 1


def test_the_picture_comes_back_with_what_it_shows(server, flow):
    result = asyncio.run(server.mcp.call_tool("lw_snapshot", {}))
    content = getattr(result, "content", result)
    text, image = content[0], content[1]
    info = json.loads(text.text)["result"]
    assert info["camera"] == "Camera" and info["frame"] == 12 and info["width"] == 480
    assert info["renderer_warnings"] == ["Can't find image x"]
    assert image.type == "image" and base64.b64decode(image.data) == PNG


def test_the_renderer_gets_copies_and_the_selection_is_put_back(server, flow):
    server.lw_snapshot(frame=30)
    command, scene, config_arg, kwargs = flow.runs[0]
    assert command[0] == "lwsn.exe" and command[3] == "-dD:/project"
    assert command[5:] == ["30", "30", "1"]
    assert os.path.basename(config_arg) == "LW2019.CFG"
    assert os.path.dirname(config_arg) != ""
    assert os.path.dirname(os.path.dirname(config_arg)) == flow.folders[0]
    assert kwargs["stdin"] == subprocess.DEVNULL
    assert "Objects/two words.lwo" not in scene and "two words.lwo" in scene
    copied = [call for call in flow.calls if call[0] == "SaveObjectCopy"]
    assert len(copied) == 2
    assert flow.calls[-2:] == [("SelectItem", "10000002"), ("AddToSelection", "10000000")]
    assert not os.path.exists(flow.folders[0])


@pytest.mark.parametrize("kwargs", [{"width": 4}, {"width": 100.5}, {"timeout_seconds": 1}])
def test_bad_arguments_send_nothing(server, flow, kwargs):
    assert "error" in json.loads(server.lw_snapshot(**kwargs))
    assert flow.calls == [] and flow.runs == []


def test_an_unknown_camera_saves_no_objects(server, flow):
    assert "no camera" in json.loads(server.lw_snapshot(camera="nope"))["error"]
    assert not [call for call in flow.calls if call[0] == "SaveObjectCopy"]


def test_a_camera_by_id(server, flow, monkeypatch):
    monkeypatch.setattr(server, "_shown_name", lambda name, kind: {
        "30000000": ("Camera", None)}.get(name, (None, "%s not found: %s" % (kind, name))))
    assert json.loads(server.lw_snapshot(camera="30000000")[0])["result"]["camera"] == "Camera"
    runs = len(flow.runs)
    assert json.loads(server.lw_snapshot(camera="30000009"))["error"] == "camera not found: 30000009"
    assert len(flow.runs) == runs


def test_no_picture_reports_the_renderers_output(server, flow):
    flow.picture = False
    out = json.loads(server.lw_snapshot())
    assert "no picture" in out["error"] and "Finished frame" in out["output"]


def test_a_slow_render_is_stopped(server, flow, monkeypatch):
    def run(command, **kwargs):
        raise subprocess.TimeoutExpired(command, kwargs["timeout"])

    monkeypatch.setattr(server.subprocess, "run", run)
    assert "longer than 9 seconds" in json.loads(server.lw_snapshot(timeout_seconds=9))["error"]


def test_only_some_objects_are_drawn():
    text = SCENE.replace("AddCamera 30000000", "AddNullObject 10000003 Null\nAddCamera 30000000")
    lines, _ = edit(text=text, only=["10000001"], objects={"Objects/two words.lwo": "C:/t/a.lwo"})
    inactive = [lines[n - 1] for n, line in enumerate(lines) if line == "ItemActive 0"]
    assert inactive == ["LoadObjectLayer 1 10000000 C:/t/a.lwo",
                        "LoadObjectLayer 1 10000002 C:elsewhere/box.lwo",
                        "AddNullObject 10000003 Null"]
    assert "ItemActive 0" not in edit(text=text)[0]


def test_a_snapshot_of_named_objects(server, flow):
    text, _ = server.lw_snapshot(only=["box"])
    assert json.loads(text)["result"]["only"] == ["box"]
    scene = flow.runs[0][1].split("\n")
    assert [n for n, line in enumerate(scene) if line == "ItemActive 0"] != []
    kept = next(n for n, line in enumerate(scene) if line.startswith("LoadObjectLayer 1 10000002"))
    assert scene[kept + 1] != "ItemActive 0"


@pytest.mark.parametrize("only", [[], ["nobody"], "box", [3]])
def test_unknown_objects_are_refused_before_rendering(server, flow, tmp_path, only, monkeypatch):
    monkeypatch.setattr(server, "_timing", lambda: {"fps": 30, "first_frame": 0, "last_frame": 9})
    assert "object" in json.loads(server.lw_snapshot(only=only))["error"]
    assert "object" in json.loads(server.lw_preview_animation(
        str(tmp_path / "p.html"), 0, 2, only=only))["error"]
    assert flow.runs == []
