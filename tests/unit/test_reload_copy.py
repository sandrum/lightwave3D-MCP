"""The file an edited scene is loaded from. Layout adds every scene it loads to
Recent Scenes, one entry per file, so the names are used again (PLAN.md "Recent
Scenes")."""
import os

import pytest


@pytest.fixture
def reload(server, fake_query, monkeypatch, tmp_path):
    """Run a reload over a fake Layout; `loaded` collects the files it opened."""
    state = type("State", (), {"loaded": [], "text": "LWSC\n5\n", "content": None})()
    fake_query.replies["get_scene_info"] = {"result": {"filename": "C:/work/mine.lws"}}

    def load(path):
        assert os.path.exists(path)
        state.loaded.append(path)
        fake_query.replies["get_scene_info"] = {"result": {"filename": path}}

    def write(path, overwrite, action):
        with open(path, "w", encoding="utf-8") as handle:
            handle.write(state.text)
        return {"written": True}

    monkeypatch.setattr(server.tempfile, "tempdir", str(tmp_path))
    monkeypatch.setattr(server, "_write_file", write)
    monkeypatch.setattr(server, "_load_edited_scene", load)
    monkeypatch.setattr(server, "_content_directory", lambda: state.content)
    monkeypatch.setattr(server, "_copy_scene_objects", lambda text, folder, only=None: ({}, None))
    state.run = lambda: server._reload_edited_copy(lambda text: (text, None))
    return state


def test_many_reloads_use_two_names_and_leave_nothing(reload, tmp_path):
    for _ in range(6):
        stopped, _ = reload.run()
        assert stopped is None
    assert len(set(reload.loaded)) == 2
    assert all(a != b for a, b in zip(reload.loaded, reload.loaded[1:]))
    assert os.listdir(tmp_path) == []


def test_work_saved_into_a_reload_copy_is_never_touched(reload):
    reload.run()
    saved = reload.loaded[0]
    os.makedirs(os.path.dirname(saved), exist_ok=True)
    with open(saved, "w") as handle:                # Save in Layout after the reload
        handle.write("the user's work")
    for _ in range(4):
        reload.run()
    assert saved not in reload.loaded[1:]
    with open(saved) as handle:
        assert handle.read() == "the user's work"


def test_the_names_are_reused_in_the_content_directory_too(reload, tmp_path):
    content = tmp_path / "project"
    content.mkdir()
    reload.content = str(content)
    reload.text = "LWSC\n5\nLoadObjectLayer 1 10000000 Objects/ball.lwo\n"
    for _ in range(4):
        reload.run()
    assert {os.path.dirname(path) for path in reload.loaded} == {str(content)}
    assert len(set(reload.loaded)) == 2 and os.listdir(content) == []


@pytest.mark.parametrize("there", [True, False])
def test_a_project_inside_another_ones_scenes_folder(reload, tmp_path, there):
    content = tmp_path / "Scenes" / "news"
    content.mkdir(parents=True)
    if there:
        (content / "Scenes").mkdir()
    reload.content = str(content)
    reload.text = "LWSC\n5\nLoadObjectLayer 1 10000000 Objects/ball.lwo\n"
    for _ in range(2):
        assert reload.run()[0] is None
    assert {os.path.dirname(path) for path in reload.loaded} == {str(content / "Scenes")}
    assert os.listdir(content) == (["Scenes"] if there else [])
    assert not there or os.listdir(content / "Scenes") == []


def test_an_unreadable_scene_name_gets_a_new_name(server, reload, fake_query):
    fake_query.replies["get_scene_info"] = {"error": "timed out"}
    number, path = server._open_reload_copy(None)
    os.close(number)
    assert "lwmcp_reload_1.lws" not in path and os.path.exists(path)
