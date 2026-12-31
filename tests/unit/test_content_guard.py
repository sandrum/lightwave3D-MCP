"""A crash during a scene reload leaves the Content Directory on the reload's
temporary folder (PLAN.md "Content Directory after a crash"). `Layout` here is a
stand-in that keeps the setting, can die, and starts again with it."""
import json
import os

import pytest


class Layout:
    def __init__(self, content):
        self.content, self.filename, self.alive = content, "C:/work/mine.lws", True
        self.dies_at, self.sent, self.asked = None, [], []

    def _send_command(self, command, args=None):
        self.sent.append(" ".join([command] + [str(a) for a in args or []]))
        if command == self.dies_at:
            self.alive = False
        if self.alive and command == "ContentDirectory":
            self.content = args[0]
        if self.alive and command == "LoadScene":
            self.filename = args[0]

    def __getattr__(self, name):
        return lambda *args: self._send_command(name, list(args))

    def ask(self, command, arg="", timeout=5.0):
        self.asked.append(command)
        if not self.alive:
            return {"error": "timed out"}
        return {"result": {"get_scene_info": {"filename": self.filename},
                           "get_content_directories": {"directories": {"Content": self.content}},
                           }.get(command, "pong")}


@pytest.fixture
def paths(tmp_path):
    for name in ("my project", "lwmcp_reload"):
        (tmp_path / name).mkdir()
    return str(tmp_path / "my project"), str(tmp_path / "lwmcp_reload" / "lwmcp_reload_1.lws")


@pytest.fixture
def lw(server, monkeypatch, paths):
    layout = Layout(paths[0])
    monkeypatch.setattr(server, "_layout", lambda: layout)
    monkeypatch.setattr(server, "_ask_ring", layout.ask)
    monkeypatch.setattr(server.time, "sleep", lambda seconds: None)
    return layout


def crash(server, lw, path):
    """Layout dies on LoadScene and is started again."""
    lw.dies_at = "LoadScene"
    why = server._load_edited_scene(path)
    lw.alive, lw.dies_at, lw.sent, lw.asked = True, None, [], []
    return why


def test_a_normal_reload_ends_where_it_began(server, lw, paths):
    assert server._load_edited_scene(paths[1]) is None
    assert lw.content == paths[0] and server._content_record()["away"] is False
    lw.asked.clear()
    assert server.lw_ping() == "pong" and lw.asked == ["ping"]


def test_a_crash_says_where_the_folder_is_and_what_happens(server, lw, paths):
    why = crash(server, lw, paths[1])
    assert "did not load" in why and paths[0] in why
    assert lw.content == os.path.dirname(paths[1])


def test_the_first_read_after_a_crash_puts_it_back(server, lw, paths):
    crash(server, lw, paths[1])
    assert server.lw_ping() == "pong"
    assert lw.content == paths[0]
    assert lw.sent == ["AutoConfirm 0", "ContentDirectory " + paths[0]]
    lw.sent.clear()
    server.lw_ping()
    assert lw.sent == []


def test_nothing_is_forgotten_while_layout_is_down(server, lw, paths):
    crash(server, lw, paths[1])
    lw.alive = False
    server.lw_ping()
    assert lw.sent == [] and server._content_record()["away"] is True
    lw.alive = True
    server.lw_ping()
    assert lw.content == paths[0]


def test_the_next_reload_does_not_take_the_temporary_folder_for_the_real_one(server, lw, paths):
    crash(server, lw, paths[1])
    assert server._load_edited_scene(paths[1]) is None
    assert lw.content == paths[0]


def test_an_old_setting_that_comes_back_later_is_put_right_too(server, lw, paths):
    """Layout saves its settings on a crash and on quitting. Killed after the
    folder was put back, it starts on the temporary one again."""
    crash(server, lw, paths[1])
    server.lw_ping()
    lw.content = os.path.dirname(paths[1])
    out = json.loads(server.lw_get_content_directories())
    assert out["result"]["directories"]["Content"] == paths[0] and paths[0] in out["note"]
    lw.content = os.path.dirname(paths[1])
    assert server._content_directory() == paths[0]


def test_a_folder_the_user_chose_meanwhile_is_kept(server, lw, paths, tmp_path):
    crash(server, lw, paths[1])
    lw.content = str(tmp_path)
    server.lw_ping()
    assert lw.content == str(tmp_path) and lw.sent == []
    assert server._content_record()["away"] is False
    assert "note" not in json.loads(server.lw_get_content_directories())


def test_a_project_folder_that_is_gone_is_not_set(server, lw, paths):
    crash(server, lw, paths[1])
    os.rmdir(paths[0])
    server.lw_ping()
    assert lw.sent == [] and server._content_directory() is None
    assert "could not read" in server._load_edited_scene(paths[1])


def test_another_servers_reload_is_not_disturbed(server, lw, paths, monkeypatch):
    server._write_content_record(paths[0], os.path.dirname(paths[1]), True)
    lw.content = os.path.dirname(paths[1])
    pid = os.getpid()
    monkeypatch.setattr(server.os, "getpid", lambda: pid + 1)
    server.lw_ping()
    assert lw.sent == []
    later = server.time.time() + server._OTHER_SERVER_SECONDS + 1
    monkeypatch.setattr(server.time, "time", lambda: later)
    server.lw_ping()
    assert lw.content == paths[0]


def test_a_copy_inside_the_content_directory_needs_no_record(server, lw, paths):
    assert server._load_edited_scene(os.path.join(paths[0], "lwmcp_reload_1.lws")) is None
    assert server._content_record() is None and lw.content == paths[0]


@pytest.mark.parametrize("text", ["", "[]", "{}", "7", '{"content": "x"}'])
def test_a_damaged_record_is_ignored(server, lw, paths, text):
    with open(server.CONTENT_RECORD_PATH, "w") as handle:
        handle.write(text)
    assert server.lw_ping() == "pong" and server._content_directory() == paths[0]
