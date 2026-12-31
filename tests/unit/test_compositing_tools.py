"""Compositing images (ROADMAP4.md category 10): the image list, the three
Compositing slots, the foreground switches read from a scene copy, and the
ring reads behind them."""
import json
import os

import pytest


def reply(text):
    return json.loads(text)


def entry(name, filename=None):
    return {"name": name, "filename": filename or os.path.join(os.path.abspath(os.sep), "pics", name),
            "size": [16, 8], "has_alpha": True, "is_color": True, "first_frame": 0, "last_frame": 0}


RED, GREEN, GRAY = entry("red.png"), entry("green.png"), entry("gray.png")
LIST = {"result": {"images": [RED, GREEN, GRAY]}}


def comp(bg=None, fg=None, alpha=None):
    return {"result": {"bg": bg, "fg": fg, "fgAlpha": alpha}}


SCENE_ALL = """LWSC
5
FirstBackgroundImageSyncFrame 7
FGImage
{ Clip
}
ForegroundKey 1
LowClipColor 0.1 0.2 0.3
HighClipColor 0.7 0.8 0.9
FGAlphaImage
{ Clip
}
FGFaderAlphaMode 1
FGDissolve 0.35
"""
SCENE_BARE = "LWSC\n5\nForegroundKey 0\nFGFaderAlphaMode 0\n"


@pytest.fixture
def scene(server, monkeypatch):
    """The saved-scene text the tools read back; set `box.text` (or a list of
    successive texts, last repeating)."""
    box = type("Box", (), {"text": SCENE_BARE})()

    def text():
        value = box.text
        if isinstance(value, list):
            value = value.pop(0) if len(value) > 1 else value[0]
        return value, None

    monkeypatch.setattr(server, "_scene_text", text)
    monkeypatch.setattr(server, "_host_is_local", lambda: True)
    return box


# --- parsing the switches --------------------------------------------------

def test_every_switch_is_read_from_the_scene_text(server):
    assert server._compositing_settings(SCENE_ALL) == {
        "foreground_key": True, "fader_alpha": True, "foreground_dissolve": 0.35,
        "low_clip_color": [0.1, 0.2, 0.3], "high_clip_color": [0.7, 0.8, 0.9],
        "background_sync_frame": 7}


def test_lines_layout_leaves_out_read_as_off_zero_or_unset(server):
    assert server._compositing_settings("LWSC\n5\n") == {
        "foreground_key": False, "fader_alpha": False, "foreground_dissolve": 0.0,
        "low_clip_color": None, "high_clip_color": None, "background_sync_frame": 0}


def test_a_garbled_line_is_skipped(server):
    assert server._compositing_settings("FGDissolve abc\nForegroundKey\n")[
        "foreground_dissolve"] == 0.0


# --- reading ---------------------------------------------------------------

def test_the_image_list_is_passed_through(server, fake_query):
    fake_query.replies["get_images"] = LIST
    assert reply(server.lw_get_images()) == LIST


def test_compositing_combines_the_slots_and_the_scene_switches(server, fake_query, scene):
    fake_query.replies["get_compositing"] = comp(bg=RED, fg=GREEN)
    scene.text = SCENE_ALL
    out = reply(server.lw_get_compositing())["result"]
    assert out["background"]["name"] == "red.png" and out["foreground"]["name"] == "green.png"
    assert out["foreground_alpha"] is None
    assert out["settings"]["foreground_dissolve"] == 0.35


def test_without_a_scene_copy_the_images_still_come_back(server, fake_query, monkeypatch):
    fake_query.replies["get_compositing"] = comp(bg=RED)
    monkeypatch.setattr(server, "_scene_text", lambda: (None, "remote host"))
    out = reply(server.lw_get_compositing())["result"]
    assert out["background"]["name"] == "red.png" and out["settings_error"] == "remote host"
    assert "settings" not in out


def test_a_silent_ring_is_reported(server, fake_query):
    assert "error" in reply(server.lw_get_compositing())


# --- loading an image ------------------------------------------------------

PIC = os.path.join(os.path.abspath(os.sep), "pics", "new pic.png")


@pytest.fixture
def pic(server, monkeypatch):
    monkeypatch.setattr(server, "_host_is_local", lambda: True)
    monkeypatch.setattr(server.os.path, "isfile", lambda p: True)


def test_a_new_image_is_loaded_and_its_entry_returned(server, fake_layout, fake_query, pic):
    fake_query.replies["get_images"] = [LIST, LIST, {"result": {"images": [RED, entry("new pic.png", PIC)]}}]
    out = reply(server.lw_load_image(PIC))["result"]
    assert fake_layout.calls == ["LoadClip " + PIC]
    assert out["image"]["name"] == "new pic.png" and out["already_loaded"] is False


def test_an_image_already_in_the_list_is_not_loaded_again(server, fake_layout, fake_query, pic):
    fake_query.replies["get_images"] = {"result": {"images": [entry("new pic.png", PIC)]}}
    out = reply(server.lw_load_image(PIC))["result"]
    assert out["already_loaded"] is True and fake_layout.calls == []


def test_an_image_that_never_appears_is_reported(server, fake_layout, fake_query, pic):
    fake_query.replies["get_images"] = LIST
    assert "did not appear" in reply(server.lw_load_image(PIC))["error"]


@pytest.mark.parametrize("filename", ["", "  ", "relative.png"])
def test_a_bad_filename_is_refused(server, fake_layout, filename):
    assert "error" in reply(server.lw_load_image(filename)) and fake_layout.calls == []


def test_a_missing_file_is_refused_on_this_machine(server, fake_layout, fake_query, monkeypatch):
    monkeypatch.setattr(server, "_host_is_local", lambda: True)
    out = reply(server.lw_load_image(PIC))
    assert "does not exist" in out["error"] and fake_layout.calls == []


# --- choosing the slots ----------------------------------------------------

def test_a_slot_is_set_and_read_back(server, fake_layout, fake_query):
    fake_query.replies["get_images"] = LIST
    fake_query.replies["get_compositing"] = [comp(), comp(bg=RED)]
    out = reply(server.lw_set_compositing_image("background", "red.png"))["result"]
    assert fake_layout.calls == ["SetBackgroundImage red.png"]
    assert out == {"slot": "background", "image": "red.png", "previous": None}


@pytest.mark.parametrize("slot,command,key", [
    ("fg", "SetForegroundImage", "fg"), ("FOREGROUND", "SetForegroundImage", "fg"),
    ("alpha", "SetForegroundAlphaImage", "fgAlpha"), ("fg_alpha", "SetForegroundAlphaImage", "fgAlpha"),
    ("foreground_alpha", "SetForegroundAlphaImage", "fgAlpha")])
def test_every_slot_name_maps_to_its_command(server, fake_layout, fake_query, slot, command, key):
    fake_query.replies["get_images"] = LIST
    fake_query.replies["get_compositing"] = [comp(), comp(**{{"fg": "fg", "fgAlpha": "alpha"}[key]: GREEN})]
    reply(server.lw_set_compositing_image(slot, "green.png"))
    assert fake_layout.calls == ["%s green.png" % command]


@pytest.mark.parametrize("word", ["none", "None", ""])
def test_none_clears_a_slot_with_a_name_layout_does_not_know(server, fake_layout, fake_query, word):
    fake_query.replies["get_images"] = LIST
    fake_query.replies["get_compositing"] = [comp(bg=RED), comp()]
    out = reply(server.lw_set_compositing_image("bg", word))["result"]
    assert fake_layout.calls == ["SetBackgroundImage (none)"]
    assert out["image"] is None and out["previous"] == "red.png"


def test_an_unknown_image_is_refused_because_layout_would_clear_the_slot(
        server, fake_layout, fake_query):
    fake_query.replies["get_images"] = LIST
    out = reply(server.lw_set_compositing_image("bg", "ghost.png"))
    assert "no image named" in out["error"] and out["images"] == ["red.png", "green.png", "gray.png"]
    assert fake_layout.calls == []


def test_an_unknown_slot_is_refused(server, fake_layout, fake_query):
    assert "slot must be" in reply(server.lw_set_compositing_image("middle", "red.png"))["error"]
    assert fake_layout.calls == []


def test_a_slot_that_reads_back_wrong_is_an_error(server, fake_layout, fake_query):
    fake_query.replies["get_images"] = LIST
    fake_query.replies["get_compositing"] = comp()
    assert "reads None" in reply(server.lw_set_compositing_image("bg", "red.png"))["error"]


# --- the foreground switches -----------------------------------------------

def switches(server, fake_query, scene, before, after, **images):
    fake_query.replies["get_compositing"] = comp(**images)
    scene.text = [before, after]


def test_key_colors_and_dissolve_are_sent_in_order_and_read_back(server, fake_layout, fake_query, scene):
    switches(server, fake_query, scene, SCENE_BARE, SCENE_ALL, fg=GREEN)
    out = reply(server.lw_set_foreground_options(
        key=True, low_clip_color=[0.1, 0.2, 0.3], high_clip_color=[0.7, 0.8, 0.9],
        dissolve=0.35))["result"]["settings"]
    assert fake_layout.calls == ["EnableForegroundKey 1", "SetLowClipColor 0.1 0.2 0.3",
                                 "SetHighClipColor 0.7 0.8 0.9", "SetForegroundDissolve 0.35"]
    assert out["foreground_key"] is True and out["foreground_dissolve"] == 0.35


def test_the_fader_alpha_needs_an_alpha_image(server, fake_layout, fake_query, scene):
    switches(server, fake_query, scene, SCENE_BARE, SCENE_ALL, fg=GREEN)
    assert "no foreground alpha" in reply(server.lw_set_foreground_options(fader_alpha=True))["error"]
    assert fake_layout.calls == []


def test_the_fader_alpha_is_sent_with_an_alpha_image(server, fake_layout, fake_query, scene):
    switches(server, fake_query, scene, SCENE_BARE, SCENE_ALL, alpha=GRAY)
    reply(server.lw_set_foreground_options(fader_alpha=True))
    assert fake_layout.calls == ["EnableForegroundFaderAlpha 1"]


@pytest.mark.parametrize("kwargs", [{"key": False}, {"dissolve": 0.5},
                                    {"low_clip_color": [0, 0, 0], "key": True}])
def test_key_clip_and_dissolve_need_a_foreground_image(server, fake_layout, fake_query, scene, kwargs):
    switches(server, fake_query, scene, SCENE_BARE, SCENE_BARE, alpha=GRAY)
    assert "no foreground image" in reply(server.lw_set_foreground_options(**kwargs))["error"]
    assert fake_layout.calls == []


def test_clip_colors_are_refused_while_the_key_is_off(server, fake_layout, fake_query, scene):
    switches(server, fake_query, scene, SCENE_BARE, SCENE_BARE, fg=GREEN)
    assert "key is on" in reply(server.lw_set_foreground_options(high_clip_color=[1, 1, 1]))["error"]
    assert fake_layout.calls == []


def test_clip_colors_alone_are_fine_when_the_key_is_already_on(server, fake_layout, fake_query, scene):
    switches(server, fake_query, scene, SCENE_ALL, SCENE_ALL, fg=GREEN)
    reply(server.lw_set_foreground_options(low_clip_color=[0.1, 0.2, 0.3]))
    assert fake_layout.calls == ["SetLowClipColor 0.1 0.2 0.3"]


@pytest.mark.parametrize("kwargs", [
    {}, {"key": "yes"}, {"fader_alpha": 1}, {"dissolve": 40}, {"dissolve": -0.1},
    {"dissolve": True}, {"dissolve": float("nan")}, {"low_clip_color": [255, 0, 0]},
    {"low_clip_color": [0.1, 0.2]}, {"high_clip_color": "red"}, {"high_clip_color": [True, 0, 0]}])
def test_bad_values_are_refused_before_anything_is_read_or_sent(server, fake_layout, fake_query, kwargs):
    assert "error" in reply(server.lw_set_foreground_options(**kwargs))
    assert fake_layout.calls == [] and fake_query.asked == []


def test_a_value_that_does_not_read_back_is_reported(server, fake_layout, fake_query, scene):
    switches(server, fake_query, scene, SCENE_BARE, SCENE_BARE, fg=GREEN)
    out = reply(server.lw_set_foreground_options(dissolve=0.5))
    assert out["error"] == "read back differently"
    assert out["differences"]["foreground_dissolve"] == {"wanted": 0.5, "read": 0.0}


def test_the_switches_cannot_be_checked_without_a_scene_copy(server, fake_layout, fake_query, monkeypatch):
    fake_query.replies["get_compositing"] = comp(fg=GREEN)
    monkeypatch.setattr(server, "_scene_text", lambda: (None, "remote host"))
    assert "same machine" in reply(server.lw_set_foreground_options(key=True))["error"]
    assert fake_layout.calls == []


# --- background sync frame -------------------------------------------------

def test_the_sync_frame_is_sent_and_read_back(server, fake_layout, fake_query, scene):
    fake_query.replies["get_compositing"] = comp()
    scene.text = ["LWSC\n", "FirstBackgroundImageSyncFrame -3\n"]
    out = reply(server.lw_sync_background_image(-3))["result"]
    assert fake_layout.calls == ["SyncImageToFrame -3"]
    assert out == {"background_sync_frame": -3, "previous": 0}


@pytest.mark.parametrize("frame", [2.5, "5", True, None])
def test_the_sync_frame_must_be_a_whole_number(server, fake_layout, frame):
    assert "whole number" in reply(server.lw_sync_background_image(frame))["error"]
    assert fake_layout.calls == []


def test_a_sync_frame_that_does_not_stick_is_an_error(server, fake_layout, fake_query, scene):
    fake_query.replies["get_compositing"] = comp()
    scene.text = "LWSC\n"
    assert "reads back" in reply(server.lw_sync_background_image(4))["error"]


# --- removing an image -----------------------------------------------------

def test_an_image_is_removed_and_the_rest_returned(server, fake_query):
    fake_query.replies["get_images"] = LIST
    fake_query.replies["remove_image"] = {"result": {"removed": "red.png",
                                                     "images": [GREEN, GRAY]}}
    out = reply(server.lw_remove_image("red.png"))["result"]
    assert out == {"removed": "red.png", "images": ["green.png", "gray.png"]}
    assert ("remove_image", "red.png") in fake_query.asked


def test_an_unknown_image_is_not_sent_to_the_ring(server, fake_query):
    fake_query.replies["get_images"] = LIST
    assert "no image named" in reply(server.lw_remove_image("ghost.png"))["error"]
    assert all(command != "remove_image" for command, _ in fake_query.asked)


def test_a_ring_error_or_a_leftover_image_is_reported(server, fake_query):
    fake_query.replies["get_images"] = LIST
    fake_query.replies["remove_image"] = {"result": {"error": "no image named red.png"}}
    assert "no image named" in reply(server.lw_remove_image("red.png"))["error"]
    fake_query.replies["remove_image"] = {"result": {"removed": "red.png", "images": [RED]}}
    assert "still in the list" in reply(server.lw_remove_image("red.png"))["error"]


# --- the ring --------------------------------------------------------------

@pytest.fixture
def sdk_images(ring, monkeypatch):
    sdk = ring.lwsdk
    state = {"images": ["a.png", "b.png"], "cleared": []}

    class ImageList(object):
        def first(self):
            return state["images"][0] if state["images"] else None

        def next(self, img):
            i = state["images"].index(img) + 1
            return state["images"][i] if i < len(state["images"]) else None

        def name(self, img):
            return img

        def filename(self, img, frame):
            return "C:/pics/" + img

        def size(self, img):
            return (16, 8)

        def hasAlpha(self, img):
            return 1

        def isColor(self, img):
            return 1

        def getFirstFrame(self, img):
            return 0

        def getLastFrame(self, img):
            raise RuntimeError("no frames")

        def clear(self, img):
            state["cleared"].append(img)
            state["images"].remove(img)

    class CompInfo(object):
        bg = "a.png"
        fg = None

        @property
        def fgAlpha(self):
            raise RuntimeError("no alpha")

    monkeypatch.setattr(sdk, "LWImageList", ImageList, raising=False)
    monkeypatch.setattr(sdk, "LWCompInfo", CompInfo, raising=False)
    return state


def test_ring_lists_every_image_with_its_details(ring, sdk_images):
    out = ring._get_images()["images"]
    assert [i["name"] for i in out] == ["a.png", "b.png"]
    assert out[0]["size"] == [16, 8] and out[0]["has_alpha"] is True
    assert out[0]["filename"] == "C:/pics/a.png"
    assert "last_frame_error" in out[0]


def test_ring_reports_the_compositing_slots_and_survives_a_failing_one(ring, sdk_images):
    out = ring._get_compositing()
    assert out["bg"]["name"] == "a.png" and out["fg"] is None
    assert "fgAlpha_error" in out


def test_ring_removes_an_image_by_name(ring, sdk_images):
    out = ring._remove_image("a.png")
    assert out["removed"] == "a.png" and [i["name"] for i in out["images"]] == ["b.png"]
    assert sdk_images["cleared"] == ["a.png"]
    assert "no image named" in ring._remove_image("ghost.png")["error"]


def test_an_animated_dissolve_is_named_and_not_overwritten(server, fake_layout, fake_query, scene):
    """The command would open a window that stops Layout."""
    scene.text = SCENE_ALL.replace("FGDissolve 0.35", "FGDissolve (envelope)\n{ Envelope\n  1\n"
                                   "  Key 0.5 0 0 0 0 0 0 0 0\n  Behaviors 1 1\n}")
    fake_query.replies["get_compositing"] = comp(fg="red.png")
    assert server._compositing_settings(scene.text)["foreground_dissolve"] == "animated"
    out = reply(server.lw_set_foreground_options(key=False, dissolve=0.5))
    assert "lw_set_scene_values" in out["error"] and fake_layout.calls == []
