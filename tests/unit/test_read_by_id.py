"""Reading items by id (PLAN.md "Reading items by ID"): the ring finds them, each
reader only among its own kind, and the server names them where a file is searched."""
import json

import pytest

SCENE = {"object": [("10000000", "Box (1)"), ("1000000a", "Box (2)"), ("1000000b", "Lamp")],
         "light": [("20000000", "Lamp"), ("20000001", "Key")],
         "camera": [("30000000", "Lamp"), ("30000001", "Shot")]}
ROWS = {item: (kind, name) for kind, rows in SCENE.items() for item, name in rows}


@pytest.fixture
def scene(ring, monkeypatch):
    """Items are their own ids; `asked` holds what the light calls were given."""
    sdk = ring.lwsdk
    asked = []

    class ItemInfo(object):
        def first(self, kind, parent):
            return SCENE[kind][0][0] if kind in SCENE else None

        def next(self, item):
            rows = [row[0] for row in SCENE[ROWS[item][0]]]
            at = rows.index(item) + 1
            return rows[at] if at < len(rows) else None

        def name(self, item):
            return ROWS[item][1]

    class LightInfo(object):
        def __getattr__(self, field):
            def read(item, *rest):
                asked.append(item)
                return 1
            return read

    for name, value in (("LWITEM_NULL", None), ("LWI_OBJECT", "object"), ("LWI_LIGHT", "light"),
                        ("LWI_CAMERA", "camera"), ("LWI_BONE", "bone"), ("LWItemInfo", ItemInfo),
                        ("LWLightInfo", LightInfo), ("itemid_to_str", lambda item: item)):
        monkeypatch.setattr(sdk, name, value, raising=False)
    monkeypatch.setattr(ring, "_current_time", lambda: 0.0)
    monkeypatch.setattr(ring, "_item_state", lambda item, kind: (kind, item))
    return asked


@pytest.mark.parametrize("asked, item", [
    ("1000000a", "1000000a"), ("1000000A", "1000000a"), ("30000001", "30000001"),
    ("Box (2)", "1000000a"), ("Key", "20000001"), ("10000009", None), ("box", None)])
def test_an_id_or_a_name(ring, scene, asked, item):
    assert ring._find_item(asked) == item


def test_a_name_that_looks_like_an_id_still_works(ring, scene, monkeypatch):
    monkeypatch.setitem(ROWS, "1000000b", ("object", "2000ABCD"))
    assert ring._find_item("2000ABCD") == "1000000b"


def test_the_answer_has_the_name(ring, scene):
    assert ring._get_item_id("1000000A") == {"name": "Box (2)", "id": "1000000a"}
    assert ring._get_light_info("20000001")["name"] == "Key"


def test_a_light_reader_only_gets_lights(ring, scene):
    ring._get_light_info("Lamp")            # an object and a camera have this name too
    assert set(scene) == {"20000000"}
    for wrong in ("10000000", "30000001", "Shot", "Box (1)"):
        assert ring._get_light_info(wrong) == {"error": "light not found: %s" % wrong}
        assert "error" in ring._get_light_properties(wrong)
    assert set(scene) == {"20000000"}


@pytest.mark.parametrize("reader, kind, wrong", [
    ("_get_camera_info", "camera", "20000000"), ("_get_antialiasing", "camera", "10000000"),
    ("_get_camera_properties", "camera", "10000000"), ("_get_bone_mode", "object", "20000000"),
    ("_get_object_gi", "object", "30000000"), ("_get_object_properties", "object", "20000000"),
    ("_get_bones_info", "object", "20000000")])
def test_the_other_readers_refuse_other_kinds(ring, scene, reader, kind, wrong):
    assert getattr(ring, reader)(wrong) == {"error": "%s not found: %s" % (kind, wrong)}


def test_item_state_by_id_or_for_all(ring, scene):
    assert ring._get_item_state("20000001") == {"items": [("light", "20000001")]}
    assert ring._get_item_state("Lamp") == {"items": [("object", "1000000b")]}
    assert len(ring._get_item_state("")["items"]) == 7
    assert ring._get_item_state("40000000") == {"error": "item not found: 40000000"}


@pytest.fixture
def names(server, monkeypatch):
    def query(command, arg="", **kwargs):
        assert command == "get_item_id"
        return {"result": {"name": ROWS[arg][1], "id": arg} if arg in ROWS
                else {"error": "item not found: " + arg}}
    monkeypatch.setattr(server, "_query", query)


def test_the_server_names_an_id(server, names):
    assert server._shown_name("Lamp", "light") == ("Lamp", None)
    assert server._shown_name("20000001", "light") == ("Key", None)
    assert server._shown_name("20000009", "light")[1] == "light not found: 20000009"
    assert "not the ID of any light" in server._shown_name("10000000", "light")[1]


def test_a_lens_flare_by_id(server, names, monkeypatch):
    text = "LightName Lamp\nFlareIntensity 0.5\nLightName Key\nFlareIntensity 0.25\n"
    monkeypatch.setattr(server, "_scene_text", lambda: (text, None))
    by_id = json.loads(server.lw_get_lens_flare("20000001"))
    assert "result" in by_id and by_id == json.loads(server.lw_get_lens_flare("Key"))
    assert by_id != json.loads(server.lw_get_lens_flare("Lamp"))
