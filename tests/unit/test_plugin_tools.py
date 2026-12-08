"""Plug-in and server tools (lw_apply_plugin, lw_remove_plugin,
lw_set_plugin_enabled, lw_reorder_plugin, lw_set_plugin_description,
lw_activate_master, lw_remove_master, lw_add_plugins,
lw_flush_unused_plugins) and the ring reads behind them, run against the
recording stand-ins: which commands go out, what is refused before sending,
and how the read-back is judged. What LightWave does with the commands was
confirmed live (PLAN.md "Plug-ins and servers")."""
import json

import pytest


def reply(text):
    return json.loads(text)


def entries(*names, disabled=()):
    return [{"index": i, "name": n, "flags": {"raw": int(i in disabled), "disabled": i in disabled,
                                              "hidden": False}}
            for i, n in enumerate(names, 1)]


def servers(**by_class):
    return {"result": {"item": None, "classes": by_class}}


def registered(*names):
    return {"result": {"class": "x", "count": len(names),
                       "plugins": [{"name": n, "path": ""} for n in names]}}


@pytest.fixture
def box(fake_query):
    fake_query.replies["ids"] = {"box": "10000002", "Light": "20000000"}
    return fake_query


# --- lw_apply_plugin -------------------------------------------------------------

def test_apply_on_an_item_uses_the_by_id_command_and_reports_the_new_index(server, fake_layout, box):
    box.replies["list_plugins"] = registered("LW_Oscillator", "LW_Jolt")
    box.replies["get_item_servers"] = [
        servers(ItemMotionHandler=entries("LW_Oscillator")),
        servers(ItemMotionHandler=entries("LW_Oscillator", "LW_Jolt"))]
    out = reply(server.lw_apply_plugin("ItemMotionHandler", "LW_Jolt", "box"))["result"]
    assert fake_layout.calls == ["ApplyServerByItemID 10000002 ItemMotionHandler LW_Jolt"]
    assert out["applied"] is True and out["index"] == 2


def test_apply_scene_wide_uses_apply_server_without_an_id(server, fake_layout, fake_query):
    fake_query.replies["list_plugins"] = registered("LW_PyNegative")
    fake_query.replies["get_item_servers"] = [
        servers(ImageFilterHandler=[]), servers(ImageFilterHandler=entries("LW_PyNegative"))]
    out = reply(server.lw_apply_plugin("ImageFilterHandler", "LW_PyNegative"))["result"]
    assert fake_layout.calls == ["ApplyServer ImageFilterHandler LW_PyNegative"]
    assert out["applied"] and out["index"] == 1


def test_apply_reports_false_when_nothing_appeared(server, fake_layout, box):
    box.replies["list_plugins"] = registered("LW_Jolt")
    box.replies["get_item_servers"] = servers(ItemMotionHandler=[])
    out = reply(server.lw_apply_plugin("ItemMotionHandler", "LW_Jolt", "box"))["result"]
    assert out["applied"] is False and "index" not in out


@pytest.mark.parametrize("args", [
    ("ItemMotionHandler", "LW_Jolt", ""),            # item class without an item
    ("ImageFilterHandler", "LW_PyNegative", "box"),  # scene class with an item
    ("ShaderHandler", "X", "box"),                   # not an offered class
])
def test_apply_refuses_bad_class_and_item_combinations(server, fake_layout, box, args):
    assert "error" in reply(server.lw_apply_plugin(*args))
    assert fake_layout.calls == []


def test_apply_refuses_unregistered_names_and_names_with_spaces(server, fake_layout, box):
    box.replies["list_plugins"] = registered("LW_Jolt")
    assert "not a registered" in reply(server.lw_apply_plugin("ItemMotionHandler", "Nope", "box"))["error"]
    assert "without spaces" in reply(server.lw_apply_plugin("ItemMotionHandler", "My Plug", "box"))["error"]
    assert fake_layout.calls == []


def test_apply_refuses_an_unknown_item(server, fake_layout, box):
    box.replies["list_plugins"] = registered("LW_Jolt")
    assert "could not find item" in reply(server.lw_apply_plugin("ItemMotionHandler", "LW_Jolt", "ghost"))["error"]
    assert fake_layout.calls == []


# --- lw_remove_plugin ------------------------------------------------------------

def test_remove_sends_by_id_and_confirms_the_list_shrank(server, fake_layout, box):
    box.replies["get_item_servers"] = [
        servers(ItemMotionHandler=entries("LW_Oscillator", "LW_Jolt")),
        servers(ItemMotionHandler=entries("LW_Jolt"))]
    out = reply(server.lw_remove_plugin("ItemMotionHandler", 1, "box"))["result"]
    assert fake_layout.calls == ["RemoveServerByItemID 10000002 ItemMotionHandler 1"]
    assert out["removed"] == "LW_Oscillator" and out["gone"] is True and out["plugins"] == ["LW_Jolt"]


def test_remove_scene_wide_uses_remove_server(server, fake_layout, fake_query):
    fake_query.replies["get_item_servers"] = [
        servers(PixelFilterHandler=entries("Tonemap")), servers(PixelFilterHandler=[])]
    assert reply(server.lw_remove_plugin("PixelFilterHandler", 1))["result"]["gone"] is True
    assert fake_layout.calls == ["RemoveServer PixelFilterHandler 1"]


def test_remove_refuses_built_in_deformers_and_missing_indexes(server, fake_layout, box):
    box.replies["get_item_servers"] = servers(
        DisplacementHandler=entries("_Morphing", "_Bones"), ItemMotionHandler=entries("LW_Jolt"))
    assert "built in" in reply(server.lw_remove_plugin("DisplacementHandler", 2, "box"))["error"]
    assert "no ItemMotionHandler plug-in at index 3" in reply(server.lw_remove_plugin("ItemMotionHandler", 3, "box"))["error"]
    for bad in (0, -1, True, 1.5):
        assert "error" in reply(server.lw_remove_plugin("ItemMotionHandler", bad, "box"))
    assert fake_layout.calls == []


# --- lw_set_plugin_enabled -------------------------------------------------------

def test_disable_sends_zero_and_reads_the_flag_back(server, fake_layout, box):
    box.replies["get_item_servers"] = [
        servers(ItemMotionHandler=entries("LW_Jolt")),
        servers(ItemMotionHandler=entries("LW_Jolt", disabled=(1,)))]
    out = reply(server.lw_set_plugin_enabled("ItemMotionHandler", 1, False, "box"))["result"]
    assert fake_layout.calls == ["EnableServerByItemID 10000002 ItemMotionHandler 1 0"]
    assert out["enabled"] is False and out["as_requested"] is True


def test_enable_scene_wide_uses_enable_server_and_flags_a_failed_change(server, fake_layout, fake_query):
    fake_query.replies["get_item_servers"] = servers(ImageFilterHandler=entries("LW_PyNegative", disabled=(1,)))
    out = reply(server.lw_set_plugin_enabled("ImageFilterHandler", 1, True))["result"]
    assert fake_layout.calls == ["EnableServer ImageFilterHandler 1 1"]
    assert out["as_requested"] is False


def test_enable_refuses_a_missing_index(server, fake_layout, box):
    box.replies["get_item_servers"] = servers(ItemMotionHandler=[])
    assert "error" in reply(server.lw_set_plugin_enabled("ItemMotionHandler", 1, True, "box"))
    assert fake_layout.calls == []


# --- lw_reorder_plugin -----------------------------------------------------------

def test_reorder_by_index_and_by_name_use_the_matching_commands(server, fake_layout, box):
    before = servers(ItemMotionHandler=entries("LW_Oscillator", "LW_Jolt"))
    after = servers(ItemMotionHandler=entries("LW_Jolt", "LW_Oscillator"))
    box.replies["get_item_servers"] = [before, after]
    out = reply(server.lw_reorder_plugin("box", "ItemMotionHandler", 1, index=2))["result"]
    assert out["changed"] is True and out["after"] == ["LW_Jolt", "LW_Oscillator"]
    box.replies["get_item_servers"] = [before, after]
    reply(server.lw_reorder_plugin("box", "ItemMotionHandler", 1, name="LW_Jolt"))
    assert fake_layout.calls == ["ReorderServerByItemID 10000002 ItemMotionHandler 2 1",
                                 "PositionServerByItemID 10000002 ItemMotionHandler LW_Jolt 1"]


def test_reorder_refuses_ambiguous_or_impossible_requests(server, fake_layout, box):
    box.replies["get_item_servers"] = servers(ItemMotionHandler=entries("LW_Oscillator", "LW_Jolt"))
    assert "exactly one" in reply(server.lw_reorder_plugin("box", "ItemMotionHandler", 1))["error"]
    assert "exactly one" in reply(server.lw_reorder_plugin("box", "ItemMotionHandler", 1, index=1, name="x"))["error"]
    assert "past the end" in reply(server.lw_reorder_plugin("box", "ItemMotionHandler", 3, index=1))["error"]
    assert "error" in reply(server.lw_reorder_plugin("box", "ItemMotionHandler", 1, index=5))
    assert "error" in reply(server.lw_reorder_plugin("box", "ItemMotionHandler", 1, name="Nope"))
    assert "error" in reply(server.lw_reorder_plugin("box", "ImageFilterHandler", 1, index=1))
    assert "error" in reply(server.lw_reorder_plugin("", "ItemMotionHandler", 1, index=1))
    assert fake_layout.calls == []


# --- lw_set_plugin_description ---------------------------------------------------

def test_description_is_sent_as_plain_words(server, fake_layout, box):
    box.replies["get_item_servers"] = servers(ItemMotionHandler=entries("LW_Jolt"))
    out = reply(server.lw_set_plugin_description("box", "ItemMotionHandler", 1, "  my note "))["result"]
    assert fake_layout.calls == ["SetServerDescriptionByItemID 10000002 ItemMotionHandler 1 my note"]
    assert out["description"] == "my note"


def test_description_refuses_blank_multiline_and_missing_plugins(server, fake_layout, box):
    box.replies["get_item_servers"] = servers(ItemMotionHandler=entries("LW_Jolt"))
    for text in ("", "   ", "a\nb"):
        assert "error" in reply(server.lw_set_plugin_description("box", "ItemMotionHandler", 1, text))
    assert "error" in reply(server.lw_set_plugin_description("box", "ItemMotionHandler", 2, "x"))
    assert fake_layout.calls == []


# --- masters ---------------------------------------------------------------------

def test_activate_master_is_unique_and_reports_the_list(server, fake_layout, fake_query):
    fake_query.replies["list_plugins"] = registered("CameraSelector")
    fake_query.replies["get_item_servers"] = [
        servers(MasterHandler=entries(".BoneMaster", "LW_MCP_Ring4")),
        servers(MasterHandler=entries(".BoneMaster", "LW_MCP_Ring4", "CameraSelector"))]
    out = reply(server.lw_activate_master("CameraSelector"))["result"]
    assert fake_layout.calls == ["ActivateMasterUnique CameraSelector"]
    assert out["active"] is True


def test_activate_master_refuses_unregistered_names(server, fake_layout, fake_query):
    fake_query.replies["list_plugins"] = registered("CameraSelector")
    assert "error" in reply(server.lw_activate_master("Nope"))
    assert "error" in reply(server.lw_activate_master("two words"))
    assert fake_layout.calls == []


def test_remove_master_sends_and_confirms(server, fake_layout, fake_query):
    fake_query.replies["get_item_servers"] = [
        servers(MasterHandler=entries(".BoneMaster", "LW_MCP_Ring4", "CameraSelector")),
        servers(MasterHandler=entries(".BoneMaster", "LW_MCP_Ring4"))]
    out = reply(server.lw_remove_master("CameraSelector"))["result"]
    assert fake_layout.calls == ["RemoveMaster CameraSelector"]
    assert out["removed"] is True


def test_remove_master_never_touches_the_connector_or_absent_masters(server, fake_layout, fake_query):
    fake_query.replies["get_item_servers"] = servers(MasterHandler=entries(".BoneMaster", "LW_MCP_Ring4"))
    assert "part of this connector" in reply(server.lw_remove_master("LW_MCP_Ring4"))["error"]
    assert "part of this connector" in reply(server.lw_remove_master("LW_MCP_Diag4"))["error"]
    assert "not in the Master Plugins list" in reply(server.lw_remove_master("CameraSelector"))["error"]
    assert fake_layout.calls == []


# --- lw_add_plugins / lw_flush_unused_plugins ------------------------------------

def test_add_plugins_reports_the_names_that_became_registered(server, fake_layout, tmp_path, monkeypatch):
    monkeypatch.setattr(server, "_host_is_local", lambda: True)
    monkeypatch.setattr(server.time, "sleep", lambda seconds: None)
    plugin = tmp_path / "some plugin.py"
    plugin.write_text("# plug-in")

    def query(command, arg="", timeout=5.0):
        assert command == "list_plugins"
        added = bool(fake_layout.calls)          # the file registers once the command is out
        if arg == "LayoutGeneric":
            return registered("Old", "New") if added else registered("Old")
        return registered("Old")

    monkeypatch.setattr(server, "_query", query)
    out = reply(server.lw_add_plugins(str(plugin)))["result"]
    assert fake_layout.calls == ["AddPlugins " + str(plugin)]
    assert out["new_plugins"] == {"LayoutGeneric": ["New"]}


def test_add_plugins_reports_nothing_when_no_new_name_appears(server, fake_layout, fake_query, tmp_path, monkeypatch):
    monkeypatch.setattr(server, "_host_is_local", lambda: True)
    plugin = tmp_path / "again.py"
    plugin.write_text("# plug-in")
    fake_query.replies["list_plugins"] = registered("Old")
    assert reply(server.lw_add_plugins(str(plugin)))["result"]["new_plugins"] == {}


def test_add_plugins_refuses_missing_files_and_remote_servers(server, fake_layout, fake_query, tmp_path, monkeypatch):
    monkeypatch.setattr(server, "_host_is_local", lambda: True)
    assert "no such file" in reply(server.lw_add_plugins(str(tmp_path / "nope.py")))["error"]
    assert "error" in reply(server.lw_add_plugins(""))
    monkeypatch.setattr(server, "_host_is_local", lambda: False)
    assert "same machine" in reply(server.lw_add_plugins(str(tmp_path / "nope.py")))["error"]
    assert fake_layout.calls == []


def test_flush_unused_plugins_sends_the_command(server, fake_layout):
    reply(server.lw_flush_unused_plugins())
    assert fake_layout.calls == ["FlushUnusedPlugins"]


# --- the ring reads --------------------------------------------------------------

@pytest.fixture
def sdk_plugins(ring, monkeypatch):
    sdk = ring.lwsdk
    for name, value in (("LWITEM_NULL", None), ("LWI_OBJECT", 1), ("LWI_LIGHT", 2), ("LWI_CAMERA", 3),
                        ("LWSRVF_DISABLED", 1), ("LWSRVF_HIDDEN", 2)):
        monkeypatch.setattr(sdk, name, value, raising=False)
    applied = {("DisplacementHandler", 1): ("_Bones", 0), ("DisplacementHandler", 2): ("Bend", 1),
               ("ImageFilterHandler", 1): ("LW_PyNegative", 2)}

    class ItemInfo(object):
        def first(self, kind, parent):
            return "box" if kind == 1 else None

        def next(self, item):
            return None

        def name(self, item):
            return item

        def server(self, item, klass, index):
            hit = applied.get((klass, index))
            return hit[0] if hit else None

        def serverFlags(self, item, klass, index):
            return applied[(klass, index)][1]

    class ServerInfo(object):
        def list(self, klass):
            return ["A", "B"] if klass == "MasterHandler" else []

        def path(self, klass, name):
            if name == "B":
                raise RuntimeError("no path")
            return ""

    monkeypatch.setattr(sdk, "LWItemInfo", ItemInfo, raising=False)
    monkeypatch.setattr(sdk, "LWServerInfo", ServerInfo, raising=False)
    return sdk


def test_ring_lists_an_items_plugins_with_one_based_indexes_and_flags(ring, sdk_plugins):
    out = ring._get_item_servers("box")
    disp = out["classes"]["DisplacementHandler"]
    assert [(e["index"], e["name"]) for e in disp] == [(1, "_Bones"), (2, "Bend")]
    assert disp[0]["flags"]["disabled"] is False and disp[1]["flags"]["disabled"] is True
    assert out["classes"]["ItemMotionHandler"] == []


def test_ring_reads_scene_wide_classes_with_the_null_item(ring, sdk_plugins):
    out = ring._get_item_servers("")
    assert out["item"] is None
    assert [e["name"] for e in out["classes"]["ImageFilterHandler"]] == ["LW_PyNegative"]
    assert out["classes"]["ImageFilterHandler"][0]["flags"]["hidden"] is True


def test_ring_reports_an_unknown_item_and_lists_registered_plugins(ring, sdk_plugins):
    assert "not found" in ring._get_item_servers("ghost")["error"]
    out = ring._list_plugins("MasterHandler")
    assert out["count"] == 2 and out["plugins"][0] == {"name": "A", "path": ""}
    assert "path_error" in out["plugins"][1]
