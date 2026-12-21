"""Preference tools, run against the recording stand-in. The values are read
from a saved config, so these tests feed `_config_text` canned config text;
that SaveConfig writes the lines and that the commands change them was
checked live (PLAN.md "Preferences")."""
import json
import types

import pytest

CONFIG = ("RenderThreads 0\nImageCacheMaximum 4096\nAutoSaveObj 0\nImageCacheEnable 0\n"
          "AutoSaveScene 0\nProtectLegacyScenes 1\nMTMeshEval 1\nUseCustomPaths 1\n"
          "ViewportOptions 7 4 -1 -1 500 300 0\n")


def reply(text):
    return json.loads(text)


@pytest.fixture
def config(server, monkeypatch, fake_layout):
    """A config whose lines follow the commands sent; `.sent` lists them."""
    box = types.SimpleNamespace(
        sent=[], lines=dict(line.split(None, 1) for line in CONFIG.splitlines()
                            if len(line.split()) == 2))

    def text():
        return "\n".join("%s %s" % pair for pair in box.lines.items()) + "\n", None

    original = fake_layout._send_command

    def record(command, args=()):
        box.sent.append(" ".join([command] + [str(a) for a in args]))
        if command in box.lines and args:
            box.lines[command] = str(args[0])
        original(command, args)

    monkeypatch.setattr(fake_layout, "_send_command", record)
    monkeypatch.setattr(server, "_config_text", text)
    return box


def test_the_preferences_are_read_from_the_config(server, monkeypatch):
    monkeypatch.setattr(server, "_config_text", lambda: (CONFIG, None))
    assert reply(server.lw_get_preferences())["result"] == {
        "protect_legacy_scenes": 1, "multithreaded_mesh_eval": 1, "image_cache_enabled": 0,
        "image_cache_max": 4096, "autosave_objects": 0, "autosave_scene": 0}


def test_a_missing_line_reads_as_none(server):
    assert server._read_preferences("RenderThreads 0\n")["autosave_scene"] is None


def test_a_failed_read_is_reported(server, monkeypatch):
    monkeypatch.setattr(server, "_config_text", lambda: (None, "needs LightWave here"))
    assert "needs LightWave" in reply(server.lw_get_preferences())["error"]


@pytest.mark.parametrize("name,value,command", [
    ("protect_legacy_scenes", False, "ProtectLegacyScenes 0"),
    ("multithreaded_mesh_eval", False, "MTMeshEval 0"),
    ("image_cache_enabled", True, "ImageCacheEnable 1"),
    ("autosave_objects", 5, "AutoSaveObj 5"),
    ("autosave_scene", 0, "AutoSaveScene 0"),
])
def test_each_preference_sends_its_command_and_is_confirmed(server, config, name, value, command):
    out = reply(server.lw_set_preference(name, value))["result"]
    assert config.sent == [command]
    assert out == {"set": name, "value": int(value), "verified": True}


def test_the_cache_size_needs_the_cache_on(server, config):
    out = reply(server.lw_set_preference("image_cache_max", 2048))
    assert "image_cache_enabled" in out["error"]
    assert config.sent == []


def test_the_cache_size_goes_through_once_the_cache_is_on(server, config):
    server.lw_set_preference("image_cache_enabled", True)
    out = reply(server.lw_set_preference("image_cache_max", 2048))["result"]
    assert config.sent == ["ImageCacheEnable 1", "ImageCacheMaximum 2048"]
    assert out["value"] == 2048


def test_a_value_the_config_does_not_show_is_an_error(server, fake_layout, monkeypatch):
    monkeypatch.setattr(server, "_config_text", lambda: (CONFIG, None))
    out = reply(server.lw_set_preference("autosave_objects", 5))
    assert "reads 0" in out["error"]


def test_an_unreadable_config_means_sent_but_not_verified(server, fake_layout, monkeypatch):
    monkeypatch.setattr(server, "_config_text", lambda: (None, "no local LightWave"))
    out = reply(server.lw_set_preference("autosave_objects", 5))["result"]
    assert out["verified"] is False
    assert fake_layout.calls == ["AutoSaveObj 5"]


@pytest.mark.parametrize("name,value,words", [
    ("bogus", 1, "must be one of"),
    ("protect_legacy_scenes", 2, "true/false"),
    ("protect_legacy_scenes", "yes", "whole number"),
    ("image_cache_max", 0, "at least 1"),
    ("autosave_objects", -1, "0 (Never)"),
    ("autosave_scene", 1.5, "whole number"),
    ("autosave_scene", None, "whole number"),
])
def test_bad_input_sends_nothing(server, fake_layout, config, name, value, words):
    out = reply(server.lw_set_preference(name, value))
    assert words in out["error"]
    assert fake_layout.calls == [] and config.sent == []


def test_save_config_sends_type_zero_and_the_quoted_path(server, fake_layout, monkeypatch, tmp_path):
    monkeypatch.setattr(server, "_host_is_local", lambda: True)
    target = str(tmp_path / "my config.cfg")
    sent = []
    monkeypatch.setattr(server, "_write_file",
                        lambda filename, overwrite, action: (action(fake_layout),
                                                             {"path": filename, "written": True})[1])
    original = fake_layout._send_command
    monkeypatch.setattr(fake_layout, "_send_command",
                        lambda c, a=(): (sent.append((c, list(a))), original(c, a)))
    out = reply(server.lw_save_config(target))["result"]
    assert sent == [("SaveConfig", ["0", '"%s"' % target])]
    assert out["file"]["written"] is True


def test_save_config_refuses_an_existing_file_or_sibling(server, fake_layout, monkeypatch, tmp_path):
    monkeypatch.setattr(server, "_host_is_local", lambda: True)
    existing = tmp_path / "a.cfg"
    existing.write_text("x")
    assert "already exists" in reply(server.lw_save_config(str(existing)))["error"]
    (tmp_path / "b.keys.cfg").write_text("x")
    assert "b.keys.cfg" in reply(server.lw_save_config(str(tmp_path / "b.cfg")))["error"]
    assert fake_layout.calls == []


def test_save_config_refuses_a_relative_path(server, fake_layout):
    assert "absolute" in reply(server.lw_save_config("config.cfg"))["error"]
    assert fake_layout.calls == []
