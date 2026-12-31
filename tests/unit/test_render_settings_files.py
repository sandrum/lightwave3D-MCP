"""Render settings and buffer sets in files, and LightWave's render presets
(PLAN.md "Render settings files, presets and buffer sets")."""
import json
import struct

import pytest


def chunk(tag, data):
    return tag + struct.pack(">I", len(data)) + data + b"\0" * (len(data) & 1)


def preset(kind, tabs, data, name="", comment=""):
    body = b"PST_" + chunk(b"NAME", name.encode() + b"\0") + chunk(b"CMNT", comment.encode() + b"\0")
    body += chunk(b"POWN", b"Render Properties\0") + chunk(b"PSUB", kind.encode() + b"\0")
    body += chunk(b"PDAT", data)
    body += chunk(b"PARM", struct.pack(">I", len(tabs)) + b"".join(t.encode() + b"\0" for t in tabs))
    return b"FORM" + struct.pack(">I", len(body)) + body


TABS = {1: ["Render"], 2: ["Global Illumination"], 3: ["Render", "Global Illumination"]}


class Layout:
    """Enough of LightWave: settings and buffers that save to and load from files."""

    def __init__(self, shelf):
        self.sent, self.shelf, self.panel_used, self.dead = [], shelf, True, False
        self.values = {1: b"render-A", 2: b"gi-A"}
        self.buffers = b"Alpha\0"

    def _data(self, flags):
        return b"|".join(self.values[bit] for bit in (1, 2) if flags & bit)

    def _send_command(self, name, args=()):
        self.sent.append(name)
        if name == "RenderProperties":
            self.panel_used = True
        if self.dead or not self.panel_used and name.startswith("SaveRender"):
            return
        if name == "SaveRenderSettings":
            path, flags = args[0], int(args[1])
            assert path[0] == path[-1] == '"'
            with open(path[1:-1], "wb") as handle:
                handle.write(preset("Render Settings Preset", TABS[flags], self._data(flags)))
        elif name == "SaveRenderPreset":
            target = self.shelf / "Render Settings Preset" / "WorkSpace"
            target.mkdir(parents=True, exist_ok=True)
            (target / ("p%d" % len(self.sent))).write_bytes(preset(
                "Render Settings Preset", TABS[args[0]], self._data(args[0]),
                args[1].strip('"'), args[2].strip('"')))
        elif name == "SaveBufferSet":
            assert '"' not in args[0]
            with open(args[0], "wb") as handle:
                handle.write(preset("Buffer Preset", [], self.buffers))
        elif name == "LoadRenderSettings":
            data = open(args[0], "rb").read()
            for bit, word in ((1, b"render-"), (2, b"gi-")):
                if word in data:
                    self.values[bit] = word + data[data.index(word) + len(word):][:1]


@pytest.fixture
def lw(server, monkeypatch, tmp_path):
    layout = Layout(tmp_path / "shelf")
    monkeypatch.setattr(server, "_layout", lambda: layout)
    monkeypatch.setattr(server.time, "sleep", lambda seconds: None)
    monkeypatch.setattr(server, "_host_is_local", lambda: True)
    monkeypatch.setattr(server, "_preset_shelf", lambda: str(layout.shelf))
    monkeypatch.setattr(server.lw_mcp_fx, "window_titles", lambda: [])
    return layout


def result(reply):
    return json.loads(reply)["result"]


def error(reply):
    return json.loads(reply)["error"]


@pytest.mark.parametrize("what, tabs", [("render_and_gi", TABS[3]), ("render", TABS[1]),
                                        ("global_illumination", TABS[2])])
def test_settings_are_saved(server, lw, tmp_path, what, tabs):
    out = result(server.lw_save_render_settings(str(tmp_path / "a b"), what))
    assert (out["kind"], out["tabs"]) == ("render_settings", tabs)
    assert lw.sent == ["SaveRenderSettings"]


def test_loading_puts_back_only_what_the_file_covers(server, lw, tmp_path):
    path = str(tmp_path / "gi")
    server.lw_save_render_settings(path, "global_illumination")
    lw.values = {1: b"render-B", 2: b"gi-B"}
    out = result(server.lw_load_render_settings(path))
    assert (out["changed"], out["verified"]) == (True, True)
    assert lw.values == {1: b"render-B", 2: b"gi-A"}


def test_a_load_that_did_nothing_is_not_verified(server, lw, tmp_path):
    path = tmp_path / "x"
    path.write_bytes(preset("Render Settings Preset", TABS[1], b"other"))
    out = result(server.lw_load_render_settings(str(path)))
    assert (out["changed"], out["verified"]) == (False, False)


def test_buffers_added_since_are_named(server, lw, tmp_path, fake_query):
    path = str(tmp_path / "buffers")
    server.lw_save_render_settings(path, "buffers")
    lw.buffers += b"mine\0"
    fake_query.replies["get_render_outputs"] = {"result": {"buffers": [{"name": "Alpha"}, {"name": "mine"}]}}
    out = result(server.lw_load_render_settings(path))
    assert out["verified"] is None and out["extra_buffers"] == ["mine"]


def test_the_panel_is_opened_once_if_the_save_is_ignored(server, lw, tmp_path):
    lw.panel_used = False
    result(server.lw_save_render_settings(str(tmp_path / "a")))
    assert lw.sent == ["SaveRenderSettings", "RenderProperties", "SaveRenderSettings", "RenderProperties"]


def test_nothing_is_loaded_when_the_check_file_cannot_be_written(server, lw, tmp_path):
    path = str(tmp_path / "a")
    server.lw_save_render_settings(path)
    lw.dead = True
    assert "nothing was loaded" in error(server.lw_load_render_settings(path))
    assert "LoadRenderSettings" not in lw.sent


def test_files_are_not_replaced_unasked(server, lw, tmp_path):
    path = tmp_path / "a"
    path.write_text("my notes")
    assert "already exists" in error(server.lw_save_render_settings(str(path)))
    assert "isn't a render settings file" in error(server.lw_save_render_settings(str(path), overwrite=True))
    assert path.read_text() == "my notes" and lw.sent == []


def test_presets_are_saved_listed_and_loaded_by_name(server, lw):
    out = result(server.lw_save_render_preset("night look", "render", "dark"))
    assert (out["name"], out["comment"], out["tabs"]) == ("night look", "dark", ["Render"])
    assert "already" in error(server.lw_save_render_preset("night look"))
    assert [entry["name"] for entry in result(server.lw_get_render_presets())] == ["night look"]
    lw.values[1] = b"render-B"
    assert result(server.lw_load_render_settings(preset="night look"))["verified"] is True
    assert lw.values[1] == b"render-A"


def test_bad_requests_send_nothing(server, lw, tmp_path):
    other = tmp_path / "scene.lws"
    other.write_text("LWSC")
    for reply in (server.lw_save_render_settings(str(tmp_path / "a"), "all"),
                  server.lw_save_render_settings("a"),
                  server.lw_save_render_preset("x", "buffers"),
                  server.lw_save_render_preset('a"b'),
                  server.lw_load_render_settings(),
                  server.lw_load_render_settings(str(other)),
                  server.lw_load_render_settings(str(tmp_path / "missing")),
                  server.lw_load_render_settings(preset="missing")):
        assert error(reply)
    assert lw.sent == []
