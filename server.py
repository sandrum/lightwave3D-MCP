"""
server.py

MCP bridge between Claude and LightWave Layout, built on LightWave's
official Command Port.

VERIFIED STATUS (tested live against LightWave 2019.1.5, see PLAN.md for
the full log of what was tried):

- WRITES work end to end. lw.AddNull("TestFromMCP") sent from this
  machine's Python over UDP to Layout's Command Port produced a real Null
  item in the live scene, confirmed visually. Any of the ~800 native
  Layout commands exposed by the bundled `lwcommandport` client (copied
  here from support/python/lwcommandport in the LightWave install) should
  work the same way via lw_run_command below.

- READS now work too, via LWComRing (not LWEVNT_COMMAND - that was a
  confirmed dead end, see PLAN.md). The working mechanism, found in
  NewTek's own bundled sample
  (support/plugins/scripts/Python/Layout/Master/command_port_test.py):
  a Master plug-in calls lwsdk.LWComRing().ringAttach(
  lwsdk.LW_PORT_COMMAND_PORT, self, self.ring_event) and receives Command
  Port traffic wrapped as "{Topic} message". The client-side Ring(topic,
  command) method that formats that wrapper already existed in NewTek's
  bundled lwcommandport client - but it has a real bug under Python 3:
  `"{{0}} {1}".format(topic, command)` produces the literal string
  "{0} message" instead of "{MCP} message" (doubled braces escape to a
  literal brace instead of substituting). Confirmed live via
  _mcp_ring_debug.log. Fixed in lwcommandport/__init__.py.

  See lw_mcp_ring.py for the Master plug-in that must be loaded (Add
  Plugins) AND activated (Master Plugins panel) once per Layout session,
  alongside lw_enable_command_port.py.

Requires: pip install "mcp[cli]"
"""

import json
import math
from typing import Union
import ntpath
import os
import posixpath
import re
import shutil
import struct
import subprocess
import tempfile
import time

try:
    # mcp 2.x renamed FastMCP to MCPServer; the API used here (constructor
    # name, @tool(), run() over stdio, list_tools()) is the same in both.
    from mcp.server.mcpserver import Image, MCPServer
except ImportError:  # mcp 1.x
    from mcp.server.fastmcp import FastMCP as MCPServer, Image

from lwcommandport.layout import Layout
from lwcommandport.modeler import Modeler

import lw_mcp_audio  # WAV files
import lw_mcp_catalog  # a folder of objects
import lw_mcp_compare  # a picture against the scene
import lw_mcp_config  # shared ports/exchange folder - see .env.example
import lw_mcp_contact  # standing one object on another
import lw_mcp_fx  # FX settings and windows
import lw_mcp_instances  # the built-in instancer's settings
import lw_mcp_lwo  # reading object files for lw_get_bounds
import lw_mcp_maps  # texture map names and the material made of them
import lw_mcp_nodevalues  # values of simple nodes in a saved graph
import lw_mcp_projection  # the picture in a light's node graph
import lw_mcp_scenefile  # items in a scene file, for lw_load_from_scene
import lw_mcp_snapshot  # scene rewriting for lw_snapshot
import lw_mcp_view  # where things are in a camera's picture

HOST = lw_mcp_config.HOST
PORT = lw_mcp_config.LAYOUT_PORT
MODELER_PORT = lw_mcp_config.MODELER_PORT

RESPONSE_PATH = lw_mcp_config.exchange_path("_mcp_response.json")
GRAPH_REQUEST_PATH = lw_mcp_config.exchange_path("_mcp_graph_request.json")
MODELER_RESPONSE_PATH = lw_mcp_config.exchange_path("_mcp_modeler_response.json")
CONTENT_RECORD_PATH = lw_mcp_config.exchange_path("_mcp_content_directory.json")


class _PlainReplyServer(MCPServer):
    """Every tool returns its JSON once, as text. With structured output on, a
    `-> str` tool also sends it wrapped as {"result": "<the JSON, escaped>"},
    and that copy is what clients show (PLAN.md "Reply format")."""

    def tool(self, *args, **kwargs):
        kwargs.setdefault("structured_output", False)
        return super().tool(*args, **kwargs)


mcp = _PlainReplyServer("lightwave")


# A ring read sent straight after a command can crash Layout (PLAN.md "Crash
# after a write then a read"), so reads wait this long after the last command.
_READ_SETTLE_SECONDS = 1.0
_last_command = {"at": None}


class _SettlingLayout(Layout):
    """Layout, noting when the last command went out."""

    def _send_command(self, command, args=None):
        if command not in ("AbortRender",) and not command.startswith("{"):
            window = _render_window()
            if window:
                raise RuntimeError(
                    "nothing was sent: LightWave's '%s' window is open. Commands sent now would "
                    "run once it closes, and may hit the wrong item. Wait for the render, or "
                    "have someone click Continue in it (or answer its question)" % window)
        # LightWave closes its Command Port for good at a message that is too long (seen with 5,600
        # bytes), and the ring can't read more than 256.
        size = len(" ".join([command] + [str(arg) for arg in args or []]).encode("utf-8"))
        longest = 255 if command.startswith("{") else 1000
        if size > longest:
            raise ValueError("nothing was sent: this is %d bytes long, and LightWave takes %d. Use shorter "
                             "names or paths" % (size, longest))
        super()._send_command(command, args)
        if not command.startswith("{"):  # "{MCP} ..." is a ring read
            _last_command["at"] = time.monotonic()


# While one of these is open Layout keeps commands for later and then loses the
# selecting ones, so a move meant for an object landed on the camera.
_RENDER_WINDOWS = ("Render Status", "Render Selected Objects")


def _render_window():
    """The title of a render window that Layout is waiting on, or None."""
    if not _host_is_local():
        return None
    return next((title for title in lw_mcp_fx.window_titles() or []
                 if title.startswith(_RENDER_WINDOWS)), None)


def _settle():
    """Give Layout time to finish the last command before a ring read."""
    at = _last_command["at"]
    if at is not None:
        wait = at + _READ_SETTLE_SECONDS - time.monotonic()
        if wait > 0:
            time.sleep(wait)


def _layout():
    return _SettlingLayout(address=HOST, port=PORT)


def _modeler():
    return Modeler(address=HOST, port=MODELER_PORT)


@mcp.tool()
def lw_run_command(command: str, args: list = None) -> str:
    """Send any native LightWave Layout command by name over the Command
    Port (e.g. command="AddLight", args=["Distant"]). This is a direct,
    one-way passthrough to LightWave's command language - the same
    commands available via hotkeys/menus/LScript. Confirmed working with
    AddNull; most of the ~800 commands in lwcommandport/layout/__init__.py
    should behave the same way. There is no response - this only tells
    you the command was sent, not whether LightWave accepted it."""
    lw = _layout()
    method = getattr(lw, command, None)
    if method is None:
        return json.dumps({"error": "no such command: %s" % command})
    try:
        method(*(args or []))
        return json.dumps({"result": "sent %s %s" % (command, args or [])})
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})


@mcp.tool()
def modeler_run_command(command: str, args: list = None) -> str:
    """Send any native LightWave Modeler command by name over Modeler's
    Command Port (a different mechanism than Layout's - see
    lw_enable_modeler_command_port.py). E.g. command="new" for New
    Object, command="boolean" for Boolean CSG, command="load",
    args=["path/to/file.lwo"] to load an object. See the Modeler class
    in lwcommandport/modeler/__init__.py for the full wrapped command
    list (mesh cleanup, extrude/clone/array tools, file ops). One-way,
    no confirmation LightWave accepted it - requires
    lw_enable_modeler_command_port.py to have been run in the current
    Modeler session first."""
    m = _modeler()
    method = getattr(m, command, None)
    if method is None:
        return json.dumps({"error": "no such command: %s" % command})
    try:
        method(*(args or []))
        return json.dumps({"result": "sent %s %s" % (command, args or [])})
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})


MODELER_QUERY_COMMAND = "LW_MCP_ModelerQuery"


def _modeler_query(command, arg="", timeout=5.0):
    """DOES NOT WORK OVER THE NETWORK - kept for the record and in case a
    future in-process invocation path is found. ROADMAP.md item 5:
    confirmed live (three ways, including against NewTek's own bundled
    sample plug-in, not just this project's code) that Modeler's network
    Command Port only reaches native/compiled commands, not
    Python-registered CommandSequence commands like
    lw_mcp_modeler_query.py's LW_MCP_ModelerQuery - unlike Layout, there
    is no LWComRing-style escape hatch for Modeler. This function will
    reliably time out. See PLAN.md "Modeler read path" for the full
    investigation. The plug-in itself works correctly when invoked from
    inside Modeler (e.g. Utilities > Additional menu) - it's specifically
    the external network call that never reaches it."""
    before_mtime = os.path.getmtime(MODELER_RESPONSE_PATH) if os.path.exists(MODELER_RESPONSE_PATH) else None

    cmd_string = ("%s %s %s" % (MODELER_QUERY_COMMAND, command, arg)).strip()
    m = _modeler()
    m._send_command(cmd_string)

    deadline = time.time() + timeout
    while time.time() < deadline:
        if os.path.exists(MODELER_RESPONSE_PATH):
            mtime = os.path.getmtime(MODELER_RESPONSE_PATH)
            if before_mtime is None or mtime > before_mtime:
                try:
                    with open(MODELER_RESPONSE_PATH) as f:
                        return json.load(f)
                except (ValueError, OSError):
                    pass
        time.sleep(0.1)

    return {"error": "timed out - is lw_mcp_modeler_query.py loaded (Add Plugins) in Modeler this session?"}


@mcp.tool()
def modeler_ping() -> str:
    """WILL ALWAYS TIME OUT - confirmed dead end, see PLAN.md "Modeler
    read path". Modeler's network Command Port doesn't route to
    Python-registered plug-in commands (unlike native ones like "new"),
    and Modeler has no LWComRing-style listener mechanism the way Layout
    does. Kept only for the record / in case a future workaround is
    found - don't spend time retrying this."""
    resp = _modeler_query("ping")
    return resp.get("result") or resp.get("error", "no response")


@mcp.tool()
def modeler_get_object_info() -> str:
    """WILL ALWAYS TIME OUT - see modeler_ping's docstring and PLAN.md
    "Modeler read path". Kept for the record only.

    (Intended behavior, unreachable over the network: point count,
    polygon count, and surface names for the foreground layer of the
    object currently open in Modeler, via lw_mcp_modeler_query.py.)"""
    return json.dumps(_modeler_query("get_object_info"))


@mcp.tool()
def lw_create_null(name: str = "MCP_Null") -> str:
    """Create a Null item in the current LightWave scene. Verified
    working: this sends AddNull over the Command Port and LightWave
    creates the item immediately."""
    try:
        _layout().AddNull(name)
        return json.dumps({"result": "sent AddNull %s" % name})
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})


# Item creation and naming (ROADMAP4 category 2). Every result is read back
# from the scene, because LightWave renames on a clash: adding a second
# "Null_A" turns BOTH into "Null_A (1)" and "Null_A (2)", and the same
# happens when renaming onto an existing name or cloning.
_ADD_COMMANDS = {
    "null": ("AddNull", "MCP_Null"), "camera": ("AddCamera", "MCP_Camera"),
    "distant_light": ("AddDistantLight", "MCP_Distant"),
    "point_light": ("AddPointLight", "MCP_Point"),
    "spot_light": ("AddSpotlight", "MCP_Spot"),
    "linear_light": ("AddLinearLight", "MCP_Linear"),
    "area_light": ("AddAreaLight", "MCP_Area"),
}
# Light type -> (command that switches the selected light to it, type number
# lw_get_light_info reports). The five commands take no argument.
_LIGHT_TYPES = {"distant": ("DistantLight", 0), "point": ("PointLight", 1),
                "spot": ("Spotlight", 2), "linear": ("LinearLight", 3),
                "area": ("AreaLight", 4)}


def _scene_items():
    reply = _query("get_scene_info")
    if "result" not in reply:
        return None
    return list(reply["result"].get("items", []))


def _scene_diff(before, after):
    """Compare by how many times each name occurs: an object and a light
    can share a name (LightWave only keeps names unique within a kind), so
    a new item can have a name that is already in the list."""
    seen = {}
    for name in before:
        seen[name] = seen.get(name, 0) + 1
    created = []
    for name in after:
        if seen.get(name, 0) > 0:
            seen[name] -= 1
        else:
            created.append(name)
    gone = []
    for name, left in seen.items():
        gone.extend([name] * left)
    return {"created": created, "renamed_or_removed": gone}


@mcp.tool()
def lw_add_item(kind: str, name: str = None) -> str:
    """Create a Null, Camera or Light and report the names that appeared.
    `kind` is null, camera, distant_light, point_light, spot_light,
    linear_light or area_light (AddNull, AddCamera, AddDistantLight,
    AddPointLight, AddSpotlight, AddLinearLight, AddAreaLight). `name`
    defaults to MCP_Null, MCP_Camera, MCP_Distant... Names with spaces work.

    Confirmed live: all seven create, and the light type reads back as
    Distant 0, Point 1, Spot 2, Linear 3, Area 4. If the name is already
    taken by the same kind of item, LightWave renames BOTH with (1)/(2)
    suffixes, so the result lists `created` and `renamed_or_removed` as
    read from the scene. An object and a light may share a name: no
    renaming happens then.

    Light plug-ins are not offered: AddLight with a name that isn't an
    installed light plug-in makes a broken light (type -1) and pops a
    modal "Plug-in Missing" dialog that blocks Layout."""
    key = str(kind).lower()
    if key not in _ADD_COMMANDS:
        return json.dumps({"error": "kind must be one of: " + ", ".join(sorted(_ADD_COMMANDS))})
    command, default = _ADD_COMMANDS[key]
    item_name = (name or "").strip() or default
    before = _scene_items()
    try:
        getattr(_layout(), command)(item_name)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    time.sleep(0.7)
    after = _scene_items()
    if before is None or after is None:
        return json.dumps({"result": "sent %s %s" % (command, item_name),
                           "warning": "could not read the scene back"})
    result = {"sent": "%s %s" % (command, item_name)}
    result.update(_scene_diff(before, after))
    return json.dumps({"result": result})


@mcp.tool()
def lw_clone_item(item: str, count: int = 1) -> str:
    """Clone an object `count` times (Clone N). `item` is a name or a
    numeric ID. Reports the names that appeared. Confirmed live on a Null:
    `Clone 2` made two clones and all three (the original too) ended up
    with (1)/(2)/(3) suffixes; cloning an item that already had a suffix
    just added the next number. Clone acts on the current item, so it is
    selected by numeric ID first."""
    if not isinstance(count, int) or not 1 <= count <= 100:
        return json.dumps({"error": "count must be a whole number from 1 to 100"})
    item_id, id_resp = _resolve_item_id(item)
    if item_id is None:
        return json.dumps({"error": "could not resolve item", "detail": id_resp})
    before = _scene_items()
    try:
        lw = _layout()
        lw.SelectItem(item_id)
        time.sleep(0.5)
        lw.Clone(count)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    time.sleep(0.5 + 0.2 * count)
    after = _scene_items()
    if before is None or after is None:
        return json.dumps({"result": "sent Clone %d" % count,
                           "warning": "could not read the scene back"})
    result = {"sent": "Clone %d" % count, "id": item_id}
    result.update(_scene_diff(before, after))
    return json.dumps({"result": result})


@mcp.tool()
def lw_rename_item(item: str, new_name: str) -> str:
    """Rename an object, light, camera or bone (Rename). `item` is a name,
    or a numeric ID - bones can only be reached by the ID that
    lw_get_hierarchy reports. Rename acts on the current item, so the item
    is selected by numeric ID first. Confirmed live on a Null, a light, a
    camera and a bone.

    Renaming onto a name that's already used renames BOTH items with
    (1)/(2) suffixes. The result lists the scene's items after the change
    (bones are not in that list - check them with lw_get_hierarchy)."""
    new_name = (new_name or "").strip()
    if not new_name:
        return json.dumps({"error": "new_name is empty"})
    item_id, id_resp = _resolve_item_id(item)
    if item_id is None:
        return json.dumps({"error": "could not resolve item", "detail": id_resp})
    try:
        lw = _layout()
        lw.SelectItem(item_id)
        time.sleep(0.5)
        lw.Rename(new_name)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    time.sleep(0.7)
    items = _scene_items()
    result = {"sent": "Rename %s" % new_name, "id": item_id}
    if items is not None:
        result["items"] = items
    return json.dumps({"result": result})


@mcp.tool()
def lw_set_light_type(light: str, light_type: str) -> str:
    """Change an existing light's type: distant, point, spot, linear or
    area (DistantLight, PointLight, Spotlight, LinearLight, AreaLight -
    bare commands that act on the current light). `light` is a name or a
    numeric ID. The type is read back with lw_get_light_info's numbering
    (Distant 0, Point 1, Spot 2, Linear 3, Area 4). Confirmed live by
    cycling one light through all five. Refuses items that aren't lights."""
    key = str(light_type).lower()
    if key not in _LIGHT_TYPES:
        return json.dumps({"error": "light_type must be one of: " + ", ".join(_LIGHT_TYPES)})
    item_id, id_resp = _resolve_item_id(light, kind="light")
    if item_id is None:
        return json.dumps({"error": "could not resolve light", "detail": id_resp})
    command, expected = _LIGHT_TYPES[key]
    try:
        lw = _layout()
        lw.SelectItem(item_id)
        time.sleep(0.5)
        getattr(lw, command)()
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    time.sleep(0.7)
    result = {"sent": command, "id": item_id, "expected_type": expected}
    info = _query("get_light_info", light)
    result["type"] = info.get("result", {}).get("type")
    return json.dumps({"result": result})


# Selection and deleting (ROADMAP4 category 2, second half).
# mode -> (command, takes a name)
_SELECT_MODES = {
    "by_name": ("SelectByName", True),
    "by_partial_name": ("SelectByPartialName", True),
    "parent": ("SelectParent", False), "child": ("SelectChild", False),
    "next_sibling": ("NextSibling", False), "previous_sibling": ("PreviousSibling", False),
    "first": ("FirstItem", False), "last": ("LastItem", False),
    "next": ("NextItem", False), "previous": ("PreviousItem", False),
    "all_objects": ("SelectAllObjects", False), "all_lights": ("SelectAllLights", False),
    "all_cameras": ("SelectAllCameras", False), "all_bones": ("SelectAllBones", False),
}
_CLEAR_COMMANDS = {"objects": "ClearAllObjects", "lights": "ClearAllLights",
                   "cameras": "ClearAllCameras", "bones": "ClearAllBones"}


def _hierarchy_rows():
    """Every object, light and camera from lw_get_hierarchy, or None if the
    read failed."""
    reply = _query("get_hierarchy")
    if "result" not in reply:
        return None
    return list(reply["result"].get("items", []))


def _names_with_bones(rows):
    names = []
    for row in rows:
        names.append(row.get("name"))
        names.extend(b.get("name") for b in row.get("bones", []))
    return names


def _run_confirmed(auto_confirm, action):
    """Run `action(lw)`, answering LightWave's confirmation dialog for it:
    AutoConfirm 1 before, AutoConfirm 0 after (its default; the setting
    can't be read back, so this assumes it was off)."""
    lw = _layout()
    if auto_confirm:
        lw.AutoConfirm(1)
        time.sleep(0.5)
    try:
        action(lw)
    finally:
        if auto_confirm:
            time.sleep(0.3)
            lw.AutoConfirm(0)


@mcp.tool()
def lw_select(mode: str, name: str = None) -> str:
    """Change what is selected, then report the selection. `mode`:
    by_name / by_partial_name (need `name`; partial picks the first match
    only), parent, child, next_sibling, previous_sibling, first, last,
    next, previous, all_objects, all_lights, all_cameras, all_bones.
    These are SelectByName, SelectByPartialName, SelectParent, SelectChild,
    NextSibling, PreviousSibling, FirstItem, LastItem, NextItem,
    PreviousItem and the four SelectAll commands.

    Confirmed live against lw_get_selection. Selection is tracked per kind:
    a current object, light and camera can all be selected at once, and
    selecting an object leaves the light and camera alone. by_name works
    on objects, lights and cameras. A name that doesn't exist changes
    nothing (no dialog). The relative modes (parent, child, siblings,
    first/last/next/previous) replace the selection with the related
    object, starting from the current object; next_sibling on the last
    sibling stays put, and next/previous walk the scene's item order.
    The all_* modes ADD to the selection and may leave an earlier
    multi-selection in place - a later by-ID select or relative mode
    clears it. all_bones is refused when the scene has no bones: with none
    in the current object, Layout pops a "There are no bones in the
    current object" dialog. Bones are not shown in the reported selection."""
    key = str(mode).lower()
    if key not in _SELECT_MODES:
        return json.dumps({"error": "mode must be one of: " + ", ".join(_SELECT_MODES)})
    command, needs_name = _SELECT_MODES[key]
    name = (name or "").strip()
    if needs_name and not name:
        return json.dumps({"error": "%s needs a name" % key})
    if key == "all_bones":
        rows = _hierarchy_rows()
        if rows is None:
            return json.dumps({"error": "could not read the scene to check for bones"})
        if not any(row.get("bones") for row in rows):
            return json.dumps({"error": "the scene has no bones; Layout would pop a dialog"})
    try:
        lw = _layout()
        if needs_name:
            getattr(lw, command)(name)
        else:
            getattr(lw, command)()
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    time.sleep(0.9)
    reply = _query("get_selection")
    result = {"sent": ("%s %s" % (command, name)).strip()}
    if "result" in reply:
        result["selected"] = reply["result"].get("selected", [])
    return json.dumps({"result": result})


@mcp.tool()
def lw_delete_item(item: str, auto_confirm: bool = True) -> str:
    """DELETE one object, light, camera or bone: SelectItem by numeric ID,
    then ClearSelected. `item` is a name or a numeric ID (bones by the ID
    lw_get_hierarchy reports). The result lists everything that
    disappeared, read from the scene.

    Confirmed live on a null, a light, a camera and a bone. DELETING AN
    OBJECT ALSO DELETES ITS CHILDREN: removing a parent took its child with
    it. ClearSelected acts on the item selected by ID, not on the rest of a
    multi-selection (Light, Camera and a second camera were selected and
    survived).

    The scene's only light can't be deleted: Layout pops "There must be at
    least one light in the scene." (a blocking error, which AutoConfirm
    doesn't answer), and "...at least one camera..." for the only camera -
    both confirmed live. This refuses both up front.

    LightWave asks for confirmation first, and a one-way command can't
    answer it, so by default `auto_confirm=True` turns AutoConfirm on for
    the delete and off again afterwards (it can't be read back; off is
    assumed to be the starting state). With False, the dialog appears and
    Layout waits for a click."""
    item_id, id_resp = _resolve_item_id(item)
    if item_id is None:
        return json.dumps({"error": "could not resolve item", "detail": id_resp})
    before = _hierarchy_rows()
    for prefix, kind, label in (("2", "LIGHT", "light"), ("3", "CAMERA", "camera")):
        if item_id.startswith(prefix) and before is not None:
            if sum(1 for row in before if row.get("type") == kind) <= 1:
                return json.dumps({"error": "%s is the only %s in the scene, and Layout refuses "
                                            "to delete it (a blocking dialog)" % (item, label)})

    def action(lw):
        lw.SelectItem(item_id)
        time.sleep(0.6)
        lw.ClearSelected()
        time.sleep(1.8)

    try:
        _run_confirmed(auto_confirm, action)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    after = _hierarchy_rows()
    result = {"sent": "SelectItem %s, ClearSelected" % item_id}
    if before is None or after is None:
        result["warning"] = "could not read the scene back"
    else:
        result["removed"] = _scene_diff(_names_with_bones(before), _names_with_bones(after))["renamed_or_removed"]
    return json.dumps({"result": result})


@mcp.tool()
def lw_clear_items(kind: str, object: str = None, auto_confirm: bool = True) -> str:
    """DELETE every item of a kind: `kind` is objects, lights, cameras or
    bones (ClearAllObjects, ClearAllLights, ClearAllCameras, ClearAllBones).
    Reports what disappeared.

    Confirmed live: objects removed every object (children included);
    lights and cameras removed every extra one but kept the first light and
    the first camera, so a scene always keeps one of each. bones removes
    only the bones of the CURRENT object, so `object` (a name or numeric
    ID) is required for it and is selected first; another object's bones
    were left alone. `auto_confirm` works as in lw_delete_item."""
    key = str(kind).lower()
    if key not in _CLEAR_COMMANDS:
        return json.dumps({"error": "kind must be one of: " + ", ".join(_CLEAR_COMMANDS)})
    object_id = None
    if key == "bones":
        if not object:
            return json.dumps({"error": "bones needs `object`: ClearAllBones acts on the current object"})
        object_id, id_resp = _resolve_item_id(object)
        if object_id is None:
            return json.dumps({"error": "could not resolve object", "detail": id_resp})
    before = _hierarchy_rows()
    if key == "objects" and before is not None and not any(row.get("type") == "OBJECT" for row in before):
        # sent anyway, Layout stops at "There are no objects in the scene."
        return json.dumps({"result": {"sent": None, "removed": []}})

    def action(lw):
        if object_id is not None:
            lw.SelectItem(object_id)
            time.sleep(0.6)
        getattr(lw, _CLEAR_COMMANDS[key])()
        time.sleep(2.0)

    try:
        _run_confirmed(auto_confirm, action)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    after = _hierarchy_rows()
    result = {"sent": _CLEAR_COMMANDS[key]}
    if before is None or after is None:
        result["warning"] = "could not read the scene back"
    else:
        result["removed"] = _scene_diff(_names_with_bones(before), _names_with_bones(after))["renamed_or_removed"]
    return json.dumps({"result": result})


# Animation and motion (ROADMAP4 category 3): time, keys.
_FRAME_TARGETS = {"first": "GoToFirstFrame", "last": "GoToLastFrame",
                  "next": "NextFrame", "previous": "PreviousFrame",
                  "next_key": "NextKey", "previous_key": "PreviousKey"}


def _timing():
    reply = _query("get_scene_timing")
    return reply.get("result") if "result" in reply else None


@mcp.tool()
def lw_go_to_frame(target: Union[int, float, str]) -> str:
    """Move the playhead and report where it ended up. `target` is a frame
    number, or first, last, next, previous, next_key or previous_key
    (GoToFrame, GoToFirstFrame, GoToLastFrame, NextFrame, PreviousFrame,
    NextKey, PreviousKey). Read back from the scene timing.

    Confirmed live. next/previous move exactly one frame whatever the Step
    field says. next_key/previous_key follow the current item's keys and
    WRAP AROUND: with keys at frames 0 and 30, next_key went 0 -> 30 -> 0
    and previous_key from 0 went to 30. Animated reads (transform, camera,
    light...) are evaluated at this playhead."""
    if isinstance(target, str) and target.lower() in _FRAME_TARGETS:
        command, args = _FRAME_TARGETS[target.lower()], []
    else:
        try:
            frame = float(target)
        except (TypeError, ValueError):
            return json.dumps({"error": "target must be a frame number or one of: "
                                        + ", ".join(_FRAME_TARGETS)})
        if frame != frame or abs(frame) > 1e7:
            return json.dumps({"error": "frame out of range"})
        command, args = "GoToFrame", [int(frame) if frame == int(frame) else frame]
    try:
        getattr(_layout(), command)(*args)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    time.sleep(0.9)
    result = {"sent": " ".join([command] + [str(a) for a in args])}
    timing = _timing()
    if timing is not None:
        result["frame"] = timing["frame"]
        result["time"] = timing["time"]
    return json.dumps({"result": result})


@mcp.tool()
def lw_set_scene_timing(fps: float = None, first_frame: int = None, last_frame: int = None,
                        frame_step: int = None) -> str:
    """Set the scene's frame rate, frame range and Step field
    (FramesPerSecond, FirstFrame, LastFrame, FrameStep) and read the timing
    back. Any can be left out. Confirmed live: each took effect at once and
    read back; changing the frame rate left the playhead's frame number
    alone. first_frame must not be above last_frame (checked against the
    values it would end up with, and refused before anything is sent).
    These are scene settings, not the Default Scene Length preferences for
    new scenes."""
    current = _timing()
    if current is None:
        return json.dumps({"error": "could not read the scene timing"})
    for name, value in (("first_frame", first_frame), ("last_frame", last_frame)):
        if value is not None and (not isinstance(value, int) or isinstance(value, bool)):
            return json.dumps({"error": "%s must be a whole number" % name})
    if frame_step is not None and (not isinstance(frame_step, int) or isinstance(frame_step, bool)
                                   or frame_step < 1):
        return json.dumps({"error": "frame_step must be a whole number, 1 or more"})
    if fps is not None and not fps > 0:
        return json.dumps({"error": "fps must be above 0"})
    new_first = current["first_frame"] if first_frame is None else first_frame
    new_last = current["last_frame"] if last_frame is None else last_frame
    if new_first > new_last:
        return json.dumps({"error": "first_frame (%s) would be above last_frame (%s)"
                                    % (new_first, new_last)})
    if fps is None and first_frame is None and last_frame is None and frame_step is None:
        return json.dumps({"error": "nothing to set"})
    try:
        lw = _layout()
        sent = []
        if fps is not None:
            lw.FramesPerSecond(fps)
            sent.append("FramesPerSecond %s" % fps)
            time.sleep(0.4)
        # keep first <= last at every step of the way
        order = ["first", "last"] if new_first <= current["last_frame"] else ["last", "first"]
        for which in order:
            if which == "first" and first_frame is not None:
                lw.FirstFrame(first_frame)
                sent.append("FirstFrame %d" % first_frame)
                time.sleep(0.4)
            if which == "last" and last_frame is not None:
                lw.LastFrame(last_frame)
                sent.append("LastFrame %d" % last_frame)
                time.sleep(0.4)
        if frame_step is not None:
            lw.FrameStep(frame_step)
            sent.append("FrameStep %d" % frame_step)
            time.sleep(0.4)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    time.sleep(0.5)
    result = {"sent": sent}
    after = _timing()
    if after is not None:
        result["timing"] = after
    return json.dumps({"result": result})


@mcp.tool()
def lw_delete_key(item: str, frame: float) -> str:
    """Delete the keys at one frame of an object, light, camera or bone
    (`item` is a name or numeric ID). Wraps DeleteKey on the item selected
    by ID, and returns the frames that still have keys (from
    lw_get_channels).

    DeleteKey takes SECONDS, not frames: this converts using the scene's
    frame rate. Confirmed live: DeleteKey 30 removed the key at 30 s (frame
    900, the scene-end key), not the key at frame 30; DeleteKey 1.0 removed
    the frame-30 key at 30 fps. It deletes whatever keys sit at that time;
    nothing happens where there is none."""
    timing = _timing()
    if timing is None or not timing.get("fps"):
        return json.dumps({"error": "could not read the frame rate"})
    item_id, id_resp = _resolve_item_id(item, bones=True)
    if item_id is None:
        return json.dumps({"error": "could not resolve item", "detail": id_resp})
    seconds = float(frame) / timing["fps"]
    try:
        lw = _layout()
        lw.SelectItem(item_id)
        time.sleep(0.6)
        lw.DeleteKey(seconds)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    time.sleep(0.8)
    result = {"sent": "DeleteKey %s (frame %s)" % (seconds, frame), "id": item_id}
    if not _is_id(item):
        chans = _query("get_channels", item)
        if "result" in chans:
            keyed = set()
            for channel in chans["result"].get("channels", []):
                keyed.update(k["frame"] for k in channel.get("keys", []))
            result["frames_with_keys"] = sorted(keyed)
    return json.dumps({"result": result})


@mcp.tool()
def lw_set_auto_key(enabled: bool) -> str:
    """Turn Auto Key on or off (AutoKey 1/0) - the checkbox next to Create
    Key in the bottom bar. Confirmed live: with it off, moving an item at
    frame 15 made no key; with it on, moving it at frame 20 made one. The
    setting can't be read back, so no read-back is reported. Layout starts
    with it on, and any tool that sets position/rotation/scale makes keys
    while it is."""
    try:
        _layout().AutoKey(1 if enabled else 0)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    return json.dumps({"result": "sent AutoKey %d" % (1 if enabled else 0)})


def _host_is_local():
    return str(HOST).lower() in ("localhost", "127.0.0.1", "::1")


def _channel_key_frames(name):
    reply = _query("get_channels", name)
    if "result" not in reply:
        return None
    keyed = set()
    for channel in reply["result"].get("channels", []):
        keyed.update(k["frame"] for k in channel.get("keys", []))
    return sorted(keyed)


@mcp.tool()
def lw_offset_item(item: str, position: list = None, rotation: list = None,
                   scale: list = None) -> str:
    """Move, turn or scale an item BY an amount from where it is now, and
    key it at the playhead. `position` and `scale` are [x, y, z] amounts
    added to the current values (AddPosition, AddScale), `rotation` is
    [heading, pitch, bank] in degrees added to the current rotation
    (AddRotation). The item is selected by numeric ID, then CreateKey is
    sent at the playhead's time so the change sticks.

    Confirmed live: AddPosition 1 1 1 after Position 1 2 3 gave (2, 3, 4),
    AddRotation 5 5 5 after 10 20 30 gave 15 25 35, and AddScale 1 1 1
    after Scale 2 gave 3 - scale is ADDED, not multiplied. Without a key
    (Auto Key off) a changed transform is only a temporary value that is
    lost when the playhead moves, which is why this creates one. Returns
    the item's transform read back (rotation in degrees; evaluated at the
    playhead)."""
    for label, value in (("position", position), ("rotation", rotation), ("scale", scale)):
        if value is not None and (not isinstance(value, (list, tuple)) or len(value) != 3
                                  or not all(isinstance(v, (int, float)) and not isinstance(v, bool)
                                             for v in value)):
            return json.dumps({"error": "%s must be three numbers" % label})
    if position is None and rotation is None and scale is None:
        return json.dumps({"error": "nothing to change"})
    timing = _timing()
    if timing is None:
        return json.dumps({"error": "could not read the scene timing"})
    item_id, id_resp = _resolve_item_id(item)
    if item_id is None:
        return json.dumps({"error": "could not resolve item", "detail": id_resp})
    try:
        lw = _layout()
        lw.SelectItem(item_id)
        time.sleep(0.4)
        if position is not None:
            lw.AddPosition(*position)
            time.sleep(0.3)
        if rotation is not None:
            lw.AddRotation(*rotation)
            time.sleep(0.3)
        if scale is not None:
            lw.AddScale(*scale)
            time.sleep(0.3)
        lw.CreateKey(timing["time"])
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    time.sleep(0.8)
    result = {"id": item_id, "keyed_at_frame": timing["frame"]}
    if not _is_id(item):
        now = _query("get_transform", item)
        if "result" in now:
            data = now["result"]
            result["position"] = data.get("position")
            result["rotation_degrees"] = [v * 180.0 / 3.141592653589793
                                          for v in data.get("rotation", [])]
            result["scale"] = data.get("scale")
    return json.dumps({"result": result})


@mcp.tool()
def lw_save_motion(item: str, filename: str) -> str:
    """Save an item's motion (its keyframes on all nine channels) to a
    .mot file (SaveMotion, on the item selected by numeric ID). `filename`
    is an absolute path on the machine LightWave runs on. Confirmed live:
    a keyed null saved a 948-byte LWMO file. When LightWave runs on this
    machine the result says whether the file now exists."""
    if not filename or not str(filename).strip():
        return json.dumps({"error": "filename is empty"})
    item_id, id_resp = _resolve_item_id(item)
    if item_id is None:
        return json.dumps({"error": "could not resolve item", "detail": id_resp})
    try:
        lw = _layout()
        lw.SelectItem(item_id)
        time.sleep(0.5)
        lw.SaveMotion(filename)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    time.sleep(1.2)
    result = {"sent": "SaveMotion %s" % filename, "id": item_id}
    if _host_is_local():
        result["file_written"] = os.path.exists(filename)
    return json.dumps({"result": result})


@mcp.tool()
def lw_load_motion(item: str, filename: str) -> str:
    """Load a .mot motion file onto an item (LoadMotion, on the item
    selected by numeric ID), replacing its keys. Confirmed live: a null
    with one key took on a saved null's keys at frames 0 and 30. Returns
    the frames that now have keys. Refuses a missing file when LightWave
    runs on this machine."""
    if not filename or not str(filename).strip():
        return json.dumps({"error": "filename is empty"})
    if _host_is_local() and not os.path.isfile(filename):
        return json.dumps({"error": "no such file: %s" % filename})
    item_id, id_resp = _resolve_item_id(item)
    if item_id is None:
        return json.dumps({"error": "could not resolve item", "detail": id_resp})
    try:
        lw = _layout()
        lw.SelectItem(item_id)
        time.sleep(0.5)
        lw.LoadMotion(filename)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    time.sleep(1.2)
    result = {"sent": "LoadMotion %s" % filename, "id": item_id}
    if not _is_id(item):
        frames = _channel_key_frames(item)
        if frames is not None:
            result["frames_with_keys"] = frames
    return json.dumps({"result": result})


# Object Properties writes (ROADMAP4 category 4). Each setting: the command,
# and what must already be on (checked against lw_get_object_properties so
# a command that would only raise a warning is never sent).
_EDGE_NAMES = ("silhouette", "unshared", "crease", "surface", "other", "patch", "intersection")
_OBJECT_FLAG_COMMANDS = {
    "matte": ("MatteObject", "flags", "matte"),
    "distance_dissolve": ("DistanceDissolve", "flags", "distance_dissolve"),
    "bump_enable": ("BumpDisplacement", "flags", "bump_enable"),
    "cast_shadow": ("CastShadow", "shadow_options", "cast"),
    "receive_shadow": ("ReceiveShadow", "shadow_options", "receive"),
    "self_shadow": ("SelfShadow", "shadow_options", "self"),
    "shrink_edges_with_distance": ("ShrinkEdgesWithDistance", "edge_options", "shrink_with_distance"),
    "unseen_by_camera": ("UnseenByCamera", "flags", "unseen_by_camera"),
    "unseen_by_rays": ("UnseenByRays", "flags", "unseen_by_rays"),
    "unseen_by_radiosity": ("UnseenByRadiosity", "flags", "unseen_by_radiosity"),
    "unaffected_by_fog": ("UnaffectedByFog", "flags", "unaffected_by_fog"),
}


def _object_properties(name):
    reply = _query("get_object_properties", name)
    return reply.get("result") if "result" in reply and "error" not in reply["result"] else None


def _pair(value):
    """A [display, render] pair, whether the ring sent a list or the older
    "(3, 3)" text."""
    if isinstance(value, str):
        import ast
        value = ast.literal_eval(value)
    return [float(v) for v in value]


def _number(value, low=None, high=None):
    ok = isinstance(value, (int, float)) and not isinstance(value, bool) and value == value
    return ok and (low is None or value >= low) and (high is None or value <= high)


@mcp.tool()
def lw_set_object_properties(item: str, dissolve: float = None, fog_level: float = None,
                             shadow_offset: float = None, bump_distance: float = None,
                             max_dissolve_distance: float = None, particle_thickness: float = None,
                             line_thickness: float = None, edge_thickness: list = None,
                             edge_options: dict = None, edge_color: list = None,
                             edge_z_scale: float = None, matte_color: list = None,
                             shrink_edges_nominal_distance: float = None,
                             patch_level: list = None, metaball_resolution: list = None) -> str:
    """Set an object's Object Properties; any can be left out. `item` is the
    object's NAME (the values are read back by name). Wraps ObjectDissolve,
    FogLevel, ShadowOffset, BumpDisplacementDistance, MaxDissolveDistance,
    ParticleThickness, LineThickness, PolygonEdgeThickness,
    PolygonEdgeFlags, PolygonEdgeColor, PolygonEdgeZScale, MatteColor,
    ShrinkEdgesNominalDistance, SubPatchLevel, MetaballResolution. Returns
    what was sent and the value read back for each (`mismatches` lists any
    that differ).

    Units, all confirmed live: `dissolve` and `fog_level` are fractions
    0-1 (0.5 = 50%); `edge_z_scale` is 0-1 (1.5 was clamped to 1);
    `edge_thickness` is seven numbers - silhouette, unshared, crease,
    surface, other, patch, intersection; `edge_options` is a dict of
    {silhouette, unshared, crease, surface, other, patch, intersection:
    true/false} (PolygonEdgeFlags is a bitmask; names not given keep
    their value); `edge_color`/`matte_color` are [r, g, b];
    `patch_level` and `metaball_resolution` are [display, render].
    `line_thickness` also sets the particle head and tail thickness, so it is
    sent first; a `particle_thickness` given with it then overrides the head.

    Needs something on first, and is refused otherwise (LightWave only
    shows a warning): `matte_color` needs the matte (lw_set_object_flag
    matte), `max_dissolve_distance` needs distance_dissolve,
    `shrink_edges_nominal_distance` needs shrink_edges_with_distance,
    `edge_color`/`edge_z_scale` need an edge option on.

    Not covered - sent with no visible effect at any value tried:
    BumpDisplacementOrder, DisplacementMapOrder, SubdivisionOrder and
    PolygonSize. SubPatchUV doesn't exist in 2019.1.5 ("Unknown
    command")."""
    spec = {}
    checks = (
        ("dissolve", dissolve, 0, 1), ("fog_level", fog_level, 0, 1),
        ("shadow_offset", shadow_offset, 0, None), ("bump_distance", bump_distance, 0, None),
        ("max_dissolve_distance", max_dissolve_distance, 0, None),
        ("particle_thickness", particle_thickness, 0, None),
        ("line_thickness", line_thickness, 0, None), ("edge_z_scale", edge_z_scale, 0, 1),
        ("shrink_edges_nominal_distance", shrink_edges_nominal_distance, 0, None),
    )
    for key, value, low, high in checks:
        if value is not None:
            if not _number(value, low, high):
                return json.dumps({"error": "%s must be a number%s" % (
                    key, " from %s to %s" % (low, high) if high is not None else " of %s or more" % low)})
            spec[key] = value
    for key, value, count in (("edge_thickness", edge_thickness, 7), ("edge_color", edge_color, 3),
                              ("matte_color", matte_color, 3), ("patch_level", patch_level, 2),
                              ("metaball_resolution", metaball_resolution, 2)):
        if value is not None:
            if (not isinstance(value, (list, tuple)) or len(value) != count
                    or not all(_number(v, 0) for v in value)):
                return json.dumps({"error": "%s must be %d numbers, none negative" % (key, count)})
            spec[key] = list(value)
    if edge_options is not None:
        if (not isinstance(edge_options, dict) or not edge_options
                or any(k not in _EDGE_NAMES or not isinstance(v, bool) for k, v in edge_options.items())):
            return json.dumps({"error": "edge_options must be a dict of %s: true/false"
                                        % ", ".join(_EDGE_NAMES)})
        spec["edge_options"] = dict(edge_options)
    if not spec:
        return json.dumps({"error": "nothing to set"})

    now = _object_properties(item)
    if now is None:
        return json.dumps({"error": "could not read object %s" % item})
    edges_after = dict(now.get("edge_options", {}))
    edges_after.update(spec.get("edge_options", {}))
    any_edge = any(edges_after.get(n) for n in _EDGE_NAMES)
    needs = (("matte_color", now.get("flags", {}).get("matte"), "the matte is off (set the matte flag first)"),
             ("max_dissolve_distance", now.get("flags", {}).get("distance_dissolve"),
              "distance_dissolve is off"),
             ("shrink_edges_nominal_distance", now.get("edge_options", {}).get("shrink_with_distance"),
              "shrink_edges_with_distance is off"),
             ("edge_color", any_edge, "no edge option is on"),
             ("edge_z_scale", any_edge, "no edge option is on"))
    for key, ok, why in needs:
        if key in spec and not ok:
            return json.dumps({"error": "%s refused: %s" % (key, why)})

    item_id, id_resp = _resolve_item_id(item, kind="object")
    if item_id is None:
        return json.dumps({"error": "could not resolve object", "detail": id_resp})
    plain = (("dissolve", "ObjectDissolve"), ("fog_level", "FogLevel"),
             ("shadow_offset", "ShadowOffset"), ("bump_distance", "BumpDisplacementDistance"),
             ("max_dissolve_distance", "MaxDissolveDistance"),
             ("line_thickness", "LineThickness"), ("particle_thickness", "ParticleThickness"),
             ("edge_z_scale", "PolygonEdgeZScale"),
             ("shrink_edges_nominal_distance", "ShrinkEdgesNominalDistance"))
    sent = []
    try:
        lw = _layout()
        lw.SelectItem(item_id)
        time.sleep(0.5)

        def send(command, *args):
            getattr(lw, command)(*args)
            sent.append(" ".join([command] + [str(a) for a in args]))
            time.sleep(0.4)

        # The edge flags go first: edge colour and z scale are refused by
        # LightWave (a warning that blocks at Medium) until an edge is on.
        if "edge_options" in spec:
            edges_after.update(spec["edge_options"])
            mask = sum(1 << i for i, n in enumerate(_EDGE_NAMES) if edges_after.get(n))
            send("PolygonEdgeFlags", mask)
        for key, command in plain:
            if key in spec:
                send(command, spec[key])
        if "edge_thickness" in spec:
            send("PolygonEdgeThickness", *spec["edge_thickness"])
        if "edge_color" in spec:
            send("PolygonEdgeColor", *spec["edge_color"])
        if "matte_color" in spec:
            send("MatteColor", *spec["matte_color"])
        if "patch_level" in spec:
            send("SubPatchLevel", *[int(v) for v in spec["patch_level"]])
        if "metaball_resolution" in spec:
            send("MetaballResolution", *spec["metaball_resolution"])
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc), "sent": sent})
    time.sleep(0.6)
    after = _object_properties(item)
    result = {"sent": sent}
    if after is None:
        result["warning"] = "could not read the object back"
        return json.dumps({"result": result})
    expect = {
        "dissolve": ("dissolve", None), "fog_level": ("fog_level", None),
        "shadow_offset": ("shadow_offset", None), "bump_distance": ("bump_distance", None),
        "max_dissolve_distance": ("max_dissolve_distance", None),
        "edge_z_scale": ("edge_z_scale", None),
        "shrink_edges_nominal_distance": ("shrink_edges_nominal_distance", None),
        "matte_color": ("matte_color", None), "edge_color": ("edge_color", None),
    }
    read_back, mismatches = {}, []

    def close(a, b):
        return abs(float(a) - float(b)) < 1e-4

    for key, (field, _unused) in expect.items():
        if key in spec:
            got = after.get(field)
            read_back[key] = got
            wanted = spec[key] if isinstance(spec[key], list) else [spec[key]]
            have = got if isinstance(got, list) else [got]
            try:
                same = len(wanted) == len(have) and all(close(a, b) for a, b in zip(wanted, have))
            except (TypeError, ValueError):
                same = False
            if not same:
                mismatches.append(key)
    for key, kind in (("particle_thickness", "particle_head"), ("line_thickness", "line")):
        if key in spec:
            got = after.get("thickness", {}).get(kind)
            read_back[key] = got
            if got is None or not close(got, spec[key]):
                mismatches.append(key)
    if "edge_thickness" in spec:
        order = ("silhouette", "unshared", "crease", "surface", "other", "patch", "intersection")
        got = [after.get("thickness", {}).get(n) for n in order]
        read_back["edge_thickness"] = got
        if any(g is None or not close(g, w) for g, w in zip(got, spec["edge_thickness"])):
            mismatches.append("edge_thickness")
    if "edge_options" in spec:
        got = dict((n, after.get("edge_options", {}).get(n)) for n in spec["edge_options"])
        read_back["edge_options"] = got
        if got != spec["edge_options"]:
            mismatches.append("edge_options")
    for key, field in (("patch_level", "patch_level"), ("metaball_resolution", "metaball_resolution")):
        if key in spec:
            try:
                got = _pair(after.get(field))
            except (TypeError, ValueError, SyntaxError):
                got = after.get(field)
            read_back[key] = got
            try:
                same = len(got) == 2 and all(close(a, b) for a, b in zip(got, spec[key]))
            except (TypeError, ValueError):
                same = False
            if not same:
                mismatches.append(key)
    result["read_back"] = read_back
    result["mismatches"] = mismatches
    return json.dumps({"result": result})


@mcp.tool()
def lw_set_object_flag(item: str, flag: str, enabled: bool) -> str:
    """Switch one Object Properties toggle to a known state. `item` is the
    object's NAME. `flag`: matte, distance_dissolve, bump_enable,
    cast_shadow, receive_shadow, self_shadow, shrink_edges_with_distance,
    unseen_by_camera, unseen_by_rays, unseen_by_radiosity,
    unaffected_by_fog.

    These commands (MatteObject, DistanceDissolve, BumpDisplacement,
    CastShadow, ReceiveShadow, SelfShadow, ShrinkEdgesWithDistance,
    UnseenByCamera, UnseenByRays, UnseenByRadiosity, UnaffectedByFog) are
    argument-less toggles - each flipped its flag every time, confirmed
    live with lw_get_object_properties. Because that read exists, this
    reads the current state and only sends the toggle when it differs, then
    reads the result back. New objects start with all three shadow options
    on and everything else off.

    The morph toggles (MorphSurfaces, MorphMTSE) are real toggles too but
    only work once the object has a morph target and a Morph Amount other
    than 0% (otherwise a dialog: "This option only applies when Morph
    Amount is not 0%"), so they're not offered here. ShadeEdges toggles
    something this read can't see."""
    key = str(flag).lower()
    if key not in _OBJECT_FLAG_COMMANDS:
        return json.dumps({"error": "flag must be one of: " + ", ".join(_OBJECT_FLAG_COMMANDS)})
    command, group, field = _OBJECT_FLAG_COMMANDS[key]
    before = _object_properties(item)
    if before is None:
        return json.dumps({"error": "could not read object %s" % item})
    current = bool(before.get(group, {}).get(field))
    result = {"flag": key, "was": current}
    if current != bool(enabled):
        item_id, id_resp = _resolve_item_id(item, kind="object")
        if item_id is None:
            return json.dumps({"error": "could not resolve object", "detail": id_resp})
        try:
            lw = _layout()
            lw.SelectItem(item_id)
            time.sleep(0.5)
            getattr(lw, command)()
        except Exception as exc:  # noqa: BLE001
            return json.dumps({"error": str(exc)})
        result["sent"] = command
        time.sleep(0.8)
    else:
        result["sent"] = None
    after = _object_properties(item)
    if after is not None:
        result["now"] = bool(after.get(group, {}).get(field))
    return json.dumps({"result": result})


# Light Properties writes (ROADMAP4 category 5).
_LIGHT_SHADOW_COMMAND_VALUES = {"off": 0, "raytrace": 1}
# flag -> (command, where to read it, inverted: the read is the opposite)
_LIGHT_FLAG_COMMANDS = {
    "affect_diffuse": ("AffectDiffuse", "flags", "no_diffuse", True),
    "affect_specular": ("AffectSpecular", "flags", "no_specular", True),
    "affect_opengl": ("AffectOpenGL", "flags", "no_opengl", True),
    "volumetric": ("VolumetricLighting", "flags", "volumetric", False),
    "visible_to_camera": ("LightVisibleToCamera", "flags", "visible_to_camera", False),
    "cast_shadows": ("LightCastsShadows", "flags", "cast_shadows", False),
    "lens_flare": ("LensFlare", "flags", "lens_flare", False),
    "use_nodes": ("LightUseNodes", None, "nodes_enabled", False),
}


def _light_properties(name):
    reply = _query("get_light_properties", name)
    return reply.get("result") if "result" in reply and "error" not in reply["result"] else None


@mcp.tool()
def lw_set_light_properties(light: str, shadow_type: str = None, shadow_color: list = None,
                            edge_angle: float = None) -> str:
    """Set a light's shadow type, shadow colour and spotlight edge angle,
    and report what was read back. `light` is the light's NAME. Wraps
    ShadowType, ShadowColor and LightEdgeAngle (the cone angle is in
    lw_set_light).

    `shadow_type` is "off" or "raytrace" (ShadowType 0/1, confirmed live).
    ShadowType 2, the old shadow map, changes nothing in 2019, and the
    ShadowMapSize / ShadowMapFuzziness / ShadowMapAngle / ShadowMapFitCone /
    CacheShadowMap commands showed no effect either, so none are offered.
    `shadow_color` is [r, g, b]. `edge_angle` is in DEGREES (10 read back as
    0.1745 rad) and is only accepted for a spotlight, where a cone has
    meaning. The read-back `cone_angles` [cone, edge] is in degrees too.

    Not offered: LightSamples (no readable effect on any light type),
    SaveLight, ProjectionImage, and the buffer-group commands. The stub's
    DoubleSidedAreaLights and AffectCaustics don't exist in 2019.1.5
    ("Unknown command")."""
    spec = {}
    if shadow_type is not None:
        key = str(shadow_type).lower()
        if key not in _LIGHT_SHADOW_COMMAND_VALUES:
            return json.dumps({"error": "shadow_type must be off or raytrace"})
        spec["shadow_type"] = key
    if shadow_color is not None:
        if (not isinstance(shadow_color, (list, tuple)) or len(shadow_color) != 3
                or not all(_number(v, 0) for v in shadow_color)):
            return json.dumps({"error": "shadow_color must be three numbers, none negative"})
        spec["shadow_color"] = list(shadow_color)
    if edge_angle is not None:
        if not _number(edge_angle, 0, 180):
            return json.dumps({"error": "edge_angle must be a number of degrees from 0 to 180"})
        spec["edge_angle"] = edge_angle
    if not spec:
        return json.dumps({"error": "nothing to set"})
    now = _light_properties(light)
    if now is None:
        return json.dumps({"error": "could not read light %s" % light})
    if "edge_angle" in spec and now.get("type") != 2:
        return json.dumps({"error": "edge_angle only applies to a spotlight (this light's type is %s)"
                                    % now.get("type")})
    item_id, id_resp = _resolve_item_id(light, kind="light")
    if item_id is None:
        return json.dumps({"error": "could not resolve light", "detail": id_resp})
    sent = []
    try:
        lw = _layout()
        lw.SelectItem(item_id)
        time.sleep(0.5)
        if "shadow_type" in spec:
            lw.ShadowType(_LIGHT_SHADOW_COMMAND_VALUES[spec["shadow_type"]])
            sent.append("ShadowType %d" % _LIGHT_SHADOW_COMMAND_VALUES[spec["shadow_type"]])
            time.sleep(0.4)
        if "shadow_color" in spec:
            lw.ShadowColor(*spec["shadow_color"])
            sent.append("ShadowColor %s" % " ".join(str(v) for v in spec["shadow_color"]))
            time.sleep(0.4)
        if "edge_angle" in spec:
            lw.LightEdgeAngle(spec["edge_angle"])
            sent.append("LightEdgeAngle %s" % spec["edge_angle"])
            time.sleep(0.4)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc), "sent": sent})
    time.sleep(0.6)
    after = _light_properties(light)
    result = {"sent": sent}
    if after is None:
        result["warning"] = "could not read the light back"
        return json.dumps({"result": result})
    read_back, mismatches = {}, []
    if "shadow_type" in spec:
        read_back["shadow_type"] = after.get("shadow_type_name")
        if read_back["shadow_type"] != spec["shadow_type"]:
            mismatches.append("shadow_type")
    if "shadow_color" in spec:
        got = after.get("shadow_color")
        read_back["shadow_color"] = got
        try:
            same = len(got) == 3 and all(abs(a - b) < 1e-4 for a, b in zip(got, spec["shadow_color"]))
        except (TypeError, ValueError):
            same = False
        if not same:
            mismatches.append("shadow_color")
    if "edge_angle" in spec:
        cones = after.get("cone_angles") or []
        cones = _degrees(cones)
        degrees = cones[1] if len(cones) == 2 else None
        read_back["edge_angle"] = degrees
        read_back["cone_angles"] = cones
        if degrees is None or abs(degrees - spec["edge_angle"]) > 1e-3:
            mismatches.append("edge_angle")
    result["read_back"] = read_back
    result["mismatches"] = mismatches
    return json.dumps({"result": result})


@mcp.tool()
def lw_set_light_flag(light: str, flag: str, enabled: bool) -> str:
    """Switch one Light Properties toggle to a known state. `light` is the
    light's NAME. `flag`: affect_diffuse, affect_specular, affect_opengl,
    volumetric, visible_to_camera, cast_shadows, lens_flare, use_nodes.

    These commands (AffectDiffuse, AffectSpecular, AffectOpenGL,
    VolumetricLighting, LightVisibleToCamera, LightCastsShadows,
    LensFlare, LightUseNodes) are argument-less toggles - each flipped its
    flag every time on distant, point, spot and area lights, confirmed live
    with lw_get_light_properties. The read stores affect_* as "no_*", so
    `enabled` means what the checkbox says. Because the state can be read,
    this reads it first and only sends the toggle when it differs, then
    reads the result back. This is how LightVisibleToCamera and
    LightCastsShadows, which could not be set to a known state before, are
    now set."""
    key = str(flag).lower()
    if key not in _LIGHT_FLAG_COMMANDS:
        return json.dumps({"error": "flag must be one of: " + ", ".join(_LIGHT_FLAG_COMMANDS)})
    command, group, field, inverted = _LIGHT_FLAG_COMMANDS[key]

    def state(props):
        raw = bool(props.get(group, {}).get(field)) if group else bool(props.get(field))
        return (not raw) if inverted else raw

    before = _light_properties(light)
    if before is None:
        return json.dumps({"error": "could not read light %s" % light})
    current = state(before)
    result = {"flag": key, "was": current}
    if current != bool(enabled):
        item_id, id_resp = _resolve_item_id(light, kind="light")
        if item_id is None:
            return json.dumps({"error": "could not resolve light", "detail": id_resp})
        try:
            lw = _layout()
            lw.SelectItem(item_id)
            time.sleep(0.5)
            getattr(lw, command)()
        except Exception as exc:  # noqa: BLE001
            return json.dumps({"error": str(exc)})
        result["sent"] = command
        time.sleep(0.8)
    else:
        result["sent"] = None
    after = _light_properties(light)
    if after is not None:
        result["now"] = state(after)
    return json.dumps({"result": result})


# Projected pictures (PLAN.md "Light nodes and projected pictures").
def _light_graph(light_id, folder, text=None):
    """The text of a light's node graph, after loading `text` into it if given.
    Raises ValueError. The path has to be quoted, or LightWave writes nothing."""
    lw = _layout()
    if text is not None:
        path = os.path.join(folder, "load.txt")
        with open(path, "w", encoding="utf-8", newline="\r\n") as handle:
            handle.write(text)
        lw._send_command("LightLoadNodes", [light_id, '"%s"' % path])
        time.sleep(0.8)
    path = os.path.join(folder, "save_%d.txt" % len(os.listdir(folder)))
    lw._send_command("LightSaveNodes", [light_id, '"%s"' % path])
    deadline = time.monotonic() + 5
    while True:
        time.sleep(0.2)
        try:
            with open(path, encoding="utf-8", errors="surrogateescape") as handle:
                found = handle.read()
            if "{ Connections" in found and found.rstrip().endswith("}"):
                return found
        except OSError:
            pass
        if time.monotonic() > deadline:
            raise ValueError("LightWave did not save the light's nodes; a dialog may be open")


def _light_for_nodes(light):
    """(light's ID, its type number, None) or (None, None, error reply)."""
    if not _host_is_local():
        return None, None, json.dumps({"error": "this exchanges the light's nodes as a file, "
                                                "which needs LightWave on the same machine as "
                                                "the server"})
    info = _query("get_light_info", light).get("result") or {}
    if "type" not in info:
        return None, None, json.dumps({"error": "could not read light %s" % light,
                                       "detail": info})
    light_id, id_resp = _resolve_item_id(light, kind="light")
    if light_id is None:
        return None, None, json.dumps({"error": "%s is not a light" % light, "detail": id_resp})
    return light_id, info["type"], None


@mcp.tool()
def lw_set_light_projection(light: str, image: str, size: float = 1.0,
                            repeat: bool = False) -> str:
    """Make a light project a picture, like a slide projector, a stained-glass
    window or a gobo (light shaped by leaves, blinds...). `light` is its name,
    `image` the absolute path of a picture file. It is upright and unmirrored as
    seen from the light, and moves and turns with it.

    `size` is the picture's width, its height follows from the file. For a spot
    light 1 means as wide as the cone, and it grows with distance, like a real
    projector's; the cone cuts the corners off. For distant, point, area and linear
    lights it is metres and the same at every distance. Outside the picture the
    light is dark, unless `repeat` tiles it.

    The picture multiplies the light's color, so a white light shows it as it is.
    Set it again after changing the light's type, since the size means something
    else then. Calling this again replaces the picture; lw_remove_light_projection takes it
    off. It is made of light nodes: an Image node wired into the light shader's
    Illumination Color, switched on with "use_nodes" (LightWave 2019 has no
    projection image setting any more). For other light nodes give the node tools
    "light:<name>" as `surface`. lw_snapshot shows the result. Needs LightWave on
    this machine."""
    if not _is_number(size) or size <= 0:
        return json.dumps({"error": "size must be a number above 0"})
    if not _is_abs_path(str(image)):
        return json.dumps({"error": "image must be an absolute path"})
    light_id, kind, error = _light_for_nodes(light)
    if error:
        return error
    loaded = json.loads(lw_load_image(image))
    if "error" in loaded:
        return json.dumps(loaded)
    width, height = loaded["result"]["image"].get("size") or (0, 0)
    if not width or not height:
        return json.dumps({"error": "could not read the picture's size"})
    # A spot light's nodes see its cone as 2 wide at any distance, with Y pointing
    # down; other lights see metres, with Y up.
    spot = kind == _LIGHT_TYPES["spot"][1]
    across = float(size) * (2 if spot else 1)
    scale = (across, across * height / width * (-1 if spot else 1))
    folder = tempfile.mkdtemp(prefix="lwmcp_")
    try:
        before = _light_graph(light_id, folder)
        was = lw_mcp_projection.picture(before)
        after = _light_graph(light_id, folder, lw_mcp_projection.with_picture(
            before, str(image), scale, repeat))
        now = lw_mcp_projection.picture(after)
        if (not now or not now.get("filename") or not now["scale"]
                or not _same_path(_full_path(now["filename"]), str(image))
                or now["repeat"] != bool(repeat)
                or any(abs(a - b) > 1e-5 * max(1, abs(b)) for a, b in zip(now["scale"], scale))):
            why = "the light's nodes read back differently"
            if now and lw_mcp_nodevalues.TILES in (now.get("filename") or ""):
                why = ("this picture is one tile of a tile set that is loaded (`read`), and LightWave "
                       "uses the whole set instead. Use a copy of the file with another name, or "
                       "remove the set with lw_remove_image first if nothing needs it")
            back = lw_mcp_projection.picture(_light_graph(light_id, folder, before)) == was
            return json.dumps({"error": why + (". The light is as it was" if back else
                                               ". The light's old nodes could not be put back"),
                               "read": now})
    except (OSError, ValueError) as exc:
        return json.dumps({"error": str(exc)})
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    switch = json.loads(lw_set_light_flag(light, "use_nodes", True))
    if not switch.get("result", {}).get("now"):
        return json.dumps({"error": "the picture is set, but the light's nodes could not be "
                                    "switched on", "detail": switch})
    result = {"light": light, "image": str(image), "node": now["node"], "repeat": now["repeat"],
              "size": size, "size_means": "part of the cone's width" if spot else "metres"}
    if was and was.get("type") != "Image":
        result["note"] = "%s fed the light's color before and is now unconnected" % was["node"]
    return json.dumps({"result": result})


@mcp.tool()
def lw_remove_light_projection(light: str) -> str:
    """Take the projected picture off a light (lw_set_light_projection), leaving
    its other nodes alone. `light` is the light's name. The picture stays in the
    Image Editor. Needs LightWave on this machine."""
    light_id, _, error = _light_for_nodes(light)
    if error:
        return error
    folder = tempfile.mkdtemp(prefix="lwmcp_")
    try:
        before = _light_graph(light_id, folder)
        was = lw_mcp_projection.picture(before)
        edited = lw_mcp_projection.without_picture(before)
        if edited is None:
            return json.dumps({"error": "%s projects no picture" % light, "feeding_color": was})
        now = lw_mcp_projection.picture(_light_graph(light_id, folder, edited))
    except (OSError, ValueError) as exc:
        return json.dumps({"error": str(exc)})
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    if now is not None:
        return json.dumps({"error": "the picture is still there", "read": now})
    return json.dumps({"result": {"light": light, "removed": _full_path(was.get("filename") or "")}})


# Camera Properties writes (ROADMAP4 category 6).
_FIELD_RENDERING = {"off": 0, "even": 1, "odd": 2}
_RADIANS = 3.141592653589793


def _camera_properties(name):
    reply = _query("get_camera_properties", name)
    return reply.get("result") if "result" in reply and "error" not in reply["result"] else None


# param -> (command, check(value), read(props) -> comparable, sent value, needs)
# `needs` names the flags the command is ignored without (checked first).
_CAMERA_VALUES = (
    ("focal_distance", "FocalDistance", lambda v: _number(v, 0), lambda p: p.get("focal_distance"),
     ("depth_of_field",)),
    ("diaphragm_sides", "DiaphragmSides", lambda v: _number(v, 0, 64) and v == int(v),
     lambda p: (p.get("diaphragm") or [None])[0], ("depth_of_field",)),
    ("diaphragm_rotation", "DiaphragmRotation", lambda v: _number(v, -360, 360),
     lambda p: (p.get("diaphragm") or [0, None])[1] * 180.0 / _RADIANS, ("depth_of_field",)),
    ("pixel_aspect", "PixelAspect", lambda v: _number(v, 0.01, 100), lambda p: p.get("pixel_aspect"), None),
    ("film_height", "FilmHeight", lambda v: _number(v, 1e-6), lambda p: (p.get("film_size") or [0, None])[1], None),
    ("blur_length", "BlurLength", lambda v: _number(v, 0, 10), lambda p: p.get("blur_length"),
     ("particle_or_motion_blur",)),
    ("motion_blur_passes", "MotionBlurSubFrames", lambda v: _number(v, 1, 1000) and v == int(v),
     lambda p: p.get("motion_blur_passes"), None),
    ("antialiasing", "Antialiasing", lambda v: _number(v, 0, 8) and v == int(v),
     lambda p: p.get("antialiasing"), None),
    ("oversampling", "Oversampling", lambda v: _number(v, 0, 10), lambda p: p.get("oversampling"), None),
    ("eye_separation", "EyeSeparation", lambda v: _number(v, 0), lambda p: p.get("eye_separation"), ("stereo",)),
    ("convergence_point", "ConvergencePoint", lambda v: _number(v, 0),
     lambda p: p.get("convergence_point"), ("stereo", "use_convergence_point")),
    ("convergence_toe_in", "ConvergenceToeIn", lambda v: _number(v, 0, 10),
     lambda p: p.get("convergence_toe_in"), ("stereo", "use_convergence_point")),
)
# Order the commands go out in: the scene-size ones first, the region last.
_CAMERA_SEND_FIRST = ("resolution_preset", "resolution_multiplier", "overscan")

# flag -> (command, how it is sent, where it is read)
_CAMERA_FLAG_COMMANDS = {
    "depth_of_field": ("DepthOfField", "toggle", lambda p: bool(p["flags"]["depth_of_field"])),
    "particle_blur": ("ParticleBlur", "toggle", lambda p: bool(p["flags"]["particle_blur"])),
    "stereo": ("Stereoscopic", "toggle", lambda p: bool(p["flags"]["stereo"])),
    "use_convergence_point": ("UseConvergencePoint", "toggle", lambda p: bool(p["using_convergence_point"])),
    "limited_region": ("LimitedRegion", "argument", lambda p: bool(p["flags"]["limited_region"])),
    "motion_blur": ("MotionBlur", "argument", lambda p: p.get("motion_blur_mode", 0) != 0),
}


def _camera_missing_needs(props, needs):
    states = {"stereo": bool(props["flags"]["stereo"]),
              "use_convergence_point": bool(props.get("using_convergence_point")),
              "depth_of_field": bool(props["flags"]["depth_of_field"]),
              "particle_or_motion_blur": bool(props["flags"]["particle_blur"])
              or props.get("motion_blur_mode", 0) != 0}
    return [n.replace("_or_", " or ") for n in (needs or ()) if not states[n]]


@mcp.tool()
def lw_set_camera_properties(camera: str, focal_distance: float = None, diaphragm_sides: int = None,
                             diaphragm_rotation: float = None, pixel_aspect: float = None,
                             film_height: float = None, blur_length: float = None,
                             motion_blur_passes: int = None, antialiasing: int = None,
                             oversampling: float = None, field_rendering: Union[str, int] = None,
                             eye_separation: float = None, convergence_point: float = None,
                             convergence_toe_in: float = None, resolution_preset: int = None,
                             resolution_multiplier: float = None, overscan: list = None,
                             region: list = None) -> str:
    """Set Camera Properties values; any can be left out. `camera` is the
    camera's NAME. Reads the camera, sends the commands, then reads it back
    and reports `read_back` and `mismatches`, so nothing here is assumed to
    have worked (ROADMAP4 category 6; each command confirmed by diffing
    lw_get_camera_properties). lw_set_camera still owns zoom_factor, f_stop,
    aperture_height and the shutter values.

    - `focal_distance` (FocalDistance, metres), `diaphragm_sides`
      (DiaphragmSides), `diaphragm_rotation` (DiaphragmRotation, degrees)
      - these only apply with Depth of Field on
      (otherwise LightWave raises "This option only applies when Depth of
      Field is turned on" and blocks Layout), so they are refused unless
      depth_of_field is on.
    - `pixel_aspect` (PixelAspect) and `film_height` (FilmHeight, metres;
      both change the film size / field of view the read reports).
    - `blur_length` (BlurLength, 0.5 = 50%; needs Particle Blur or Motion
      Blur on, else a blocking dialog, so it is refused otherwise),
      `motion_blur_passes`
      (MotionBlurSubFrames; MotionBlurPasses with no argument opens a
      numeric requester that blocks Layout, so it is never sent bare),
      `antialiasing` (Antialiasing level), `oversampling` (Oversampling).
    - `field_rendering`: "off", "even" or "odd" (or 0/1/2; FieldRendering
      0/1/2 confirmed, the names are LightWave's UI order).
    - `eye_separation` needs Stereoscopic on; `convergence_point` and
      `convergence_toe_in` need Stereoscopic AND Use Convergence Point on
      (turn them on with lw_set_camera_flag first; without them the command
      is ignored with a status-bar message), so they are refused otherwise.
    - `resolution_preset` (ResolutionPreset index: 0 = 640x480, 1 = 800x600,
      2 = 1024x768 confirmed) and `resolution_multiplier`
      (ResolutionMultiplier 2 doubled the resolution, 1 restored it) change
      the scene's render resolution; the resolution read back is reported,
      not compared.
    - `overscan` [width, height] pixels each side (OverscanMode 1 then
      OverscanSize; [40, 20] turned 800x600 into 880x640). [0, 0] removes it.
      OverscanMode 0 alone does not update until the next FrameSize.
    - `region` [left, top, width, height] (RegionPosition) needs Limited
      Region on; the read's `region_limits` is [left, top, right, bottom].

    Not offered, no readable effect: NoiseSampler, EnhancedAA, SoftFilter,
    StereoTrackedEye, OverscanMode on its own."""
    given = {"focal_distance": focal_distance, "diaphragm_sides": diaphragm_sides,
             "diaphragm_rotation": diaphragm_rotation, "pixel_aspect": pixel_aspect,
             "film_height": film_height, "blur_length": blur_length,
             "motion_blur_passes": motion_blur_passes, "antialiasing": antialiasing,
             "oversampling": oversampling, "eye_separation": eye_separation,
             "convergence_point": convergence_point, "convergence_toe_in": convergence_toe_in}
    spec = {k: v for k, v in given.items() if v is not None}
    table = dict((row[0], row) for row in _CAMERA_VALUES)
    for key, value in spec.items():
        if not table[key][2](value):
            return json.dumps({"error": "%s is out of range or not a number: %r" % (key, value)})
    if field_rendering is not None:
        name = str(field_rendering).lower()
        names = {"0": "off", "1": "even", "2": "odd"}
        name = names.get(name, name)
        if name not in _FIELD_RENDERING:
            return json.dumps({"error": "field_rendering must be off, even or odd"})
        spec["field_rendering"] = _FIELD_RENDERING[name]
    if resolution_preset is not None:
        if not _number(resolution_preset, 0) or resolution_preset != int(resolution_preset):
            return json.dumps({"error": "resolution_preset must be a whole number, 0 or more"})
        spec["resolution_preset"] = int(resolution_preset)
    if resolution_multiplier is not None:
        if not _number(resolution_multiplier, 0.01, 16):
            return json.dumps({"error": "resolution_multiplier must be a number from 0.01 to 16"})
        spec["resolution_multiplier"] = resolution_multiplier
    if overscan is not None:
        if (not isinstance(overscan, (list, tuple)) or len(overscan) != 2
                or not all(_number(v, 0, 10000) and v == int(v) for v in overscan)):
            return json.dumps({"error": "overscan must be [width, height], whole pixels, 0 or more"})
        spec["overscan"] = [int(v) for v in overscan]
    if region is not None:
        if (not isinstance(region, (list, tuple)) or len(region) != 4
                or not all(_number(v, 0, 100000) and v == int(v) for v in region)
                or region[2] < 1 or region[3] < 1):
            return json.dumps({"error": "region must be [left, top, width, height], whole pixels, "
                                        "width and height at least 1"})
        spec["region"] = [int(v) for v in region]
    if not spec:
        return json.dumps({"error": "nothing to set"})
    now = _camera_properties(camera)
    if now is None:
        return json.dumps({"error": "could not read camera %s" % camera})
    for key in spec:
        if key in table and table[key][4]:
            missing = _camera_missing_needs(now, table[key][4])
            if missing:
                return json.dumps({"error": "%s needs %s on first (lw_set_camera_flag); without it "
                                            "LightWave raises a blocking dialog" % (key, " and ".join(missing))})
    if "region" in spec and not now["flags"]["limited_region"]:
        return json.dumps({"error": "region needs limited_region on first (lw_set_camera_flag)"})
    item_id, id_resp = _resolve_item_id(camera, kind="camera")
    if item_id is None:
        return json.dumps({"error": "could not resolve camera", "detail": id_resp})
    sent = []

    def send(command, *args):
        getattr(lw, command)(*args)
        sent.append(" ".join([command] + [str(a) for a in args]))
        time.sleep(0.5)

    try:
        lw = _layout()
        lw.SelectItem(item_id)
        time.sleep(0.5)
        if "resolution_preset" in spec:
            send("ResolutionPreset", spec["resolution_preset"])
        if "resolution_multiplier" in spec:
            send("ResolutionMultiplier", spec["resolution_multiplier"])
        if "overscan" in spec:
            if spec["overscan"] != [0, 0]:
                send("OverscanMode", 1)
            send("OverscanSize", *spec["overscan"])
            if spec["overscan"] == [0, 0]:
                send("OverscanMode", 0)
        for key, command, _check, _read, _needs in _CAMERA_VALUES:
            if key in spec:
                send(command, spec[key])
        if "field_rendering" in spec:
            send("FieldRendering", spec["field_rendering"])
        if "region" in spec:
            send("RegionPosition", *spec["region"])
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc), "sent": sent})
    time.sleep(0.6)
    after = _camera_properties(camera)
    result = {"sent": sent}
    if after is None:
        result["warning"] = "could not read the camera back"
        return json.dumps({"result": result})
    read_back, mismatches = {}, []

    def close(got, want):
        try:
            return abs(float(got) - float(want)) <= 1e-3 * max(1.0, abs(float(want)))
        except (TypeError, ValueError):
            return False

    for key, _command, _check, read, _needs in _CAMERA_VALUES:
        if key in spec:
            read_back[key] = read(after)
            if not close(read_back[key], spec[key]):
                mismatches.append(key)
    if "field_rendering" in spec:
        read_back["field_rendering"] = after.get("field_rendering")
        if read_back["field_rendering"] != spec["field_rendering"]:
            mismatches.append("field_rendering")
    if "region" in spec:
        left, top, width, height = spec["region"]
        read_back["region_limits"] = after.get("region_limits")
        if read_back["region_limits"] != [left, top, left + width - 1, top + height - 1]:
            mismatches.append("region")
    if any(k in spec for k in ("resolution_preset", "resolution_multiplier", "overscan")):
        read_back["resolution"] = after.get("resolution")
        read_back["film_size"] = after.get("film_size")
    result["read_back"] = read_back
    result["mismatches"] = mismatches
    return json.dumps({"result": result})


@mcp.tool()
def lw_set_camera_flag(camera: str, flag: str, enabled: bool) -> str:
    """Switch one Camera Properties toggle to a known state. `camera` is the
    camera's NAME. `flag`: depth_of_field, particle_blur, stereo,
    use_convergence_point, limited_region, motion_blur.

    DepthOfField, ParticleBlur, Stereoscopic and UseConvergencePoint are
    argument-less toggles (each flipped its flag twice in a row, confirmed
    live), so this reads the state first and only sends one when it
    differs. LimitedRegion (1 on / 0 off) and MotionBlur (1 on / 0 off)
    take an argument; MotionBlur 1 reads back as photoreal (mode 3) and any
    non-zero value does the same. use_convergence_point only works with
    stereo on (otherwise LightWave puts "This option only applies when
    Stereoscopic Rendering is turned on" in the status bar), so it is
    refused otherwise. Reads the result back. These are also the
    preconditions of lw_set_camera (f_stop needs depth_of_field; the shutter
    values need motion_blur) and of lw_set_camera_properties."""
    key = str(flag).lower()
    if key not in _CAMERA_FLAG_COMMANDS:
        return json.dumps({"error": "flag must be one of: " + ", ".join(sorted(_CAMERA_FLAG_COMMANDS))})
    command, how, read = _CAMERA_FLAG_COMMANDS[key]
    before = _camera_properties(camera)
    if before is None:
        return json.dumps({"error": "could not read camera %s" % camera})
    current = read(before)
    result = {"flag": key, "was": current}
    if key == "use_convergence_point" and bool(enabled) and not before["flags"]["stereo"]:
        return json.dumps({"error": "use_convergence_point needs stereo on first"})
    if current != bool(enabled):
        item_id, id_resp = _resolve_item_id(camera, kind="camera")
        if item_id is None:
            return json.dumps({"error": "could not resolve camera", "detail": id_resp})
        try:
            lw = _layout()
            lw.SelectItem(item_id)
            time.sleep(0.5)
            if how == "toggle":
                getattr(lw, command)()
                result["sent"] = command
            else:
                getattr(lw, command)(1 if enabled else 0)
                result["sent"] = "%s %d" % (command, 1 if enabled else 0)
        except Exception as exc:  # noqa: BLE001
            return json.dumps({"error": str(exc)})
        time.sleep(0.8)
    else:
        result["sent"] = None
    after = _camera_properties(camera)
    if after is not None:
        result["now"] = read(after)
    return json.dumps({"result": result})


# Global render settings writes (ROADMAP4 category 7).
# param -> (command, check, ring key, kind)
_RENDER_GLOBAL_VALUES = (
    ("ray_cutoff", "RayCutoff", lambda v: _number(v, 0, 1), "ray_cutoff"),
    ("light_samples", "LightSamples", lambda v: _number(v, 1, 256) and v == int(v), "light_samples"),
    ("z_min", "ZBufferMinimum", lambda v: _number(v, 0), "z_min"),
    ("z_max", "ZBufferMaximum", lambda v: _number(v, 0), "z_max"),
    ("dynamic_range_min", "LimitDynamicRangeMin", lambda v: _number(v, 0), "dynamic_range_min"),
    ("dynamic_range_max", "LimitDynamicRangeMax", lambda v: _number(v, 0), "dynamic_range_max"),
    ("sky_squeeze", "SkySqueezeColor", lambda v: _number(v, 0, 100), ("backdrop", "sky_squeeze")),
    ("ground_squeeze", "GroundSqueezeColor", lambda v: _number(v, 0, 100), ("backdrop", "ground_squeeze")),
)
# flag -> (command, how it is sent, how it is read)
_RENDER_GLOBAL_FLAGS = {
    "raytrace_transparency": ("RayTraceTransparency", "toggle", ("flags", "raytrace_transparency")),
    "raytrace_occlusion": ("RayTraceOcclusion", "toggle", ("flags", "raytrace_occlusion")),
    "limit_dynamic_range": ("LimitDynamicRange", "toggle", ("flags", "limit_dynamic_range")),
    "use_z_min_max": ("UseZMinimumMaximum", "argument", ("use_z_min_max",)),
    "depth_buffer_aa": ("DepthBufferAA", "argument", ("flags", "zbuffer_aa")),
    "pixel_filters_multithreaded": ("PixelFiltersMT", "argument", ("pixel_filters_multithreaded",)),
}


def _render_globals():
    reply = _query("get_render_globals")
    return reply.get("result") if "result" in reply and "error" not in reply["result"] else None


def _dig(data, path):
    for key in (path if isinstance(path, tuple) else (path,)):
        data = data.get(key) if isinstance(data, dict) else None
    return data


@mcp.tool()
def lw_set_global_render_settings(ray_cutoff: float = None, light_samples: int = None,
                                  z_min: float = None, z_max: float = None,
                                  dynamic_range_min: float = None, dynamic_range_max: float = None,
                                  sky_squeeze: float = None, ground_squeeze: float = None) -> str:
    """Set global render values; any can be left out. Reads the settings
    back with lw_get_render_globals and reports `read_back` and
    `mismatches` (ROADMAP4 category 7; each command confirmed live by
    diffing that read).

    `ray_cutoff` (RayCutoff, 0-1), `light_samples` (LightSamples),
    `z_min`/`z_max` (ZBufferMinimum/Maximum), `dynamic_range_min`/`_max`
    (LimitDynamicRangeMin/Max) apply whether or not the matching on/off
    switch is on (checked both ways), so no precondition is needed.
    `sky_squeeze`/`ground_squeeze` are the backdrop's Sky/Ground Squeeze
    numbers: SkySqueezeColor and GroundSqueezeColor are misnamed and take
    ONE number, not a colour (the stub declares r, g, b; only the first
    argument is used).

    Switches (raytrace transparency/occlusion, limit dynamic range, Z
    min/max, depth buffer AA, multithreaded pixel filters) are in
    lw_set_render_flag.

    No readable effect, so not offered: AmbientOcclusionShadows and
    AmbientOcclusionRange (even with raytrace occlusion on), CacheRadiosity,
    DitherIntensity, DefaultDitherIntensity, HDRFilter, EnableMipMapping,
    UseBackgroundColor, BackgroundColor. ImageProcessing probably opens a
    panel and was not tried."""
    given = {"ray_cutoff": ray_cutoff, "light_samples": light_samples, "z_min": z_min,
             "z_max": z_max, "dynamic_range_min": dynamic_range_min,
             "dynamic_range_max": dynamic_range_max, "sky_squeeze": sky_squeeze,
             "ground_squeeze": ground_squeeze}
    spec = {k: v for k, v in given.items() if v is not None}
    table = dict((row[0], row) for row in _RENDER_GLOBAL_VALUES)
    for key, value in spec.items():
        if not table[key][2](value):
            return json.dumps({"error": "%s is out of range or not a number: %r" % (key, value)})
    for low, high in (("z_min", "z_max"), ("dynamic_range_min", "dynamic_range_max")):
        if low in spec and high in spec and spec[low] > spec[high]:
            return json.dumps({"error": "%s must not be larger than %s" % (low, high)})
    if not spec:
        return json.dumps({"error": "nothing to set"})
    sent = []
    try:
        lw = _layout()
        for key, command, _check, _read in _RENDER_GLOBAL_VALUES:
            if key in spec:
                lw._send_command(command, [spec[key]])
                sent.append("%s %s" % (command, spec[key]))
                time.sleep(0.4)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc), "sent": sent})
    time.sleep(0.5)
    after = _render_globals()
    result = {"sent": sent}
    if after is None:
        result["warning"] = "could not read the render settings back"
        return json.dumps({"result": result})
    read_back, mismatches = {}, []
    for key, _command, _check, read in _RENDER_GLOBAL_VALUES:
        if key in spec:
            got = _dig(after, read)
            read_back[key] = got
            try:
                same = abs(float(got) - float(spec[key])) <= 1e-3 * max(1.0, abs(float(spec[key])))
            except (TypeError, ValueError):
                same = False
            if not same:
                mismatches.append(key)
    result["read_back"] = read_back
    result["mismatches"] = mismatches
    return json.dumps({"result": result})


@mcp.tool()
def lw_set_render_flag(flag: str, enabled: bool) -> str:
    """Switch one global render setting to a known state. `flag`:
    raytrace_transparency, raytrace_occlusion, limit_dynamic_range,
    use_z_min_max, depth_buffer_aa, pixel_filters_multithreaded.

    RayTraceTransparency, RayTraceOcclusion and LimitDynamicRange are
    argument-less toggles that ignore any argument (sending 0 twice flipped
    the flag twice, confirmed live), so this reads the state first and only
    sends one when it differs. UseZMinimumMaximum, DepthBufferAA and
    PixelFiltersMT take a real 0/1 argument (the stub declares none for the
    first) and are set directly. Reads the result back. The raytrace
    shadows/reflection/refraction checkboxes are in lw_set_render_options."""
    key = str(flag).lower()
    if key not in _RENDER_GLOBAL_FLAGS:
        return json.dumps({"error": "flag must be one of: " + ", ".join(sorted(_RENDER_GLOBAL_FLAGS))})
    command, how, read = _RENDER_GLOBAL_FLAGS[key]
    before = _render_globals()
    if before is None:
        return json.dumps({"error": "could not read the render settings"})
    current = bool(_dig(before, read))
    result = {"flag": key, "was": current}
    if current != bool(enabled):
        try:
            lw = _layout()
            if how == "toggle":
                lw._send_command(command, [])
                result["sent"] = command
            else:
                lw._send_command(command, [1 if enabled else 0])
                result["sent"] = "%s %d" % (command, 1 if enabled else 0)
        except Exception as exc:  # noqa: BLE001
            return json.dumps({"error": str(exc)})
        time.sleep(0.8)
    else:
        result["sent"] = None
    after = _render_globals()
    if after is not None:
        result["now"] = bool(_dig(after, read))
    return json.dumps({"result": result})


# Scene and object file I/O (ROADMAP4 category 8). Every save is checked on
# disk when LightWave runs on this machine: the Command Port is one-way, so
# the only proof a save happened is the file itself.
_LEGACY_SCENE_COMMANDS = {"4.0": "SaveLWSC_4_0", "5.6": "SaveLWSC_5_6", "6.0": "SaveLWSC_6_0",
                          "9.2": "SaveLWSC_9_2", "9.5": "SaveLWSC_9_5"}
# format -> (command, takes the object id first, first bytes of a good file)
_OBJECT_EXPORTS = {
    "lwo_copy": ("SaveObjectCopy", False, b"FORM"),
    "lwo2": ("ExportLWO2", False, b"FORM"),
    "lwo_transformed": ("SaveTransformed", False, b"FORM"),
    "obj": ("SaveWavefrontObj", True, b"####"),
    "obj_transformed": ("SaveTransformedWavefrontObj", True, b"####"),
}
_OBJ_EXPORT_OPTIONS = {
    "one_layer": "OBJOneLayer", "one_vmap": "OBJOneVMap", "pivot_in_center": "OBJPivotInCenter",
    "write_normals": "OBJWriteNormals", "merge_points": "OBJMergePoints",
    "reverse_ka_kd": "OBJReverseKaKd", "parts": "OBJParts", "remove_hidden": "OBJRemoveHidden",
    "foreground": "OBJForegound", "continuous_uv": "OBJContinuousUV", "double_sided": "OBJDoubleSided",
}


def _is_abs_path(path):
    """True for an absolute path in either flavour. Layout's paths are
    Windows or POSIX paths whatever OS this server runs on (the MCP server
    can be on Linux while Layout is on Windows), so the host's os.path alone
    isn't enough."""
    return os.path.isabs(path) or ntpath.isabs(path) or posixpath.isabs(path)


def _path_inside(path, root):
    """True when `path` is under folder `root`, comparing like LightWave's
    host does: Windows rules (case-insensitive, either slash) when either
    path starts with a drive letter or UNC prefix, the host's rules
    otherwise. Doesn't touch the disk."""
    windows = any(re.match(r"^([A-Za-z]:|[\\/]{2})", p) for p in (path, root))
    flavour = ntpath if windows else os.path
    norm = lambda p: flavour.normcase(flavour.normpath(p))  # noqa: E731
    return norm(path).startswith(norm(root).rstrip("\\/") + flavour.sep)


def _file_target_error(filename, overwrite, no_spaces=False):
    """Why `filename` can't be written, or None. The checks that need the
    disk only run when LightWave is on this machine."""
    if not filename or not str(filename).strip():
        return "filename is empty"
    filename = str(filename)
    if not _is_abs_path(filename):
        return "filename must be an absolute path"
    if no_spaces and " " in filename:
        return ("this command takes the object id before the path and splits the path at the "
                "first space, so the path must not contain spaces: %s" % filename)
    if _host_is_local():
        folder = os.path.dirname(filename)
        if not os.path.isdir(folder):
            return "folder does not exist: %s" % folder
        if os.path.exists(filename) and not overwrite:
            return "file already exists (pass overwrite=True to replace it): %s" % filename
    return None


def _file_report(filename, before):
    """Wait for `filename` to be (re)written, then describe it. `before` is
    its modification time beforehand, or None if it didn't exist."""
    if not _host_is_local():
        return {"path": filename, "checked": False}
    for _ in range(40):
        if os.path.exists(filename) and (before is None or os.path.getmtime(filename) > before):
            time.sleep(0.4)
            return {"path": filename, "written": True, "size": os.path.getsize(filename)}
        time.sleep(0.2)
    return {"path": filename, "written": False}


def _write_file(filename, overwrite, action):
    """Run `action(lw)` (which sends the save), answering LightWave's overwrite
    confirmation when replacing, and report the file."""
    existed = _host_is_local() and os.path.exists(filename)
    before = os.path.getmtime(filename) if existed else None
    _run_confirmed(bool(overwrite) and existed, action)
    report = _file_report(filename, before)
    if report.get("written") is False:
        report["warning"] = ("no file appeared - a dialog or file picker may be open in Layout; "
                             "check it before sending anything else")
    return report


@mcp.tool()
def lw_save_scene_copy(filename: str, overwrite: bool = False) -> str:
    """Save a COPY of the current scene to `filename` (SaveSceneCopy),
    leaving the scene's own name and file untouched - unlike
    lw_save_scene_as, which renames the scene. `filename` is an absolute path
    on the machine LightWave runs on (spaces are fine). Refuses to replace an
    existing file unless `overwrite` is true (then it answers LightWave's
    "Overwrite existing file?" prompt). When LightWave runs on this machine
    the result reports the file's size and whether it was written. Confirmed
    live: the file appeared, the scene kept its filename, overwriting needed
    the confirmation answered."""
    error = _file_target_error(filename, overwrite)
    if error:
        return json.dumps({"error": error})
    try:
        report = _write_file(filename, overwrite, lambda lw: lw.SaveSceneCopy(filename))
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    return json.dumps({"result": {"sent": "SaveSceneCopy", "file": report}})


@mcp.tool()
def lw_save_scene_legacy(filename: str, version: str, overwrite: bool = False) -> str:
    """Save a copy of the scene in an older LWS format, for an older
    LightWave: `version` "4.0", "5.6", "6.0", "9.2" or "9.5"
    (SaveLWSC_4_0 ... SaveLWSC_9_5). Like lw_save_scene_copy the scene keeps
    its own name. Confirmed live: they write LWSC format 1, 2, 3, 4 and 5
    respectively (the file's header), with older formats dropping what they
    can't hold (the same scene was 6 KB as 4.0 and 33 KB as 9.5).
    SaveLWSC1/3/4 are aliases of 4.0, 6.0 and 9.2. Absolute path; refuses to
    replace a file unless `overwrite`."""
    if str(version) not in _LEGACY_SCENE_COMMANDS:
        return json.dumps({"error": "version must be one of: " + ", ".join(_LEGACY_SCENE_COMMANDS)})
    error = _file_target_error(filename, overwrite)
    if error:
        return json.dumps({"error": error})
    command = _LEGACY_SCENE_COMMANDS[str(version)]
    try:
        report = _write_file(filename, overwrite, lambda lw: getattr(lw, command)(filename))
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    return json.dumps({"result": {"sent": command, "file": report}})


def _scene_file_version(path):
    """The format number a scene file starts with (lw_mcp_scenefile.version), 0 if unknown."""
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            return lw_mcp_scenefile.version(handle.read(100))
    except OSError:
        return 0


def _scene_file():
    info = _query("get_scene_info")
    result = info.get("result") if isinstance(info, dict) else None
    name = result.get("filename") if isinstance(result, dict) else None
    if not name or name == "(unnamed)":
        return None, result
    return name, result


@mcp.tool()
def lw_save_scene(replace_older: bool = False) -> str:
    """Save the current scene to the file it already has (the bare SaveScene
    command), answering the "Overwrite existing file?" prompt LightWave
    raises for it. Refuses an unnamed scene - use lw_save_scene_as for the
    first save, since SaveScene on a scene with no file opens a file picker
    that a one-way command can't answer. Reports whether the file was
    rewritten when LightWave runs on this machine. Confirmed live: the file
    grew when an item had been added.

    LightWave 2019 saves a scene from an older LightWave in its own format, which the older
    one can't read, over the old file and without asking. So that is refused unless
    replace_older=True; lw_save_scene_as keeps the old file."""
    filename, _ = _scene_file()
    if filename is None:
        return json.dumps({"error": "the scene has no file yet - use lw_save_scene_as first"})
    if not replace_older and _host_is_local() and 0 < _scene_file_version(filename) < 8:
        return json.dumps({"error": "not saved: %s is from an older LightWave, and saving would "
                                    "replace it with a LightWave 2019 scene, which older versions "
                                    "can't read. Use lw_save_scene_as with a new name, or "
                                    "replace_older=True if the user wants it replaced" % filename})
    try:
        report = _write_file(filename, True, lambda lw: lw.SaveScene())
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    return json.dumps({"result": {"sent": "SaveScene", "file": report}})


@mcp.tool()
def lw_revert_scene(confirm: bool = False) -> str:
    """Reload the scene from its saved file, DISCARDING every unsaved change
    (RevertScene). It does not ask first, so `confirm` must be true. Refuses
    an unnamed scene. RevertScene is a scene load: when the scene's file is
    outside LightWave's Content Directory it raises the "Change Content
    Directory?" dialog, which a one-way command can't answer (Yes changes the
    content path, No still loads) - so this refuses that case; call
    lw_set_content_directory first, or save the scene inside the content
    path. Reports the scene's items before and after. Confirmed live: an
    item added after the last save was gone afterwards."""
    if not confirm:
        return json.dumps({"error": "this discards unsaved changes - pass confirm=true to proceed"})
    filename, before = _scene_file()
    if filename is None:
        return json.dumps({"error": "the scene has no file to revert to"})
    content = _query("get_content_directories")
    root = ((content.get("result") or {}).get("directories") or {}).get("Content") if isinstance(content, dict) else None
    if root:
        if not _path_inside(filename, root):
            return json.dumps({"error": "the scene file is outside the Content Directory (%s), so "
                                        "RevertScene would raise a Change Content Directory dialog; "
                                        "use lw_set_content_directory first" % root})
    try:
        _layout().RevertScene()
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    time.sleep(3.0)
    _, after = _scene_file()
    return json.dumps({"result": {"sent": "RevertScene", "items_before": (before or {}).get("items"),
                                  "items_after": (after or {}).get("items")}})


@mcp.tool()
def lw_export_object(item: str, filename: str, format: str = "lwo_copy", overwrite: bool = False) -> str:
    """Write one object to a file, leaving the scene alone. `item` is the
    object's NAME; `filename` an absolute path on the machine LightWave runs
    on. `format`:
    - "lwo_copy" (SaveObjectCopy): a copy in LWO3, the scene's object is not
      renamed or redirected (unlike lw_save_object);
    - "lwo2" (ExportLWO2): an LWO2 file;
    - "lwo_transformed" (SaveTransformed): LWO3 with the object's Layout
      transform applied;
    - "obj" (SaveWavefrontObj) and "obj_transformed"
      (SaveTransformedWavefrontObj): Wavefront OBJ plus a .mtl. These take
      the object id before the path and split the path at the first space,
      quoted or not, so their path must not contain spaces; the others are
      fine with them.
    Refuses to replace a file unless `overwrite` (the exports themselves
    overwrite silently). Reports the file's size and checks its header (FORM
    for LWO, "####" for OBJ). Confirmed live on a two-layer test object; the
    OBJ options (lw_toggle_obj_export_option, lw_set_obj_export_scale) change
    what the OBJ formats write.

    Not offered: SaveFrozenLwo and SaveFrozenWavefrontObj wrote EMPTY meshes
    (a 46-byte LWO, an OBJ header with no vertices) with either value of
    their `trippled` flag, and SaveFrozenLwo without an id opens a file
    picker. SaveAllObjects writes every modified object back to its own file
    after a "Are you sure" prompt, so it isn't wrapped."""
    key = str(format).lower()
    if key not in _OBJECT_EXPORTS:
        return json.dumps({"error": "format must be one of: " + ", ".join(_OBJECT_EXPORTS)})
    command, with_id, magic = _OBJECT_EXPORTS[key]
    error = _file_target_error(filename, overwrite, no_spaces=with_id)
    if error:
        return json.dumps({"error": error})
    item_id, id_resp = _resolve_item_id(item, kind="object")
    if item_id is None:
        return json.dumps({"error": "could not resolve object", "detail": id_resp})
    if not str(item_id).startswith("1"):
        # object ids start with 1, lights 2, cameras 3; selecting a light and
        # sending an object save opens a dialog that blocks Layout
        return json.dumps({"error": "%s is not an object (its id is %s)" % (item, item_id)})

    def action(lw):
        lw.SelectItem(item_id)
        time.sleep(0.5)
        if with_id:
            getattr(lw, command)(item_id, filename)
        else:
            getattr(lw, command)(filename)

    try:
        report = _write_file(filename, overwrite, action)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    if report.get("written"):
        try:
            with open(filename, "rb") as handle:
                report["header_ok"] = handle.read(len(magic)) == magic
        except OSError:
            pass
    return json.dumps({"result": {"sent": command, "object": item, "file": report}})


@mcp.tool()
def lw_set_obj_export_scale(scale: float) -> str:
    """Set the scale applied when OBJ files are exported (OBJExportScale).
    Confirmed live: 2 doubled every exported coordinate, 1 restored them.
    Nothing reads the setting back, so check it with an export
    (lw_export_object, format "obj")."""
    if not _number(scale, 1e-6, 1e6):
        return json.dumps({"error": "scale must be a positive number"})
    try:
        # the stub declares no argument, so it can't be called as a method
        _layout()._send_command("OBJExportScale", [scale])
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    return json.dumps({"result": "sent OBJExportScale %s" % scale})


@mcp.tool()
def lw_toggle_obj_export_option(option: str) -> str:
    """FLIP one OBJ export option. `option`: one_layer, one_vmap,
    pivot_in_center, write_normals, merge_points, reverse_ka_kd, parts,
    remove_hidden, foreground, continuous_uv, double_sided (the OBJ*
    commands). They are argument-less toggles and LightWave can't read their
    state, so this can only flip, not set: sending one twice returned every
    one to its baseline (confirmed by diffing exports). Their effects,
    confirmed on a two-layer test object: write_normals is on by default and
    flipping it removes the `vn` lines; merge_points flipped on merged 16
    vertices to 15 and 32 normals to 6; one_layer changes what is exported
    (the other layer's geometry). The rest changed nothing for that object -
    which doesn't prove they do nothing for others. To see the current
    state, export a small object and look at the file."""
    key = str(option).lower()
    if key not in _OBJ_EXPORT_OPTIONS:
        return json.dumps({"error": "option must be one of: " + ", ".join(_OBJ_EXPORT_OPTIONS)})
    try:
        getattr(_layout(), _OBJ_EXPORT_OPTIONS[key])()
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    return json.dumps({"result": "flipped %s (%s); the state can't be read back"
                                 % (key, _OBJ_EXPORT_OPTIONS[key])})


@mcp.tool()
def lw_get_item_plugins(item: str = "") -> str:
    """Read the plug-ins applied to an item (name or id): per class (DisplacementHandler,
    ItemMotionHandler, CustomObjHandler, ObjReplacementHandler)
    a list of `{index, name, flags}` (index is 1-based, the one the
    plug-in commands take; flags has `disabled` and `hidden`). With no
    `item`, lists the plug-ins that aren't tied to an item
    (ImageFilterHandler, PixelFilterHandler, VolumetricHandler,
    EnvironmentHandler, MasterHandler, LayoutGeneric). Read-only. Confirmed live
    (ROADMAP4 category 9)."""
    return json.dumps(_query("get_item_servers", item))


@mcp.tool()
def lw_list_plugins(plugin_class: str) -> str:
    """List every plug-in registered under a class (LWServerInfo), with its
    module path (empty for built-ins): e.g. ImageFilterHandler,
    PixelFilterHandler, DisplacementHandler, ItemMotionHandler,
    CustomObjHandler, ObjReplacementHandler, MasterHandler, LayoutGeneric,
    VolumetricHandler, EnvironmentHandler (also ChannelHandler,
    ImageLoader, ImageSaver, SceneConverter). Not every SDK class name is
    known to this binding: MotionHandler, ImageFilter, PixelFilter and
    ShaderHandler return nothing. Use it to find the exact name to
    apply. Read-only. Confirmed live (ROADMAP4 category 9)."""
    if not plugin_class or not str(plugin_class).strip():
        return json.dumps({"error": "plugin_class is required"})
    return json.dumps(_query("list_plugins", str(plugin_class).strip()))


# Plug-ins and servers writes (ROADMAP4 category 9).
_ITEM_PLUGIN_CLASSES = ("DisplacementHandler", "ItemMotionHandler", "CustomObjHandler",
                        "ObjReplacementHandler")
_GLOBAL_PLUGIN_CLASSES = ("ImageFilterHandler", "PixelFilterHandler", "VolumetricHandler",
                          "EnvironmentHandler")
# classes whose registered plug-ins add_plugins compares before and after
_ADD_PLUGINS_CLASSES = _ITEM_PLUGIN_CLASSES + _GLOBAL_PLUGIN_CLASSES + (
    "MasterHandler", "LayoutGeneric", "ChannelHandler", "ImageLoader", "ImageSaver", "SceneConverter")


def _plugin_class_error(plugin_class, item):
    """None when the class/item combination is acceptable, else the message."""
    if plugin_class in _ITEM_PLUGIN_CLASSES:
        if not item:
            return "%s plug-ins belong to an item; give `item`" % plugin_class
    elif plugin_class in _GLOBAL_PLUGIN_CLASSES:
        if item:
            return "%s plug-ins belong to the scene, not an item; leave `item` empty" % plugin_class
    else:
        return "plugin_class must be one of: " + ", ".join(_ITEM_PLUGIN_CLASSES + _GLOBAL_PLUGIN_CLASSES)
    return None


def _plugins_on(item, plugin_class):
    """The plug-ins in one class (of an item, or of the scene when `item` is
    empty) as [{index, name, flags}], or None if the read failed."""
    reply = _query("get_item_servers", item)
    classes = (reply.get("result") or {}).get("classes") if "error" not in reply else None
    if not isinstance(classes, dict) or not isinstance(classes.get(plugin_class), list):
        return None
    return classes[plugin_class]


def _registered_plugin_names(plugin_class):
    reply = _query("list_plugins", plugin_class)
    plugins = (reply.get("result") or {}).get("plugins") if "error" not in reply else None
    return None if plugins is None else [p["name"] for p in plugins]


def _plugin_target(plugin_class, item):
    """(item id or None, error JSON or None)."""
    error = _plugin_class_error(plugin_class, item)
    if error:
        return None, json.dumps({"error": error})
    if not item:
        return None, None
    item_id, reply = _resolve_item_id(item)
    if not item_id:
        return None, json.dumps({"error": "could not find item %r" % item, "reply": reply})
    return item_id, None


@mcp.tool()
def lw_apply_plugin(plugin_class: str, name: str, item: str = "") -> str:
    """Apply a plug-in with its default settings (ROADMAP4 category 9).
    `plugin_class`: DisplacementHandler, ItemMotionHandler, CustomObjHandler
    or ObjReplacementHandler (these need `item`), or ImageFilterHandler,
    PixelFilterHandler, VolumetricHandler or EnvironmentHandler (these are
    scene-wide, leave `item` empty). `name` must be one lw_list_plugins
    shows for the class (e.g. LW_Oscillator, LW_Deform::Bend, LW_PyNegative,
    Tonemap, LW_GroundFog); names with spaces are refused (the Command Port
    can't quote). Applying adds it at the END of the class's list and
    reports the new 1-based `index`, or `applied: false` if it did not
    appear (a class that doesn't fit the item, say). Confirmed live for all
    eight classes, with no dialogs; the plug-in's own panel is not opened
    (EditServer would, and is not offered).

    FX_HardLink is added by loading an edited copy of the scene, with the side
    effects of lw_set_plugin_settings: applied the plain way it makes every
    save of the scene enormous."""
    plugin_class, name, item = str(plugin_class).strip(), str(name).strip(), str(item or "").strip()
    item_id, error = _plugin_target(plugin_class, item)
    if error:
        return error
    if not name or any(ch.isspace() for ch in name):
        return json.dumps({"error": "name must be one plug-in name without spaces"})
    registered = _registered_plugin_names(plugin_class)
    if registered is None:
        return json.dumps({"error": "could not list the registered %s plug-ins" % plugin_class})
    if name not in registered:
        return json.dumps({"error": "%r is not a registered %s plug-in (see lw_list_plugins)" % (name, plugin_class)})
    before = _plugins_on(item, plugin_class)
    if before is None:
        return json.dumps({"error": "could not read the plug-ins first"})
    warning = None
    if name == "FX_HardLink":
        if not _host_is_local():
            return json.dumps({"error": "FX_HardLink is added by loading an edited scene copy, which "
                                        "needs LightWave on the same machine as the server"})
        if any(entry["name"] == name for entry in before):
            return json.dumps({"error": "%s already has FX_HardLink" % item})
        stopped, warning = _put_hard_link(item_id)
        if stopped is not None:
            return json.dumps(stopped)
    try:
        lw = _layout()
        if warning is not None:
            pass
        elif item_id:
            lw._send_command("ApplyServerByItemID", [item_id, plugin_class, name])
        else:
            lw._send_command("ApplyServer", [plugin_class, name])
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    time.sleep(1.0)
    after = _plugins_on(item, plugin_class)
    result = {"sent": "%s %s" % (plugin_class, name), "item": item or None}
    if after is None:
        result["warning"] = "could not read the plug-ins back"
    else:
        result["applied"] = len(after) == len(before) + 1 and after[-1]["name"] == name
        if result["applied"]:
            result["index"] = after[-1]["index"]
        result["plugins"] = [e["name"] for e in after]
    if warning is not None:
        result.update(sent="loaded a scene copy with %s" % name, warning=warning,
                      note=_HARD_LINK_NOTE)
    return json.dumps({"result": result})


@mcp.tool()
def lw_remove_plugin(plugin_class: str, index: int, item: str = "") -> str:
    """Remove the plug-in at 1-based `index` (as lw_get_item_plugins shows
    it) from an item's class, or from the scene's class when `item` is empty
    (same class/item rules as lw_apply_plugin). Later plug-ins move up one
    index, so re-read before removing another. Refuses the built-in
    mesh deformers whose names start with an underscore (_Bones,
    _Subdivision...). Reads the list back. Confirmed live."""
    plugin_class, item = str(plugin_class).strip(), str(item or "").strip()
    if not isinstance(index, int) or isinstance(index, bool) or index < 1:
        return json.dumps({"error": "index must be a whole number from 1"})
    item_id, error = _plugin_target(plugin_class, item)
    if error:
        return error
    before = _plugins_on(item, plugin_class)
    if before is None:
        return json.dumps({"error": "could not read the plug-ins first"})
    target = next((e for e in before if e["index"] == index), None)
    if target is None:
        return json.dumps({"error": "no %s plug-in at index %d" % (plugin_class, index),
                           "plugins": [e["name"] for e in before]})
    if target["name"].startswith("_"):
        return json.dumps({"error": "%s is built in; not removing it" % target["name"]})
    try:
        lw = _layout()
        if item_id:
            lw._send_command("RemoveServerByItemID", [item_id, plugin_class, index])
        else:
            lw._send_command("RemoveServer", [plugin_class, index])
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    time.sleep(1.0)
    after = _plugins_on(item, plugin_class)
    result = {"removed": target["name"], "index": index}
    if after is None:
        result["warning"] = "could not read the plug-ins back"
    else:
        result["gone"] = len(after) == len(before) - 1
        result["plugins"] = [e["name"] for e in after]
    return json.dumps({"result": result})


@mcp.tool()
def lw_set_plugin_enabled(plugin_class: str, index: int, enabled: bool, item: str = "") -> str:
    """Enable or disable the plug-in at 1-based `index` (same class/item
    rules as lw_apply_plugin). Reads the `disabled` flag back. Confirmed
    live on item and scene-wide plug-ins. A disabled FX_Collision still
    collides: take it off with lw_remove_plugin instead."""
    plugin_class, item = str(plugin_class).strip(), str(item or "").strip()
    if not isinstance(index, int) or isinstance(index, bool) or index < 1:
        return json.dumps({"error": "index must be a whole number from 1"})
    item_id, error = _plugin_target(plugin_class, item)
    if error:
        return error
    before = _plugins_on(item, plugin_class)
    target = None if before is None else next((e for e in before if e["index"] == index), None)
    if target is None:
        return json.dumps({"error": "no %s plug-in at index %d (or the read failed)" % (plugin_class, index)})
    flag = 1 if enabled else 0
    try:
        lw = _layout()
        if item_id:
            lw._send_command("EnableServerByItemID", [item_id, plugin_class, index, flag])
        else:
            lw._send_command("EnableServer", [plugin_class, index, flag])
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    time.sleep(1.0)
    after = _plugins_on(item, plugin_class)
    now = None if after is None else next((e for e in after if e["index"] == index), None)
    result = {"plugin": target["name"], "index": index}
    if now and now.get("flags"):
        result["enabled"] = not now["flags"]["disabled"]
        result["as_requested"] = result["enabled"] == bool(enabled)
    else:
        result["warning"] = "could not read the state back"
    return json.dumps({"result": result})


@mcp.tool()
def lw_reorder_plugin(item: str, plugin_class: str, position: int, index: int = None, name: str = None) -> str:
    """Move one plug-in on an item to 1-based `position` in its class's
    list. Identify it by `index` (ReorderServerByItemID) or by `name`
    (PositionServerByItemID), exactly one of them; both confirmed live (the
    order matters for motion and displacement plug-ins: they run top to
    bottom). Reads the order back."""
    plugin_class, item = str(plugin_class).strip(), str(item or "").strip()
    if plugin_class not in _ITEM_PLUGIN_CLASSES or not item:
        return json.dumps({"error": "needs an item and one of: " + ", ".join(_ITEM_PLUGIN_CLASSES)})
    if (index is None) == (name is None):
        return json.dumps({"error": "give exactly one of index or name"})
    if not isinstance(position, int) or isinstance(position, bool) or position < 1:
        return json.dumps({"error": "position must be a whole number from 1"})
    item_id, error = _plugin_target(plugin_class, item)
    if error:
        return error
    before = _plugins_on(item, plugin_class)
    if before is None:
        return json.dumps({"error": "could not read the plug-ins first"})
    if position > len(before):
        return json.dumps({"error": "position %d is past the end (%d plug-ins)" % (position, len(before))})
    if index is not None:
        if not any(e["index"] == index for e in before):
            return json.dumps({"error": "no %s plug-in at index %r" % (plugin_class, index)})
        command, args = "ReorderServerByItemID", [item_id, plugin_class, index, position]
    else:
        if any(ch.isspace() for ch in str(name)) or not any(e["name"] == name for e in before):
            return json.dumps({"error": "%r is not applied to %s (names with spaces are refused)" % (name, item)})
        command, args = "PositionServerByItemID", [item_id, plugin_class, name, position]
    try:
        _layout()._send_command(command, args)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    time.sleep(1.0)
    after = _plugins_on(item, plugin_class)
    result = {"sent": command, "before": [e["name"] for e in before]}
    if after is None:
        result["warning"] = "could not read the plug-ins back"
    else:
        result["after"] = [e["name"] for e in after]
        result["changed"] = result["after"] != result["before"]
    return json.dumps({"result": result})


@mcp.tool()
def lw_set_plugin_description(item: str, plugin_class: str, index: int, description: str) -> str:
    """Set the user description (the note shown beside a plug-in in its
    list) of the plug-in at 1-based `index`. Confirmed live by saving the
    scene: it appears as a `PluginUserDescLn` line, multi-word text included.
    Nothing in the SDK reads it back, so this reports `sent` only; no
    newlines."""
    plugin_class, item = str(plugin_class).strip(), str(item or "").strip()
    if plugin_class not in _ITEM_PLUGIN_CLASSES or not item:
        return json.dumps({"error": "needs an item and one of: " + ", ".join(_ITEM_PLUGIN_CLASSES)})
    if not isinstance(index, int) or isinstance(index, bool) or index < 1:
        return json.dumps({"error": "index must be a whole number from 1"})
    text = str(description).strip()
    if not text or "\n" in text or "\r" in text:
        return json.dumps({"error": "description must be one non-empty line"})
    item_id, error = _plugin_target(plugin_class, item)
    if error:
        return error
    current = _plugins_on(item, plugin_class)
    if current is None or not any(e["index"] == index for e in current):
        return json.dumps({"error": "no %s plug-in at index %d (or the read failed)" % (plugin_class, index)})
    try:
        _layout()._send_command("SetServerDescriptionByItemID", [item_id, plugin_class, index, text])
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    return json.dumps({"result": {"sent": "SetServerDescriptionByItemID", "index": index, "description": text}})


def _master_names():
    reply = _query("get_item_servers", "")
    classes = (reply.get("result") or {}).get("classes") if "error" not in reply else None
    masters = classes.get("MasterHandler") if isinstance(classes, dict) else None
    return None if masters is None else [e["name"] for e in masters]


@mcp.tool()
def lw_activate_master(name: str) -> str:
    """Add a Master plug-in to the Master Plugins list (ActivateMasterUnique,
    so one that is already there is not added twice). `name` must be a
    registered MasterHandler (lw_list_plugins MasterHandler), e.g.
    CameraSelector. Reads the list back. Confirmed live; no dialog.
    LW_MCP_Ring4 can be activated here too, but a ring that was just loaded
    still has to be added through Add Plugins first."""
    name = str(name).strip()
    if not name or any(ch.isspace() for ch in name):
        return json.dumps({"error": "name must be one plug-in name without spaces"})
    registered = _registered_plugin_names("MasterHandler")
    if registered is None or name not in registered:
        return json.dumps({"error": "%r is not a registered MasterHandler (see lw_list_plugins)" % name})
    before = _master_names()
    try:
        _layout()._send_command("ActivateMasterUnique", [name])
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    time.sleep(1.2)
    after = _master_names()
    return json.dumps({"result": {"sent": "ActivateMasterUnique " + name, "before": before, "after": after,
                                  "active": bool(after) and name in after}})


@mcp.tool()
def lw_remove_master(name: str) -> str:
    """Remove a Master plug-in from the Master Plugins list (RemoveMaster).
    Refuses anything starting LW_MCP, because removing LW_MCP_Ring4 would cut
    off every read tool until someone re-adds it by hand. Reads the list
    back. Confirmed live (removing a master that isn't there does nothing)."""
    name = str(name).strip()
    if not name or any(ch.isspace() for ch in name):
        return json.dumps({"error": "name must be one plug-in name without spaces"})
    if name.startswith("LW_MCP"):
        return json.dumps({"error": "not removing %s: it is part of this connector" % name})
    before = _master_names()
    if before is None or name not in before:
        return json.dumps({"error": "%r is not in the Master Plugins list" % name, "masters": before})
    try:
        _layout()._send_command("RemoveMaster", [name])
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    time.sleep(1.2)
    after = _master_names()
    return json.dumps({"result": {"sent": "RemoveMaster " + name, "before": before, "after": after,
                                  "removed": bool(after is not None) and name not in after}})


@mcp.tool()
def lw_add_plugins(filename: str) -> str:
    """Register a plug-in file with the running Layout (AddPlugins), the
    command-line version of Utilities > Add Plugins; no restart needed.
    Checks that the file exists (this needs the MCP server on the same
    machine as Layout) and reports which plug-in names are new in each
    class (item, scene, master, generic, channel, image loader/saver and
    scene converter classes), `new_plugins`; empty means nothing registered
    (a bad file, or names already registered). Confirmed live with a Python
    generic plug-in, including a path containing spaces. A registered
    plug-in stays registered until Layout restarts (there is no remove
    command; FlushUnusedPlugins only unloads modules)."""
    name = str(filename).strip()
    if not name:
        return json.dumps({"error": "filename is required"})
    if not _host_is_local():
        return json.dumps({"error": "this tool checks the file on disk, so the MCP server must run on the same machine as Layout"})
    if not os.path.isfile(name):
        return json.dumps({"error": "no such file: %s" % name})
    snapshot = {}
    for klass in _ADD_PLUGINS_CLASSES:
        names = _registered_plugin_names(klass)
        if names is None:
            return json.dumps({"error": "could not list the registered plug-ins first (is the ring loaded?)"})
        snapshot[klass] = set(names)
    try:
        _layout()._send_command("AddPlugins", [name])
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    new = {}
    for _ in range(8):
        time.sleep(1.0)
        for klass in _ADD_PLUGINS_CLASSES:
            names = _registered_plugin_names(klass)
            if names is not None and set(names) - snapshot[klass]:
                new[klass] = sorted(set(names) - snapshot[klass])
        if new:
            break
    return json.dumps({"result": {"sent": "AddPlugins", "file": name, "new_plugins": new}})


@mcp.tool()
def lw_flush_unused_plugins() -> str:
    """Unload plug-in modules that are not in use (FlushUnusedPlugins). It
    does not unregister anything (confirmed: a freshly added plug-in was
    still listed afterwards). Sent only; there is nothing to read back."""
    try:
        _layout().FlushUnusedPlugins()
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    return json.dumps({"result": "sent FlushUnusedPlugins"})


# The SDK reports rotations in radians; the commands and Layout's own fields use
# degrees. The ring passes the SDK's numbers through and the tools that compare
# or bake them work on those, so only what a read tool returns is converted
# (PLAN.md "Rotations read back in degrees").
_ROTATION_CHANNELS = ("Rotation.H", "Rotation.P", "Rotation.B")


def _degrees(value):
    """Radians, one number or a list, as degrees. Four decimals: the SDK's
    numbers are single precision, so 45 arrives as 45.0000013."""
    if isinstance(value, (list, tuple)):
        return [_degrees(v) for v in value]
    return round(math.degrees(value), 4) + 0.0 if _is_number(value) else value


def _in_degrees(part, *keys):
    """A copy of `part` with the angles under `keys` in degrees."""
    return {k: _degrees(v) if k in keys else v for k, v in part.items()}


def _reply_in_degrees(reply, convert):
    """`reply` as JSON, its result passed through `convert` unless it failed."""
    result = reply.get("result")
    if isinstance(result, dict) and "error" not in result:
        reply = dict(reply, result=convert(result))
    return json.dumps(reply)


@mcp.tool()
def lw_get_motion_options(item: str) -> str:
    """Read the per-channel motion options (LWItemInfo) of an item or a bone (its
    name or id): for position,
    rotation and scale - `controller` (per channel X/Y/Z, H/P/B or
    SX/SY/SZ: keyframes, targeting, align_to_velocity, ik, align_to_path,
    pole, same_as_item or spline), `multiplier` and `offset` (the controller transform), `limited`
    (which channels have a limit) with `limit_min` / `limit_max`, and
    `axis_locks`. Also `pivot_position`, `pivot_rotation`, `look_ahead` and
    `max_look_steps`. Rotation offsets, limits and pivot are in degrees.
    Read-only. Confirmed live on a null, and used to read back every write tool
    below (ROADMAP4 category 3)."""
    def convert(result):
        out = _in_degrees(result, "pivot_rotation")
        if isinstance(out.get("rotation"), dict):
            out["rotation"] = _in_degrees(out["rotation"], "offset", "limit_min", "limit_max")
        return dict(out, rotation_unit="degrees")
    return _reply_in_degrees(_name_controllers(_query("get_motion_options", item)), convert)


_MOTION_CHANNELS = {
    "x": ("position", 0), "y": ("position", 1), "z": ("position", 2),
    "h": ("rotation", 0), "p": ("rotation", 1), "b": ("rotation", 2),
    "sx": ("scale", 0), "sy": ("scale", 1), "sz": ("scale", 2),
}
_MOTION_CONTROLLER_CODES = {"keyframes": 0, "targeting": 1, "align_to_velocity": 2,
                            "ik": 3, "align_to_path": 4, "pole": 5, "same_as_item": 6,
                            "spline": 7}
# The ring's names stop at pole; these are LWMOTCTL_SAMEITEM and _SPLINE.
_EXTRA_CONTROLLER_NAMES = {6: "same_as_item", 7: "spline"}


def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _motion_channel(channel):
    key = str(channel).strip().lower()
    if key not in _MOTION_CHANNELS:
        return None, None, None
    group, index = _MOTION_CHANNELS[key]
    return key.upper(), group, index


def _name_controllers(reply):
    """Give controller codes 6 and 7 their names in a motion options reply."""
    result = reply.get("result")
    if isinstance(result, dict):
        for group in ("position", "rotation", "scale"):
            part = result.get(group)
            if isinstance(part, dict) and "controller" in part:
                part["controller"] = [_EXTRA_CONTROLLER_NAMES.get(c, c) for c in part["controller"]]
    return reply


def _read_motion(item):
    reply = _name_controllers(_query("get_motion_options", item))
    return reply.get("result") if isinstance(reply.get("result"), dict) \
        and "error" not in reply["result"] else None


def _select_for_motion(item):
    item_id, id_resp = _resolve_item_id(item, bones=True)
    if item_id is None:
        return None, id_resp
    lw = _layout()
    lw.SelectItem(item_id)
    time.sleep(0.4)
    return lw, None


_CHANNEL_HELP = "channel must be one of X, Y, Z, H, P, B, SX, SY, SZ"


@mcp.tool()
def lw_set_channel_limits(item: str, channel: str, minimum: float = None,
                          maximum: float = None, enabled: bool = None) -> str:
    """Set or switch off the limit on one motion channel of an item.
    `channel` is X, Y, Z (position), H, P, B (rotation, in DEGREES) or SX,
    SY, SZ (scale). Give `minimum` and/or `maximum` to set the range (the
    limit is switched on if it was off; whichever you leave out keeps its
    current value), or `enabled=False` to switch the limit off, or
    `enabled=True` on its own to switch it on with the current range.

    Confirmed live on a null, read back with lw_get_motion_options: the
    native LimitX is a TOGGLE (so the tool reads the state first and only
    toggles when needed), and XLimits min max is silently ignored while the
    limit is off (so the tool switches it on first). Same for H/P/B (the
    values are degrees) and SX/SY/SZ. Refuses
    minimum > maximum. Returns the limit as read back."""
    key, group, index = _motion_channel(channel)
    if key is None:
        return json.dumps({"error": _CHANNEL_HELP})
    for label, value in (("minimum", minimum), ("maximum", maximum)):
        if value is not None and not _is_number(value):
            return json.dumps({"error": "%s must be a number" % label})
    has_values = minimum is not None or maximum is not None
    if not has_values and enabled is None:
        return json.dumps({"error": "nothing to set"})
    if enabled is False and has_values:
        return json.dumps({"error": "enabled=False can't be combined with a range"})
    before = _read_motion(item)
    if before is None:
        return json.dumps({"error": "could not read the motion options of %s" % item})
    part = before[group]
    to_user = 180.0 / math.pi if group == "rotation" else 1.0
    was_on = bool(part["limited"][index])
    new_min = minimum if minimum is not None else part["limit_min"][index] * to_user
    new_max = maximum if maximum is not None else part["limit_max"][index] * to_user
    want_on = True if enabled is None else bool(enabled)
    if want_on and new_min > new_max:
        return json.dumps({"error": "minimum %s is above maximum %s" % (new_min, new_max)})
    try:
        lw, failure = _select_for_motion(item)
        if lw is None:
            return json.dumps({"error": "could not resolve item", "detail": failure})
        if want_on != was_on:
            lw._send_command("Limit" + key)
            time.sleep(0.5)
        if want_on and has_values:
            lw._send_command(key + "Limits", [new_min, new_max])
            time.sleep(0.5)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    time.sleep(0.3)
    after = _read_motion(item)
    if after is None:
        return json.dumps({"error": "sent, but could not read the result back"})
    got = after[group]
    result = {"item": item, "channel": key, "limited": bool(got["limited"][index]),
              "minimum": round(got["limit_min"][index] * to_user, 6),
              "maximum": round(got["limit_max"][index] * to_user, 6)}
    if group == "rotation":
        result["unit"] = "degrees"
    ok = result["limited"] == want_on
    if want_on and has_values:
        ok = ok and abs(result["minimum"] - new_min) < 1e-3 * max(1.0, abs(new_min)) \
            and abs(result["maximum"] - new_max) < 1e-3 * max(1.0, abs(new_max))
    if not ok:
        return json.dumps({"error": "the read-back doesn't match what was sent", "read": result})
    return json.dumps({"result": result})


@mcp.tool()
def lw_set_channel_controller(item: str, channel: str, controller) -> str:
    """Choose what controls one motion channel of an item (the Controller
    column in Motion Options): `controller` is a name - keyframes,
    targeting, align_to_velocity, ik, align_to_path, pole, same_as_item,
    spline - or its code (0 to 7). `channel` is X, Y, Z, H, P, B, SX, SY
    or SZ; spline is for X, Y and Z only, with the curve chosen by
    lw_set_spline. same_as_item copies the item chosen by
    lw_set_same_as_item.

    Confirmed live on a null, read back with lw_get_motion_options: codes
    0-5 in that order set position X, rotation H and scale SY, with no
    dialog. Code 6 (same_as_item) was confirmed on all nine channels, code 7
    (spline) on X, Y and Z. Returns the controller read back. Note that choosing targeting,
    ik and so on only changes the channel's controller; set the target or
    goal with lw_set_target / lw_set_goal."""
    key, group, index = _motion_channel(channel)
    if key is None:
        return json.dumps({"error": _CHANNEL_HELP})
    if isinstance(controller, str) and controller.strip().lower() in _MOTION_CONTROLLER_CODES:
        code = _MOTION_CONTROLLER_CODES[controller.strip().lower()]
    elif isinstance(controller, int) and not isinstance(controller, bool) \
            and controller in _MOTION_CONTROLLER_CODES.values():
        code = controller
    elif isinstance(controller, str) and controller.strip() in ("0", "1", "2", "3", "4", "5", "6", "7"):
        code = int(controller.strip())
    else:
        return json.dumps({"error": "controller must be one of %s, or their codes"
                                    % ", ".join(sorted(_MOTION_CONTROLLER_CODES,
                                                       key=_MOTION_CONTROLLER_CODES.get))})
    if code == 7 and group != "position":
        return json.dumps({"error": "the spline controller is for X, Y and Z"})
    if _read_motion(item) is None:
        return json.dumps({"error": "could not read the motion options of %s" % item})
    try:
        lw, failure = _select_for_motion(item)
        if lw is None:
            return json.dumps({"error": "could not resolve item", "detail": failure})
        lw._send_command(key + "Controller", [code])
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    time.sleep(0.8)
    after = _read_motion(item)
    if after is None:
        return json.dumps({"error": "sent, but could not read the result back"})
    got = after[group]["controller_codes"][index]
    result = {"item": item, "channel": key, "controller": after[group]["controller"][index],
              "code": got}
    if got != code:
        return json.dumps({"error": "the read-back doesn't match what was sent", "read": result})
    return json.dumps({"result": result})


@mcp.tool()
def lw_set_path_alignment(item: str, look_ahead: float = None, max_look_steps: int = None,
                          reliable_distance: float = None) -> str:
    """Set how an item turns to follow its own path: `look_ahead` in seconds
    (how early the turn anticipates the path), `max_look_steps` (1 or more)
    and `reliable_distance` in metres (the travel needed to trust a
    direction). At least one channel must be on the align_to_path or
    align_to_velocity controller (lw_set_channel_controller), because
    Layout silently ignores these settings otherwise.

    Confirmed live on a null. look_ahead and max_look_steps are read back;
    reliable_distance is checked in a saved scene copy, which needs
    LightWave on this machine."""
    if look_ahead is None and max_look_steps is None and reliable_distance is None:
        return json.dumps({"error": "nothing to set"})
    if look_ahead is not None and not _is_number(look_ahead):
        return json.dumps({"error": "look_ahead must be a number"})
    if max_look_steps is not None and not (isinstance(max_look_steps, int)
                                           and not isinstance(max_look_steps, bool)
                                           and max_look_steps >= 1):
        return json.dumps({"error": "max_look_steps must be a whole number from 1 up"})
    if reliable_distance is not None and not (_is_number(reliable_distance)
                                              and reliable_distance >= 0):
        return json.dumps({"error": "reliable_distance must be a number from 0 up"})
    before = _read_motion(item)
    if before is None:
        return json.dumps({"error": "could not read the motion options of %s" % item})
    if not any(code in (2, 4) for group in ("position", "rotation", "scale")
               for code in before[group].get("controller_codes", [])):
        return json.dumps({"error": "no channel of %s is on align_to_path or align_to_velocity; "
                                    "set one with lw_set_channel_controller first" % item})
    try:
        lw, failure = _select_for_motion(item)
        if lw is None:
            return json.dumps({"error": "could not resolve item", "detail": failure})
        for command, value in (("PathAlignLookAhead", look_ahead),
                               ("PathAlignMaxLookSteps", max_look_steps),
                               ("PathAlignReliableDist", reliable_distance)):
            if value is not None:
                lw._send_command(command, [value])
                time.sleep(0.5)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    result, wrong = {"item": item}, []
    if look_ahead is not None or max_look_steps is not None:
        after = _read_motion(item)
        if after is None:
            return json.dumps({"error": "sent, but could not read the result back"})
        if look_ahead is not None:
            result["look_ahead"] = round(after["look_ahead"], 6)
            if not math.isclose(after["look_ahead"], look_ahead, rel_tol=1e-4, abs_tol=1e-6):
                wrong.append("look_ahead")
        if max_look_steps is not None:
            result["max_look_steps"] = after["max_look_steps"]
            if after["max_look_steps"] != max_look_steps:
                wrong.append("max_look_steps")
    if reliable_distance is not None:
        values, why = _scene_item_values(item, ("PathAlignReliableDist",))
        if values is None:
            return json.dumps({"error": "sent, but could not check reliable_distance: %s" % why})
        stored = values.get("PathAlignReliableDist")
        result["reliable_distance"] = None if stored is None else float(stored)
        if stored is None or not math.isclose(float(stored), reliable_distance,
                                              rel_tol=1e-4, abs_tol=1e-6):
            wrong.append("reliable_distance")
    if wrong:
        return json.dumps({"error": "the read-back doesn't match what was sent for %s"
                                    % ", ".join(wrong), "read": result})
    return json.dumps({"result": result})


_SPLINE_FITS = ("linear_distance", "spline_distance", "fit_to_spline")


def _scene_sections(text):
    """A saved scene's item sections as {item id: {key: value}}, keeping the
    first `key value` line of each key in a section. "_name" is what the
    section's first line calls the item (a loaded object's file name)."""
    sections, values = {}, None
    for line in text.splitlines():
        section = _ITEM_SECTION.match(line)
        if section:
            values = sections.setdefault(section.group(1).upper(), {})
            name = line[section.end():].strip()
            if line.startswith("LoadObjectLayer"):
                name = os.path.splitext(os.path.basename(name))[0]
            values.setdefault("_name", name)
        elif values is not None:
            key, _, value = line.strip().partition(" ")
            values.setdefault(key, value.strip())
    return sections


def _scene_item_values(item, keys):
    """The first `key value` line for each key in one item's section of a
    saved scene copy, as ({key: value}, None), or (None, reason). A key the
    section does not have is left out."""
    item_id, _ = _resolve_item_id(item)
    if item_id is None:
        return None, "could not resolve %s" % item
    text, why = _scene_text()
    if text is None:
        return None, why
    section = _scene_sections(text).get(item_id.upper())
    if section is None:
        return None, "%s is not in the saved scene" % item
    return {key: section[key] for key in keys if key in section}, None


# transform: (command and scene key stem, blend line, blend envelope, channels)
_SAME_ITEM = {
    "position": ("PositionItem", "CtrlPosItemBlend", "Ctrl.PosItemBlend", ("X", "Y", "Z")),
    "rotation": ("RotationItem", "CtrlRotItemBlend", "Ctrl.RotItemBlend", ("H", "P", "B")),
    "scale": ("ScaleItem", "CtrlScaleItemBlend", "Ctrl.ScaleItemBlend", ("SX", "SY", "SZ")),
}
_SAME_ITEM_METHODS = ("interpolate", "compensate")
_SAME_ITEM_WORLD = 128


def _name_for_id(sections, item_id):
    """The name of the item with this id, if the saved scene's name for it
    resolves back to the same id; otherwise the id itself."""
    section = sections.get(item_id.upper(), {})
    name = next((section[key] for key in ("LightName", "CameraName", "BoneName", "_name")
                 if section.get(key)), None)
    if not name:
        return item_id
    # Layout numbers items that share a name, "box (1)", "box (2)", in scene order.
    same = [key for key, other in sections.items() if other.get("_name") == section.get("_name")]
    candidates = [name]
    if len(same) > 1:
        candidates.insert(0, "%s (%d)" % (name, same.index(item_id.upper()) + 1))
    for candidate in candidates:
        if str(_resolve_item_id(candidate)[0]).upper() == item_id.upper():
            return candidate
    # A layer of a multi-layer object is named "file:layer" by Layout, which
    # the scene text doesn't spell out: ask which listed name has this id.
    listed = (_query("get_selection").get("result") or {}).get("items") or []
    for entry in listed:
        other = str(entry.get("name"))
        if (other.startswith(name + ":")
                and str(_resolve_item_id(other)[0]).upper() == item_id.upper()):
            return other
    return item_id


def _same_item_state(section, transform):
    """What an item's scene section says about one "Same As Item" transform."""
    stem, blend_key = _SAME_ITEM[transform][:2]
    source = section.get(stem)
    blend = section.get(blend_key, "1")
    state = {"source_id": source, "blend": "animated" if blend == "(envelope)" else float(blend)}
    if source is not None:
        flags = int(section.get(stem + "Flags", 0))
        state["method"] = _SAME_ITEM_METHODS[flags & 1]
        state["world"] = bool(flags & _SAME_ITEM_WORLD)
    return state


@mcp.tool()
def lw_set_same_as_item(item: str, transform: str, source: str = None, blend: float = None,
                        method: str = None, world: bool = None) -> str:
    """The "Same As Item" motion controller: make an item copy another item's
    position, rotation or scale. `transform` is position, rotation or scale.
    `source` is the item to copy ("none" removes it). `blend` mixes the two:
    0 is the item's own value, 1 the source's, 0.5 halfway, and values
    outside 0-1 overshoot. `method` is interpolate (as just described) or
    compensate, which works in reverse: the source's value is subtracted
    from the item's own (divided out, for scale). `world` copies the source's
    world position or rotation instead of its values under its parent; it
    does nothing for scale, so it is refused there. With only `item` and
    `transform`, reports the current settings.

    The item only follows on channels set to the controller: call
    lw_set_channel_controller(item, channel, "same_as_item") for X, Y, Z
    (position), H, P, B (rotation) or SX, SY, SZ (scale). `channels` in the
    result lists the ones that are. method and world need a source. To animate
    the blend, use lw_add_envelope on Ctrl.PosItemBlend, Ctrl.RotItemBlend or
    Ctrl.ScaleItemBlend; a plain blend is refused while it has one.

    Confirmed live on nulls, checked in a saved scene copy (needs LightWave
    on this machine) and by the transforms Layout reported."""
    key = str(transform).strip().lower()
    if key not in _SAME_ITEM:
        return json.dumps({"error": "transform must be position, rotation or scale"})
    stem, _, envelope, channels = _SAME_ITEM[key]
    if blend is not None and not _is_number(blend):
        return json.dumps({"error": "blend must be a number"})
    if method is not None:
        method = str(method).strip().lower()
        if method not in _SAME_ITEM_METHODS:
            return json.dumps({"error": "method must be interpolate or compensate"})
    if world is not None and not isinstance(world, bool):
        return json.dumps({"error": "world must be true or false"})
    if world is not None and key == "scale":
        return json.dumps({"error": "the world option does nothing for scale"})
    motion = _read_motion(item)
    if motion is None:
        return json.dumps({"error": "could not read the motion options of %s" % item})
    item_id, id_resp = _resolve_item_id(item)
    if item_id is None:
        return json.dumps({"error": "could not resolve item", "detail": id_resp})
    source_id = None
    if source is not None:
        if str(source).strip().lower() in ("", "none"):
            source_id = "0"
        else:
            source_id, id_resp = _resolve_item_id(source)
            if source_id is None:
                return json.dumps({"error": "could not resolve the source item",
                                   "detail": id_resp})
            if source_id.upper() == item_id.upper():
                return json.dumps({"error": "an item cannot copy itself"})
    text, why = _scene_text()
    if text is None:
        return json.dumps({"error": why})
    sections = _scene_sections(text)
    section = sections.get(item_id.upper())
    if section is None:
        return json.dumps({"error": "%s is not in the saved scene" % item})

    def report(section):
        state = _same_item_state(section, key)
        found = state.pop("source_id")
        if found is not None:
            if source_id is not None and found.upper() == source_id.upper():
                found = source
            else:
                found = _name_for_id(sections, found)
        on = [name for name, code in zip(channels, motion[key].get("controller_codes", []))
              if code == 6]
        return dict({"item": item, "transform": key, "source": found, "channels": on}, **state)

    if source is None and blend is None and method is None and world is None:
        return json.dumps({"result": report(section)})
    if source_id not in (None, "0"):
        seen, current = set(), source_id.upper()
        while current and current not in seen:
            seen.add(current)
            current = sections.get(current, {}).get(stem, "").upper()
            if current == item_id.upper():
                return json.dumps({"error": "%s already copies the %s of %s, directly or through "
                                            "others; that would be a loop" % (source, key, item)})
    has_source = section.get(stem) is not None if source_id is None else source_id != "0"
    if (method is not None or world is not None) and not has_source:
        return json.dumps({"error": "method and world need a source; give one"})
    if blend is not None and _same_item_state(section, key)["blend"] == "animated":
        return json.dumps({"error": "the blend has an envelope, so a plain value is ignored; use "
                                    'lw_set_envelope_key(item, "%s", frame, value) or '
                                    "lw_remove_envelope" % envelope})
    try:
        lw, failure = _select_for_motion(item)
        if lw is None:
            return json.dumps({"error": "could not resolve item", "detail": failure})
        for command, value in ((stem, source_id),
                               (stem + "BlendMethod",
                                None if method is None else _SAME_ITEM_METHODS.index(method)),
                               (stem + "World", None if world is None else int(world)),
                               (stem + "Blend", blend)):
            if value is not None:
                lw._send_command(command, [value])
                time.sleep(0.5)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    values, why = _scene_item_values(item, [stem, stem + "Flags", _SAME_ITEM[key][1]])
    if values is None:
        return json.dumps({"error": "sent, but could not check the result: %s" % why})
    state, wrong = _same_item_state(values, key), []
    if source_id is not None and (state["source_id"] or "0").upper() != source_id.upper():
        wrong.append("source")
    if blend is not None and not (state["blend"] != "animated"
                                  and math.isclose(state["blend"], blend, rel_tol=1e-4,
                                                   abs_tol=1e-6)):
        wrong.append("blend")
    if method is not None and state.get("method") != method:
        wrong.append("method")
    if world is not None and state.get("world") != world:
        wrong.append("world")
    if wrong:
        return json.dumps({"error": "the saved scene doesn't match what was sent for %s"
                                    % ", ".join(wrong), "read": report(values)})
    return json.dumps({"result": report(values)})


@mcp.tool()
def lw_set_spline(item: str, spline: str = None, fit=None) -> str:
    """Make an item travel along a curve. `spline` is the name of an object
    holding a curve, or "none" to remove it. The item only follows it on
    channels set to the spline controller: call
    lw_set_channel_controller(item, "X", "spline"), and the same for Y and
    Z, since each channel takes just its own coordinate from the curve.
    How far along it is comes from the item's position keys. `fit` is
    linear_distance, spline_distance or fit_to_spline (or 0-2) and needs a
    position channel already on the spline controller.

    Confirmed live with a curve object and a null, checked in a saved scene
    copy (needs LightWave on this machine). Layout does not check that
    `spline` holds a curve: a plain null is accepted and leads nowhere."""
    if spline is None and fit is None:
        return json.dumps({"error": "nothing to set"})
    code = None
    if fit is not None:
        key = str(fit).strip().lower()
        if isinstance(fit, bool) or not (key in _SPLINE_FITS or key in ("0", "1", "2")):
            return json.dumps({"error": "fit must be one of %s, or 0-2" % ", ".join(_SPLINE_FITS)})
        code = _SPLINE_FITS.index(key) if key in _SPLINE_FITS else int(key)
    before = _read_motion(item)
    if before is None:
        return json.dumps({"error": "could not read the motion options of %s" % item})
    spline_id = None
    if spline is not None:
        if str(spline).strip().lower() in ("", "none"):
            spline_id = 0
        else:
            spline_id, id_resp = _resolve_item_id(spline)
            if spline_id is None:
                return json.dumps({"error": "could not resolve the spline object",
                                   "detail": id_resp})
            if not spline_id.startswith("1"):
                return json.dumps({"error": "%s is not an object; a spline is an object "
                                            "holding a curve" % spline})
            if spline_id == _resolve_item_id(item)[0]:
                return json.dumps({"error": "an item cannot be its own spline"})
    if code is not None and 7 not in before["position"].get("controller_codes", []):
        return json.dumps({"error": "fit only applies once a position channel is on the spline "
                                    'controller; use lw_set_channel_controller(item, "X", '
                                    '"spline") first'})
    try:
        lw, failure = _select_for_motion(item)
        if lw is None:
            return json.dumps({"error": "could not resolve item", "detail": failure})
        if spline_id is not None:
            lw._send_command("SplineItem", [spline_id])
            time.sleep(0.5)
        if code is not None:
            lw._send_command("SplineFit", [code])
            time.sleep(0.5)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    values, why = _scene_item_values(item, ("SplineItem", "SplineFit"))
    if values is None:
        return json.dumps({"error": "sent, but could not check the result: %s" % why})
    result, wrong = {"item": item}, []
    if spline_id is not None:
        stored = values.get("SplineItem")
        result["spline"] = spline if stored else None
        if (stored or "0").upper() != str(spline_id).upper():
            wrong.append("spline")
    if code is not None:
        stored = values.get("SplineFit")
        result["fit"] = _SPLINE_FITS[int(stored)] if stored in ("0", "1", "2") else stored
        if stored != str(code):
            wrong.append("fit")
    if wrong:
        return json.dumps({"error": "the saved scene doesn't match what was sent for %s"
                                    % ", ".join(wrong), "read": result})
    return json.dumps({"result": result})


@mcp.tool()
def lw_set_spline_shape(curve: str, closed: bool = None, sideways: bool = None) -> str:
    """Set whether a curve object used as a spline is closed (its ends
    joined) and whether it is flipped sideways. `curve` is the object's
    name; leave out whichever should stay as it is.

    Confirmed live on a curve object, checked in a saved scene copy (needs
    LightWave on this machine)."""
    if closed is None and sideways is None:
        return json.dumps({"error": "nothing to set"})
    for label, value in (("closed", closed), ("sideways", sideways)):
        if value is not None and not isinstance(value, bool):
            return json.dumps({"error": "%s must be true or false" % label})
    try:
        lw, failure = _select_for_motion(curve)
        if lw is None:
            return json.dumps({"error": "could not resolve item", "detail": failure})
        for command, value in (("ClosedSpline", closed), ("FlipSideSpline", sideways)):
            if value is not None:
                lw._send_command(command, [1 if value else 0])
                time.sleep(0.5)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    values, why = _scene_item_values(curve, ("SplineFlags",))
    if values is None or "SplineFlags" not in values:
        return json.dumps({"error": "sent, but could not check the result: %s"
                                    % (why or "no SplineFlags line")})
    flags = int(values["SplineFlags"])
    result = {"curve": curve, "closed": bool(flags & 1), "sideways": bool(flags & 2)}
    if (closed is not None and result["closed"] != closed) or \
            (sideways is not None and result["sideways"] != sideways):
        return json.dumps({"error": "the saved scene doesn't match what was sent",
                           "read": result})
    return json.dumps({"result": result})


@mcp.tool()
def lw_set_channel_stiffness(item: str, channel: str, stiffness: float) -> str:
    """Set the joint stiffness of one motion channel (XStiffness and the
    like; X, Y, Z, H, P, B, SX, SY, SZ). Only meaningful while that
    channel's controller is IK, so this refuses otherwise - confirmed
    live that a stiffness sent while the channel was on keyframes,
    targeting, align to velocity, align to path or pole was not kept,
    while with the controller on IK the saved scene gained
    `XJointStiffness 50`. There is no reader for it, so the result only
    says what was sent; the saved scene is where it shows. Use
    lw_set_channel_controller first."""
    key, group, index = _motion_channel(channel)
    if key is None:
        return json.dumps({"error": _CHANNEL_HELP})
    if not _is_number(stiffness) or stiffness < 0:
        return json.dumps({"error": "stiffness must be a number from 0 up"})
    current = _read_motion(item)
    if current is None:
        return json.dumps({"error": "could not read the motion options of %s" % item})
    if current[group]["controller"][index] != "ik":
        return json.dumps({"error": "channel %s is on %s; stiffness only applies to ik - "
                                    "set the controller first"
                                    % (key, current[group]["controller"][index])})
    try:
        lw, failure = _select_for_motion(item)
        if lw is None:
            return json.dumps({"error": "could not resolve item", "detail": failure})
        lw._send_command(key + "Stiffness", [stiffness])
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    return json.dumps({"result": "sent %sStiffness %s; it can't be read back" % (key, stiffness)})


@mcp.tool()
def lw_set_pivot(item: str, position: list = None, rotation: list = None) -> str:
    """Set an item's pivot point: `position` is [x, y, z] (PivotPosition)
    and `rotation` is [heading, pitch, bank] in DEGREES (PivotRotation),
    both in the item's own coordinates. Confirmed live on a null: sending
    1 2 3 and 10 20 30 read back as the same values and put `PivotPosition 1 2 3` / `PivotRotation 10 20 30`
    in the saved scene. The record-from-current-rotation command
    (RecordPivotRotation) is not offered: it changed (10, 20, 30) to
    (20, 40, 60) for reasons that weren't worked out. Returns the pivot
    read back."""
    for label, value in (("position", position), ("rotation", rotation)):
        if value is not None and (not isinstance(value, (list, tuple)) or len(value) != 3
                                  or not all(_is_number(v) for v in value)):
            return json.dumps({"error": "%s must be three numbers" % label})
    if position is None and rotation is None:
        return json.dumps({"error": "nothing to set"})
    if _read_motion(item) is None:
        return json.dumps({"error": "could not read the motion options of %s" % item})
    try:
        lw, failure = _select_for_motion(item)
        if lw is None:
            return json.dumps({"error": "could not resolve item", "detail": failure})
        if position is not None:
            lw._send_command("PivotPosition", list(position))
            time.sleep(0.4)
        if rotation is not None:
            lw._send_command("PivotRotation", list(rotation))
            time.sleep(0.4)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    time.sleep(0.4)
    after = _read_motion(item)
    if after is None:
        return json.dumps({"error": "sent, but could not read the result back"})
    result = {"item": item, "position": after["pivot_position"],
              "rotation_degrees": [round(v * 180.0 / math.pi, 6)
                                  for v in after["pivot_rotation"]]}
    bad = (position is not None and any(abs(a - b) > 1e-4 * max(1.0, abs(b))
                                        for a, b in zip(result["position"], position))) \
        or (rotation is not None and any(abs(a - b) > 1e-3 * max(1.0, abs(b))
                                         for a, b in zip(result["rotation_degrees"], rotation)))
    if bad:
        return json.dumps({"error": "the read-back doesn't match what was sent", "read": result})
    return json.dumps({"result": result})


# Plug-in settings live in a saved scene as `Plugin <file class> <n> <name>` ...
# `EndPlugin` blocks whose body is private to each plug-in. The file's class
# names differ from the SDK's for displacements (the built-in deformers are
# MeshDeformerHandler / MeshModifierHandler), but the number is the SDK index.
_SETTINGS_FILE_CLASSES = {
    "ItemMotionHandler": ("ItemMotionHandler",),
    "DisplacementHandler": ("MeshDeformerHandler", "MeshModifierHandler",
                            "DisplacementHandler"),
    "CustomObjHandler": ("CustomObjHandler",),
    "ObjReplacementHandler": ("ObjReplacementHandler",),
    "ImageFilterHandler": ("ImageFilterHandler",),
    "PixelFilterHandler": ("PixelFilterHandler",),
    "VolumetricHandler": ("VolumetricHandler",),
    "EnvironmentHandler": ("EnvironmentHandler",),
}
_ITEM_SECTION = re.compile(r"^(?:Add\w+\s+|LoadObjectLayer\s+\d+\s+)([0-9A-Fa-f]{8})\b")
_PLUGIN_START = re.compile(r"^Plugin (\S+) (\d+)(?: (.*))?$")
# An object's bones are saved before its mesh plug-ins, so one of these after an
# AddBone line belongs to the object.
_MESH_PLUGIN_CLASSES = ("DisplacementHandler", "MeshDeformerHandler", "MeshModifierHandler",
                        "PrimitiveHandler", "CustomObjHandler", "ObjReplacementHandler",
                        "ExtRendererHandler", "InstancerHandler")


def _parse_scene_plugins(text):
    """Every `Plugin ... EndPlugin` block of a scene file as a dict:
    file_class, index, name, item_id (the id of the item section it sits in,
    or None before the first item), body (the lines between), enabled
    (PluginEnabled 0 after EndPlugin) and description (PluginUserDescLn)."""
    lines = text.splitlines()
    blocks = []
    item_id = owner = None
    i = 0
    while i < len(lines):
        line = lines[i]
        start = _PLUGIN_START.match(line)
        if start:
            body = []
            i += 1
            body_start = i
            while i < len(lines) and lines[i].rstrip() != "EndPlugin":
                body.append(lines[i])
                i += 1
            block = {"file_class": start.group(1), "index": int(start.group(2)),
                     "name": start.group(3) or "", "body": body,
                     "item_id": owner if start.group(1) in _MESH_PLUGIN_CLASSES else item_id,
                     "first_line": body_start, "enabled": True, "description": None}
            for extra in lines[i + 1:i + 4]:
                if extra.startswith("PluginEnabled "):
                    block["enabled"] = extra.split()[1] != "0"
                elif extra.startswith("PluginUserDescLn"):
                    block["description"] = extra[len("PluginUserDescLn"):].strip()
                else:
                    break
            blocks.append(block)
        else:
            section = _ITEM_SECTION.match(line)
            if section:
                item_id = section.group(1)
                if not line.startswith("AddBone "):
                    owner = item_id
        i += 1
    return blocks


def _scene_text():
    """The text of a saved copy of the current scene, or (None, reason). The
    copy goes in a temporary folder that is removed again."""
    if not _host_is_local():
        return None, ("this saves a scene copy and reads it back, which needs LightWave on "
                      "the same machine as the server")
    folder = tempfile.mkdtemp(prefix="lwmcp_")
    path = os.path.join(folder, "scene.lws")
    try:
        report = _write_file(path, False, lambda lw: lw.SaveSceneCopy(path))
        if not report.get("written"):
            return None, report.get("warning") or "the scene copy was not written"
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read(), None
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _find_plugin_block(blocks, plugin_class, index, item_id):
    wanted = _SETTINGS_FILE_CLASSES[plugin_class]
    for block in blocks:
        if block["file_class"] in wanted and block["index"] == index \
                and (item_id is None or str(block["item_id"]).upper() == str(item_id).upper()):
            return block
    return None


@mcp.tool()
def lw_get_plugin_settings(plugin_class: str, index: int, item: str = "") -> str:
    """Read a plug-in's saved settings: its raw block from a saved copy of
    the scene (SaveSceneCopy to a temporary file that is deleted again).
    `plugin_class` and `index` are as lw_get_item_plugins reports them
    (DisplacementHandler, ItemMotionHandler, CustomObjHandler,
    ObjReplacementHandler with an `item`; ImageFilterHandler,
    PixelFilterHandler, VolumetricHandler, EnvironmentHandler with no
    item). Returns the plug-in's name, `enabled`, the user `description`
    and `lines`, the block's body exactly as saved.

    The body's format belongs to each plug-in and carries no field names:
    LW_Oscillator saves a `Channels` line and nine rows of five numbers,
    LW_Jolt nine bare numbers. Compare a body before and after changing a
    setting in Layout to learn what each line is. Needs LightWave on this
    machine. Confirmed live on all eight classes (an Oscillator and a Jolt on a null, a
    Bend on a loaded object, and a filter, tonemap, environment and fog on the
    scene); a wrong item, a number that isn't there and a missing item are
    refused."""
    item_id, problem = _settings_target(plugin_class, index, item)
    if problem:
        return json.dumps({"error": problem})
    text, why = _scene_text()
    if text is None:
        return json.dumps({"error": why})
    block = _find_plugin_block(_parse_scene_plugins(text), plugin_class, index, item_id)
    if block is None:
        return json.dumps({"error": "no %s plug-in number %d found in the saved scene%s"
                                    % (plugin_class, index, " for " + item if item else "")})
    return json.dumps({"result": {
        "item": item or None, "class": plugin_class, "index": index, "name": block["name"],
        "enabled": block["enabled"], "description": block["description"],
        "line_count": len(block["body"]), "lines": block["body"]}})


def _settings_target(plugin_class, index, item):
    """Validate plug-in settings arguments shared by the read and write
    tools. Returns (item_id, error)."""
    if plugin_class not in _SETTINGS_FILE_CLASSES:
        return None, ("plugin_class must be one of: "
                      + ", ".join(sorted(_SETTINGS_FILE_CLASSES)))
    if isinstance(index, bool) or not isinstance(index, int) or index < 1:
        return None, ("index must be a whole number from 1 (as lw_get_item_plugins "
                      "reports it)")
    problem = _plugin_class_error(plugin_class, item)
    if problem:
        return None, problem
    if not item:
        return None, None
    item_id, id_resp = _resolve_item_id(item)
    if item_id is None:
        return None, "could not resolve item: %s" % (id_resp,)
    return item_id, None


def _same_path(a, b):
    return os.path.normcase(os.path.normpath(str(a))) == os.path.normcase(os.path.normpath(str(b)))


def _read_content_directory():
    content = ((_query("get_content_directories").get("result") or {})
               .get("directories") or {}).get("Content")
    return content if content and os.path.isabs(content) else None


def _content_directory():
    """LightWave's Content Directory, or None when it can't be read. Never the
    temporary folder a crash during a reload left it on."""
    content = _read_content_directory()
    record = _content_record()
    if content and record and _same_path(content, record["moved_to"]):
        return _mend_content_directory()
    return content


# A scene reload points the Content Directory at a temporary folder for some
# seconds. When Layout crashes in between, it saves that folder as its setting
# and starts with it the next time. So the real one is written down first, in a
# file, since the server may be restarted too.
_content_guard = {"busy": False}
_OTHER_SERVER_SECONDS = 60


def _content_record():
    """{content, moved_to, away, pid, at} of the last move, or None. `away`
    until the Content Directory was seen to be back."""
    try:
        with open(CONTENT_RECORD_PATH, encoding="utf-8") as handle:
            record = json.load(handle)
        return record if {"content", "moved_to", "away", "pid", "at"} <= set(record) else None
    except (OSError, ValueError, TypeError):
        return None


def _write_content_record(content, moved_to, away):
    fresh = "%s.%d" % (CONTENT_RECORD_PATH, os.getpid())
    try:
        with open(fresh, "w", encoding="utf-8") as handle:
            json.dump({"content": content, "moved_to": moved_to, "away": away,
                       "pid": os.getpid(), "at": time.time()}, handle)
        os.replace(fresh, CONTENT_RECORD_PATH)
    except OSError:
        _delete_file(fresh)


def _mend_content_directory():
    """Put the Content Directory back if it is still on a reload's temporary
    folder. Returns the folder it was put back to, otherwise None."""
    record = _content_record()
    if not record or _content_guard["busy"]:
        return None
    if (record["pid"] != os.getpid()
            and 0 <= time.time() - record["at"] < _OTHER_SERVER_SECONDS):
        return None                               # another server is reloading now
    content, moved_to = record["content"], record["moved_to"]
    _content_guard["busy"] = True
    try:
        now = _read_content_directory()
        if now is None:
            return None
        mended = None
        if _same_path(now, moved_to):
            if not os.path.isdir(content):
                return None
            lw = _layout()
            lw.AutoConfirm(0)
            time.sleep(0.3)
            lw.ContentDirectory(content)
            now = _read_content_directory()
            if now is None or not _same_path(now, content):
                return None
            mended = content
        if record["away"]:
            _write_content_record(content, moved_to, False)
        return mended
    finally:
        _content_guard["busy"] = False


_LONGEST_LOAD = 600


def _wait_until_loaded(path, seconds):
    """None once the scene `path` is open with everything in it, otherwise why not.
    Layout reports the new scene's name long before its items are there, and answers
    while it loads; its "Loading Scene" window shows until the end. The time only runs
    out while that window is not there."""
    try:
        with open(path, encoding="utf-8", errors="replace") as handle:
            expected = len(lw_mcp_scenefile.items(handle.read()))
    except OSError:
        expected = 0
    before, idle, busy = None, 0, 0
    while idle < seconds and busy < _LONGEST_LOAD:
        time.sleep(0.5)
        titles = lw_mcp_fx.window_titles() or []
        question = next((title for title in titles if title in _LOAD_QUESTIONS), None)
        if question:
            return ("LightWave is waiting in its %s window. Answer it there (%s); the load then "
                    "goes on" % (question, _LOAD_QUESTIONS[question]))
        if "Loading Scene" in titles:
            busy += 0.5
            continue
        idle += 0.5
        info = _query("get_scene_info", timeout=3.0).get("result") or {}
        if _same_path(info.get("filename") or "", path):
            count = len(info.get("items") or [])
            # Fewer than the file has, but no longer growing: loaded all the same.
            if count >= expected or before == (count, True):
                return None
            before = (count, before is not None and before[0] == count)
    return "LightWave did not load the scene within %d seconds" % (idle + busy)


def _load_edited_scene(path, folder=None, keep=False, seconds=20):
    """Load `path` over the current scene without dialogs and wait until the
    scene reports that file. The Content Directory is pointed at `folder` (the
    one LightWave switches to by itself, by default: with any other, it also moves the
    folder settings that lie inside that one) for the load and put back afterwards (even on failure,
    and by the next read when Layout crashed meanwhile), unless `keep`. Returns an
    error string or None."""
    folder = folder or lw_mcp_scenefile.project_of(path)
    content = _content_directory()
    if content is None:
        return ("could not read LightWave's Content Directory, so it could not be put back "
                "afterwards")
    lw = _layout()
    if keep:
        content = folder
    moves = not _same_path(folder, content)
    if moves:
        _write_content_record(content, folder, True)
    _content_guard["busy"] = True
    try:
        lw.ContentDirectory(folder)
        time.sleep(0.8)
        lw.AutoConfirm(1)
        time.sleep(0.5)
        lw.LoadScene(path)
        failure = _wait_until_loaded(path, seconds)
    finally:
        try:
            lw.AutoConfirm(0)
            time.sleep(0.3)
            lw.ContentDirectory(content)
            time.sleep(0.8)
        finally:
            _content_guard["busy"] = False
    away = False
    if moves:
        _mend_content_directory()
        away = (_content_record() or {}).get("away", False)
    if failure:
        return (failure
                + (". It doesn't answer either, so its Content Directory may still be on a "
                   "temporary folder. The next tool that reads from LightWave puts it back to %s"
                   % content if away else ""))
    return None


_OBJECT_LINE = re.compile(r"^\s*LoadObject(?:Layer\s+\d+)?\s+(?:[0-9A-Fa-f]{8}\s+)?(.+?)\s*$")
_RELOADED_WARNING = ("the scene was reloaded from a temporary copy: its filename is now that "
                     "copy, which is deleted - use lw_save_scene_as to save it, and treat "
                     "Layout's undo history as lost (untested)")


def _full_path(name):
    """LightWave writes a full Windows path as "C:folder/file" once it has read
    it from a scene; put the slash back so it isn't taken for a relative one."""
    return re.sub(r"^([A-Za-z]):(?![\\/])", r"\1:/", name)


def _is_full_path(name):
    """True when LightWave finds `name` without the Content Directory. Windows
    rules (a drive letter or a leading slash) whatever runs this code."""
    return bool(re.match(r"^([A-Za-z]:|[\\/])", name))


def _files_from_content(text, content):
    """The files the scene takes from inside the Content Directory `content`.
    A copy loaded from anywhere else moves the Content Directory, and they
    would not be found."""
    found = []
    for line in text.splitlines():
        match = _OBJECT_LINE.match(line)
        if match:
            if not _is_full_path(match.group(1)):
                found.append(match.group(1))
        elif "/" in line or "\\" in line:
            words = line.split()
            for name in (re.findall(r'"([^"]+)"', line)
                         or [" ".join(words[i:]) for i in range(len(words))]):
                if not _is_full_path(name) and os.path.isfile(os.path.join(content, name)):
                    found.append(name)
                    break
    images = _query("get_images").get("result")
    if images is None:
        found.append("(the image list could not be read)")
    else:
        found += [image["filename"] for image in images.get("images", [])
                  if image.get("filename")
                  and _path_inside(_full_path(image["filename"]), content)]
    return found


def _delete_file(path):
    """Delete `path`, waiting a little if something still has it open. True once
    it is gone."""
    for _ in range(5):
        try:
            os.remove(path)
            return True
        except FileNotFoundError:
            return True
        except OSError:
            time.sleep(1.0)
    return False


_KEPT_GRAPH_FILE = "_mcp_kept_graph.bin"


def _binary_graph(name, data=None):
    """Export the node graph of the surface `name` as LightWave's binary, which keeps the
    envelopes, or import `data` into it. Returns the bytes, or None when it failed."""
    exchange = lw_mcp_config.exchange_path(_KEPT_GRAPH_FILE)
    direction = "export" if data is None else "import"
    try:
        if data is not None:
            with open(exchange, "wb") as handle:
                handle.write(data)
        result = _query("%s_node_graph" % direction, "%s|%s|binary" % (name, _KEPT_GRAPH_FILE),
                        timeout=10.0).get("result")
        if not isinstance(result, dict) or "error" in result:
            return None
        return _read_bytes(exchange) if data is None else data
    except OSError:
        return None
    finally:
        _delete_file(exchange)


_LAYER_PICTURE = re.compile(r'\{ Image\s+(?:\}|\{ Clip\s+\{ \w+\s+"([^"]*)")')


def _whole_graph(name):
    """{"binary", "text"} of a surface's node graph, or None."""
    binary = _binary_graph(name)
    text = None if binary is None else _node_graph(name, "export")[0]
    return None if text is None else {"binary": binary, "text": text}


def _same_graph(a, b):
    """Compared by what they hold: the numbers of the pictures don't matter, their names
    do. The text rounds its numbers and leaves envelopes out, so the rest is compared in
    the binary."""
    def held(graph):
        binary = graph["binary"]
        blank = lw_mcp_lwo.with_picture_numbers(binary, [0] * len(lw_mcp_lwo.picture_numbers(binary)))
        return blank, _LAYER_PICTURE.findall(graph["text"])
    return a is not None and b is not None and held(a) == held(b)


def _put_graph_back(name, kept):
    """Load a kept node graph into its surface again. True when it is all there. Pictures
    of texture layers have other numbers after a load, and only the text has their names:
    it is loaded first to learn the numbers, then the exact binary with those."""
    numbers = lw_mcp_lwo.picture_numbers(kept["binary"])
    if any(numbers):
        if _node_graph(name, "import", kept["text"])[1]:
            return False
        now = _binary_graph(name)
        if now is None or len(lw_mcp_lwo.picture_numbers(now)) != len(numbers):
            return False
        numbers = lw_mcp_lwo.picture_numbers(now)
    if _binary_graph(name, lw_mcp_lwo.with_picture_numbers(kept["binary"], numbers)) is None:
        return False
    return _same_graph(kept, _whole_graph(name))


def _set_smoothing(name, angle):
    """Set a surface's smoothing angle, in radians. None when it is held afterwards,
    otherwise what went wrong."""
    reply = _query("set_smoothing", "%s|%.17g" % (name, angle))
    held = (reply.get("result") or {}).get("smoothing")
    if held is None:
        why = str(reply.get("error", "no reply"))
        return _OLD_RING if "not a graph command" in why else why
    return None if abs(held - angle) < 1e-6 else "LightWave holds %s radians" % held


def _is_as_saved(path, copy):
    """True when an object in the scene, saved to `copy`, is what its file holds."""
    try:
        return lw_mcp_lwo.same_as_file(_read_bytes(path), _read_bytes(copy))
    except (OSError, ValueError, struct.error):
        return False


def _keep_unsaved(text, folder):
    """Before a reload, which reads every object from its file again and so
    drops surface changes that were never saved: copy each object as it is now
    and export its surfaces' node graphs. Returns ((copies, graphs), None) or
    (None, reason); graphs is {surface: (object path, graph)}. A surface name
    used by several objects can't be told apart by the ring, so it has none.
    Objects that are as their files say can't lose anything and are left out."""
    copies, why = _copy_scene_objects(text, os.path.join(folder, "before"))
    if why:
        return None, why
    owners = {}
    for path, copy in copies.items():
        for name in lw_mcp_lwo.surface_names(_read_bytes(copy)):
            owners.setdefault(name, []).append(path)
    content = _content_directory() or ""
    copies = {path: copy for path, copy in copies.items()
              if not _is_as_saved(os.path.join(content, _full_path(path)), copy)}
    graphs = {}
    for name, paths in owners.items():
        known = len(paths) == 1 and paths[0] in copies and "|" not in name
        graph = _whole_graph(name) if known else None
        if graph:
            graphs[name] = (paths[0], graph)
    return (copies, graphs), None


def _save_kept(copies, paths):
    """Move the copies of `paths` somewhere that outlives the call."""
    folder = tempfile.mkdtemp(prefix="lwmcp_unsaved_")
    for path in paths:
        target = os.path.join(folder, ntpath.basename(path))
        if os.path.exists(target):
            target = os.path.join(tempfile.mkdtemp(dir=folder), ntpath.basename(path))
        shutil.copyfile(copies[path], target)
    return folder


def _restore_unsaved(text, folder, kept):
    """After a reload: find the objects that differ from their copies, load the
    node graphs that changed back and check again. Returns a sentence for the reply,
    empty when nothing had been lost. What can't be put back is kept in a folder
    the sentence names. Graphs that are as they were are left alone: loading one is
    never without risk."""
    copies, graphs = kept
    left = list(copies)
    back = []
    try:
        now, why = _copy_scene_objects(text, os.path.join(folder, "after"), list(copies))
        if why:
            raise OSError(why)
        differ = [path for path in now if _read_bytes(now[path]) != _read_bytes(copies[path])]
        checked, touched, failed = {}, [], set()
        for name, (path, graph) in graphs.items():
            if path not in differ:
                continue
            checked.setdefault(path, []).append(name)
            if not _same_graph(graph, _whole_graph(name)):
                touched.append(path)
                if not _put_graph_back(name, graph):
                    failed.add(path)
            smoothing, held = (lw_mcp_lwo.smoothing(_read_bytes(found[path]), name)
                               for found in (copies, now))
            if held != smoothing:
                touched.append(path)
                if _set_smoothing(name, smoothing):
                    failed.add(path)
        if touched:
            time.sleep(1.0)
            again, why = _copy_scene_objects(text, os.path.join(folder, "restored"),
                                             sorted(set(touched)))
            if why:
                raise OSError(why)
            now.update(again)
        left = [path for path in differ
                if path in failed or not lw_mcp_lwo.same_besides_graphs(
                    _read_bytes(copies[path]), _read_bytes(now[path]), checked.get(path, []))]
        back = [path for path in differ if path in touched and path not in left]
    except Exception:  # noqa: BLE001 - whatever failed, the copies must survive
        pass
    names = lambda paths: ", ".join(ntpath.basename(path) for path in paths)  # noqa: E731
    said = ""
    if back:
        said = (". Unsaved surface changes in %s were put back; they are still not saved to the "
                "object file" % names(back))
    if left:
        said += (". CHANGES LOST: unsaved changes in %s could not be put back or checked. The "
                 "objects as they were before are in %s" % (names(left), _save_kept(copies, left)))
    return said


_RELOAD_FOLDER = "lwmcp_reload"


def _open_reload_copy(content):
    """Create the file an edited scene is loaded from: in the Content Directory
    `content`, or in a temporary folder when that is None. Returns (handle
    number, path).

    Layout lists every scene it loads under Recent Scenes, once per file, so the
    same few names are used again instead of filling the list. Never the name of
    the scene that is open, since a load is recognised by the name changing, and
    never one that exists: after a reload, Save in Layout writes there."""
    folder = content
    if folder is None:
        folder = os.path.join(tempfile.gettempdir(), _RELOAD_FOLDER)
        os.makedirs(folder, exist_ok=True)
    current = (_query("get_scene_info", timeout=3.0).get("result") or {}).get("filename")
    if current:
        for slot in range(1, 5):
            path = os.path.join(folder, "lwmcp_reload_%d.lws" % slot)
            if _same_path(current, path):
                continue
            try:
                return os.open(path, os.O_CREAT | os.O_EXCL | os.O_RDWR), path
            except FileExistsError:
                continue
    return tempfile.mkstemp(prefix="lwmcp_reload_", suffix=".lws", dir=folder)


def _reload_edited_copy(edit):
    """Save a copy of the scene, rewrite it with edit(text) and load the result
    over the scene. edit returns (new_text, None) to have it loaded, or
    (None, answer) to stop. Returns (None, warning) once loaded, otherwise
    (answer, None).

    Loading a scene moves the Content Directory to its project, so a scene that
    uses files from inside it has its edited copy written into the Content
    Directory itself, and deleted after the load. When that directory is inside a
    "Scenes" folder, LightWave would go to the project around it, so the copy goes
    into a "Scenes" folder in it, made for the load if there is none. Surface changes that aren't
    in the object files are carried over the load; the warning tells."""
    folder = tempfile.mkdtemp(prefix="lwmcp_")
    try:
        source = os.path.join(folder, "source.lws")
        report = _write_file(source, False, lambda lw: lw.SaveSceneCopy(source))
        if not report.get("written"):
            return {"error": report.get("warning") or "the scene copy was not written"}, None
        # surrogateescape: a real project's names may not be UTF-8, and every
        # byte that isn't edited has to come through unchanged.
        with open(source, encoding="utf-8", errors="surrogateescape", newline="") as handle:
            text = handle.read()
        new_text, answer = edit(text)
        if new_text is None:
            return answer, None
        kept, why = _keep_unsaved(text, folder)
        if why:
            return {"error": "nothing was loaded: " + why}, None
        content = _content_directory()
        inside = content is not None and bool(_files_from_content(text, content))
        place, made = content if inside else None, False
        try:
            if inside and not _same_path(
                    lw_mcp_scenefile.project_of(os.path.join(content, "copy.lws")), content):
                place = os.path.join(content, "Scenes")
                if not os.path.isdir(place):
                    os.mkdir(place)
                    made = True
            number, edited = _open_reload_copy(place)
        except OSError as exc:
            if made:
                os.rmdir(place)
            return {"error": "nothing was loaded: could not write the edited scene: %s" % exc}, None
        try:
            with open(number, "w", encoding="utf-8", errors="surrogateescape",
                      newline="") as handle:
                handle.write(new_text)
            failure = _load_edited_scene(edited)
        except Exception as exc:  # noqa: BLE001
            failure = str(exc)
        finally:
            removed = _delete_file(edited)
            if made or not inside:
                try:
                    os.rmdir(os.path.dirname(edited))       # only when it is empty
                except OSError:
                    pass
        warning = _RELOADED_WARNING
        if inside:
            warning += (". The scene uses files from the Content Directory, so the copy was "
                        "written there")
        if not removed:
            warning += ". The copy could not be deleted, remove it: %s" % edited
        if failure:
            left = "" if removed else ". Remove the copy left at %s" % edited
            if kept[0]:
                left += (". In case the scene did change, the objects as they were are in %s"
                         % _save_kept(kept[0], kept[0]))
            return {"error": failure + left}, None
        return None, warning + _restore_unsaved(text, folder, kept)
    finally:
        shutil.rmtree(folder, ignore_errors=True)


_NUMBER = re.compile(r"^[-+]?(\d+(\.\d*)?|\.\d+)([eE][-+]?\d+)?$")


def _same_word(a, b):
    """The same word, or the same decimal number written differently. Whole
    numbers and everything else have to match exactly."""
    if a == b:
        return True
    if not ("." in a + b and _NUMBER.match(a) and _NUMBER.match(b)):
        return False
    return math.isclose(float(a), float(b), rel_tol=1e-7, abs_tol=1e-7)


def _same_settings(a, b):
    """True when two plug-in blocks say the same thing. LightWave rewrites
    numbers in its own format (2.5 comes back as 2.5000000) and spacing with
    them. A line with quoted text has to match exactly."""
    if len(a) != len(b):
        return False
    for first, second in zip(a, b):
        if first == second:
            continue
        words, others = first.split(), second.split()
        if ('"' in first + second or len(words) != len(others)
                or not all(map(_same_word, words, others))):
            return False
    return True


@mcp.tool()
def lw_set_plugin_settings(plugin_class: str, index: int, lines: list, item: str = "") -> str:
    """Change a plug-in's saved settings by rewriting its block in the scene
    and loading the result. `plugin_class`, `index` and `item` are as for
    lw_get_plugin_settings; `lines` replaces the block's body and must have
    exactly as many lines as lw_get_plugin_settings returns (the format
    belongs to the plug-in and has no field names, so read the current
    lines, change the ones you mean to and send them all back).

    HOW IT WORKS and what it costs: LightWave has no command that sets a
    plug-in's data, so this saves a copy of the scene, edits the block in
    the copy and loads the copy with LoadScene, which replaces the whole
    scene with an identical one carrying your edit. The Content Directory is
    pointed at the copy's folder for the load (otherwise "Change Content
    Directory?" pops) and put back afterwards. Side effects:
      - the scene's filename becomes the temporary copy, which is deleted
        afterwards: use lw_save_scene_as before saving, or the next Save
        goes to a folder that no longer exists;
      - Layout's undo history is untested after a reload: treat it as lost;
      - unsaved changes are kept: the copy holds the scene's, and surface
        changes not saved to an object file are put back after the load. If any
        can't be, `warning` says CHANGES LOST and where copies of those objects
        are.
    A scene that uses files from inside the Content Directory (a normal saved
    project) has the copy written into the Content Directory instead, so that
    it stays put and the files are found; the copy is deleted after the load.
    The block is read back after the load and compared with `lines`, numbers
    by value (LightWave writes 2.5 as 2.5000000); a difference is returned as
    an error. Needs LightWave on this machine."""
    item_id, problem = _settings_target(plugin_class, index, item)
    if problem:
        return json.dumps({"error": problem})
    if (not isinstance(lines, list) or not lines
            or not all(isinstance(line, str) and "\n" not in line and "\r" not in line
                       for line in lines)):
        return json.dumps({"error": "lines must be a non-empty list of strings, one per line "
                                    "of the block, none containing a line break"})
    if not _host_is_local():
        return json.dumps({"error": "this edits a scene copy and loads it, which needs "
                                    "LightWave on the same machine as the server"})
    seen = {}

    def edit(text):
        block = _find_plugin_block(_parse_scene_plugins(text), plugin_class, index, item_id)
        if block is None:
            return None, {"error": "no %s plug-in number %d found in the saved scene%s"
                                   % (plugin_class, index, " for " + item if item else "")}
        if len(lines) != len(block["body"]):
            return None, {"error": "lines must have %d entries (the block's current "
                                   "length), got %d" % (len(block["body"]), len(lines)),
                          "current": block["body"]}
        if block["name"] == "FX_HardLink" and lines[1].strip() != block["body"][1].strip():
            return None, {"error": "the second line is how many links follow and can't be changed: "
                                   "a wrong number hangs LightWave. lw_set_fx_settings changes the "
                                   "piece mode"}
        if _same_settings(lines, block["body"]):
            return None, {"result": {"changed": False, "note": "lines already match; "
                                                               "nothing was loaded"}}
        seen["name"] = block["name"]
        old_lines = text.splitlines(keepends=True)
        start = block["first_line"]
        for offset, line in enumerate(lines):
            ending = old_lines[start + offset][len(old_lines[start + offset].rstrip("\r\n")):]
            old_lines[start + offset] = line + ending
        return "".join(old_lines), None

    stopped, warning = _reload_edited_copy(edit)
    if stopped is not None:
        return json.dumps(stopped)
    verify, why = _scene_text()
    if verify is None:
        return json.dumps({"error": "loaded, but could not read it back: %s" % why})
    after = _find_plugin_block(_parse_scene_plugins(verify), plugin_class, index, item_id)
    if after is None or not _same_settings(lines, after["body"]):
        return json.dumps({"error": "loaded, but the block read back differently",
                           "read_back": after["body"] if after else None, "warning": warning})
    return json.dumps({"result": {
        "changed": True, "item": item or None, "class": plugin_class, "index": index,
        "name": seen["name"], "lines": after["body"], "warning": warning}})


# --- Instances (PLAN.md "Instances") -----------------------------------------

def _instancers(text):
    """The built-in instancers of a saved scene, as its plug-in blocks."""
    return [block for block in _parse_scene_plugins(text)
            if block["file_class"] == lw_mcp_instances.FILE_CLASS
            and block["name"] == lw_mcp_instances.PLUGIN]


def _show_instancer(block):
    """An instancer as the tools report it."""
    found = {"index": block["index"], "enabled": block["enabled"]}
    try:
        found.update(lw_mcp_instances.read(block["body"]))
    except (ValueError, StopIteration, IndexError) as exc:
        found["error"] = "could not read it: %s" % exc
    return found


def _instance_sources(sources):
    """[{id, name, ...settings}] from names or {item, ...settings}. Raises ValueError."""
    if not isinstance(sources, list) or not sources:
        raise ValueError("sources must be a list with at least one object")
    found = []
    for source in sources:
        entry = {"item": source} if isinstance(source, str) else source
        if not isinstance(entry, dict) or not isinstance(entry.get("item"), str):
            raise ValueError("each source is an object's name or id, or {item, ...settings}")
        name, why = _shown_name(entry["item"], "object")
        item_id = _resolve_item_id(entry["item"], kind="object")[0] if not why else None
        if not item_id:
            raise ValueError(why or "no object is called %s" % entry["item"])
        found.append(dict({key: value for key, value in entry.items() if key != "item"},
                          id=item_id, name=name))
    return found


def _instance_circle(blocks, item_id, sources):
    """True if copies of `sources` on the item would hold copies of the item itself."""
    feeds = {}
    for block in blocks:
        try:
            ids = [s["id"].upper() for s in lw_mcp_instances.read(block["body"])["sources"]]
        except (ValueError, StopIteration, IndexError):
            continue
        feeds.setdefault(str(block["item_id"]).upper(), []).extend(ids)
    seen, ahead = set(), [entry["id"].upper() for entry in sources]
    while ahead:
        one = ahead.pop()
        if one == item_id.upper():
            return True
        if one not in seen:
            seen.add(one)
            ahead += feeds.get(one, [])
    return False


def _instancer_place(text, item_id):
    """The line a new instancer of this object goes before, or None."""
    owner = None
    for row, line in enumerate(text.splitlines()):
        section = _ITEM_SECTION.match(line)
        if section and not line.startswith("AddBone "):
            owner = section.group(1)
        elif line.startswith("UseObjGI") and str(owner).upper() == item_id.upper():
            return row
    return None


def _strange_surfaces(text, item_id, settings):
    """An error if the settings name surfaces the object's file doesn't have: LightWave takes
    them without a word and makes no copies."""
    wanted = (settings or {}).get("surfaces")
    if not isinstance(wanted, (list, tuple)):
        return None
    rows = map(lw_mcp_snapshot.OBJECT_LINE.match, text.splitlines())
    name = next((row.group(3) for row in rows if row and row.group(2) == item_id), None)
    scene = (_query("get_scene_info").get("result") or {}).get("filename") or ""
    path = name and lw_mcp_scenefile.find(name, scene, _content_directory())
    try:
        have = lw_mcp_lwo.surface_names(_read_bytes(path)) if path else None
    except (OSError, ValueError, struct.error):
        have = None
    lost = [] if have is None else [surface for surface in wanted if surface not in have]
    return {"error": "no surface called %s on this object" % ", ".join(map(str, lost)),
            "surfaces": have} if lost else None


def _check_instancer(item_id, index, wanted, warning):
    """Read an instancer back after a load: (what it is now, None) or (None, error)."""
    text, why = _scene_text()
    if text is None:
        return None, {"error": "loaded, but could not read it back: %s" % why, "warning": warning}
    block = next((b for b in _instancers(text) if b["index"] == index
                  and str(b["item_id"]).upper() == item_id.upper()), None)
    if block is None:
        return None, {"error": "loaded, but the instancer is not there", "warning": warning}
    lost = lw_mcp_instances.differences(wanted, block["body"])
    if lost:
        return None, {"error": "loaded, but LightWave did not keep: " + ", ".join(lost),
                      "instancer": _show_instancer(block), "warning": warning}
    return _show_instancer(block), None


@mcp.tool()
def lw_get_instancers(item: str = "") -> str:
    """The instancers in the scene, or only those of one object (its name or id): which object
    holds each, its `index`, `kind`, where the copies go and the `sources` that are copied, with
    the names lw_add_instancer uses. Instancing puts copies of an object in the scene without
    the memory of real ones: a forest, a crowd, a fence.

    `count` is what LightWave was asked for. `animated` names settings with an envelope, and
    `uses_nodes` a source with a node graph, which can override its plain settings. The kinds
    item, particles and spline are shown, but can't be made or changed here. Reads a saved copy
    of the scene, so it needs LightWave on this machine."""
    item_id = None
    if item:
        item_id, reply = _resolve_item_id(item, kind="object")
        if not item_id:
            return json.dumps({"error": "no object is called %s" % item, "detail": reply})
    text, why = _scene_text()
    if text is None:
        return json.dumps({"error": why})
    names = {str(row.get("id")).upper(): row.get("name") for row in _hierarchy_rows() or []}
    found = []
    for block in _instancers(text):
        owner = str(block["item_id"]).upper()
        if item_id is None or owner == item_id.upper():
            found.append(dict({"on": names.get(owner, owner)}, **_show_instancer(block)))
    return json.dumps({"result": {"count": len(found), "instancers": found}})


@mcp.tool()
def lw_add_instancer(item: str, kind: str, sources: list, settings: dict = None,
                     hide_sources: bool = False) -> str:
    """Fill the scene with copies of one or more objects, held by the object `item`: trees on a
    hill, a row of posts, a ring of stones. Copies are cheap: 200,000 small objects rendered in
    seconds. They show in lw_snapshot.

    `kind` and its `settings` (distances in metres, angles in degrees):
    - grid: counts [x, y, z] and spacing [x, y, z], centred on `item`.
    - ring: count, radius, axis (x, y or z, the one it turns around), start and end angle, rise
      (height of the whole turn, for a spiral). The end is left free, as
      in a full circle: 4 from 0 to 180 stand at 0, 45, 90 and 135.
    - surface: count copies scattered over `item`'s polygons; even=true spaces them out and
      relax (1 to about 30) makes that more regular; surfaces limits it to these surface names.
    - points, polygons: one copy on each of `item`'s; or a count for fewer.
    - path: count copies along `item`'s own motion, `seconds` apart; along "trail" (behind it),
      "ahead" or "fixed" (from the start of the path); start_frame and end_frame.
    - seed, a whole number, for every kind: another random arrangement.
    surface, points and polygons need a mesh; a null will do for the others.

    `sources`: object names, or {"item": name, ...} with any of
    - weight: how often this source is picked compared with the others.
    - scale: a number; stretch: [x, y, z] factors on top of it, 1 for none.
    - rotation [heading, pitch, bank] and offset [x, y, z].
      For a random value per copy, give scale, stretch, rotation or offset as a pair:
      [0.8, 1.3], or [[0, 0, 0], [360, 0, 0]].
    - align "normal": stand on the surface, pointing away from it. "none" stays upright.
    - own_transform=true: also apply the original's own position, rotation and scale.
    - display: how the viewport draws the copies: none, point, box (the usual; none above 10,000
      copies), wireframe, front_face_wireframe, solid or textured. Renders don't change.
    - active=false: leave this source out.

    The originals stay visible where they are. hide_sources=true switches them off, which the
    copies don't follow. Don't hide an original from the camera instead: that hides its copies.

    HOW IT WORKS: no command sets an instancer up, so this loads an edited copy of the scene.
    Read lw_set_plugin_settings for the side effects (the scene's filename changes, undo history
    is lost). The instancer is read back after the load."""
    item_id, reply = _resolve_item_id(item, kind="object")
    if not item_id:
        return json.dumps({"error": "no object is called %s" % item, "detail": reply})
    if not _host_is_local():
        return json.dumps({"error": "this loads an edited scene copy, which needs LightWave on "
                                    "the same machine as the server"})
    try:
        wanted = _instance_sources(sources)
        lw_mcp_instances.build(kind, wanted, settings or {})    # refuse before saving anything
    except ValueError as exc:
        return json.dumps({"error": str(exc)})
    made = {}

    def edit(text):
        blocks = _instancers(text)
        if _instance_circle(blocks, item_id, wanted):
            return None, {"error": "%s would hold copies of itself - not added" % item}
        rows = text.splitlines(keepends=True)
        if kind in lw_mcp_instances.NEEDS_MESH and any(
                re.match(r"AddNullObject %s\b" % item_id, row, re.I) for row in rows):
            return None, {"error": "%s is a null and has no %s; grid, ring and path work on one"
                                   % (item, "polygons" if kind == "surface" else kind)}
        strange = _strange_surfaces(text, item_id, settings)
        if strange:
            return None, strange
        place = _instancer_place(text, item_id)
        if place is None:
            return None, {"error": "could not find where %s is in the saved scene" % item}
        made["index"] = 1 + sum(block["file_class"] == lw_mcp_instances.FILE_CLASS
                                and str(block["item_id"]).upper() == item_id.upper()
                                for block in _parse_scene_plugins(text))
        made["body"] = lw_mcp_instances.build(kind, wanted, settings or {}, made["index"])
        ending = rows[place][len(rows[place].rstrip("\r\n")):]
        rows[place:place] = [line + ending for line in
                             ["Plugin %s %d %s" % (lw_mcp_instances.FILE_CLASS, made["index"],
                                                   lw_mcp_instances.PLUGIN)]
                             + made["body"] + ["EndPlugin"]]
        return "".join(rows), None

    stopped, warning = _reload_edited_copy(edit)
    if stopped is not None:
        return json.dumps(stopped)
    found, problem = _check_instancer(item_id, made["index"], made["body"], warning)
    if problem:
        return json.dumps(problem)
    result = {"on": item, "instancer": found, "warning": warning}
    if hide_sources:
        left = [name for name in dict.fromkeys(entry["name"] for entry in wanted)
                if "error" in json.loads(lw_set_item_state(name, active=False))]
        result["hidden"] = not left
        if left:
            result["still_shown"] = left
    return json.dumps({"result": result})


@mcp.tool()
def lw_set_instancer(item: str, index: int, settings: dict = None, sources: list = None) -> str:
    """Change an instancer. `item` and `index` are as lw_get_instancers reports them, the rest as
    for lw_add_instancer; what you leave out stays as it is.

    `sources`, if given, is the whole new list: an object that was a source keeps the settings
    you don't mention, its node graph and its animation, and one that isn't listed goes. The
    kind can't be changed: remove the instancer and add another. An animated setting is refused.
    Loads an edited copy of the scene, like lw_add_instancer."""
    if settings is None and sources is None:
        return json.dumps({"error": "nothing to change: give settings or sources"})
    item_id, reply = _resolve_item_id(item, kind="object")
    if not item_id:
        return json.dumps({"error": "no object is called %s" % item, "detail": reply})
    if not _host_is_local():
        return json.dumps({"error": "this loads an edited scene copy, which needs LightWave on "
                                    "the same machine as the server"})
    try:
        wanted = None if sources is None else _instance_sources(sources)
    except ValueError as exc:
        return json.dumps({"error": str(exc)})
    made = {}

    def edit(text):
        blocks = _instancers(text)
        block = next((b for b in blocks if b["index"] == index
                      and str(b["item_id"]).upper() == item_id.upper()), None)
        if block is None:
            return None, {"error": "%s has no instancer number %s" % (item, index)}
        if wanted and _instance_circle(
                [b for b in blocks if b is not block], item_id, wanted):
            return None, {"error": "%s would hold copies of itself - not changed" % item}
        strange = _strange_surfaces(text, item_id, settings)
        if strange:
            return None, strange
        try:
            body = lw_mcp_instances.change(block["body"], settings, wanted)
        except (ValueError, StopIteration, IndexError) as exc:
            return None, {"error": str(exc) or "could not read this instancer"}
        if body == block["body"]:
            return None, {"result": {"changed": False, "on": item,
                                     "instancer": _show_instancer(block)}}
        made["body"] = body
        rows = text.splitlines(keepends=True)
        first = block["first_line"]
        ending = rows[first][len(rows[first].rstrip("\r\n")):]
        rows[first:first + len(block["body"])] = [line + ending for line in body]
        return "".join(rows), None

    stopped, warning = _reload_edited_copy(edit)
    if stopped is not None:
        return json.dumps(stopped)
    found, problem = _check_instancer(item_id, index, made["body"], warning)
    if problem:
        return json.dumps(problem)
    return json.dumps({"result": {"changed": True, "on": item, "instancer": found,
                                  "warning": warning}})


@mcp.tool()
def lw_remove_instancer(item: str, index: int) -> str:
    """Remove an instancer, and its copies with it, by the `item` and `index` lw_get_instancers
    reports. The sources stay in the scene (switch a hidden one on again with
    lw_set_item_state). Later instancers of the object move up one number. Reads the rest back."""
    item_id, reply = _resolve_item_id(item, kind="object")
    if not item_id:
        return json.dumps({"error": "no object is called %s" % item, "detail": reply})

    def mine():
        text, why = _scene_text()
        if text is None:
            return None, why
        return [b for b in _parse_scene_plugins(text)
                if b["file_class"] == lw_mcp_instances.FILE_CLASS
                and str(b["item_id"]).upper() == item_id.upper()], None
    before, why = mine()
    if before is None:
        return json.dumps({"error": why})
    if not any(b["index"] == index and b["name"] == lw_mcp_instances.PLUGIN for b in before):
        return json.dumps({"error": "%s has no instancer number %s" % (item, index)})
    _layout()._send_command("RemoveServerByItemID",
                            [item_id, lw_mcp_instances.FILE_CLASS, index])
    time.sleep(0.5)
    after, why = mine()
    if after is None:
        return json.dumps({"error": "sent, but could not read it back: %s" % why})
    if len(after) != len(before) - 1:
        return json.dumps({"error": "the instancer is still there"})
    return json.dumps({"result": {"removed": index, "on": item, "left": len(after)}})


# --- FX: ClothFX, SoftFX, HardFX, ParticleFX (PLAN.md "FX plug-ins") ---------

_FX_DISPLACEMENTS = ("FX_MotionDrive", "FX_Distortion", "FX_Break", "FX_HardLink",
                     "FX_MetaLink", "FX_MetaLink_Morph")
# Motion plug-ins that follow the simulation, such as an item sitting on a particle.
_FX_MOTIONS = ("FX_Link", "FX_CLink", "FX_Motion")
# A cloth on a ball sank into it at a collision bounce of 50% and rested on it
# at 100%; the plug-in starts at 200%.
_FIRM_BOUNCE = 100
_FX_WINDOW_GRACE = 3.0


def _fx_blocks(text):
    return [block for block in _parse_scene_plugins(text) if block["name"].startswith("FX_")]


def _plugin_class_of(block):
    return next((plugin_class for plugin_class, names in _SETTINGS_FILE_CLASSES.items()
                 if block["file_class"] in names), block["file_class"])


def _relink_meta(text, lw):
    """Take each FX_MetaLink off its object and put it back. Returns (ids done, ids left
    alone, problem).

    It keeps which polygons it follows in memory, by number, and nothing but this or loading
    the scene makes it look again: after another subdivision level the object is torn apart.
    Only one that comes back the same is touched: as added, and with nothing after it whose
    turn would change (its morph companion may stand before or after it)."""
    plugins = [b for b in _parse_scene_plugins(text)
               if _plugin_class_of(b) == "DisplacementHandler" and b["item_id"]]
    done, left = [], []
    for block in plugins:
        item_id = block["item_id"]
        if block["name"] != "FX_MetaLink" or not block["enabled"]:
            continue
        on_item = [b for b in plugins if b["item_id"] == item_id]
        after = [b for b in on_item if b["index"] > block["index"] and b["name"] != "FX_MetaLink_Morph"]
        if (after or block["description"] or item_id in done
                or [line.split() for line in block["body"]] != [["ver", "1"], ["1"]]):
            left.append(item_id)
            continue
        lw._send_command("RemoveServerByItemID", [item_id, "DisplacementHandler", block["index"]])
        time.sleep(0.6)
        lw._send_command("ApplyServerByItemID", [item_id, "DisplacementHandler", "FX_MetaLink"])
        time.sleep(0.8)
        now = _plugins_on(item_id, "DisplacementHandler")
        if not now or now[-1]["name"] != "FX_MetaLink":
            return done, left, ("FX_MetaLink was taken off object %s to refresh its links and did not "
                                "come back: add it again with lw_apply_plugin" % item_id)
        done.append(item_id)
    return done, left, None


def _put_hard_link(item_id, mode=0):
    """Put FX_HardLink on an object, or give the one it has another piece mode, by loading
    an edited copy of the scene. Returns (error answer or None, warning).

    Not with ApplyServer: the plug-in then starts with whatever memory held as its number of
    links, and LightWave writes that many lines at every save (385 million once, 1.1 GB).
    Without links in the file it finds them when the simulation is calculated."""
    def edit(text):
        block = next((b for b in _parse_scene_plugins(text) if b["name"] == "FX_HardLink"
                      and str(b["item_id"]).upper() == str(item_id).upper()), None)
        lines = text.splitlines(keepends=True)
        end = "\r\n" if "\r\n" in text else "\n"
        body = ["ver 3" + end, "0" + end, "%d %s" % (mode, end)]
        if block:
            first = block["first_line"]
            lines[first:first + len(block["body"])] = body
            return "".join(lines), None
        inside, last = False, 0
        for number, line in enumerate(lines):
            section = _ITEM_SECTION.match(line)
            if section and not line.startswith("AddBone "):
                inside = section.group(1).upper() == str(item_id).upper()
            elif inside and line.startswith("Plugin DisplacementHandler "):
                last = int(line.split()[2])
            elif inside and line.startswith("UseObjGI "):
                lines[number:number] = ["Plugin DisplacementHandler %d FX_HardLink%s"
                                        % (last + 1, end)] + body + ["EndPlugin" + end]
                return "".join(lines), None
        return None, {"error": "could not find the object's place in the saved scene"}

    return _reload_edited_copy(edit)


_HARD_LINK_NOTE = ("parent the object to one that cloth (FX_MotionDrive) moves, usually a chain "
                   "of 2-point polygons, then run lw_calculate_fx; a hard body moves nothing")


def _fx_on_item(item):
    """(the FX plug-in blocks on `item`, None) or (None, error)."""
    if not item:
        return None, "item must be the name or ID of the item with the FX plug-in"
    item_id, id_resp = _resolve_item_id(item)
    if item_id is None:
        return None, "could not resolve item: %s" % (id_resp,)
    text, why = _scene_text()
    if text is None:
        return None, why
    blocks = [block for block in _fx_blocks(text)
              if str(block["item_id"]).upper() == str(item_id).upper()]
    if not blocks:
        return None, ("%s has no FX plug-in - lw_apply_plugin adds one (see "
                      "lw_calculate_fx)" % item)
    return blocks, None


def _wait_for_fx(timeout_seconds):
    """Wait for an FX calculation to end by watching for its progress window,
    sending LightWave nothing: a ring read arriving mid-calculation is what
    crashed Layout. Returns (error or None)."""
    started = time.monotonic()
    seen = False
    while True:
        titles = lw_mcp_fx.window_titles() or []
        if lw_mcp_fx.CRASH_WINDOW in titles:
            return ("LightWave's crash reporter opened during the calculation: restart "
                    "Layout (it can still answer pings behind that window)")
        elapsed = time.monotonic() - started
        if lw_mcp_fx.BUSY_WINDOW in titles:
            seen = True
        elif seen or elapsed >= _FX_WINDOW_GRACE:
            return None
        if elapsed >= timeout_seconds:
            return ("still calculating after %d seconds - send LightWave nothing until the "
                    "'%s' window has closed" % (timeout_seconds, lw_mcp_fx.BUSY_WINDOW))
        time.sleep(0.25)


@mcp.tool()
def lw_calculate_fx(timeout_seconds: int = 600) -> str:
    """Calculate the scene's FX simulation (cloth, soft and hard bodies,
    particles) over the frame range - the panels' Start button. Nothing moves
    until this has run, and it must be run again after changing a setting.

    Set up with lw_apply_plugin: DisplacementHandler FX_MotionDrive (ClothFX),
    FX_Distortion (SoftFX) or FX_Break (HardFX) on an object;
    CustomObjHandler FX_Collision on an object to collide with, FX_Gravity or
    FX_Wind on a null, FX_Emitter on a null for particles. Then
    lw_set_fx_settings. To carry a detailed object on a simple cloth, parent it
    to the cloth and give it FX_HardLink (rigid pieces) or FX_MetaLink (bends
    along). Nothing falls without gravity: an FX_Gravity null, or
    a cloth's own `gravity`. A cloth collides with nothing until its
    `collision_detect` is set. FX_MetaLink is taken off and put back first, as it
    otherwise goes on using links to the cloth's old polygons. Read the result with lw_get_bounds at the
    frames of interest (a cloth that stayed flat did not simulate), or look
    with lw_snapshot or lw_preview_animation.

    It waits for LightWave's progress window to close before sending anything
    else. Needs LightWave on this machine (Windows)."""
    if not _host_is_local():
        return json.dumps({"error": "this watches LightWave's windows, which needs LightWave "
                                    "on the same machine as the server"})
    if not 1 <= timeout_seconds <= 3600:
        return json.dumps({"error": "timeout_seconds must be from 1 to 3600"})
    titles = lw_mcp_fx.window_titles()
    if titles is None:
        return json.dumps({"error": "this needs Windows: the end of a calculation is only "
                                    "visible from its progress window"})
    if lw_mcp_fx.CRASH_WINDOW in titles:
        return json.dumps({"error": "LightWave's crash reporter is open: restart Layout"})
    if lw_mcp_fx.BUSY_WINDOW in titles:
        return json.dumps({"error": "a calculation is already running - wait for it"})
    text, why = _scene_text()
    if text is None:
        return json.dumps({"error": why})
    blocks = _fx_blocks(text)
    if not blocks:
        return json.dumps({"error": "the scene has no FX plug-in to calculate - "
                                    "lw_apply_plugin adds one"})
    timing = _timing()
    if timing is None:
        return json.dumps({"error": "could not read the scene timing"})
    started = time.monotonic()
    try:
        lw = _layout()
        # LightWave calculates no further than the last frame the playhead has been on.
        lw.GoToFrame(int(timing["last_frame"]))
        time.sleep(0.9)
        lw.GoToFrame(int(timing["first_frame"]))
        time.sleep(0.9)
        # After the move: with a one-time morph the object keeps the shape it has now.
        _, old_links, problem = _relink_meta(text, lw)
        if problem:
            lw.GoToFrame(int(timing["frame"]))
            return json.dumps({"error": problem})
        lw._send_command("Generic_FX_Start", [])
        problem = _wait_for_fx(timeout_seconds)
        if problem:
            return json.dumps({"error": problem})
        time.sleep(1.0)
        lw.GoToFrame(int(timing["frame"]))
        time.sleep(0.9)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    if _query("ping").get("result") != "pong" \
            or lw_mcp_fx.CRASH_WINDOW in (lw_mcp_fx.window_titles() or []):
        return json.dumps({"error": "LightWave did not come through the calculation - check "
                                    "Layout for a crash or a dialog"})
    sections = _scene_sections(text)
    result = {
        "plugins": [{"item": _name_for_id(sections, block["item_id"]), "plugin": block["name"]}
                    for block in blocks],
        "frames": [int(timing["first_frame"]), int(timing["last_frame"])],
        "seconds": round(time.monotonic() - started, 1)}
    kept = [_name_for_id(sections, block["item_id"]) for block in blocks
            if block["name"] == "FX_HardLink" and len(block["body"]) > 3]
    if kept:
        result["kept_links"] = (
            "%s kept the FX_HardLink links from before. If the cloth's polygons or subdivision "
            "level changed since, its pieces are now in the wrong places: set piece_mode again "
            "with lw_set_fx_settings, then calculate" % ", ".join(kept))
    if old_links:
        result["old_metalinks"] = (
            "FX_MetaLink on %s may use links from before, as its settings or the plug-ins after it "
            "kept it from being refreshed. If the cloth's polygons or subdivision level changed "
            "since, save and load the scene, then calculate"
            % ", ".join(_name_for_id(sections, item_id) for item_id in old_links))
    return json.dumps({"result": result})


@mcp.tool()
def lw_get_fx_settings(item: str) -> str:
    """Read the FX plug-ins on an item with their settings by name, where
    known: `cloth` (ClothFX), `soft` (SoftFX), `hard` (HardFX), `particles`
    (emitter), `collision`, `wind`, `gravity`, `hardlink`, `metalink` and
    `metalink_morph`, as lw_set_fx_settings takes
    them. A block with an envelope or texture may be refused; read its raw
    lines with lw_get_plugin_settings. Read from a saved copy of the scene."""
    blocks, problem = _fx_on_item(item)
    if problem:
        return json.dumps({"error": problem})
    plugins = []
    for block in blocks:
        entry = {"plugin": block["name"], "class": _plugin_class_of(block),
                 "index": block["index"], "enabled": block["enabled"]}
        kind = lw_mcp_fx.kind_of(block["name"])
        if kind is None:
            entry["note"] = "no named settings - lw_get_plugin_settings reads its raw lines"
        else:
            try:
                entry.update(kind=kind, settings=lw_mcp_fx.decode(kind, block["body"]))
            except ValueError as exc:
                entry["note"] = str(exc)
        plugins.append(entry)
    return json.dumps({"result": {"item": item, "plugins": plugins}})


@mcp.tool()
def lw_get_particles(item: str, frame: int = None, limit: int = 20) -> str:
    """Where an emitter's particles are: how many are `alive`, their `bounds` and
    `center` in world coordinates (metres), and `positions` of up to `limit` of
    them, evenly picked. `frame` moves the playhead there first and leaves it
    there; otherwise it is the current frame. Calculate first (lw_calculate_fx):
    without that Layout only approximates. lw_snapshot shows them."""
    if isinstance(limit, bool) or not isinstance(limit, int) or not 0 <= limit <= 1000:
        return json.dumps({"error": "limit must be a whole number from 0 to 1000"})
    item_id, id_resp = _resolve_item_id(item)
    if item_id is None:
        return json.dumps({"error": "could not resolve item: %s" % (id_resp,)})
    if frame is not None:
        _layout().GoToFrame(frame)
    result, why = _read_particles(item_id, 20000)
    if why:
        return json.dumps({"error": why.replace("object not found: %s" % item_id,
                                                "%s is not an object" % item)})
    if not result["systems"]:
        return json.dumps({"error": "%s has no particles - lw_apply_plugin adds FX_Emitter" % item})
    found, out = result["positions"], {"item": item, "frame": result["frame"], "alive": result["alive"]}
    if found:
        axes = list(zip(*found))
        out["bounds"] = {"min": list(map(min, axes)), "max": list(map(max, axes))}
        out["center"] = [round(sum(axis) / len(axis), 5) for axis in axes]
        count = min(limit, len(found))
        out["positions"] = [found[n * len(found) // count] for n in range(count)]
    return json.dumps({"result": out})


@mcp.tool()
def lw_set_fx_settings(item: str, kind: str, settings: dict) -> str:
    """Change settings of an FX plug-in already on `item` (lw_apply_plugin adds
    one). Only the settings you name change. Then run lw_calculate_fx.

    kind "cloth" (FX_MotionDrive): weight, spring, viscosity, resistance,
    sub_structure, hold_structure; gravity [x, y, z] in m/s^2; resolution and
    collision_offset in metres; compress_stress_percent,
    stretch_limit_percent, bound_percent, friction_percent,
    fix_force_percent; `fix` - the points that stay put: the name of a point
    set or surface of the object, "all" or "none"; `collision_detect` - "all"
    to collide with FX_Collision objects (it starts as "none"). The cloth then
    collides with its own polygons too, so narrow strips are flung about: use
    chains of 2-point polygons for hair. Strands closer together than
    collision_offset push each other into kinks. hold_structure pulls the cloth
    back to its modelled shape (0: not at all; 500 keeps styled hair springy,
    5000 nearly stiff). The name of a collision object is not taken here.
    kind "collision" (FX_Collision): type (sphere, box, plane, object,
    object_subdiv, infinite, object_advanced), mode (bounce, stick, erase,
    event, scatter, attract), radius in metres, bounce_percent,
    friction_power, fix_power, roughness_percent, probability_percent. `type`
    object collides with the object's own surface as modelled, object_subdiv with
    the smooth one of a subdivided object, sphere with `radius`;
    infinite is everywhere, so for a floor use plane or object.
    bounce_percent is also how firmly things are held out: it starts at 200;
    below 100 cloth sinks into the object, and at 10 falls through it.
    kind "gravity" (FX_Gravity): gravity [x, y, z] in m/s^2 (starts as
    [0, -1, 0]).

    The other kinds have many more; lw_get_fx_settings lists them all with their
    values, and a wrong menu name is answered with the right ones. Checkboxes
    are true or false.
    kind "wind" (FX_Wind): mode (direction, explosion, rotation_y, turbulence,
    vortex...), wind [x, y, z] in m/s, power_percent, radius, falloff (off works
    everywhere, the others only within `radius`), blend, turbulence_size and
    turbulence_vector.
    kind "particles" (FX_Emitter): birth_rate per generate_by (frame, second,
    speed...), nozzle (box, sphere, cone, object_surface...), generator_size
    [x, y, z], particle_limit, life_frames (0: never die) and life_random,
    weight, particle_size, resistance, velocity [x, y, z] in m/s, explosion and
    vibration in m/s, gravity, rotation, self_interaction and interaction.
    kind "hard" (FX_Break, rigid pieces): piece_mode (one_piece, parts,
    break_on_collision, break_on_event), weight, resistance, gravity in m/s^2
    (starts at 0: negative falls), bounce_percent, collision_by (node, box,
    sphere), self_interaction and interaction between pieces, velocity
    [x, y, z], rotation_percent, axis, impact_effect.
    kind "hardlink" (FX_HardLink, on an object parented to a cloth, usually a
    chain of 2-point polygons): piece_mode - parts (each connected piece follows
    the nearest polygon of the cloth and stays rigid), one_piece (the whole
    object follows one) or point_set (each point set moves as one). The links are
    kept as polygon numbers: after changing the cloth's polygons or its subdivision
    level, set piece_mode again (the same one will do) to have them found again.
    kind "metalink" (FX_MetaLink, on an object parented to a cloth; it bends
    along): smoothing. A coarse cloth makes it kink and drift: subdivide the cloth.
    It ignores the object's own morphs, bones and displacements unless
    FX_MetaLink_Morph is added too: kind "metalink_morph": morph_mode (off,
    every_time, which is how it starts, or one_time: the object keeps the shape it has
    at the first frame, so animated bones and morphs stand still).
    kind "soft" (FX_Distortion, jiggle): operator1_map - the points that move,
    a weight map, point set or surface name, "all" or "none" - with
    operator1_size_percent, operator1_wave_cycle and operator1_wave_size in
    seconds; the same for operator2; motion_force_percent, wind_force_percent;
    collision_detect like cloth; compress_bump_percent.

    It writes the way lw_set_plugin_settings does, by loading an edited copy of
    the scene: read that tool's side effects (the scene's filename changes,
    undo history is lost)."""
    problem = lw_mcp_fx.check(kind, settings)
    if problem:
        return json.dumps({"error": problem})
    blocks, problem = _fx_on_item(item)
    if problem:
        return json.dumps({"error": problem})
    plugin = lw_mcp_fx.KINDS[kind]["plugin"]
    block = next((found for found in blocks if found["name"] == plugin), None)
    if block is None:
        return json.dumps({"error": "%s has no %s plug-in" % (item, plugin)})
    try:
        lines = lw_mcp_fx.encode(kind, block["body"], settings)
    except ValueError as exc:
        return json.dumps({"error": str(exc)})
    # Setting the mode it has finds the links again.
    if kind == "hardlink" and (lines != block["body"] or lines[1].strip() != "0"):
        if not _host_is_local():
            return json.dumps({"error": "this loads an edited scene copy, which needs LightWave "
                                        "on the same machine as the server"})
        stopped, warning = _put_hard_link(block["item_id"], int(lines[-1].split()[0]))
        if stopped is not None:
            return json.dumps(stopped)
        blocks, problem = _fx_on_item(item)
        found = next((b for b in blocks or [] if b["name"] == plugin), None)
        if found is None or found["body"][-1].split() != lines[-1].split():
            return json.dumps({"error": "loaded, but the setting did not read back: %s"
                                        % (problem or (found and found["body"])),
                               "warning": warning})
        return json.dumps({"result": {"changed": True, "item": item, "kind": kind,
                                      "settings": lw_mcp_fx.decode(kind, found["body"]),
                                      "warning": warning, "note": _HARD_LINK_NOTE}})
    answer = json.loads(lw_set_plugin_settings(_plugin_class_of(block), block["index"],
                                               lines, item))
    if answer.get("read_back"):
        # Some settings are saved twice, or bring lines of their own, so what
        # counts is what the settings now say.
        try:
            lost = lw_mcp_fx.differences(kind, lines, answer["read_back"])
        except ValueError:
            return json.dumps(answer)
        if lost:
            return json.dumps({
                "error": "loaded, but LightWave did not keep: %s. A map or surface has to be "
                         "one %s has" % (", ".join(lost), item),
                "settings": lw_mcp_fx.decode(kind, answer["read_back"]),
                "warning": answer.get("warning")})
        answer = {"result": {"changed": True, "lines": answer["read_back"],
                             "warning": answer.get("warning")}}
    if "result" not in answer:
        return json.dumps(answer)
    changed = answer["result"]["changed"]
    result = {"changed": changed, "item": item, "kind": kind,
              "settings": lw_mcp_fx.decode(kind, answer["result"].get("lines", lines))}
    if changed:
        result["warning"] = answer["result"]["warning"]
        result["note"] = "run lw_calculate_fx to see the effect"
    if kind == "collision" and result["settings"]["bounce_percent"] < _FIRM_BOUNCE:
        result["bounce_warning"] = (
            "bounce_percent is also how firmly things are held out: below %d cloth sinks into "
            "the object, and at 10 or less it falls through" % _FIRM_BOUNCE)
    return json.dumps({"result": result})


# --- Compositing (ROADMAP4.md category 10) -----------------------------------

_COMP_SLOTS = {
    "background": ("SetBackgroundImage", "bg"), "bg": ("SetBackgroundImage", "bg"),
    "foreground": ("SetForegroundImage", "fg"), "fg": ("SetForegroundImage", "fg"),
    "foreground_alpha": ("SetForegroundAlphaImage", "fgAlpha"),
    "fg_alpha": ("SetForegroundAlphaImage", "fgAlpha"),
    "alpha": ("SetForegroundAlphaImage", "fgAlpha"),
}
_COMP_SLOT_NAMES = {"bg": "background", "fg": "foreground", "fgAlpha": "foreground_alpha"}
_COMP_LINES = (
    ("ForegroundKey", "foreground_key", lambda parts: parts[0] != "0"),
    ("FGFaderAlphaMode", "fader_alpha", lambda parts: parts[0] != "0"),
    ("FGDissolve", "foreground_dissolve",
     lambda parts: "animated" if parts[0] == "(envelope)" else float(parts[0])),
    ("LowClipColor", "low_clip_color", lambda parts: [float(p) for p in parts[:3]]),
    ("HighClipColor", "high_clip_color", lambda parts: [float(p) for p in parts[:3]]),
    ("FirstBackgroundImageSyncFrame", "background_sync_frame", lambda parts: int(parts[0])),
)


def _compositing_settings(text):
    """The Compositing panel's switches from a saved scene's text. Layout only
    writes a line when it applies: the key lines with a foreground image, the
    fader with an alpha image, the clip colors with the key on, and a dissolve
    of 0 is left out - so a missing line reads as off / 0 / unset."""
    found = {}
    for line in text.splitlines():
        parts = line.split()
        for keyword, label, convert in _COMP_LINES:
            if parts and parts[0] == keyword and len(parts) > 1:
                try:
                    found[label] = convert(parts[1:])
                except ValueError:
                    pass
    return {"foreground_key": found.get("foreground_key", False),
            "fader_alpha": found.get("fader_alpha", False),
            "foreground_dissolve": found.get("foreground_dissolve", 0.0),
            "low_clip_color": found.get("low_clip_color"),
            "high_clip_color": found.get("high_clip_color"),
            "background_sync_frame": found.get("background_sync_frame", 0)}


def _read_compositing():
    """(images, settings, reason): the three Compositing slots from the ring
    and the switches from a saved scene copy (settings is None, with a
    reason, when the copy could not be made)."""
    resp = _query("get_compositing")
    if "result" not in resp:
        return None, None, resp.get("error", "no answer from the ring")
    out = {name: resp["result"].get(key) for key, name in _COMP_SLOT_NAMES.items()}
    text, why = _scene_text()
    return out, (_compositing_settings(text) if text is not None else None), why


# Bullet dynamics (PLAN.md "Dynamics"). Bodies are made with the Dynamics
# plug-in's own commands and set with Generic_DynamicsSetParam "item" Key
# value; they are read back from a saved copy of the scene.
# kind: (command suffix, the Type the scene stores, plug-in family)
_DYNAMICS_KINDS = {
    "rigid": ("Rigid", 0, "body"), "static": ("Static", 1, "body"),
    "kinematic": ("Kinematic", 2, "body"),
    "parts": ("Parts", 3, "mesh"), "deforming": ("Deforming", 4, "mesh"),
    "force": ("GeneralField", 5, "field"), "vortex": ("Vortex", 6, "field"),
    "explosion": ("Explosion", 7, "field"),
    "point_to_point": ("PointToPointConstraint", 8, "constraint"),
    "hinge": ("HingeConstraint", 9, "constraint"),
    "slider": ("SliderConstraint", 10, "constraint"),
    "cone_twist": ("ConeTwistConstraint", 11, "constraint"),
    "spring": ("SpringConstraint", 12, "constraint"),
    "six_dof": ("6DofConstraint", 13, "constraint"),
}
_DYNAMICS_PLUGINS = ("DynamicsMotion", "DynamicsMeshDeformer", "DynamicsForce",
                     "DynamicsConstraint")
_DYNAMICS_MASTER = ".DynamicsMaster"
# Drop-down settings, in the order their numbers are stored.
_DYNAMICS_CHOICES = {
    "Shape": ("box", "sphere", "cylinder", "capsule", "convex_pieces", "mesh"),
    "ShapeAxis": ("x", "y", "z"),
    "InitialActivation": ("active", "sleeping", "always_active", "last_key"),
    "MassSpecification": ("given_mass", "density"),
    "MassDistribution": ("solid", "surface", "vertices"),
    "FieldType": ("force", "acceleration", "velocity"),
}
# Setting one of these also has to choose how the mass is given, or it is ignored.
_DYNAMICS_MASS = {"mass": ("GivenMass", 0), "givenmass": ("GivenMass", 0),
                  "density": ("Density", 1)}
_DYNAMICS_BODY_LINKS = ("ParentRigidBody", "ChildRigidBody")


def _dynamics_block(body):
    """A Dynamics plug-in's saved block as {key: [text tokens]}. A setting that
    can be animated keeps its value inside a ParameterValue block."""
    values, stack = {}, []
    for line in body:
        text = line.strip()
        if text.startswith("{"):
            stack.append(text[1:].strip())
        elif text == "}":
            if stack:
                stack.pop()
        elif len(stack) == 1:
            key, _, value = text.partition(" ")
            values.setdefault(key, value.split())
        elif len(stack) == 2:
            values.setdefault(stack[1], text.split())
        elif len(stack) == 4 and stack[3] == "ParameterValue":
            values.setdefault(stack[1], text.split())
    return values


def _dynamics_scene():
    """The scene's dynamics, as ((world, items, sections), None) or
    (None, reason). world is the settings of the Bullet world, or None when the
    scene has none; items is {item id: settings} for every body."""
    text, why = _scene_text()
    if text is None:
        return None, why
    return _dynamics_parse(text), None


def _dynamics_parse(text):
    world, items = None, {}
    for block in _parse_scene_plugins(text):
        if block["name"] == _DYNAMICS_MASTER:
            world = _dynamics_block(block["body"])
        elif block["name"] in _DYNAMICS_PLUGINS and block["item_id"]:
            items[block["item_id"].upper()] = _dynamics_block(block["body"])
    return world, items, _scene_sections(text)


def _dynamics_kind(settings):
    number = int(settings.get("Type", ["-1"])[0])
    return next((kind for kind, entry in _DYNAMICS_KINDS.items() if entry[1] == number), None)


def _dynamics_value(key, tokens):
    """A stored setting as the tools report it."""
    try:
        numbers = [float(token) for token in tokens]
    except ValueError:
        return " ".join(tokens).strip('"')
    numbers = [int(n) if n == int(n) else round(n, 6) for n in numbers]
    if len(numbers) != 1:
        return numbers
    choices = _DYNAMICS_CHOICES.get(key)
    if choices and 0 <= numbers[0] < len(choices):
        return choices[int(numbers[0])]
    return numbers[0]


def _dynamics_report(settings, sections):
    report = {}
    for key, tokens in settings.items():
        if key in _DYNAMICS_BODY_LINKS:
            # Stored as the joined item's id, or 0 for none.
            linked = tokens[0] if tokens else "0"
            report[key] = None if linked == "0" else _name_for_id(sections, linked)
        elif key not in ("Version", "Type"):
            report[key] = _dynamics_value(key, tokens)
    return report


def _dynamics_send(command, args=(), wait=1.0):
    _layout()._send_command(command, list(args))
    time.sleep(wait)


def _dynamics_matches(tokens, sent):
    if tokens is None or len(tokens) != len(sent):
        return False
    return all(math.isclose(float(a), b, rel_tol=1e-4, abs_tol=1e-6)
               for a, b in zip(tokens, sent))


@mcp.tool()
def lw_set_dynamics_body(item: str, kind: str) -> str:
    """Make an item part of the Bullet dynamics simulation, or take it out.
    `kind` is rigid (falls and collides), static (collides, never moves),
    kinematic (moves by its keyframes and pushes others), parts (breaks into
    pieces), deforming (soft body), a force field (force, vortex, explosion),
    a constraint (point_to_point, hinge, slider, cone_twist, spring, six_dof)
    or none. Fields and constraints normally go on a null.

    A rigid body's keys at its first frames give it a starting speed: key it at
    frame 0 and a little further along at frame 1 to throw it.

    Change its settings with lw_set_dynamics and the world's with
    lw_set_dynamics_world. To see the result, lw_go_to_frame and
    lw_get_transform give the simulated position. Choose the bodies a
    constraint joins with lw_set_constraint_bodies. Checked in a saved scene
    copy (needs LightWave on this machine)."""
    kind = str(kind).strip().lower()
    if kind != "none" and kind not in _DYNAMICS_KINDS:
        return json.dumps({"error": "kind must be none or one of: %s"
                                    % ", ".join(_DYNAMICS_KINDS)})
    item_id, id_resp = _resolve_item_id(item)
    if item_id is None:
        return json.dumps({"error": "could not resolve item", "detail": id_resp})
    found, why = _dynamics_scene()
    if found is None:
        return json.dumps({"error": why})
    current = found[1].get(item_id.upper())
    present = None if current is None else _dynamics_kind(current)
    if (current is None and kind == "none") or present == kind:
        return json.dumps({"result": {"item": item, "kind": kind, "changed": False}})
    try:
        _dynamics_send("SelectItem", [item_id], 0.4)
        # The same family keeps the item's settings; another one is a different
        # plug-in, so the old one is removed first.
        if current is not None and (kind == "none" or present is None
                                    or _DYNAMICS_KINDS[present][2] != _DYNAMICS_KINDS[kind][2]):
            _dynamics_send("Generic_DynamicsRemove", wait=1.5)
        if kind != "none":
            _dynamics_send("Generic_DynamicsMake" + _DYNAMICS_KINDS[kind][0], wait=1.5)
        _dynamics_send("Generic_DynamicsReset")
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    found, why = _dynamics_scene()
    if found is None:
        return json.dumps({"error": "sent, but could not check the result: %s" % why})
    after = found[1].get(item_id.upper())
    now = "none" if after is None else _dynamics_kind(after)
    if now != kind:
        return json.dumps({"error": "%s is %s in the saved scene, not %s - is the Dynamics "
                                    "plug-in loaded, or is a dialog open in Layout?"
                                    % (item, now, kind)})
    return json.dumps({"result": {"item": item, "kind": kind, "changed": True}})


@mcp.tool()
def lw_get_dynamics(item: str = None) -> str:
    """Read the Bullet dynamics setup: the world's settings and, without
    `item`, which items take part and as what. With `item`, all of that item's
    settings, under the names lw_set_dynamics takes. Distances are in metres
    and angles in radians. The bodies a constraint joins (ParentRigidBody,
    ChildRigidBody) are item names, or null. A saved scene stores settings for
    every kind, so many of an item's entries don't apply to its own. Needs
    LightWave on this machine."""
    item_id = None
    if item is not None:
        item_id, id_resp = _resolve_item_id(item)
        if item_id is None:
            return json.dumps({"error": "could not resolve item", "detail": id_resp})
    found, why = _dynamics_scene()
    if found is None:
        return json.dumps({"error": why})
    world, items, sections = found
    world = None if world is None else {
        key: _dynamics_value(key, tokens) for key, tokens in world.items()
        if key in ("Enabled", "Gravity", "StepsPerSecond", "StartTime", "TimeScale")}
    if item is None:
        return json.dumps({"result": {"world": world, "items": [
            {"item": _name_for_id(sections, key), "kind": _dynamics_kind(settings)}
            for key, settings in items.items()]}})
    settings = items.get(item_id.upper())
    if settings is None:
        return json.dumps({"result": {"world": world, "item": item, "kind": "none"}})
    return json.dumps({"result": {"world": world, "item": item,
                                  "kind": _dynamics_kind(settings),
                                  "settings": _dynamics_report(settings, sections)}})


@mcp.tool()
def lw_set_dynamics(item: str, settings: dict) -> str:
    """Change settings of a dynamics body, force field or constraint (made with
    lw_set_dynamics_body). `settings` is {name: value} with the names
    lw_get_dynamics shows, in any case, underscores optional: e.g.
    {"mass": 5, "bounciness": 0.8, "friction": 0.2, "shape": "sphere"}.

    Common ones: mass (kg) or density, friction, bounciness, linear_damping,
    angular_damping, shape (box, sphere, cylinder, capsule, convex_pieces,
    mesh), initial_activation (active, sleeping, always_active, last_key). On
    a force field: field_type (force, acceleration, velocity), strength,
    vector [x, y, z]. On a constraint: enable_limits, lower_limit,
    upper_limit, enable_motor, motor_target_speed. Angles are in radians.
    A setting's value must have as many numbers as it has now.

    The simulation is reset so the change takes effect. The bodies a
    constraint joins are set with lw_set_constraint_bodies. Checked in a saved
    scene copy."""
    if not isinstance(settings, dict) or not settings:
        return json.dumps({"error": "settings must be a non-empty {name: value} object"})
    item_id, id_resp = _resolve_item_id(item)
    if item_id is None:
        return json.dumps({"error": "could not resolve item", "detail": id_resp})
    found, why = _dynamics_scene()
    if found is None:
        return json.dumps({"error": why})
    _, items, sections = found
    current = items.get(item_id.upper())
    if current is None:
        return json.dumps({"error": "%s is not a dynamics item - use lw_set_dynamics_body first"
                                    % item})
    name = _name_for_id(sections, item_id) if _is_id(item) else item
    if '"' in name or name.lower() == "world":
        return json.dumps({"error": "the plug-in can't address an item named %s - rename it" % name})
    short_names = {str(given).replace("_", "").lower() for given in settings}
    if "density" in short_names and short_names & {"mass", "givenmass"}:
        return json.dumps({"error": "give mass or density, not both"})
    keys = {key.lower(): key for key in current if key not in ("Version", "Type")}
    wanted = {}
    for given, value in settings.items():
        short = str(given).replace("_", "").lower()
        if short == "type":
            return json.dumps({"error": "change the kind with lw_set_dynamics_body"})
        key = keys.get(short)
        if short in _DYNAMICS_MASS:
            key, mode = _DYNAMICS_MASS[short]
            wanted.setdefault("MassSpecification", [mode])
        if key is None or key not in current:
            return json.dumps({"error": "%s has no setting %s" % (item, given),
                               "settings": sorted(keys.values())})
        if key in _DYNAMICS_BODY_LINKS:
            return json.dumps({"error": "choose the bodies a constraint joins with "
                                        "lw_set_constraint_bodies"})
        choices = _DYNAMICS_CHOICES.get(key)
        if choices and isinstance(value, str):
            label = value.strip().lower().replace(" ", "_")
            value = choices.index(label) if label in choices else value
        parts = value if isinstance(value, list) else [value]
        parts = [int(part) if isinstance(part, bool) else part for part in parts]
        if not all(_is_number(part) for part in parts) or (
                choices and parts and parts[0] not in range(len(choices))):
            return json.dumps({"error": "%s must be %s" % (
                given, "one of: " + ", ".join(choices) if choices else "a number or numbers")})
        try:
            [float(token) for token in current[key]]
        except ValueError:
            return json.dumps({"error": "%s is not a numeric setting" % given})
        if len(parts) != len(current[key]):
            return json.dumps({"error": "%s takes %d number(s)" % (given, len(current[key]))})
        wanted[key] = parts
    try:
        for key, parts in wanted.items():
            _dynamics_send("Generic_DynamicsSetParam", ['"%s"' % name, key] + parts, 0.5)
        _dynamics_send("Generic_DynamicsReset")
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    found, why = _dynamics_scene()
    if found is None:
        return json.dumps({"error": "sent, but could not check the result: %s" % why})
    after = found[1].get(item_id.upper(), {})
    wrong = [key for key, parts in wanted.items()
             if not _dynamics_matches(after.get(key), parts)]
    if wrong:
        return json.dumps({"error": "the saved scene doesn't match what was sent for %s"
                                    % ", ".join(wrong)})
    return json.dumps({"result": {"item": item, "changed": {
        key: _dynamics_value(key, after[key]) for key in wanted}}})


@mcp.tool()
def lw_set_constraint_bodies(item: str, body1: str = None, body2: str = None) -> str:
    """Choose what a dynamics constraint joins: Attach Body 1 and 2 on its Item
    Properties panel. `item` is the constraint; `body1` and `body2` are rigid,
    static or kinematic bodies, "none" to detach, or left out to keep.

    HOW IT WORKS and what it costs: the plug-in has no command for this, so a
    copy of the scene is edited and loaded over the scene (as
    lw_set_plugin_settings does). The scene's filename becomes the temporary
    copy (save with lw_save_scene_as) and undo history should be treated as
    lost. For a scene that uses files from inside the Content Directory the copy
    is written there and deleted after the load. Read back after the load."""
    if body1 is None and body2 is None:
        return json.dumps({"error": "give body1, body2 or both"})
    item_id, id_resp = _resolve_item_id(item)
    if item_id is None:
        return json.dumps({"error": "could not resolve item", "detail": id_resp})
    wanted = {}
    for key, body in zip(_DYNAMICS_BODY_LINKS, (body1, body2)):
        if body is None:
            continue
        if str(body).strip().lower() == "none":
            wanted[key] = "0"
            continue
        body_id, id_resp = _resolve_item_id(body)
        if body_id is None:
            return json.dumps({"error": "could not resolve %s" % body, "detail": id_resp})
        wanted[key] = str(body_id).lower()
    if not _host_is_local():
        return json.dumps({"error": "this edits a scene copy and loads it, which needs "
                                    "LightWave on the same machine as the server"})
    expected = {}

    def edit(text):
        _, items, sections = _dynamics_parse(text)
        current = items.get(str(item_id).upper())
        kind = None if current is None else _dynamics_kind(current)
        if kind is None or _DYNAMICS_KINDS[kind][2] != "constraint":
            return None, {"error": "%s is not a constraint - make one with lw_set_dynamics_body"
                                   % item}
        for key, body_id in wanted.items():
            other = items.get(body_id.upper())
            other_kind = None if other is None else _dynamics_kind(other)
            if body_id != "0" and (other_kind is None or _DYNAMICS_KINDS[other_kind][2] != "body"):
                return None, {"error": "%s is not a rigid, static or kinematic body"
                                       % _name_for_id(sections, body_id)}
        stored = {key: current.get(key, ["0"])[0].lower() for key in _DYNAMICS_BODY_LINKS}
        merged = dict(stored, **wanted)
        if len(set(merged.values())) == 1 and "0" not in merged.values():
            return None, {"error": "a constraint can't join a body to itself"}
        for key, body_id in merged.items():
            expected[key] = None if body_id == "0" else _name_for_id(sections, body_id)
        if merged == stored:
            return None, {"result": dict({"item": item, "changed": False}, **expected)}
        block = next(b for b in _parse_scene_plugins(text)
                     if b["name"] == "DynamicsConstraint"
                     and str(b["item_id"]).upper() == str(item_id).upper())
        lines = text.splitlines(keepends=True)
        for offset, line in enumerate(block["body"]):
            opened = line.strip()
            key = opened[1:].strip() if opened.startswith("{") else None
            if key in wanted:
                at = block["first_line"] + offset + 1
                indent = lines[at][:len(lines[at]) - len(lines[at].lstrip())]
                ending = lines[at][len(lines[at].rstrip("\r\n")):]
                lines[at] = indent + wanted[key] + ending
        return "".join(lines), None

    stopped, warning = _reload_edited_copy(edit)
    if stopped is not None:
        return json.dumps(stopped)
    try:
        _dynamics_send("Generic_DynamicsReset")
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    found, why = _dynamics_scene()
    if found is None:
        return json.dumps({"error": "loaded, but could not read it back: %s" % why})
    _, items, sections = found
    item_id, _ = _resolve_item_id(item)
    after = items.get(str(item_id).upper())
    report = {} if after is None else _dynamics_report(after, sections)
    got = {key: report.get(key) for key in _DYNAMICS_BODY_LINKS}
    if got != expected:
        return json.dumps({"error": "loaded, but the constraint reads back differently",
                           "read_back": got})
    return json.dumps({"result": {"item": item, "changed": True,
                                  "ParentRigidBody": got["ParentRigidBody"],
                                  "ChildRigidBody": got["ChildRigidBody"],
                                  "warning": warning}})


@mcp.tool()
def lw_set_dynamics_world(gravity: list = None, steps_per_second: int = None,
                          time_scale: float = None, start_time: float = None,
                          enabled: bool = None) -> str:
    """Change the Bullet world: `gravity` [x, y, z] in m/s2 (earth is
    [0, -9.8, 0]), `steps_per_second` of the simulation, `time_scale` (0.5 is
    slow motion), `start_time` offset in seconds and `enabled` (the whole
    simulation). The world exists once a body has been made. The simulation is
    reset so the change takes effect. Checked in a saved scene copy."""
    wanted = {}
    if gravity is not None:
        if not (isinstance(gravity, list) and len(gravity) == 3
                and all(_is_number(part) for part in gravity)):
            return json.dumps({"error": "gravity must be [x, y, z]"})
        wanted["Gravity"] = gravity
    if steps_per_second is not None:
        if isinstance(steps_per_second, bool) or not isinstance(steps_per_second, int) \
                or steps_per_second < 1:
            return json.dumps({"error": "steps_per_second must be a whole number from 1"})
        wanted["StepsPerSecond"] = [steps_per_second]
    for key, value in (("TimeScale", time_scale), ("StartTime", start_time)):
        if value is not None:
            if not _is_number(value):
                return json.dumps({"error": "time_scale and start_time must be numbers"})
            wanted[key] = [value]
    if enabled is not None:
        if not isinstance(enabled, bool):
            return json.dumps({"error": "enabled must be true or false"})
        wanted["Enabled"] = [int(enabled)]
    if not wanted:
        return json.dumps({"error": "give at least one setting"})
    found, why = _dynamics_scene()
    if found is None:
        return json.dumps({"error": why})
    if found[0] is None:
        return json.dumps({"error": "this scene has no dynamics yet - make a body with "
                                    "lw_set_dynamics_body first"})
    try:
        for key, parts in wanted.items():
            _dynamics_send("Generic_DynamicsSetParam", ["World", key] + parts, 0.5)
        _dynamics_send("Generic_DynamicsReset")
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    found, why = _dynamics_scene()
    if found is None:
        return json.dumps({"error": "sent, but could not check the result: %s" % why})
    world = found[0] or {}
    wrong = [key for key, parts in wanted.items()
             if not _dynamics_matches(world.get(key), parts)]
    if wrong:
        return json.dumps({"error": "the saved scene doesn't match what was sent for %s"
                                    % ", ".join(wrong)})
    return json.dumps({"result": {key: _dynamics_value(key, world[key]) for key in wanted}})


@mcp.tool()
def lw_reset_dynamics() -> str:
    """Make Bullet recalculate the simulation. The dynamics tools already send
    this after a change, and moving a body's keyframe was picked up without
    it. Use it if the motion Layout shows looks out of date after some other
    edit. It moves nothing by itself."""
    try:
        _dynamics_send("Generic_DynamicsReset")
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    return json.dumps({"result": "sent DynamicsReset"})


# Baking (PLAN.md "Baking dynamics"): the channels that are keyed, and the most
# frames one call reads at up to two seconds each.
_BAKE_CHANNELS = ("X", "Y", "Z", "H", "P", "B")
_BAKE_MAX_FRAMES = 600


def _nearest_angles(angles, previous):
    """[heading, pitch, bank] in radians for the same orientation as `angles`,
    chosen closest to `previous`, so a straight line between two baked keys
    doesn't spin an object the long way round."""
    heading, pitch, bank = angles
    best = None
    # Every orientation has two heading/pitch/bank forms, each good modulo a turn.
    for form in ((heading, pitch, bank), (heading + math.pi, math.pi - pitch, bank + math.pi)):
        near = [value + 2 * math.pi * round((old - value) / (2 * math.pi))
                for value, old in zip(form, previous)]
        away = sum(abs(value - old) for value, old in zip(near, previous))
        if best is None or away < best[0] - 1e-9:
            best = (away, near)
    return best[1]


def _baked_motion(text, samples):
    """The motion file `text` with linear keys on X Y Z H P B for `samples`,
    [(seconds, [x, y, z, h, p, b])] in time order. Keys after the last sample
    stay, as do the other channels."""
    curves = _parse_motion(text)
    lines = text.split("\n")
    # From the last channel up, so the line numbers of the others still hold.
    for number in reversed(range(len(_BAKE_CHANNELS))):
        data = curves[_BAKE_CHANNELS[number]]
        end = data["behaviors"][2]
        start = end - len(data["keys"]) - 1             # the key count line
        keys = ["  Key %r %r 3 0 0 0 0 0 0" % (values[number], seconds)
                for seconds, values in samples]
        keys += [lines[key["line"]] for key in data["keys"]
                 if key["time"] > samples[-1][0] + 1e-6]
        lines[start:end] = ["  %d" % len(keys)] + keys
    return "\n".join(lines)


def _sample_motion(bodies, frames, fps):
    """Play through `frames` and read where each body in `bodies` ({id: name})
    is. Returns ({id: [(seconds, values)]}, None) or (None, reason)."""
    lw = _layout()
    samples = {item_id: [] for item_id in bodies}
    previous = {}
    for frame in frames:
        lw.GoToFrame(frame)
        for item_id, name in bodies.items():
            got = _query("get_transform", name).get("result") or {}
            at = got.get("evaluated_at_time")
            if at is None or abs(at - frame / fps) > 0.5 / fps:
                return None, ("could not read %s at frame %d - is a dialog open in Layout?"
                              % (name, frame))
            angles = list(got["rotation"])
            if item_id in previous:
                angles = _nearest_angles(angles, previous[item_id])
            previous[item_id] = angles
            samples[item_id].append((frame / fps, list(got["position"]) + angles))
    return samples, None


def _write_baked_motion(item_id, samples, folder, number):
    """Load `samples` into the item's motion and check the saved result.
    Returns None, or why it failed."""
    text, why = _motion_text(item_id, folder, "before%d" % number)
    if text is None:
        return why
    edited = _baked_motion(text, samples)
    path = os.path.join(folder, "baked%d.mot" % number)
    with open(path, "w", encoding="utf-8", newline="\r\n") as handle:
        handle.write(edited)
    _layout().LoadMotion(path)
    time.sleep(1.2)
    after, why = _motion_text(item_id, folder, "after%d" % number)
    if after is None:
        return why
    wrong = _curves_differ(_parse_motion(edited), _parse_motion(after))
    return "these channels read back differently: %s" % ", ".join(wrong) if wrong else None


@mcp.tool()
def lw_bake_dynamics(items: list = None, end: int = None, step: int = 1,
                     keep: str = "kinematic") -> str:
    """Turn the motion of rigid bodies into keyframes, so it plays without
    simulating, can be edited, and renders the same everywhere. `items` are
    rigid body names (all of them if left out). The simulation is played from
    the scene's first frame to `end` (the last frame if left out) and position
    and rotation are keyed every `step` frames, linear between keys; keys
    already after `end` stay. Takes up to two seconds per frame read.

    `keep` is what the bodies become:
    - "kinematic": the keys move them and they still push other bodies, and
      mass, friction and the rest are kept. LightWave plays a kinematic body
      one physics step (1/180 s by default) behind its keys, which is a couple
      of centimetres for something falling fast.
    - "none": removed from the simulation. It plays the keys exactly, and its
      dynamics settings are gone.
    Setting a baked body back to rigid simulates again, but its keys give it a
    slightly different starting speed, so the path won't repeat exactly.
    `still_moving` in the result means a body had not come to rest at `end`.
    Deforming and parts bodies can't be baked this way. Needs LightWave on this
    machine."""
    keep = str(keep).strip().lower()
    if keep not in ("kinematic", "none"):
        return json.dumps({"error": "keep must be kinematic or none"})
    if isinstance(step, bool) or not isinstance(step, int) or step < 1:
        return json.dumps({"error": "step must be a whole number from 1"})
    if end is not None and (isinstance(end, bool) or not isinstance(end, int)):
        return json.dumps({"error": "end must be a frame number"})
    if items is not None and (not isinstance(items, list) or not items):
        return json.dumps({"error": "items must be a non-empty list of rigid body names"})
    if not _host_is_local():
        return json.dumps({"error": "this saves motion files and reads them back, which needs "
                                    "LightWave on the same machine as the server"})
    timing = _timing()
    if timing is None or not timing.get("fps"):
        return json.dumps({"error": "could not read the scene timing"})
    fps, first = timing["fps"], int(timing["first_frame"])
    last = int(timing["last_frame"]) if end is None else end
    if last <= first:
        return json.dumps({"error": "end must be after the scene's first frame, %d" % first})
    frames = list(range(first, last, step)) + [last]
    if len(frames) > _BAKE_MAX_FRAMES:
        return json.dumps({"error": "that reads %d frames; the most in one call is %d - use a "
                                    "larger step or an earlier end"
                                    % (len(frames), _BAKE_MAX_FRAMES)})
    found, why = _dynamics_scene()
    if found is None:
        return json.dumps({"error": why})
    world, settings, sections = found
    if world is not None and world.get("Enabled") == ["0"]:
        return json.dumps({"error": "the dynamics world is turned off, so nothing would move - "
                                    "see lw_set_dynamics_world"})
    rigid = {item_id: body for item_id, body in settings.items()
             if _dynamics_kind(body) == "rigid"}
    if items is None:
        bodies = {item_id: _name_for_id(sections, item_id) for item_id in rigid}
    else:
        bodies = {}
        for item in items:
            item_id, id_resp = _resolve_item_id(str(item))
            if item_id is None:
                return json.dumps({"error": "could not resolve %s" % item, "detail": id_resp})
            if str(item_id).upper() not in rigid:
                return json.dumps({"error": "%s is not a rigid body" % item})
            bodies[str(item_id).upper()] = str(item)
    if not bodies:
        return json.dumps({"error": "the scene has no rigid bodies to bake"})
    selected = (_query("get_selection").get("result") or {}).get("selected") or []
    folder = tempfile.mkdtemp(prefix="lwmcp_")
    try:
        _dynamics_send("Generic_DynamicsReset")
        samples, why = _sample_motion(bodies, frames, fps)
        if samples is None:
            return json.dumps({"error": "nothing was changed: %s" % why})
        # Every body is read before anything is written, and every key written
        # before any body leaves the simulation: both change what it computes.
        written = []
        for number, (item_id, name) in enumerate(bodies.items()):
            why = _write_baked_motion(item_id, samples[item_id], folder, number)
            if why:
                return json.dumps({"error": "%s was not baked: %s. No body's dynamics was "
                                            "changed" % (name, why), "keys_written": written})
            written.append(name)
        report = []
        for item_id, name in bodies.items():
            outcome = json.loads(lw_set_dynamics_body(name, keep))
            if "error" in outcome:
                return json.dumps({"error": "keys were written, but %s is still rigid: %s"
                                            % (name, outcome["error"]), "keys_written": written})
            moved = [abs(a - b) for a, b in zip(samples[item_id][-1][1], samples[item_id][-2][1])]
            report.append({"item": name, "keys": len(frames),
                           "end_position": [round(v, 4) for v in samples[item_id][-1][1][:3]],
                           "still_moving": max(moved) > 1e-3})
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    finally:
        shutil.rmtree(folder, ignore_errors=True)
        try:
            _layout().GoToFrame(int(round(timing.get("frame") or first)))
            _restore_selection(selected)
        except Exception:  # noqa: BLE001 - the outcome above matters more
            pass
    return json.dumps({"result": {"frames": [first, last], "step": step, "now": keep,
                                  "bodies": report}})


@mcp.tool()
def lw_get_images() -> str:
    """List the images in the Image Editor: name, filename, size in pixels,
    has_alpha, is_color and first/last frame (0/0 for a still). The `name`
    is what lw_set_compositing_image takes."""
    return json.dumps(_query("get_images"))


@mcp.tool()
def lw_get_compositing() -> str:
    """Read the Compositing panel (Effects > Compositing): the background,
    foreground and foreground alpha images (each an Image Editor entry, or
    null), and the switches `foreground_key`, `fader_alpha`,
    `foreground_dissolve` (a fraction, 0-1), `low_clip_color` and
    `high_clip_color` (0-1 rgb, only present while the key is on) and
    `background_sync_frame`. The images come from the SDK's LWCompInfo; the
    switches are read from a saved copy of the scene (deleted again), because
    the SDK has no reader for them. Needs LightWave on this machine for the
    switches; without that only the images are returned."""
    images, settings, why = _read_compositing()
    if images is None:
        return json.dumps({"error": why})
    result = dict(images)
    if settings is not None:
        result["settings"] = settings
    else:
        result["settings_error"] = why
    return json.dumps({"result": result})


@mcp.tool()
def lw_load_image(filename: str) -> str:
    """Add an image to the Image Editor (LoadClip) and report its entry.
    `filename` is an absolute path on the machine LightWave runs on; spaces
    are fine. Loading a file that is already in the list adds nothing (the
    existing entry is returned with `already_loaded`). A missing or unreadable
    file is refused when LightWave is on this machine, and otherwise
    reported when the list does not grow. Confirmed live with PNG files, no
    dialog appeared."""
    if not filename or not str(filename).strip():
        return json.dumps({"error": "filename is empty"})
    if not _is_abs_path(str(filename)):
        return json.dumps({"error": "filename must be an absolute path"})
    if _host_is_local() and not os.path.isfile(filename):
        return json.dumps({"error": "file does not exist: %s" % filename})
    before = _query("get_images")
    if "result" not in before:
        return json.dumps({"error": before.get("error", "could not read the image list")})

    def find(listing):
        for entry in listing["result"]["images"]:
            if _same_path(entry.get("filename") or "", filename):
                return entry
        return None

    existing = find(before)
    if existing is not None:
        return json.dumps({"result": {"image": existing, "already_loaded": True}})
    try:
        _layout().LoadClip(filename)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    for _ in range(10):
        time.sleep(0.5)
        after = _query("get_images")
        if "result" in after and find(after) is not None:
            return json.dumps({"result": {"image": find(after), "already_loaded": False}})
    return json.dumps({"error": "the image did not appear in the Image Editor: the file may "
                                "be unreadable or in a format LightWave does not load"})


@mcp.tool()
def lw_set_compositing_image(slot: str, image: str) -> str:
    """Choose the background, foreground or foreground alpha image
    (SetBackgroundImage / SetForegroundImage / SetForegroundAlphaImage).
    `slot` is background, foreground or foreground_alpha (also bg, fg,
    fg_alpha, alpha); `image` is the name of an Image Editor entry as
    lw_get_images lists it (load one first with lw_load_image), or "none" to
    clear the slot. A name LightWave does not know silently CLEARS the slot,
    so the name is checked against the list first. The slot is read back."""
    spec = _COMP_SLOTS.get(str(slot).strip().lower())
    if spec is None:
        return json.dumps({"error": "slot must be one of: background, foreground, "
                                    "foreground_alpha"})
    command, key = spec
    listing = _query("get_images")
    if "result" not in listing:
        return json.dumps({"error": listing.get("error", "could not read the image list")})
    names = [entry["name"] for entry in listing["result"]["images"]]
    clearing = str(image).strip().lower() in ("none", "")
    if not clearing and image not in names:
        return json.dumps({"error": "no image named %r in the Image Editor (load it with "
                                    "lw_load_image first)" % image, "images": names})
    before = (_query("get_compositing").get("result") or {}).get(key)
    try:
        _layout()._send_command(command, ["(none)" if clearing else image])
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    time.sleep(0.8)
    now = (_query("get_compositing").get("result") or {}).get(key)
    now_name = now["name"] if now else None
    if now_name != (None if clearing else image):
        return json.dumps({"error": "sent %s but the slot reads %r" % (command, now_name)})
    return json.dumps({"result": {
        "slot": _COMP_SLOT_NAMES[key], "image": now_name,
        "previous": before["name"] if before else None}})


def _unit_color(value):
    return (isinstance(value, (list, tuple)) and len(value) == 3
            and all(_is_number(v) and 0 <= v <= 1 for v in value))


@mcp.tool()
def lw_set_foreground_options(key: bool = None, fader_alpha: bool = None,
                              dissolve: float = None, low_clip_color: list = None,
                              high_clip_color: list = None) -> str:
    """Set the foreground image's compositing switches; leave out whatever
    should stay. `key` turns the clip key on or off (EnableForegroundKey),
    `low_clip_color` / `high_clip_color` are [r, g, b] 0-1 (SetLowClipColor /
    SetHighClipColor), `dissolve` is a fraction 0-1 (SetForegroundDissolve:
    a value above 1 is capped at 1, below 0 is ignored), `fader_alpha` is
    EnableForegroundFaderAlpha.

    Live findings: the commands do nothing (and are not remembered) without
    the images - the key, clip colors and dissolve need a foreground image
    and the fader alpha needs a foreground alpha image - and the clip colors
    only take while the key is on. Each of those is refused here before
    anything is sent. Everything is read back from a saved scene copy and a
    difference is returned as an error. Needs LightWave on this machine."""
    changes = {"key": key, "fader_alpha": fader_alpha, "dissolve": dissolve,
               "low_clip_color": low_clip_color, "high_clip_color": high_clip_color}
    if all(v is None for v in changes.values()):
        return json.dumps({"error": "give at least one of key, fader_alpha, dissolve, "
                                    "low_clip_color, high_clip_color"})
    for flag, label in ((key, "key"), (fader_alpha, "fader_alpha")):
        if flag is not None and not isinstance(flag, bool):
            return json.dumps({"error": "%s must be true or false" % label})
    if dissolve is not None and not (_is_number(dissolve) and 0 <= dissolve <= 1):
        return json.dumps({"error": "dissolve must be a fraction from 0 to 1"})
    for color, label in ((low_clip_color, "low_clip_color"), (high_clip_color, "high_clip_color")):
        if color is not None and not _unit_color(color):
            return json.dumps({"error": "%s must be [r, g, b] with each from 0 to 1" % label})
    images, settings, why = _read_compositing()
    if images is None:
        return json.dumps({"error": why})
    if settings is None:
        return json.dumps({"error": "this reads a saved scene copy back, which needs LightWave "
                                    "on the same machine as the server: %s" % why})
    if any(v is not None for v in (key, dissolve, low_clip_color, high_clip_color)) \
            and images["foreground"] is None:
        return json.dumps({"error": "there is no foreground image: the key, clip colors and "
                                    "dissolve do nothing without one (lw_set_compositing_image)"})
    if fader_alpha is not None and images["foreground_alpha"] is None:
        return json.dumps({"error": "there is no foreground alpha image: the fader alpha does "
                                    "nothing without one (lw_set_compositing_image)"})
    if dissolve is not None and settings["foreground_dissolve"] == "animated":
        # The command would open a window that stops Layout until it is closed.
        return json.dumps({"error": "the dissolve is animated; change or remove its keys with "
                                    "lw_set_scene_values(foreground_dissolve=...) - nothing "
                                    "was changed"})
    key_on = settings["foreground_key"] if key is None else key
    if (low_clip_color is not None or high_clip_color is not None) and not key_on:
        return json.dumps({"error": "the clip colors only take while the key is on: pass "
                                    "key=true as well"})
    try:
        lw = _layout()
        if key is not None:
            lw._send_command("EnableForegroundKey", [1 if key else 0])
            time.sleep(0.5)
        for command, color in (("SetLowClipColor", low_clip_color),
                               ("SetHighClipColor", high_clip_color)):
            if color is not None:
                lw._send_command(command, [repr(float(c)) for c in color])
                time.sleep(0.5)
        if fader_alpha is not None:
            lw._send_command("EnableForegroundFaderAlpha", [1 if fader_alpha else 0])
            time.sleep(0.5)
        if dissolve is not None:
            lw._send_command("SetForegroundDissolve", [repr(float(dissolve))])
            time.sleep(0.5)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    _images, after, why = _read_compositing()
    if after is None:
        return json.dumps({"error": "sent, but could not read it back: %s" % why})
    wanted = {"foreground_key": key, "fader_alpha": fader_alpha,
              "foreground_dissolve": dissolve,
              "low_clip_color": None if low_clip_color is None else [float(c) for c in low_clip_color],
              "high_clip_color": None if high_clip_color is None
              else [float(c) for c in high_clip_color]}
    wrong = {label: {"wanted": want, "read": after[label]}
             for label, want in wanted.items()
             if want is not None and not _comp_equal(after[label], want)}
    if wrong:
        return json.dumps({"error": "read back differently", "differences": wrong,
                           "settings": after})
    return json.dumps({"result": {"settings": after}})


def _comp_equal(read, wanted):
    if isinstance(wanted, list):
        return (isinstance(read, list) and len(read) == len(wanted)
                and all(abs(a - b) < 1e-6 for a, b in zip(read, wanted)))
    if isinstance(wanted, float):
        return isinstance(read, (int, float)) and abs(read - wanted) < 1e-6
    return read == wanted


@mcp.tool()
def lw_sync_background_image(frame: int) -> str:
    """Set the frame at which the background image sequence starts playing
    (SyncImageToFrame; the scene's FirstBackgroundImageSyncFrame). Whole
    frames, negative allowed (a fraction is cut to a whole number by
    LightWave). Read back from a saved scene copy; needs LightWave on this
    machine."""
    if isinstance(frame, bool) or not isinstance(frame, int):
        return json.dumps({"error": "frame must be a whole number"})
    images, settings, why = _read_compositing()
    if settings is None:
        return json.dumps({"error": "this reads a saved scene copy back, which needs LightWave "
                                    "on the same machine as the server: %s" % why})
    try:
        _layout()._send_command("SyncImageToFrame", [frame])
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    time.sleep(0.8)
    _images, after, why = _read_compositing()
    if after is None or after["background_sync_frame"] != frame:
        return json.dumps({"error": "sent, but it reads back as %r" % (
            after["background_sync_frame"] if after else why)})
    return json.dumps({"result": {"background_sync_frame": frame,
                                  "previous": settings["background_sync_frame"]}})


@mcp.tool()
def lw_remove_image(name: str) -> str:
    """Remove an image from the Image Editor's list (the SDK's
    LWImageList.clear, done by the ring - there is no Command Port command
    for it). `name` is as lw_get_images lists it. Every reference to the
    image in the scene goes with it: a compositing slot or a texture that
    used it is emptied. Not undoable. Returns the images left."""
    listing = _query("get_images")
    if "result" not in listing:
        return json.dumps({"error": listing.get("error", "could not read the image list")})
    names = [entry["name"] for entry in listing["result"]["images"]]
    if name not in names:
        return json.dumps({"error": "no image named %r in the Image Editor" % name,
                           "images": names})
    resp = _query("remove_image", name)
    inner = resp.get("result")
    if not isinstance(inner, dict) or "error" in inner:
        return json.dumps({"error": (inner or resp).get("error", "the ring did not answer")})
    left = [entry["name"] for entry in inner.get("images", [])]
    if name in left:
        return json.dumps({"error": "the image is still in the list", "images": left})
    return json.dumps({"result": {"removed": name, "images": left}})


# --- Bones extras (ROADMAP4.md category 11) ----------------------------------

_BONE_FLAG_COMMANDS = {
    "active": "BoneActive", "limited_range": "BoneLimitedRange",
    "strength_multiply": "BoneStrengthMultiply", "weight_map_only": "BoneWeightMapOnly",
    "joint_comp": "BoneJointComp", "joint_comp_parent": "BoneJointCompParent",
    "muscle_flex": "BoneMuscleFlex", "muscle_flex_parent": "BoneMuscleFlexParent",
}


def _section_lines(text, item_id):
    """The lines of a scene file's section for the item with this id (from its
    `Add... <id>` line to the next one), or None. A bone is a section of its
    own; the object-level bone lines (UseBonesFrom, BoneMode...) sit in the
    object's section before its first bone."""
    out = None
    for line in text.splitlines():
        match = _ITEM_SECTION.match(line)
        if match:
            if out is not None:
                break
            if match.group(1).upper() == str(item_id).upper():
                out = []
        elif out is not None:
            out.append(line)
    return out


def _bone_object(bone_id):
    """(object name, error) of the object that owns the bone with this id."""
    resp = _query("get_hierarchy")
    for entry in (resp.get("result") or {}).get("items", []):
        for bone in entry.get("bones", []):
            if bone.get("id") == str(bone_id):
                return entry["name"], None
    if "result" not in resp:
        return None, resp.get("error", "could not read the hierarchy")
    return None, ("no bone with id %s (ids come from lw_get_bones or lw_get_hierarchy)" % bone_id)


def _read_bones(obj):
    resp = _query("get_bones_info", obj)
    inner = resp.get("result")
    if not isinstance(inner, dict) or "bones" not in inner:
        return None, (inner or resp).get("error", "no answer from the ring")
    return [_in_degrees(bone, "rest_rotation") for bone in inner["bones"]], None


@mcp.tool()
def lw_get_bones(item: str, include_scene_settings: bool = False) -> str:
    """Read every bone of an object (`item` is its name or id) from the
    SDK's LWBoneInfo: name, id (what the bone tools take), parent, `type`
    (z_axis or joint), `strength`, `rest_length`, `rest_position`,
    `rest_rotation` (degrees), `falloff` (an index; the falloff is one
    setting for the whole object), `limits` [inner, outer], the amounts
    `joint_comp_amounts`, `muscle_flex_amounts`, `muscle_bulge_amounts` (each
    [self, parent]), `twist`, `weight_map`, and `flags`: active,
    limited_range, strength_multiply, weight_map_only, weight_normalization,
    joint_comp, joint_comp_parent, muscle_flex, muscle_flex_parent.

    With `include_scene_settings` the object's `bone_source_id` (the object
    whose bones it uses, null when it uses its own) and each bone's
    `draw_as_joint` are added; the SDK has no reader for those, so they are
    read from a temporary scene copy (slower, needs LightWave on this
    machine)."""
    bones, why = _read_bones(item)
    if bones is None:
        return json.dumps({"error": why})
    result = {"object": item, "rotation_unit": "degrees", "bones": bones}
    if include_scene_settings:
        text, why = _scene_text()
        if text is None:
            result["scene_settings_error"] = why
        else:
            item_id, _ = _resolve_item_id(item)
            section = _section_lines(text, item_id) or []
            result["bone_source_id"] = next(
                (line.split()[1] for line in section if line.startswith("UseBonesFrom ")), None)
            for bone in bones:
                lines = _section_lines(text, bone["id"]) or []
                bone["draw_as_joint"] = "BoneForceDrawAsJoint" in lines
    return json.dumps({"result": result})


@mcp.tool()
def lw_add_bone(item: str, name: str, parent_bone: str = "", joint: bool = False) -> str:
    """Add a bone to an object (`item` is the object's name; a null is fine,
    no mesh is needed). With `parent_bone` (a bone id or name from
    lw_get_bones) the new bone is a child of that bone and starts at its tip;
    without it the bone attaches to the object. `joint` makes a joint-type
    bone (AddJoint / AddChildJoint) instead of a Z-axis one (AddBone /
    AddChildBone). Returns the new bone's entry, id included: the bones are
    read before and after and exactly one must be new.

    Names are passed to LightWave as typed, so keep them free of line breaks;
    a name with spaces is checked live."""
    if not isinstance(name, str) or not name.strip() or "\n" in name or "\r" in name:
        return json.dumps({"error": "name must be a non-empty single line"})
    if not isinstance(joint, bool):
        return json.dumps({"error": "joint must be true or false"})
    before, why = _read_bones(item)
    if before is None:
        return json.dumps({"error": why})
    lw = _layout()
    if parent_bone:
        parent = next((b for b in before if parent_bone in (b["id"], b["name"])), None)
        if parent is None:
            return json.dumps({"error": "no bone %r on %s" % (parent_bone, item),
                               "bones": [b["name"] for b in before]})
        select, command = parent["id"], "AddChildJoint" if joint else "AddChildBone"
    else:
        select, _resp = _resolve_item_id(item)
        if not select:
            return json.dumps({"error": "could not resolve object: %s" % item})
        command = "AddJoint" if joint else "AddBone"
    try:
        lw.SelectItem(select)
        time.sleep(0.4)
        lw._send_command(command, [name])
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    time.sleep(0.8)
    after, why = _read_bones(item)
    if after is None:
        return json.dumps({"error": "sent, but could not read the bones back: %s" % why})
    known = {b["id"] for b in before}
    added = [b for b in after if b["id"] not in known]
    if len(added) != 1:
        return json.dumps({"error": "expected one new bone, found %d" % len(added),
                           "bones": [b["name"] for b in after]})
    return json.dumps({"result": {"sent": "%s %s" % (command, name), "rotation_unit": "degrees",
                                  "bone": added[0]}})


@mcp.tool()
def lw_set_bone_flag(item: str, flag: str, enabled: bool) -> str:
    """Turn one of a bone's switches on or off. `item` is a bone id (from
    lw_get_bones); `flag` is active, limited_range, strength_multiply,
    weight_map_only, joint_comp, joint_comp_parent, muscle_flex or
    muscle_flex_parent. Unlike lw_toggle_bone_flag (which flips blindly) this
    reads the bone first, sends the toggle only when the state differs and
    reads it back, returning an error if it didn't take. weight_map_only is
    refused while the bone has no weight map (LightWave pops a dialog).
    The bulge and twist toggles can't be read back and stay with
    lw_toggle_bone_flag."""
    command = _BONE_FLAG_COMMANDS.get(flag)
    if command is None:
        return json.dumps({"error": "flag must be one of: " + ", ".join(sorted(_BONE_FLAG_COMMANDS))})
    if not isinstance(enabled, bool):
        return json.dumps({"error": "enabled must be true or false"})
    if not _is_id(item):
        return json.dumps({"error": "item must be a bone id (a number from lw_get_bones)"})
    obj, why = _bone_object(item)
    if obj is None:
        return json.dumps({"error": why})
    bones, why = _read_bones(obj)
    if bones is None:
        return json.dumps({"error": why})
    bone = next((b for b in bones if b["id"] == str(item)), None)
    if bone is None or "flags" not in bone:
        return json.dumps({"error": "could not read the bone's flags"})
    if bone["flags"].get(flag) is enabled:
        return json.dumps({"result": {"bone": bone["name"], "flag": flag, "enabled": enabled,
                                      "changed": False}})
    if flag == "weight_map_only" and enabled and not bone.get("weight_map"):
        return json.dumps({"error": "this bone has no weight map; weight_map_only only applies "
                                    "with one (lw_set_bone weight_map_name=)"})
    try:
        lw = _layout()
        lw.SelectItem(str(item))
        time.sleep(0.4)
        lw._send_command(command, [])
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    time.sleep(0.7)
    after, why = _read_bones(obj)
    now = next((b for b in after or [] if b["id"] == str(item)), None)
    if now is None or now.get("flags", {}).get(flag) is not enabled:
        return json.dumps({"error": "sent %s but the flag did not change" % command,
                           "flags": (now or {}).get("flags")})
    return json.dumps({"result": {"bone": bone["name"], "flag": flag, "enabled": enabled,
                                  "changed": True}})


@mcp.tool()
def lw_set_limited_bones(item: str, number: int) -> str:
    """Set an object's Limited Bones number (NumLimitedBones): how many bones
    may influence a point in the Limited Bones mode. The setting is kept in
    every bone mode; it only matters in `limited` (lw_set_bone_mode).
    `item` is the object's name, `number` a whole number from 0. Read back
    through lw_get_bone_mode's `limited_bones`. (LightWave ignores a negative
    number, so it is refused here.)"""
    if isinstance(number, bool) or not isinstance(number, int) or number < 0 or number > 1000:
        return json.dumps({"error": "number must be a whole number from 0 to 1000"})
    item_id, id_resp = _resolve_item_id(item)
    if not item_id:
        return json.dumps({"error": "could not resolve object: %s" % item, "detail": id_resp})
    try:
        lw = _layout()
        lw.SelectItem(item_id)
        time.sleep(0.4)
        lw._send_command("NumLimitedBones", [number])
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    time.sleep(0.5)
    state = (_query("get_bone_mode", item).get("result") or {})
    if state.get("limited_bones") != number:
        return json.dumps({"error": "sent NumLimitedBones %d but it reads %r"
                                    % (number, state.get("limited_bones"))})
    return json.dumps({"result": {"item": item, "limited_bones": number,
                                  "bone_mode": state.get("bone_mode")}})


@mcp.tool()
def lw_set_bone_source(item: str, source: str) -> str:
    """Make an object use another object's bones (BoneSource; the scene file's
    UseBonesFrom). `item` and `source` are object names, or `source` is "none"
    to go back to its own bones (BoneSource 0). The source's bones must exist
    for the deformation to show. An object id LightWave does not know is
    silently ignored, so the source is resolved by name first. Read back from
    a temporary scene copy; needs LightWave on this machine. Note that
    naming the object itself writes an explicit UseBonesFrom of its own id
    and "none" removes the line."""
    item_id, id_resp = _resolve_item_id(item)
    if not item_id:
        return json.dumps({"error": "could not resolve object: %s" % item, "detail": id_resp})
    if str(source).strip().lower() == "none":
        wanted = None
        argument = "0"
    else:
        wanted, id_resp = _resolve_item_id(source)
        if not wanted:
            return json.dumps({"error": "could not resolve source object: %s" % source,
                               "detail": id_resp})
        argument = wanted
    try:
        lw = _layout()
        lw.SelectItem(item_id)
        time.sleep(0.4)
        lw._send_command("BoneSource", [argument])
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    time.sleep(0.8)
    text, why = _scene_text()
    if text is None:
        return json.dumps({"error": "sent, but could not read it back: %s" % why})
    section = _section_lines(text, item_id) or []
    read = next((line.split()[1] for line in section if line.startswith("UseBonesFrom ")), None)
    if (read or "").upper() != (wanted or "").upper():
        return json.dumps({"error": "sent BoneSource %s but the scene has UseBonesFrom %r"
                                    % (argument, read)})
    return json.dumps({"result": {"item": item, "bone_source": source if wanted else None,
                                  "bone_source_id": read}})


@mcp.tool()
def lw_set_bone_draw_as_joint(item: str, enabled: bool) -> str:
    """Draw a bone like a joint (the Maya-style bone display; BoneMayaStyleDraw,
    a toggle stored per bone as BoneForceDrawAsJoint). `item` is a bone id.
    Reads the bone's current state from a temporary scene copy, toggles only
    when it differs and reads it back. Needs LightWave on this machine."""
    if not isinstance(enabled, bool):
        return json.dumps({"error": "enabled must be true or false"})
    if not _is_id(item):
        return json.dumps({"error": "item must be a bone id (a number from lw_get_bones)"})
    obj, why = _bone_object(item)
    if obj is None:
        return json.dumps({"error": why})

    def state():
        text, reason = _scene_text()
        if text is None:
            return None, reason
        section = _section_lines(text, item)
        if section is None:
            return None, "the bone is not in the saved scene"
        return "BoneForceDrawAsJoint" in section, None

    current, why = state()
    if current is None:
        return json.dumps({"error": why})
    if current is enabled:
        return json.dumps({"result": {"bone": str(item), "draw_as_joint": enabled,
                                      "changed": False}})
    try:
        lw = _layout()
        lw.SelectItem(str(item))
        time.sleep(0.4)
        lw._send_command("BoneMayaStyleDraw", [])
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    time.sleep(0.7)
    now, why = state()
    if now is not enabled:
        return json.dumps({"error": "toggled, but the bone reads draw_as_joint=%r (%s)"
                                    % (now, why or "")})
    return json.dumps({"result": {"bone": str(item), "draw_as_joint": enabled, "changed": True}})



_PREVIEW_KEYS = {"first_frame": "PreviewFirstFrame", "last_frame": "PreviewLastFrame",
                 "frame_step": "PreviewFrameStep"}


def _preview_range(text):
    """first_frame / last_frame / frame_step from a saved scene's text (the
    three Preview lines at the top of the file); a key that is missing is None."""
    found = dict.fromkeys(_PREVIEW_KEYS)
    for line in text.splitlines():
        parts = line.split()
        for name, key in _PREVIEW_KEYS.items():
            if len(parts) == 2 and parts[0] == key:
                try:
                    found[name] = int(parts[1])
                except ValueError:
                    pass
    return found


@mcp.tool()
def lw_get_preview_range() -> str:
    """Read the frame range Layout's Make Preview uses: first_frame,
    last_frame and frame_step, from a saved copy of the scene
    (PreviewFirstFrame / PreviewLastFrame / PreviewFrameStep lines). Needs
    LightWave on this machine. Layout writes the range into the scene file,
    so it is also saved with the scene."""
    text, why = _scene_text()
    if text is None:
        return json.dumps({"error": why})
    return json.dumps({"result": _preview_range(text)})


@mcp.tool()
def lw_set_preview_range(first_frame: int = None, last_frame: int = None,
                         frame_step: int = None) -> str:
    """Set the frame range for Make Preview (PreviewFirstFrame,
    PreviewLastFrame, PreviewFrameStep); give any of the three. Whole
    frames; frame_step is at least 1. The result is read back from a saved
    copy of the scene, which is the only place the values can be read.

    Confirmed live: each command changed its line in the saved scene, and
    the Make Preview requester that MakePreview opens showed the values.
    Setting first_frame can also move the current frame (first_frame 3
    took it from 0 to 3). The defaults are 0, the scene's last frame and 1.

    NOT wrapped, on purpose: MakePreview opens a requester that needs a
    human click on OK, then a Preview Playback Controls panel that needs a
    click on End Preview, so it cannot run unattended. PlayPreview with no
    preview in memory opens a blocking Yes/No dialog ("Do you want to make
    one now?"), even at Alert Level Low. FreePreview showed no effect.
    LoadPreview and SavePreview use the file paths in the Preview Options
    panel, which has no command. PreviewFrameRateScale and
    PreviewScaleLevel are accepted but changed nothing in the scene or the
    playback panel (tried 0.5, 1, 2 and 4)."""
    values = {"first_frame": first_frame, "last_frame": last_frame, "frame_step": frame_step}
    given = {name: value for name, value in values.items() if value is not None}
    if not given:
        return json.dumps({"error": "give first_frame, last_frame and/or frame_step"})
    for name, value in given.items():
        if isinstance(value, bool) or not isinstance(value, int):
            return json.dumps({"error": "%s must be a whole number of frames" % name})
    if "frame_step" in given and given["frame_step"] < 1:
        return json.dumps({"error": "frame_step must be at least 1"})
    if "first_frame" in given and "last_frame" in given and given["last_frame"] < given["first_frame"]:
        return json.dumps({"error": "last_frame is before first_frame"})
    try:
        lw = _layout()
        for name in ("first_frame", "last_frame", "frame_step"):
            if name in given:
                lw._send_command(_PREVIEW_KEYS[name], [str(given[name])])
                time.sleep(0.4)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    time.sleep(0.5)
    text, why = _scene_text()
    if text is None:
        return json.dumps({"result": {"sent": given, "verified": False, "note": why}})
    now = _preview_range(text)
    wrong = {name: now[name] for name, value in given.items() if now[name] != value}
    if wrong:
        return json.dumps({"error": "sent, but the saved scene reads %s" % wrong,
                           "range": now})
    return json.dumps({"result": {"set": given, "range": now, "verified": True}})



# name -> (config key, kind). Every one was changed live and read back from a
# saved config (SaveConfig 0 "<file>"), then put back.
_PREFERENCES = {
    "protect_legacy_scenes": ("ProtectLegacyScenes", "bool"),
    "multithreaded_mesh_eval": ("MTMeshEval", "bool"),
    "image_cache_enabled": ("ImageCacheEnable", "bool"),
    "image_cache_max": ("ImageCacheMaximum", "positive"),
    "autosave_objects": ("AutoSaveObj", "count"),
    "autosave_scene": ("AutoSaveScene", "count"),
}


def _config_text():
    """The text of Layout's live configuration, written with SaveConfig to a
    temporary folder that is removed again: (text, None) or (None, reason).
    SaveConfig also writes the keys and menus configs beside it."""
    if not _host_is_local():
        return None, ("this saves the configuration and reads it back, which needs LightWave "
                      "on the same machine as the server")
    folder = tempfile.mkdtemp(prefix="lwmcp_")
    path = os.path.join(folder, "config.cfg")
    try:
        report = _write_file(path, False,
                             lambda lw: lw._send_command("SaveConfig", ["0", '"%s"' % path]))
        if not report.get("written"):
            return None, report.get("warning") or "the configuration was not written"
        with open(path, encoding="utf-8", errors="replace") as handle:
            return handle.read(), None
    finally:
        shutil.rmtree(folder, ignore_errors=True)


def _read_preferences(text):
    """name -> int for every preference the config has a line for."""
    lines = {}
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[0] not in lines:
            lines[parts[0]] = parts[1]
    found = {}
    for name, (key, _kind) in _PREFERENCES.items():
        try:
            found[name] = int(lines[key])
        except (KeyError, ValueError):
            found[name] = None
    return found


@mcp.tool()
def lw_get_preferences() -> str:
    """Read the preferences this connector can set, from Layout's live
    configuration (SaveConfig to a temporary folder that is deleted again):
    protect_legacy_scenes, multithreaded_mesh_eval, image_cache_enabled and
    image_cache_max, autosave_objects and autosave_scene (0 is Never;
    other numbers are the Auto Save requester's interval choice). Needs
    LightWave on this machine. Your own config files are not touched."""
    text, why = _config_text()
    if text is None:
        return json.dumps({"error": why})
    return json.dumps({"result": _read_preferences(text)})


@mcp.tool()
def lw_set_preference(name: str, value: int) -> str:
    """Set one preference and confirm it from the live configuration.
    `name` and what `value` means:
    - protect_legacy_scenes, multithreaded_mesh_eval, image_cache_enabled:
      true/false (1/0). ProtectLegacyScenes, MTMeshEval, ImageCacheEnable.
    - image_cache_max: a positive number (ImageCacheMaximum). Layout only
      applies it while image_cache_enabled is on, so this refuses otherwise.
    - autosave_objects, autosave_scene: a whole number, 0 = Never
      (AutoSaveObj, AutoSaveScene). 1, 2 and 5 were stored as given.

    Preferences stay changed for the Layout session (and are saved when
    Layout writes its config), so put a value back after a test. Confirmed
    live on all six: each changed its config line and went back. The no-
    argument forms of AutoSaveObj and AutoSaveScene open an On/Off requester
    that blocks Layout, so this always sends a value.

    NOT wrapped: DefaultKeyframe (values 1, 2, 3 and 5 changed nothing),
    UseCustomPaths (0 changed nothing), InitialKeyframePerScene (no
    visible effect, and it is not in the config), LoadConfig (replaces the
    live preferences from a file) and ExportSceneInfo (writes a file; not
    tried)."""
    if name not in _PREFERENCES:
        return json.dumps({"error": "name must be one of: " + ", ".join(_PREFERENCES)})
    key, kind = _PREFERENCES[name]
    if isinstance(value, bool):
        value = int(value)
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    if not isinstance(value, int):
        return json.dumps({"error": "value must be a whole number (true/false for %s)" % name
                           if kind == "bool" else "value must be a whole number"})
    if kind == "bool" and value not in (0, 1):
        return json.dumps({"error": "%s takes true/false (1 or 0)" % name})
    if kind == "positive" and value < 1:
        return json.dumps({"error": "%s must be at least 1" % name})
    if kind == "count" and value < 0:
        return json.dumps({"error": "%s must be 0 (Never) or more" % name})
    if name == "image_cache_max":
        text, why = _config_text()
        if text is None:
            return json.dumps({"error": why})
        if not _read_preferences(text)["image_cache_enabled"]:
            return json.dumps({"error": "Layout only applies image_cache_max while the image "
                                        "cache is on: set image_cache_enabled to true first"})
    try:
        _layout()._send_command(key, [str(value)])
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    time.sleep(0.8)
    text, why = _config_text()
    if text is None:
        return json.dumps({"result": {"sent": "%s %d" % (key, value), "verified": False,
                                      "note": why}})
    now = _read_preferences(text)[name]
    if now != value:
        return json.dumps({"error": "sent %s %d, but the configuration reads %r"
                                    % (key, value, now)})
    return json.dumps({"result": {"set": name, "value": now, "verified": True}})


@mcp.tool()
def lw_save_config(filename: str) -> str:
    """Save a copy of Layout's configuration (SaveConfig 0): the main file
    at `filename` plus its keys and menus configs beside it, named by
    replacing the `.cfg` ending with `.keys.cfg` and `.menus.cfg`
    (t0.cfg -> t0.keys.cfg, t0.menus.cfg). Absolute path, never over an
    existing file, and none of the three may exist. The main file is text
    (about 21 KB here): the same lines as Layout's own config, including
    the preferences lw_get_preferences reads. Confirmed live with type 0;
    other types were not tried. Your own config files are not touched."""
    error = _file_target_error(filename, True)
    if error:
        return json.dumps({"error": error})
    if _host_is_local() and os.path.exists(filename):
        return json.dumps({"error": "file already exists: %s" % filename})
    stem = filename[:-4] if filename.lower().endswith(".cfg") else filename
    if _host_is_local():
        for sibling in (stem + ".keys.cfg", stem + ".menus.cfg"):
            if os.path.exists(sibling):
                return json.dumps({"error": "file already exists: %s" % sibling})
    try:
        report = _write_file(filename, False,
                             lambda lw: lw._send_command("SaveConfig", ["0", '"%s"' % filename]))
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    return json.dumps({"result": {"sent": "SaveConfig 0", "file": report}})



# Lens flares. Layout saves a light's flare settings as plain lines in its block
# of the scene file, which is the only way to read them. LensFlareOptions and
# LensFlareFade are bit masks; every bit and command below was confirmed live.
_FLARE_SWITCHES = {   # name -> (command, scene line, bit)
    "central_glow": ("FlareCentralGlow", "LensFlareOptions", 1),
    "central_ring": ("FlareCentralRing", "LensFlareOptions", 2),
    "random_streaks": ("FlareStreaksRandom", "LensFlareOptions", 8),
    "reflections": ("FlareLensReflections", "LensFlareOptions", 16),
    "red_outer_glow": ("FlareRedOuterGlow", "LensFlareOptions", 32),
    "anamorphic_distortion": ("FlareAnamorphicDistortion", "LensFlareOptions", 64),
    "streaks_anamorphic": ("FlareStreaksAnamorphic", "LensFlareOptions", 128),
    "streaks_off_screen": ("FlareStreaksOffScreen", "LensFlareOptions", 256),
    "glow_behind_object": ("FlareGlowBehindObject", "LensFlareOptions", 512),
    "fade_with_distance": ("FlareFadeWithDistance", "LensFlareFade", 2),
    "fade_off_screen": ("FlareFadeOffScreen", "LensFlareFade", 4),
    "fade_behind_objects": ("FlareFadeBehindObjects", "LensFlareFade", 8),
    "fade_in_fog": ("FlareFadeInFog", "LensFlareFade", 16),
}
_FLARE_STAR_BIT = 4   # LensFlareOptions bit set while a star filter is chosen
# name -> (command, scene line, low, high, switch it needs or None)
_FLARE_VALUES = {
    "intensity": ("SetFlareIntensity", "FlareIntensity", 0, None, None),
    "dissolve": ("FlareDissolve", "FlareDissolve", 0, 1, None),
    "nominal_distance": ("FlareFadeNominalDistance", "FlareNominalDistance", 0, None,
                         "fade_with_distance"),
    "distortion_amount": ("FlareAnamorphicDistortionAmount", "FlareDistortFactor", 0, None,
                          "anamorphic_distortion"),
    "ring_size": ("FlareRingSize", "FlareRingSize", 0, None, "central_ring"),
    "streak_rotation": ("FlareStreaksRotation", "FlareRotationAngle", None, None, None),
    "streak_intensity": ("FlareStreaksIntensity", "FlareRandStreakInt", 0, None, "random_streaks"),
    "streak_density": ("FlareStreaksDensity", "FlareRandStreakDens", 0, None, "random_streaks"),
    "streak_sharpness": ("FlareStreaksSharpness", "FlareRandStreakSharp", 0, None,
                         "random_streaks"),
}
_FLARE_ELEMENT_COUNT = 16


def _flare_block(text, light):
    """The lines of one light's block (LightName to the next item), or None.
    `light` is the name Layout shows, "Light (2)" for the second of several."""
    lines = text.splitlines()
    starts = [n for n, line in enumerate(lines) if line.startswith("LightName ")]
    shown = lw_mcp_snapshot.numbered([lines[n][len("LightName "):] for n in starts])
    if light not in shown:
        return None
    start = starts[shown.index(light)]
    end = start + 1
    while end < len(lines) and not lines[end].startswith(
            ("LightName ", "AddLight ", "AddCamera", "CameraName ")):
        end += 1
    return lines[start:end]


def _parse_flare_scene(text):
    """The scene-wide flare settings: the 16 reflection elements and the
    polygon element shape. Layout writes them once, after the last light."""
    elements, shape = [], 0
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 7 and parts[0] == "ElementDefinition":
            elements.append({"element": len(elements), "type": int(float(parts[1])),
                             "position": float(parts[2]), "size": float(parts[3]),
                             "color": [float(v) for v in parts[4:7]]})
        elif len(parts) == 2 and parts[0] == "PolygonalElementShape":
            shape = int(float(parts[1]))
    return {"elements": elements or None, "element_shape": shape}


def _parse_flare(block):
    """A light block's own flare settings. A value the file leaves out (its
    switch is off, or it is at the default) reads as None, 0 or a default."""
    fields = {}
    for line in block:
        parts = line.split()
        if parts:
            fields[parts[0]] = parts[1:]

    def number(key, default=None):
        try:
            return float(fields[key][0])
        except (KeyError, IndexError, ValueError):
            return default

    options = int(number("LensFlareOptions", 0))
    fade = int(number("LensFlareFade", 0))
    mask = {"LensFlareOptions": options, "LensFlareFade": fade}
    result = {
        "enabled": bool(number("LensFlare", 0)),
        "switches": {name: bool(mask[key] & bit)
                     for name, (_c, key, bit) in _FLARE_SWITCHES.items()},
        "star_filter": int(number("FlareStarFilter", 0)),
        "ring_color": ([float(v) for v in fields["FlareRingColor"]]
                       if "FlareRingColor" in fields else None),
    }
    for name, (_c, key, _lo, _hi, _switch) in _FLARE_VALUES.items():
        result[name] = number(key, 0.0 if name == "streak_rotation" else None)
    return result


def _read_flare(light):
    """(settings, None) or (None, reason)."""
    light, why = _shown_name(light, "light")
    if why:
        return None, why
    text, why = _scene_text()
    if text is None:
        return None, why
    block = _flare_block(text, light)
    if block is None:
        return None, "there is no light named %r" % light
    return _parse_flare(block), None


def _read_flare_scene():
    text, why = _scene_text()
    if text is None:
        return None, why
    return _parse_flare_scene(text), None


def _close(a, b):
    """Equal as LightWave writes numbers (colours to 4 places)."""
    return a is not None and abs(a - b) <= max(1e-3, abs(b) * 1e-4)


def _select_light_for_flare(light):
    item_id, id_resp = _resolve_item_id(light, kind="light")
    if item_id is None:
        return None, json.dumps({"error": "could not resolve light", "detail": id_resp})
    lw = _layout()
    lw.SelectItem(item_id)
    time.sleep(0.5)
    return lw, None


@mcp.tool()
def lw_get_lens_flare(light: str) -> str:
    """Read one light's lens flare settings from a saved copy of the scene
    (needs LightWave on this machine). `light` is its name or id. Returns
    `enabled` (the light's LensFlare switch, set with lw_set_light_flag),
    `switches`, intensity, dissolve (0-1), ring_color, star_filter (0 = off)
    and the other values, plus `scene`: the scene-wide `element_shape`
    (0 = the default, 5-8 = polygon) and `elements` (the 16 reflection
    elements, shared by every light). A value is None when the file leaves it
    out: ring, random-streak, nominal-distance and distortion values are
    written only while their switch is on; `elements` is None until one
    element has been edited."""
    light, why = _shown_name(light, "light")
    if why:
        return json.dumps({"error": why})
    text, why = _scene_text()
    if text is None:
        return json.dumps({"error": why})
    block = _flare_block(text, light)
    if block is None:
        return json.dumps({"error": "there is no light named %r" % light})
    return json.dumps({"result": dict(_parse_flare(block), scene=_parse_flare_scene(text))})


@mcp.tool()
def lw_set_lens_flare(light: str, switches: dict = None, intensity: float = None,
                      dissolve: float = None, nominal_distance: float = None,
                      distortion_amount: float = None, ring_size: float = None,
                      ring_color: list = None, star_filter: int = None,
                      streak_rotation: float = None, streak_intensity: float = None,
                      streak_density: float = None, streak_sharpness: float = None) -> str:
    """Set one light's lens flare options, then confirm them from a saved copy
    of the scene. `light` is the light's NAME. Turn the flare itself on with
    lw_set_light_flag(light, "lens_flare", True); values set while it is off
    are still kept.

    `switches` is {name: true/false} from: central_glow, central_ring,
    random_streaks, reflections, red_outer_glow, anamorphic_distortion,
    streaks_anamorphic, streaks_off_screen, glow_behind_object,
    fade_with_distance, fade_off_screen, fade_behind_objects, fade_in_fog.
    These commands are toggles, so each is sent only when the light differs.

    intensity (SetFlareIntensity, 1.0 = 100%) and dissolve (0-1),
    ring_color [r, g, b] 0-1, star_filter (FlareStreaksStarFilter, 0 = off,
    1, 2, 5, 9 and 13 seen) and streak_rotation (degrees). The element
    shape is scene-wide: lw_set_global_lens_flares. nominal_distance needs fade_with_distance, distortion_amount
    needs anamorphic_distortion, ring_size and ring_color need central_ring,
    and streak_intensity / density / sharpness need random_streaks: Layout
    ignores them or leaves them out while the switch is off. A switch given in
    the same call counts.

    Confirmed live: every command changed its own line (or bit) in the saved
    scene. FlareOptions (opens the panel) is not wrapped."""
    wanted = dict(switches or {})
    for name, state in wanted.items():
        if name not in _FLARE_SWITCHES:
            return json.dumps({"error": "switches must be from: " + ", ".join(_FLARE_SWITCHES)})
        if not isinstance(state, bool):
            return json.dumps({"error": "switch %s takes true or false" % name})
    values = {"intensity": intensity, "dissolve": dissolve, "nominal_distance": nominal_distance,
              "distortion_amount": distortion_amount, "ring_size": ring_size,
              "streak_rotation": streak_rotation, "streak_intensity": streak_intensity,
              "streak_density": streak_density, "streak_sharpness": streak_sharpness}
    values = {name: v for name, v in values.items() if v is not None}
    for name, v in values.items():
        _c, _k, low, high, _s = _FLARE_VALUES[name]
        if not _number(v, low, high):
            limits = "0 to 1" if high == 1 else "0 or more" if low == 0 else "a number"
            return json.dumps({"error": "%s must be %s" % (name, limits)})
    if ring_color is not None and (not isinstance(ring_color, (list, tuple)) or len(ring_color) != 3
                                   or not all(_number(v, 0, 1) for v in ring_color)):
        return json.dumps({"error": "ring_color must be three numbers from 0 to 1"})
    if star_filter is not None and (isinstance(star_filter, bool) or not isinstance(star_filter, int)
                                    or star_filter < 0):
        return json.dumps({"error": "star_filter must be a whole number, 0 (off) or more"})
    if not (wanted or values or ring_color is not None or star_filter is not None):
        return json.dumps({"error": "nothing to set"})

    before, why = _read_flare(light)
    if before is None:
        return json.dumps({"error": why})
    final = dict(before["switches"], **wanted)
    needs = {name: _FLARE_VALUES[name][4] for name in values}
    if ring_color is not None:
        needs["ring_color"] = "central_ring"
    for name, switch in needs.items():
        if switch and not final[switch]:
            return json.dumps({"error": "%s only applies while %s is on; pass "
                                        "switches={\"%s\": true} too" % (name, switch, switch)})

    sent = []
    try:
        lw, problem = _select_light_for_flare(light)
        if problem:
            return problem

        def send(command, *args):
            lw._send_command(command, [str(a) for a in args])
            sent.append(" ".join([command] + [str(a) for a in args]))
            time.sleep(0.4)

        for name, state in wanted.items():   # switches first: values depend on them
            if before["switches"][name] != state:
                send(_FLARE_SWITCHES[name][0])
        for name, v in values.items():
            send(_FLARE_VALUES[name][0], v)
        if ring_color is not None:
            send("FlareRingColor", *ring_color)
        if star_filter is not None:
            send("FlareStreaksStarFilter", star_filter)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc), "sent": sent})

    now, why = _read_flare(light)
    if now is None:
        return json.dumps({"result": {"sent": sent, "verified": False, "note": why}})
    wrong = {name: now["switches"][name] for name, state in wanted.items()
             if now["switches"][name] != state}
    wrong.update({name: now[name] for name, v in values.items() if not _close(now[name], v)})
    if ring_color is not None and not (now["ring_color"] and all(
            _close(a, b) for a, b in zip(now["ring_color"], ring_color))):
        wrong["ring_color"] = now["ring_color"]
    if star_filter is not None and now["star_filter"] != star_filter:
        wrong["star_filter"] = now["star_filter"]
    if wrong:
        return json.dumps({"error": "sent, but the saved scene reads %s" % wrong,
                           "sent": sent, "flare": now})
    return json.dumps({"result": {"sent": sent, "verified": True, "flare": now}})


@mcp.tool()
def lw_set_lens_flare_element(element: int, element_type: int = None, position: float = None,
                              size: float = None, color: list = None) -> str:
    """Set one of the 16 lens reflection elements (`element` 0-15, the order
    lw_get_lens_flare lists them under `scene`), then confirm from a saved
    copy of the scene. The elements are SCENE-WIDE: every light with its
    reflections switch on uses the same ones (confirmed live: edits applied
    with either light selected, one with reflections off). element_type 0-8
    (FlareLensElementType; higher values are clamped to 8; the names behind the
    numbers are not known), position, size (both numbers) and color [r, g, b]
    0-1."""
    if isinstance(element, bool) or not isinstance(element, int) \
            or not 0 <= element < _FLARE_ELEMENT_COUNT:
        return json.dumps({"error": "element must be a whole number from 0 to 15"})
    if element_type is not None and (isinstance(element_type, bool)
                                     or not isinstance(element_type, int)
                                     or not 0 <= element_type <= 8):
        return json.dumps({"error": "element_type must be a whole number from 0 to 8"})
    for name, v in (("position", position), ("size", size)):
        if v is not None and not _number(v, 0 if name == "size" else None):
            return json.dumps({"error": "%s must be a number%s"
                                        % (name, ", 0 or more" if name == "size" else "")})
    if color is not None and (not isinstance(color, (list, tuple)) or len(color) != 3
                              or not all(_number(v, 0, 1) for v in color)):
        return json.dumps({"error": "color must be three numbers from 0 to 1"})
    if element_type is None and position is None and size is None and color is None:
        return json.dumps({"error": "nothing to set"})
    sent = []
    try:
        lw = _layout()

        def send(command, *args):
            lw._send_command(command, [str(a) for a in args])
            sent.append(" ".join([command] + [str(a) for a in args]))
            time.sleep(0.4)

        if element_type is not None:
            send("FlareLensElementType", element, element_type)
        if position is not None:
            send("FlareLensElementPosition", element, position)
        if size is not None:
            send("FlareLensElementSize", element, size)
        if color is not None:
            send("FlareLensElementColor", element, *color)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc), "sent": sent})
    now, why = _read_flare_scene()
    if now is None or not now["elements"] or element >= len(now["elements"]):
        return json.dumps({"result": {"sent": sent, "verified": False,
                                      "note": why or "the element is not in the saved scene"}})
    got = now["elements"][element]
    wrong = {}
    if element_type is not None and got["type"] != element_type:
        wrong["type"] = got["type"]
    for name, v in (("position", position), ("size", size)):
        if v is not None and not _close(got[name], v):
            wrong[name] = got[name]
    if color is not None and not all(_close(a, b) for a, b in zip(got["color"], color)):
        wrong["color"] = got["color"]
    if wrong:
        return json.dumps({"error": "sent, but the saved scene reads %s" % wrong,
                           "sent": sent, "element": got})
    return json.dumps({"result": {"sent": sent, "verified": True, "element": got}})


@mcp.tool()
def lw_set_global_lens_flares(enabled: bool = None, intensity: float = None,
                              element_shape: int = None) -> str:
    """The scene-wide lens flare settings: `enabled` (EnableLensFlares),
    `intensity` (GlobalLensFlareIntensity, 1.0 = 100%) and `element_shape`
    (FlareLensElementShape: 0 = default, 5-8 = polygon; 1-4 and 12 read back
    as the default, so they are refused), confirmed from a saved copy of the
    scene. The file writes only non-default values, so a missing line means
    enabled, 1.0 and the default shape. lw_get_render_globals also reports the
    first two."""
    if enabled is None and intensity is None and element_shape is None:
        return json.dumps({"error": "give enabled, intensity and/or element_shape"})
    if element_shape is not None and (isinstance(element_shape, bool)
                                      or element_shape not in (0, 5, 6, 7, 8)):
        return json.dumps({"error": "element_shape must be 0 (default), 5, 6, 7 or 8"})
    if enabled is not None and not isinstance(enabled, bool):
        return json.dumps({"error": "enabled takes true or false"})
    if intensity is not None and not _number(intensity, 0):
        return json.dumps({"error": "intensity must be 0 or more"})
    sent = []
    try:
        lw = _layout()
        if enabled is not None:
            lw._send_command("EnableLensFlares", [str(int(enabled))])
            sent.append("EnableLensFlares %d" % enabled)
            time.sleep(0.4)
        if intensity is not None:
            lw._send_command("GlobalLensFlareIntensity", [str(intensity)])
            sent.append("GlobalLensFlareIntensity %s" % intensity)
            time.sleep(0.4)
        if element_shape is not None:
            lw._send_command("FlareLensElementShape", [str(element_shape)])
            sent.append("FlareLensElementShape %d" % element_shape)
            time.sleep(0.4)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc), "sent": sent})
    text, why = _scene_text()
    if text is None:
        return json.dumps({"result": {"sent": sent, "verified": False, "note": why}})
    lines = dict(line.split(None, 1) for line in text.splitlines()
                 if line.startswith(("EnableLensFlares ", "GlobalFlareIntensity ")))
    now = {"enabled": lines.get("EnableLensFlares", "1") != "0",
           "intensity": float(lines.get("GlobalFlareIntensity", 1.0)),
           "element_shape": _parse_flare_scene(text)["element_shape"]}
    if (enabled is not None and now["enabled"] != enabled) or \
            (intensity is not None and not _close(now["intensity"], intensity)) or \
            (element_shape is not None and now["element_shape"] != element_shape):
        return json.dumps({"error": "sent, but the saved scene reads %s" % now, "sent": sent})
    return json.dumps({"result": {"sent": sent, "verified": True, "now": now}})



# Output settings that live in the scene file (the old Output tab). Confirmed
# live: MultiLayer* wrote two EXR files from a render.
_SCENE_OUTPUT_LINES = {
    "multilayer_enabled": ("MultilayerEnabled", "MultiLayerEnabled", "bool"),
    "use_output_path": ("MultilayerUseOutputPath", "MultiLayerUseOutputPath", "bool"),
    "multilayer_path": ("MultilayerPath", "MultiLayerPath", "text"),
    "multilayer_filename": ("MultilayerFilename", "MultiLayerFilename", "text"),
    "unpremultiply_alpha": ("UnPreMultiplyAlpha", "AlphaMode", "bool"),
}


def _parse_scene_output(text):
    """The settings above from a saved scene's text. A line that is missing
    means off / empty (AlphaMode is written only when unpremultiply is on)."""
    lines = {}
    for line in text.splitlines():
        key, _sep, value = line.partition(" ")
        lines.setdefault(key, value)
    result = {}
    for name, (_command, key, kind) in _SCENE_OUTPUT_LINES.items():
        value = lines.get(key, "")
        result[name] = value == "1" if kind == "bool" else value
    return result


@mcp.tool()
def lw_get_scene_output() -> str:
    """Read the scene's Multi-Layer output settings and unpremultiply-alpha
    flag from a saved copy of the scene (needs LightWave on this machine):
    multilayer_enabled, use_output_path, multilayer_path,
    multilayer_filename, unpremultiply_alpha. Per-buffer output settings are
    lw_get_render_outputs, a separate thing."""
    text, why = _scene_text()
    if text is None:
        return json.dumps({"error": why})
    return json.dumps({"result": _parse_scene_output(text)})


# Render settings and buffer sets in files. LightWave writes both as preset files
# (FORM PST_): PSUB says which kind, PARM which tabs, PDAT holds the values. Saving
# the same settings twice gives the same PDAT, which is how a load is checked.
_RENDER_PARTS = {"render_and_gi": 3, "render": 1, "global_illumination": 2}
_PRESET_KINDS = {"Render Settings Preset": "render_settings", "Buffer Preset": "buffers"}


def _read_preset(path):
    """{"kind", "name", "comment", "tabs", "data"} of a render preset file, or None."""
    try:
        with open(path, "rb") as handle:
            data = handle.read()
    except OSError:
        return None
    if data[:4] != b"FORM" or data[8:12] != b"PST_":
        return None
    chunks, at = {}, 12
    while at + 8 <= len(data):
        size = struct.unpack_from(">I", data, at + 4)[0]
        chunks[data[at:at + 4]] = data[at + 8:at + 8 + size]
        at += 8 + size + (size & 1)

    def word(tag):
        return chunks.get(tag, b"").split(b"\0")[0].decode("utf-8", "replace")
    kind = _PRESET_KINDS.get(word(b"PSUB"))
    if kind is None:
        return None
    tabs = [part.decode("utf-8", "replace")
            for part in chunks.get(b"PARM", b"")[4:].split(b"\0") if part]
    return {"kind": kind, "name": word(b"NAME"), "comment": word(b"CMNT"), "tabs": tabs,
            "data": chunks.get(b"PDAT", b"")}


def _preset_shelf():
    """The folder LightWave keeps the Render Properties presets in, or None."""
    found, _reason = lw_mcp_snapshot.find_renderer()
    return os.path.join(os.path.dirname(found[1]), "presets", "Render Properties") if found else None


def _shelf_presets():
    presets = []
    for folder, _folders, files in os.walk(_preset_shelf() or ""):
        for name in sorted(files):
            preset = _read_preset(os.path.join(folder, name))
            if preset:
                presets.append(dict(preset, file=os.path.join(folder, name)))
    return presets


def _with_render_panel(send, written):
    """Send a render settings save and wait for its file. LightWave ignored the command
    until Render Properties had been open once, so if nothing appears the panel is
    opened, the command repeated and the panel closed again."""
    def wait():
        for _ in range(15):
            if written():
                time.sleep(0.2)
                return True
            time.sleep(0.2)
        return False
    send()
    if wait():
        return True
    if any(title.startswith("Render Properties") for title in lw_mcp_fx.window_titles()):
        return False
    _layout()._send_command("RenderProperties", [])
    time.sleep(1)
    send()
    done = wait()
    _layout()._send_command("RenderProperties", [])
    return done


def _write_render_file(path, what):
    """Save the settings `what` names to `path`; False if no file was written."""
    before = os.path.getmtime(path) if os.path.exists(path) else None

    def written():
        return os.path.exists(path) and os.path.getmtime(path) != before
    if what == "buffers":     # this one takes the path without quotes
        _layout()._send_command("SaveBufferSet", [path])
        for _ in range(15):
            if written():
                time.sleep(0.2)
                return True
            time.sleep(0.2)
        return False
    return _with_render_panel(lambda: _layout()._send_command(
        "SaveRenderSettings", ['"%s"' % path, _RENDER_PARTS[what], '""', '""']), written)


@mcp.tool()
def lw_save_render_settings(filename: str, what: str = "render_and_gi", overwrite: bool = False) -> str:
    """Save render settings to a file that lw_load_render_settings puts back,
    in this scene or another. `what`: "render_and_gi" (the Render and Global
    Illumination tabs of Render Properties), "render", "global_illumination",
    or "buffers" (every render buffer: which are rendered and saved, with
    folder, file name and format). One file holds settings or buffers, not
    both. Absolute path; no ending is added; needs LightWave on this machine.

    Not in any of them: last frame, Ray Cutoff, backdrop (all checked). The
    camera has its own settings. Confirmed live by changing settings, loading the file
    and comparing the whole scene."""
    if what != "buffers" and what not in _RENDER_PARTS:
        return json.dumps({"error": "what must be one of: " + ", ".join(list(_RENDER_PARTS) + ["buffers"])})
    if not _host_is_local():
        return json.dumps({"error": "this needs LightWave on the same machine as the MCP server"})
    error = _file_target_error(filename, overwrite)
    if error:
        return json.dumps({"error": error})
    if os.path.exists(filename) and _read_preset(filename) is None:
        return json.dumps({"error": "not replaced, it isn't a render settings file: %s" % filename})
    filename = os.path.normpath(filename)
    try:
        if not _write_render_file(filename, what):
            return json.dumps({"error": "LightWave wrote no file; check it for an open window"})
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    preset = _read_preset(filename) or {}
    return json.dumps({"result": {"file": filename, "kind": preset.get("kind"),
                                  "tabs": preset.get("tabs")}})


@mcp.tool()
def lw_save_render_preset(name: str, what: str = "render_and_gi", comment: str = "") -> str:
    """Add the render settings to LightWave's own presets under `name`, where
    the Render Preset menu of Render Properties and lw_load_render_settings
    (preset=...) find them. `what` as in lw_save_render_settings, except
    "buffers": LightWave asks for that name in a window. Refuses a name that is
    already there. To delete a preset, use LightWave's Presets window."""
    if what not in _RENDER_PARTS:
        return json.dumps({"error": "what must be one of: " + ", ".join(_RENDER_PARTS)})
    if not str(name).strip() or '"' in name + comment:
        return json.dumps({"error": "give a name; name and comment can't contain a double quote"})
    if not _host_is_local() or not _preset_shelf():
        return json.dumps({"error": "this needs LightWave running on the same machine as the MCP server"})
    before = {preset["file"] for preset in _shelf_presets()}
    if any(preset["name"] == name for preset in _shelf_presets()):
        return json.dumps({"error": "there already is a preset named %s" % name})

    def added():
        return [preset for preset in _shelf_presets() if preset["file"] not in before]
    try:
        done = _with_render_panel(lambda: _layout()._send_command(
            "SaveRenderPreset", [_RENDER_PARTS[what], '"%s"' % name, '"%s"' % comment]), added)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    if not done:
        return json.dumps({"error": "LightWave added no preset; check it for an open window"})
    preset = added()[0]
    return json.dumps({"result": {key: preset[key] for key in ("name", "comment", "tabs", "file")}})


@mcp.tool()
def lw_get_render_presets() -> str:
    """List LightWave's saved Render Properties presets: name, comment, kind
    ("render_settings" or "buffers"), the tabs each one covers, and its file."""
    if not _host_is_local() or not _preset_shelf():
        return json.dumps({"error": "this needs LightWave running on the same machine as the MCP server"})
    return json.dumps({"result": [{key: preset[key] for key in ("name", "comment", "kind", "tabs", "file")}
                                  for preset in _shelf_presets()]})


@mcp.tool()
def lw_load_render_settings(filename: str = None, preset: str = None) -> str:
    """Put back render settings or buffers from a file written by
    lw_save_render_settings, or from the LightWave preset named `preset`
    (lw_get_render_presets). Replaces the current values of what the file
    covers. `verified` says whether the settings now equal the file's, checked
    by saving them again; `changed` whether the load changed anything.

    Custom buffers added since a buffer file was saved are kept, listed in
    `extra_buffers`; then `verified` is null. Custom buffers in the file that
    are missing from the scene are added."""
    if bool(filename) == bool(preset):
        return json.dumps({"error": "give either filename or preset"})
    if not _host_is_local():
        return json.dumps({"error": "this needs LightWave on the same machine as the MCP server"})
    if preset:
        found = [entry for entry in _shelf_presets() if entry["name"] == preset]
        if len(found) != 1:
            return json.dumps({"error": "%s preset named %s" % ("more than one" if found else "no", preset)})
        filename = found[0]["file"]
    if not _is_abs_path(filename):
        return json.dumps({"error": "filename must be an absolute path"})
    filename = os.path.normpath(filename)
    wanted = _read_preset(filename)
    if wanted is None:
        return json.dumps({"error": "not a render settings or buffer file: %s" % filename})
    what = "buffers"
    if wanted["kind"] == "render_settings":
        flags = ("Render" in wanted["tabs"]) + 2 * ("Global Illumination" in wanted["tabs"])
        what = {value: key for key, value in _RENDER_PARTS.items()}.get(flags)
        if what is None:
            return json.dumps({"error": "the file covers neither the Render nor the GI tab"})
    folder = tempfile.mkdtemp(prefix="lwmcp_render_")
    try:
        old, new = os.path.join(folder, "before"), os.path.join(folder, "after")
        if not _write_render_file(old, what):
            return json.dumps({"error": "nothing was loaded: LightWave could not save the present "
                                        "settings to compare with; check it for an open window"})
        _layout()._send_command("LoadBufferSet" if what == "buffers" else "LoadRenderSettings", [filename])
        time.sleep(0.5)
        if not _write_render_file(new, what):
            return json.dumps({"error": "the load was sent, but could not be checked"})
        before, after = _read_preset(old)["data"], _read_preset(new)["data"]
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    result = {"file": filename, "kind": wanted["kind"], "tabs": wanted["tabs"],
              "changed": before != after, "verified": after == wanted["data"]}
    if what == "buffers" and not result["verified"]:
        reply = _query("get_render_outputs")
        names = [buffer["name"] for buffer in (reply.get("result") or {}).get("buffers", [])]
        extra = [name for name in names if name.encode("utf-8") + b"\0" not in wanted["data"]]
        if extra:
            result.update(verified=None, extra_buffers=extra)
    return json.dumps({"result": result})


@mcp.tool()
def lw_set_scene_output(multilayer_enabled: bool = None, use_output_path: bool = None,
                        multilayer_path: str = None, multilayer_filename: str = None,
                        unpremultiply_alpha: bool = None) -> str:
    """Set the scene's Multi-Layer (EXR) output and the unpremultiply-alpha
    flag, then confirm from a saved copy of the scene. With
    multilayer_enabled on, a scene render (lw_render_scene) writes one .exr
    per frame into `multilayer_path` (confirmed live: two frames, two files).
    `multilayer_filename` is a prefix: Layout adds the frame number
    (`x_000.exr`); a `###` in it is kept as text. Spaces are fine in both.
    `use_output_path` is MultilayerUseOutputPath; which folder it selects
    when on was not checked with a render (the live render had it off).
    unpremultiply_alpha (UnPreMultiplyAlpha) is stored in the scene; its
    effect on rendered files was not checked.

    An empty string can't be sent (the command would be bare), so a path or
    filename can be changed but not cleared here.

    NOT wrapped, because nothing happened: SaveRGB / SaveAlpha and their
    prefixes and servers (no change to the scene). SaveAnimationName / SaveAnimationServer are written to
    the scene but a render produced no animation file. Per-buffer outputs are
    lw_set_render_output."""
    given = {name: value for name, value in (
        ("multilayer_enabled", multilayer_enabled), ("use_output_path", use_output_path),
        ("multilayer_path", multilayer_path), ("multilayer_filename", multilayer_filename),
        ("unpremultiply_alpha", unpremultiply_alpha)) if value is not None}
    if not given:
        return json.dumps({"error": "nothing to set"})
    for name, value in given.items():
        if _SCENE_OUTPUT_LINES[name][2] == "bool":
            if not isinstance(value, bool):
                return json.dumps({"error": "%s takes true or false" % name})
        elif not isinstance(value, str) or not value.strip() or "\n" in value:
            return json.dumps({"error": "%s must be a non-empty single line" % name})
    if "multilayer_path" in given and not _is_abs_path(given["multilayer_path"]):
        return json.dumps({"error": "multilayer_path must be an absolute folder path"})
    sent = []
    try:
        lw = _layout()
        for name, value in given.items():
            command = _SCENE_OUTPUT_LINES[name][0]
            argument = str(int(value)) if isinstance(value, bool) else value
            lw._send_command(command, [argument])
            sent.append("%s %s" % (command, argument))
            time.sleep(0.5)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc), "sent": sent})
    text, why = _scene_text()
    if text is None:
        return json.dumps({"result": {"sent": sent, "verified": False, "note": why}})
    now = _parse_scene_output(text)
    wrong = {name: now[name] for name, value in given.items() if now[name] != value}
    if wrong:
        return json.dumps({"error": "sent, but the saved scene reads %s" % wrong,
                           "sent": sent})
    return json.dumps({"result": {"sent": sent, "verified": True, "now": now}})


def _buffer_names():
    """The render buffer names, or None if the read path did not answer."""
    reply = _query("get_render_outputs", timeout=8.0).get("result")
    if not isinstance(reply, dict) or "buffers" not in reply:
        return None
    return [b.get("name") for b in reply["buffers"]]


def _custom_buffer(name, command, want_present):
    if not isinstance(name, str) or not name.strip() or "\n" in name:
        return json.dumps({"error": "name must be a non-empty single line"})
    before = _buffer_names()
    if before is None:
        return json.dumps({"error": "could not read the buffer list"})
    if want_present and name in before:
        return json.dumps({"error": "there is already a buffer named %r" % name})
    if not want_present and name not in before:
        return json.dumps({"error": "there is no buffer named %r" % name})
    try:
        _layout()._send_command(command, [name])
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    time.sleep(1.0)
    after = _buffer_names()
    if after is None:
        return json.dumps({"result": {"sent": command, "verified": False}})
    if (name in after) != want_present:
        return json.dumps({"error": "sent %s, but the buffer list did not change%s" % (
            command, "" if want_present else " (built-in buffers cannot be removed)")})
    return json.dumps({"result": {"sent": command, "verified": True, "buffers": len(after)}})


@mcp.tool()
def lw_add_custom_buffer(name: str) -> str:
    """Add a custom render buffer (AddCustomBuffer) and confirm it appears in
    the buffer list lw_get_render_outputs reads. A name already in use is
    refused. Spaces are fine. Confirmed live: it is listed (not rendered, not
    saved by default; set its output with lw_set_render_output) and saved in
    the scene. Whether a custom buffer receives any image data was not
    tested."""
    return _custom_buffer(name, "AddCustomBuffer", True)


@mcp.tool()
def lw_remove_custom_buffer(name: str) -> str:
    """Remove a custom render buffer (RemoveCustomBuffer), confirmed in the
    buffer list. Layout ignores the command for built-in buffers (tried with
    Alpha and Depth), and the tool then reports that nothing changed."""
    return _custom_buffer(name, "RemoveCustomBuffer", False)



# Animation curves, through the motion file. A saved .mot holds, per channel,
# "Key <value> <seconds> <shape> p1 p2 p3 p4 p5 p6" lines and
# "Behaviors <pre> <post>". All of it was checked live against evaluated
# positions (PLAN.md "Animation curves").
_CURVE_CHANNELS = ("X", "Y", "Z", "H", "P", "B", "SX", "SY", "SZ")
_CURVE_ROTATION = ("H", "P", "B")
# 2 (1D Bezier) is read, but LightWave turns it into Hermite on load.
_CURVE_SHAPES = {0: "tcb", 1: "hermite", 2: "bezier", 3: "linear", 4: "stepped", 5: "bezier_2d"}
_CURVE_BEHAVIORS = ("reset", "constant", "repeat", "oscillate", "offset_repeat", "linear")


def _parse_motion(text):
    """{channel name: {"keys": [...], "behaviors": (pre, post, line number)}}
    for a .mot file's text. Each key is {"line", "value", "time", "shape",
    "params"}; line numbers index text.split("\n")."""
    lines = text.split("\n")
    channels = {}
    for number, line in enumerate(lines):
        words = line.split()
        if len(words) != 2 or words[0] != "Channel" or not words[1].isdigit():
            continue
        name = _CURVE_CHANNELS[int(words[1])]
        assert lines[number + 1].split() == ["{", "Envelope"]
        count = int(lines[number + 2])
        keys = []
        for index in range(number + 3, number + 3 + count):
            fields = lines[index].split()
            assert fields[0] == "Key" and len(fields) == 10
            keys.append({"line": index, "value": float(fields[1]), "time": float(fields[2]),
                         "shape": int(fields[3]), "params": [float(f) for f in fields[4:]]})
        after = number + 3 + count
        behaviors = lines[after].split()
        assert behaviors[0] == "Behaviors"
        channels[name] = {"keys": keys,
                          "behaviors": (int(behaviors[1]), int(behaviors[2]), after)}
    return channels


def _curve_unit(channel):
    """File value -> user units: rotations are stored in radians."""
    return 180.0 / math.pi if channel in _CURVE_ROTATION else 1.0


def _describe_curve(channel, data, fps):
    unit = _curve_unit(channel)
    keys = []
    for key in data["keys"]:
        shape = _CURVE_SHAPES.get(key["shape"], key["shape"])
        p = key["params"]
        entry = {"frame": round(key["time"] * fps, 4), "value": round(key["value"] * unit, 6),
                 "shape": shape}
        if shape == "tcb":
            entry.update(tension=p[0], continuity=p[1], bias=p[2])
        elif shape in ("hermite", "bezier"):
            entry.update(in_tangent=round(p[3] * unit, 6), out_tangent=round(p[4] * unit, 6))
        elif shape == "bezier_2d":
            entry.update(in_handle=[round(p[0] * fps, 4), round(p[1] * unit, 6)],
                         out_handle=[round(p[2] * fps, 4), round(p[3] * unit, 6)])
        keys.append(entry)
    pre, post, _line = data["behaviors"]
    return {"pre_behavior": _CURVE_BEHAVIORS[pre], "post_behavior": _CURVE_BEHAVIORS[post],
            "keys": keys}


def _motion_text(item_id, folder, tag):
    """SaveMotion of the item into `folder`; (text, None) or (None, reason)."""
    path = os.path.join(folder, tag + ".mot")
    lw = _layout()
    lw.SelectItem(item_id)
    time.sleep(0.5)
    report = _write_file(path, False, lambda lw: lw.SaveMotion(path))
    if not report.get("written"):
        return None, report.get("warning") or "the motion file was not written"
    with open(path, encoding="utf-8", errors="replace", newline="") as handle:
        return handle.read().replace("\r\n", "\n"), None


def _curve_context(item):
    """(item_id, fps, None) or (None, None, error reply)."""
    if not _host_is_local():
        return None, None, json.dumps({"error": "this saves a motion file and reads it back, "
                                                "which needs LightWave on the same machine "
                                                "as the server"})
    timing = _timing()
    if timing is None or not timing.get("fps"):
        return None, None, json.dumps({"error": "could not read the frame rate"})
    item_id, id_resp = _resolve_item_id(item, bones=True)
    if item_id is None:
        return None, None, json.dumps({"error": "could not resolve item", "detail": id_resp})
    return item_id, timing["fps"], None


@mcp.tool()
def lw_get_curves(item: str, channel: str = None) -> str:
    """Read the animation curves of an item or a bone (its name or id): for each channel (X, Y, Z, H, P, B,
    SX, SY, SZ - cameras have no scale) the behaviour before the first and
    after the last key, and every key's frame, value (degrees for H/P/B),
    curve `shape` and that shape's settings: tension/continuity/bias (tcb),
    in_tangent/out_tangent (hermite), in_handle/out_handle as [frames,
    value] (bezier_2d). Pass `channel` for one channel.

    Reads a motion file saved with SaveMotion, so it selects the item and
    needs LightWave on this machine. lw_get_channels reads key values without
    that, but not these settings."""
    wanted = None
    if channel is not None:
        wanted = str(channel).upper()
        if wanted not in _CURVE_CHANNELS:
            return json.dumps({"error": _CHANNEL_HELP})
    item_id, fps, error = _curve_context(item)
    if error:
        return error
    folder = tempfile.mkdtemp(prefix="lwmcp_")
    try:
        text, why = _motion_text(item_id, folder, "curves")
        if text is None:
            return json.dumps({"error": why})
        channels = _parse_motion(text)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    if wanted is not None:
        if wanted not in channels:
            return json.dumps({"error": "%s has no %s channel" % (item, wanted)})
        channels = {wanted: channels[wanted]}
    return json.dumps({"result": {"item": item, "channels": {
        name: _describe_curve(name, data, fps) for name, data in channels.items()}}})


def _curve_key_params(key, shape_code, changes, unit, fps):
    """The six parameters for a key that will have `shape_code`, keeping
    settings it already has for that shape and taking `changes`."""
    same = key["shape"] == shape_code
    p = list(key["params"]) if same else [0.0] * 6
    name = _CURVE_SHAPES[shape_code]
    if name == "tcb":
        for slot, setting in enumerate(("tension", "continuity", "bias")):
            if setting in changes:
                p[slot] = float(changes[setting])
    elif name in ("hermite", "bezier"):
        for slot, setting in ((3, "in_tangent"), (4, "out_tangent")):
            if setting in changes:
                p[slot] = float(changes[setting]) / unit
    elif name == "bezier_2d":
        for slot, setting in ((0, "in_handle"), (2, "out_handle")):
            if setting in changes:
                frames, value = changes[setting]
                p[slot] = float(frames) / fps
                p[slot + 1] = float(value) / unit
    return p


# Which slots of the six carry settings, per shape; LightWave recomputes the rest.
_CURVE_SLOTS = {"tcb": (0, 1, 2), "hermite": (3, 4), "bezier": (3, 4),
                "bezier_2d": (0, 1, 2, 3), "linear": (), "stepped": ()}
_CURVE_SETTINGS = {"tcb": ("tension", "continuity", "bias"),
                   "hermite": ("in_tangent", "out_tangent"),
                   "bezier_2d": ("in_handle", "out_handle")}


def _curves_differ(expected, actual):
    """Names of channels whose behaviours, keys or key settings differ."""
    def close(a, b):
        return abs(a - b) <= 1e-6 * max(1.0, abs(a))

    wrong = []
    for name, data in expected.items():
        other = actual.get(name)
        if (other is None or data["behaviors"][:2] != other["behaviors"][:2]
                or len(data["keys"]) != len(other["keys"])):
            wrong.append(name)
            continue
        for a, b in zip(data["keys"], other["keys"]):
            slots = _CURVE_SLOTS.get(_CURVE_SHAPES.get(a["shape"]), ())
            if (a["shape"] != b["shape"] or not close(a["value"], b["value"])
                    or not close(a["time"], b["time"])
                    or not all(close(a["params"][i], b["params"][i]) for i in slots)):
                wrong.append(name)
                break
    return wrong


@mcp.tool()
def lw_set_curve(item: str, channels: list, shape: str = None, frames: list = None,
                 tension: float = None, continuity: float = None, bias: float = None,
                 in_tangent: float = None, out_tangent: float = None,
                 in_handle: list = None, out_handle: list = None,
                 pre_behavior: str = None, post_behavior: str = None) -> str:
    """Change how an item's existing keys curve, then confirm by reading the
    curves back. `channels` is a list from X, Y, Z, H, P, B, SX, SY, SZ.
    `frames` picks keys (all keys of those channels if left out).

    `shape` is "tcb" (LightWave's default), "linear", "stepped", "hermite" or
    "bezier_2d". A key's shape governs the segment ARRIVING at it: to make
    the move from frame 0 to 30 linear, set the key at 30 (confirmed live).
    - tcb: `tension`, `continuity`, `bias`, each -1 to 1. A key's TCB also
      shapes the segment leaving it.
    - hermite: `in_tangent` / `out_tangent` in the channel's units (degrees
      for H, P, B). LightWave scales a tangent by the spacing of the
      neighbouring keys. `out_tangent` shapes the start of the segment
      leaving the key: it takes effect when the next key is tcb or hermite,
      and not when it is linear (confirmed live).
    - bezier_2d: `in_handle` / `out_handle` as [frames, value] offsets from
      the key; in frames are 0 or negative, out frames 0 or positive.
    Settings not given are kept if the key already has that shape, else 0.

    `pre_behavior` / `post_behavior` (before the first and after the last key,
    per channel): "reset", "constant", "repeat", "oscillate",
    "offset_repeat" or "linear".

    Works by saving the item's motion, editing the file and loading it back
    with LoadMotion, so it selects the item and needs LightWave on this
    machine. Reloading an unchanged motion left the item's parent, motion
    plug-in, limits, controller and pivot alone; channel modifiers and
    expressions were not tested. Values and frames of keys are not changed -
    use lw_set_keyframe for that."""
    if not isinstance(channels, list) or not channels:
        return json.dumps({"error": "channels must be a list, e.g. [\"X\", \"Y\"]"})
    names = [str(c).upper() for c in channels]
    if any(n not in _CURVE_CHANNELS for n in names):
        return json.dumps({"error": _CHANNEL_HELP})
    settings = {k: v for k, v in (("tension", tension), ("continuity", continuity),
                                  ("bias", bias), ("in_tangent", in_tangent),
                                  ("out_tangent", out_tangent), ("in_handle", in_handle),
                                  ("out_handle", out_handle)) if v is not None}
    if shape is None and not settings and pre_behavior is None and post_behavior is None:
        return json.dumps({"error": "nothing to set"})
    if shape is not None and shape not in ("tcb", "linear", "stepped", "hermite", "bezier_2d"):
        return json.dumps({"error": "shape must be tcb, linear, stepped, hermite or bezier_2d"})
    for behavior in (pre_behavior, post_behavior):
        if behavior is not None and behavior not in _CURVE_BEHAVIORS:
            return json.dumps({"error": "behaviors are: %s" % ", ".join(_CURVE_BEHAVIORS)})
    for name in ("tension", "continuity", "bias"):
        if name in settings and not -1.0 <= float(settings[name]) <= 1.0:
            return json.dumps({"error": "%s must be between -1 and 1" % name})
    for name, sign in (("in_handle", -1), ("out_handle", 1)):
        if name in settings:
            handle = settings[name]
            if not isinstance(handle, list) or len(handle) != 2:
                return json.dumps({"error": "%s must be [frames, value]" % name})
            if handle[0] * sign < 0 or (handle[0] == 0 and handle[1] != 0):
                return json.dumps({"error": "%s frames must be %s, and not 0 when the value "
                                            "isn't" % (name, "negative" if sign < 0
                                                       else "positive")})
    item_id, fps, error = _curve_context(item)
    if error:
        return error
    folder = tempfile.mkdtemp(prefix="lwmcp_")
    try:
        text, why = _motion_text(item_id, folder, "before")
        if text is None:
            return json.dumps({"error": why})
        curves = _parse_motion(text)
        lines = text.split("\n")
        changed = 0
        for name in names:
            if name not in curves:
                return json.dumps({"error": "%s has no %s channel" % (item, name)})
            data = curves[name]
            pre, post, behavior_line = data["behaviors"]
            if pre_behavior is not None:
                pre = _CURVE_BEHAVIORS.index(pre_behavior)
            if post_behavior is not None:
                post = _CURVE_BEHAVIORS.index(post_behavior)
            data["behaviors"] = (pre, post, behavior_line)
            lines[behavior_line] = "  Behaviors %d %d" % (pre, post)
            if shape is None and not settings:
                continue
            targets = data["keys"]
            if frames is not None:
                targets = []
                for frame in frames:
                    found = [k for k in data["keys"] if abs(k["time"] * fps - float(frame)) < 1e-3]
                    if not found:
                        return json.dumps({"error": "%s has no key at frame %s" % (name, frame),
                                           "key_frames": [round(k["time"] * fps, 4)
                                                          for k in data["keys"]]})
                    targets.extend(found)
            for key in targets:
                code = key["shape"]
                if shape is not None:
                    code = next(c for c, n in _CURVE_SHAPES.items() if n == shape)
                kind = _CURVE_SHAPES.get(code)
                allowed = _CURVE_SETTINGS.get("hermite" if kind == "bezier" else kind, ())
                unused = sorted(set(settings) - set(allowed))
                if unused:
                    return json.dumps({"error": "%s does not apply to a %s key (%s frame %s)" % (
                        ", ".join(unused), kind, name, round(key["time"] * fps, 4))})
                key["params"] = _curve_key_params(key, code, settings, _curve_unit(name), fps)
                key["shape"] = code
                lines[key["line"]] = "  Key %r %r %d %s" % (
                    key["value"], key["time"], code,
                    " ".join("%r" % v for v in key["params"]))
                changed += 1
        edited = os.path.join(folder, "edited.mot")
        with open(edited, "w", encoding="utf-8", newline="\r\n") as handle:
            handle.write("\n".join(lines))
        _layout().LoadMotion(edited)
        time.sleep(1.2)
        after, why = _motion_text(item_id, folder, "after")
        if after is None:
            return json.dumps({"result": {"sent": "LoadMotion", "verified": False, "note": why}})
        now = _parse_motion(after)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    wrong = _curves_differ(curves, now)
    if wrong:
        return json.dumps({"error": "loaded the motion, but these channels read back "
                                    "differently: %s" % ", ".join(wrong)})
    return json.dumps({"result": {"item": item, "verified": True, "keys_changed": changed,
                                  "channels": {n: _describe_curve(n, now[n], fps)
                                               for n in names}}})


# Mirror, replace, layer names (PLAN.md "Mirroring, replacing and layer names").
# A reflection also turns the item's own X around, which keeps its front and its
# top where the reflection puts them. {axis: {channel: (sign, offset)}}
_MIRRORED = {
    "x": {"X": (-1, 0.0), "H": (-1, 0.0), "B": (-1, 0.0)},
    "y": {"Y": (-1, 0.0), "P": (-1, 0.0), "B": (-1, math.pi)},
    "z": {"Z": (-1, 0.0), "H": (-1, math.pi), "B": (-1, 0.0)},
}


def _mirror_motion(text, axis, flip):
    """A motion file's text reflected across the plane where `axis` is 0, with
    every key and curve setting; `flip` also reverses the X scale."""
    changes = dict(_MIRRORED[axis])
    if flip:
        changes["SX"] = (-1, 0.0)
    lines = text.split("\n")
    for name, data in _parse_motion(text).items():
        if name not in changes:
            continue
        sign, offset = changes[name]
        for key in data["keys"]:
            params = list(key["params"])
            # The settings that are amounts of the channel's value.
            for slot in {"hermite": (3, 4), "bezier": (3, 4),
                         "bezier_2d": (1, 3)}.get(_CURVE_SHAPES.get(key["shape"]), ()):
                params[slot] *= sign
            lines[key["line"]] = "  Key %r %r %d %s" % (
                key["value"] * sign + offset, key["time"], key["shape"],
                " ".join("%r" % value for value in params))
    return "\n".join(lines)


def _object_line(text, item_id):
    """(layer, path) of an object in a scene's text, or None (a null)."""
    for line in text.splitlines():
        match = re.match(r"LoadObjectLayer\s+(\d+)\s+([0-9A-Fa-f]{8})\s+(.+?)\s*$", line)
        if match and match.group(2).upper() == str(item_id).upper():
            return int(match.group(1)), _full_path(match.group(3))
    return None


def _pivot_rotations(text):
    """{item id: [h, p, b]} for the items with a turned pivot."""
    found, current = {}, None
    for line in text.splitlines():
        match = _ITEM_SECTION.match(line)
        if match:
            current = match.group(1).upper()
        elif current and line.startswith("PivotRotation "):
            angles = [float(word) for word in line.split()[1:4]]
            if any(angles):
                found[current] = angles
    return found


def _new_ids(before, known):
    """{id: name} of the names that appeared since `before`, leaving out the
    ids in `known`."""
    after = _scene_items()
    if after is None:
        return {}
    names = _scene_diff(before, after)["created"]
    ids = {_resolve_item_id(name)[0]: name for name in names}
    return {item_id: name for item_id, name in ids.items() if item_id and item_id not in known}


def _family(item, item_id):
    """[(id, name, parent's id)] of the item and all below it, parents first.
    Raises ValueError when names don't lead to one item each."""
    rows = _hierarchy_rows()
    if rows is None:
        raise ValueError("could not read the scene's hierarchy")
    digits = {"OBJECT": "1", "LIGHT": "2", "CAMERA": "3"}
    top = [row["name"] for row in rows if row["name"] == item]
    if not top:
        top = [row["name"] for row in rows if _resolve_item_id(row["name"])[0] == item_id]
    family = [(item_id, top[0] if top else item, None)]
    for parent_id, parent, _ in family:
        for row in rows:
            if row.get("parent") != parent:
                continue
            child_id = _resolve_item_id(row["name"])[0]
            if (not child_id or child_id[0] != digits.get(row.get("type"), child_id[0])
                    or any(child_id == known for known, _, _ in family)):
                raise ValueError("the name %s is used by more than one item; rename one first"
                                 % row["name"])
            family.append((child_id, row["name"], parent_id))
    return family


@mcp.tool()
def lw_mirror_item(item: str, axis: str = "x", flip: bool = True, children: bool = True) -> str:
    """Make a mirrored copy of an object, light or camera: clone it and reflect
    the copy's position, rotation and all its keys and curves. `axis` is the
    direction that is reversed: "x" swaps left and right, "y" up and down, "z"
    front and back. The mirror plane goes through the origin, or for a parented
    item through its parent's. The original stays as it is.

    `flip` reverses the shape too, by a negative X scale, so that the copy is a
    true mirror image (a left hand becomes a right hand). With False the copy
    keeps the original's shape and is only placed and turned in reflection, its
    pivot landing on the mirrored spot: enough for symmetric things. Lights and cameras are never flipped.
    `children` copies everything parented below it as well.

    `copies` in the reply maps each original to its copy. LightWave numbers the
    names, so an original may get a new name too: "arm" becomes "arm (1)" and
    its copy "arm (2)". Motion that doesn't come from keys (targets, IK,
    expressions, motion plug-ins) is copied, not mirrored. Selects items and
    needs LightWave on this machine."""
    axis = str(axis).strip().lower()
    if axis not in _MIRRORED:
        return json.dumps({"error": "axis must be x, y or z"})
    if not _host_is_local():
        return json.dumps({"error": "this edits motion files, which needs LightWave on the same "
                                    "machine as the server"})
    item_id, id_resp = _resolve_item_id(item)
    if item_id is None:
        return json.dumps({"error": "could not resolve item", "detail": id_resp})
    if item_id[0] not in "123":
        return json.dumps({"error": "only objects, lights and cameras can be mirrored"})
    flip = bool(flip) and item_id[0] == "1"
    copies = {}
    folder = tempfile.mkdtemp(prefix="lwmcp_")
    try:
        family = _family(item, item_id)
        if not children:
            family = family[:1]
        scene, why = _scene_text()
        if scene is None:
            return json.dumps({"error": why})
        pivots = _pivot_rotations(scene)
        start = _scene_items()
        # Everything is read before the first clone, which changes names.
        motions = {}
        for number, (old_id, _name, _parent) in enumerate(family):
            motions[old_id], why = _motion_text(old_id, folder, "item_%d" % number)
            if why:
                return json.dumps({"error": why})
        lw = _layout()
        for number, (old_id, name, parent_id) in enumerate(family):
            before = _scene_items()
            lw.SelectItem(old_id)
            time.sleep(0.5)
            lw.Clone(1)
            time.sleep(0.8)
            made = _new_ids(before, [known for known, _, _ in family] + list(copies.values()))
            if len(made) != 1:
                raise ValueError("Clone of %s made %d new items" % (name, len(made)))
            new_id = copies[old_id] = next(iter(made))
            # Below a flipped item everything is reversed with it. Otherwise each
            # child is reflected in its parent, whose own X was reversed.
            is_top = parent_id is None
            mirrored = is_top or not flip
            expected = (_mirror_motion(motions[old_id], axis if is_top else "x", flip and is_top)
                        if mirrored else motions[old_id])
            path = os.path.join(folder, "copy_%d.mot" % number)
            with open(path, "w", encoding="utf-8", newline="\r\n") as handle:
                handle.write(expected)
            lw.SelectItem(new_id)
            time.sleep(0.4)
            if not is_top:
                lw.ParentItem(copies[parent_id])
                time.sleep(0.4)
            if mirrored and old_id.upper() in pivots:
                heading, pitch, bank = pivots[old_id.upper()]
                lw._send_command("PivotRotation", [-heading, pitch, -bank])
                time.sleep(0.3)
            # Last: with Parent in Place on, parenting changes the motion.
            lw.LoadMotion(path)
            time.sleep(1.0)
            now, why = _motion_text(new_id, folder, "check_%d" % number)
            if now is None:
                raise ValueError(why)
            wrong = _curves_differ(_parse_motion(expected), _parse_motion(now))
            if wrong:
                raise ValueError("%s was cloned, but these channels of the copy read back "
                                 "differently: %s" % (name, ", ".join(wrong)))
        names = _new_ids(start, ())
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc), "copies_made": list(copies.values())})
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    result = {"axis": axis, "flipped": flip, "copies": [
        {"original": names.get(old_id, name), "copy": names.get(copies[old_id]),
         "id": copies[old_id]} for old_id, name, _ in family]}
    return json.dumps({"result": result})


@mcp.tool()
def lw_replace_item(item: str, filename: str = None, layer: int = None,
                    null_name: str = None) -> str:
    """Swap an object for another one in place: the item keeps its position,
    keys, parent, children and ID, and gets the new geometry. For example a
    stand-in for the finished model, or a null for an object.

    Give `filename`, an absolute .lwo path, with `layer` when the file has more
    than one (its first otherwise), or `null_name` to turn the object into a null
    of that name. The item is named after the file afterwards, see `name`.

    Surface changes that were not saved to the old object's file are lost, unless
    another item uses that file: save it first with lw_save_object. There is no
    question about it. Needs LightWave on this machine."""
    if (filename is None) == (null_name is None):
        return json.dumps({"error": "give either filename or null_name"})
    if null_name is not None:
        null_name = str(null_name).strip()
        if not null_name:
            return json.dumps({"error": "null_name is empty"})
        if layer is not None:
            return json.dumps({"error": "layer goes with filename"})
    if not _host_is_local():
        return json.dumps({"error": "this checks the result in a saved scene copy, which needs "
                                    "LightWave on the same machine as the server"})
    sizes = {}
    if filename is not None:
        if not _is_abs_path(filename):
            return json.dumps({"error": "filename must be an absolute path"})
        try:
            sizes = lw_mcp_lwo.layer_sizes(_read_bytes(filename))
        except (OSError, ValueError) as exc:
            return json.dumps({"error": "could not read %s: %s" % (filename, exc)})
        # Asked for a layer the file doesn't have, LightWave deletes the item.
        if not sizes:
            return json.dumps({"error": "%s has no layer with points" % filename})
        if layer is None:
            layer = min(sizes)
        elif isinstance(layer, bool) or layer not in sizes:
            return json.dumps({"error": "the file has no layer %s with points; it has %s"
                                        % (layer, ", ".join(map(str, sorted(sizes))))})
    item_id, id_resp = _resolve_item_id(item)
    if item_id is None:
        return json.dumps({"error": "could not resolve item", "detail": id_resp})
    if item_id[0] != "1":
        return json.dumps({"error": "only objects and nulls can be replaced"})
    before = _scene_items()
    try:
        lw = _layout()
        lw.SelectItem(item_id)
        time.sleep(0.5)
        if null_name is not None:
            lw.ReplaceWithNull(null_name)
        else:
            lw.ReplaceObjectLayer(layer, filename)
        time.sleep(1.0)
        text, why = _scene_text()
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    if text is None:
        return json.dumps({"error": "sent, but could not check it: %s" % why})
    now = _object_line(text, item_id)
    is_there = any(match and match.group(1).upper() == item_id.upper()
                   for match in map(_ITEM_SECTION.match, text.splitlines()))
    if filename is None:
        done = is_there and now is None
    else:
        done = (now is not None and now[0] == layer
                and ntpath.basename(now[1]).lower() == ntpath.basename(filename).lower())
    if not done:
        return json.dumps({"error": "the item was not replaced as asked" if is_there
                                    else "the item is gone from the scene",
                           "in_the_scene": now and {"layer": now[0], "filename": now[1]}})
    after = _scene_items()
    name = next((name for name in _scene_diff(before or [], after or [])["created"]
                 if _resolve_item_id(name)[0] == item_id), item)
    result = {"id": item_id, "name": name}
    if filename is not None:
        result.update(filename=filename, layer=layer)
        if len(sizes) > 1:
            result["layers_in_file"] = sorted(sizes)
    return json.dumps({"result": result})


@mcp.tool()
def lw_rename_layer(item: str, name: str, layer: int = None) -> str:
    """Rename a layer of a multi-layer object, the part after the colon in names
    like "robot:arm". `item` is any item from that object file; `layer` is the
    item's own layer unless given. Every item that uses the layer gets the name.

    The name can't have spaces: LightWave keeps only the first word. An object
    with one layer has no layer name to change (lw_rename_item renames nulls,
    lights and cameras). The name lives in the object, so it is only kept once the
    object is saved with lw_save_object. Needs LightWave on this machine."""
    name = str(name or "").strip()
    if not name or re.search(r'[\s":]', name):
        return json.dumps({"error": "name must be one word without quotes or colons, e.g. "
                                    "left_arm: LightWave drops everything after a space"})
    item_id, id_resp = _resolve_item_id(item)
    if item_id is None:
        return json.dumps({"error": "could not resolve item", "detail": id_resp})
    text, why = _scene_text()
    if text is None:
        return json.dumps({"error": why})
    found = _object_line(text, item_id)
    if found is None:
        return json.dumps({"error": "%s is not an object from a file" % item})
    own, path = found
    if not _is_full_path(path):
        path = os.path.join(_content_directory() or "", path)
    try:
        sizes = lw_mcp_lwo.layer_sizes(_read_bytes(path))
    except (OSError, ValueError) as exc:
        return json.dumps({"error": "could not read the object's file: %s" % exc})
    layer = own if layer is None else layer
    if len(sizes) < 2:
        return json.dumps({"error": "%s has one layer, and LightWave only renames layers of "
                                    "objects with several" % ntpath.basename(path)})
    if isinstance(layer, bool) or layer not in sizes:
        return json.dumps({"error": "the object has no layer %s; it has %s"
                                    % (layer, ", ".join(map(str, sorted(sizes))))})
    try:
        lw = _layout()
        lw.SelectItem(item_id)
        time.sleep(0.5)
        lw.RenameLayer(layer, name)
        time.sleep(0.8)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    items = _scene_items()
    if items is None:
        return json.dumps({"error": "sent, but could not read the names back"})
    renamed = [shown for shown in items
               if re.sub(r" \(\d+\)$", "", shown).endswith(":" + name)]
    result = {"layer": layer, "name": name, "items": renamed,
              "note": "save the object with lw_save_object to keep the name"}
    if not renamed:
        if layer == own:
            return json.dumps({"error": "the name did not change", "items": items})
        result["warning"] = "layer %d is not in the scene, so its name can't be checked" % layer
    return json.dumps({"result": result})


# Envelopes on settings (PLAN.md "Envelopes on settings").
_TRANSFORM_CHANNELS = ("Position.", "Rotation.", "Scale.")
# Channel names AddEnvelope accepted, by the kind of item (PLAN.md
# "Envelope channel names").
_KNOWN_ENVELOPES = (
    "on a light Color, Intensity, Range, ConeAngle, EdgeAngle, ShadowColor, ShadowMapAngle, "
    "Quality, VolumetricIntensity, FlareIntensity, FlareDissolve, FlareAngle, RingSize; "
    "on a camera ZoomFactor, FocalDistance, FStop, BlurLength, ShutterOpen, ShutterEfficiency, "
    "RollingShutter, OverSampling, Threshold, EyeSeparation, ConvergencePoint, ConvergenceToeIn; "
    "on an object Dissolve, PolygonSize, ShadowOffset; on any item IK.FKBlending, IK.InitFrame, "
    "IK.SoftMin, IK.SoftMax, IK.GoalStrength, Ctrl.PosItemBlend, Ctrl.RotItemBlend, "
    "Ctrl.ScaleItemBlend")


def _channel_keys(item):
    """({channel name: keys}, None) from the ring, or (None, error reply)."""
    reply = _query("get_channels", item)
    result = reply.get("result")
    if not result or "channels" not in result:
        return None, json.dumps(reply if not result else result)
    return {c["name"]: c["keys"] for c in result["channels"]}, None


def _colour_parts(channel, channels):
    """The .R .G .B channels `channel` stands for, if it names a colour."""
    base = channel[:-2] if channel[-2:] in (".R", ".G", ".B") else channel
    return [base + s for s in (".R", ".G", ".B") if base + s in channels]


def _send_envelope_command(command, item, channel):
    item_id, id_resp = _resolve_item_id(item, bones=True)
    if item_id is None:
        return json.dumps({"error": "could not resolve item", "detail": id_resp})
    lw = _layout()
    lw.SelectItem(item_id)
    time.sleep(0.3)
    lw._send_command(command, [channel])
    time.sleep(0.5)
    return None


@mcp.tool()
def lw_add_envelope(item: str, channel: str) -> str:
    """Give one setting of an object, light or camera an envelope, so it can
    be animated - the "E" button next to the field (AddEnvelope). A colour
    adds its R, G and B together. The new envelope has one key, at frame 0,
    holding the present value; add more with lw_set_envelope_key. A name the
    item does not have adds nothing, which is reported.

    Names confirmed live:
    - light (any type): Color, Intensity, Range, ConeAngle, EdgeAngle,
      ShadowColor, ShadowMapAngle, Quality, VolumetricIntensity,
      FlareIntensity, FlareDissolve, FlareAngle, RingSize
    - camera: ZoomFactor, FocalDistance, FStop, BlurLength, ShutterOpen,
      ShutterEfficiency, RollingShutter, OverSampling, Threshold,
      EyeSeparation, ConvergencePoint, ConvergenceToeIn
    - object: Dissolve, PolygonSize, ShadowOffset, MorphAmount (after lw_set_morph has
      given it a target)
    - any item: IK.FKBlending, IK.InitFrame, IK.SoftMin, IK.SoftMax,
      IK.GoalStrength, Ctrl.PosItemBlend, Ctrl.RotItemBlend,
      Ctrl.ScaleItemBlend"""
    before, error = _channel_keys(item)
    if error:
        return error
    if channel in before or _colour_parts(channel, before):
        return json.dumps({"error": "%s %s already has an envelope" % (item, channel)})
    error = _send_envelope_command("AddEnvelope", item, channel)
    if error:
        return error
    after, error = _channel_keys(item)
    if error:
        return error
    added = {name: keys for name, keys in after.items() if name not in before}
    if not added:
        return json.dumps({"error": "nothing was added: %s has no setting called %s. Names "
                                    "seen to work: %s" % (item, channel, _KNOWN_ENVELOPES)})
    return json.dumps({"result": {"item": item, "added": added}})


@mcp.tool()
def lw_remove_envelope(item: str, channel: str) -> str:
    """Remove the envelope from one setting (RemoveEnvelope), discarding its
    keys; a colour loses R, G and B together. The setting keeps the value it
    had at the current frame, and Layout asks for no confirmation (confirmed
    live). Position, rotation and scale are refused - use lw_delete_key for
    their keys."""
    if channel.startswith(_TRANSFORM_CHANNELS):
        return json.dumps({"error": "%s is a transform channel; delete its keys with "
                                    "lw_delete_key" % channel})
    before, error = _channel_keys(item)
    if error:
        return error
    if channel not in before and not _colour_parts(channel, before):
        return json.dumps({"error": "%s has no envelope on %s" % (item, channel),
                           "channels": sorted(before)})
    error = _send_envelope_command("RemoveEnvelope", item, channel)
    if error:
        return error
    after, error = _channel_keys(item)
    if error:
        return error
    removed = sorted(name for name in before if name not in after)
    if not removed:
        return json.dumps({"error": "the envelope is still there - Layout may be showing a "
                                    "dialog; check it before sending anything else"})
    return json.dumps({"result": {"item": item, "removed": removed}})


def _envelope_targets(item, channel):
    """(channel names to edit, None) or (None, error reply)."""
    if channel.startswith(_TRANSFORM_CHANNELS):
        return None, json.dumps({"error": "%s is a transform channel; use lw_set_keyframe, "
                                          "lw_delete_key or lw_set_curve" % channel})
    channels, error = _channel_keys(item)
    if error:
        return None, error
    if channel in channels:
        return [channel], None
    parts = _colour_parts(channel, channels)
    if parts:
        return parts, None
    return None, json.dumps({"error": "%s has no envelope on %s - add one with "
                                      "lw_add_envelope" % (item, channel),
                             "channels": sorted(channels)})


@mcp.tool()
def lw_set_envelope_key(item: str, channel: str, frame: float,
                        value: Union[float, list], shape: str = None) -> str:
    """Key a setting that has an envelope (lw_add_envelope): change the key at
    `frame`, or add one there. `channel` as lw_get_channels reports it; give a
    colour as "Color" with value [r, g, b] (0-1), or one part as "Color.R".
    Values are in LightWave's internal units: percentages as fractions (100% =
    1.0), distances in metres, angles such as ConeAngle in radians. `shape` is "tcb", "linear" or "stepped" for the
    segment arriving at this key; left out, the key keeps its shape."""
    if shape not in (None, "tcb", "linear", "stepped"):
        return json.dumps({"error": "shape must be tcb, linear or stepped"})
    targets, error = _envelope_targets(item, channel)
    if error:
        return error
    values = value if isinstance(value, list) else [value]
    if len(values) != len(targets):
        return json.dumps({"error": "%s takes %d value%s" % (
            channel, len(targets), "" if len(targets) == 1 else "s (r, g, b)")})
    done = {}
    for name, part in zip(targets, values):
        reply = _query("set_envelope_key", "%s|%s|%s|%s|%s" % (item, name, frame, float(part),
                                                               shape or ""))
        result = reply.get("result")
        if not result or "error" in result:
            return json.dumps({"error": (result or reply).get("error"), "done": done})
        done[name] = {"action": result["action"], "keys": result["keys"]}
    return json.dumps({"result": {"item": item, "frame": frame, "channels": done}})


@mcp.tool()
def lw_delete_envelope_key(item: str, channel: str, frame: float) -> str:
    """Delete the key at `frame` on a setting's envelope; "Color" deletes it
    from R, G and B. Refuses if there is no key there, and won't delete an
    envelope's last key (lw_remove_envelope removes the whole envelope)."""
    targets, error = _envelope_targets(item, channel)
    if error:
        return error
    done = {}
    for name in targets:
        reply = _query("delete_envelope_key", "%s|%s|%s" % (item, name, frame))
        result = reply.get("result")
        if not result or "error" in result:
            return json.dumps({"error": (result or reply).get("error"), "done": done})
        done[name] = {"action": result["action"], "keys": result["keys"]}
    return json.dumps({"result": {"item": item, "frame": frame, "channels": done}})


# Per-item settings (PLAN.md "Per-item settings").
_ITEM_VISIBILITY = {"hidden": 0, "bounding_box": 1, "vertices": 2, "wireframe": 3,
                    "front_face_wireframe": 4, "shaded": 5, "textured": 6, "textured_wire": 7}
# The palette ItemColor takes and itemColor reports. (The scene file numbers
# the same colours differently.)
_ITEM_COLORS = range(1, 15)
_ITEM_SWITCHES = (("active", "ItemActive"), ("locked", "ItemLock"),
                  ("show_children", "ItemShowChildren"), ("show_channels", "ItemShowChannels"))


def _describe_item_state(raw):
    """The ring's reading in the words lw_set_item_state takes."""
    state = {k: v for k, v in raw.items() if k not in ("visibility", "color_index")}
    code = raw.get("visibility")
    if raw.get("kind") == "object":
        state["visibility"] = next((n for n, c in _ITEM_VISIBILITY.items() if c == code), code)
    else:
        state["visibility"] = {0: "hidden", 1: "visible"}.get(code, code)
    # an item on its own custom colour reports a number outside the palette
    index = raw.get("color_index")
    state["color"] = index if index in _ITEM_COLORS else "custom"
    return state


def _read_item_state(item=""):
    """(ring rows, None) or (None, error reply)."""
    reply = _query("get_item_state", item)
    result = reply.get("result")
    if not result or "items" not in result:
        return None, json.dumps(reply if not result else result)
    return result["items"], None


@mcp.tool()
def lw_get_item_state(item: str = None) -> str:
    """Read the per-item settings of one object, light or camera (name or id), or of every
    one: active, locked, visibility, wireframe color (1-14, or "custom") with
    its RGB, icon scale, and whether the Scene Editor shows its children and
    channels."""
    rows, error = _read_item_state(item or "")
    if error:
        return error
    described = [_describe_item_state(row) for row in rows]
    return json.dumps({"result": described[0] if item else described})


@mcp.tool()
def lw_set_item_state(item: str, active: bool = None, locked: bool = None,
                      visibility: str = None, color: int = None, icon_scale: float = None,
                      show_children: bool = None, show_channels: bool = None) -> str:
    """Change settings of one object, light or camera, then read them back.
    This selects the item.

    - active: an inactive item takes no part in rendering (objects are fully
      dissolved, lights have no intensity; no effect on cameras).
    - locked: a locked item can't be clicked in the viewport.
    - visibility: "hidden", or for an object "bounding_box", "vertices",
      "wireframe", "front_face_wireframe", "shaded", "textured" or
      "textured_wire"; for a light or camera "visible".
    - color: wireframe colour. 1 dark blue, 2 dark green, 3 teal, 4 dark red,
      5 purple, 6 brown, 7 grey, 8 blue, 9 green, 10 cyan, 11 red, 12 magenta,
      13 orange, 14 white. 0 is refused: it opens a colour picker. An item's
      default custom colour can't be restored once replaced.
    - icon_scale: size of the item's icon, above 0.
    - show_children / show_channels: the Scene Editor's expand arrows."""
    given = {"active": active, "locked": locked, "show_children": show_children,
             "show_channels": show_channels}
    if all(v is None for v in list(given.values()) + [visibility, color, icon_scale]):
        return json.dumps({"error": "nothing to set"})
    if color is not None and color not in _ITEM_COLORS:
        return json.dumps({"error": "color must be 1 to 14 (0 opens a colour picker)"})
    if icon_scale is not None and not icon_scale > 0:
        return json.dumps({"error": "icon_scale must be above 0"})
    item_id, id_resp = _resolve_item_id(item)
    if item_id is None:
        return json.dumps({"error": "could not resolve item", "detail": id_resp})
    is_object = item_id.startswith("1")
    if visibility is not None:
        names = _ITEM_VISIBILITY if is_object else {"hidden": 0, "visible": 1}
        if visibility not in names:
            return json.dumps({"error": "visibility for %s must be one of: %s"
                                        % (item, ", ".join(names))})

    lw = _layout()
    lw.SelectItem(item_id)
    time.sleep(0.3)
    wanted = {}
    for key, command in _ITEM_SWITCHES:
        if given[key] is not None:
            lw._send_command(command, [1 if given[key] else 0])
            time.sleep(0.2)
            wanted[key] = bool(given[key])
    if visibility is not None:
        lw._send_command("ItemVisibility", [names[visibility]])
        time.sleep(0.2)
        wanted["visibility"] = visibility
    if color is not None:
        lw._send_command("ItemColor", [color])
        time.sleep(0.2)
        wanted["color"] = color
    if icon_scale is not None:
        lw._send_command("ItemIconScale", [float(icon_scale)])
        time.sleep(0.2)
        wanted["icon_scale"] = float(icon_scale)

    rows, error = _read_item_state(item)
    if error:
        return error
    state = _describe_item_state(rows[0])
    wrong = {}
    for key, value in wanted.items():
        got = state.get(key)
        same = (isinstance(got, (int, float)) and abs(got - value) < 1e-4
                if key == "icon_scale" else got == value)
        if not same:
            wrong[key] = {"wanted": value, "read_back": got}
    if wrong:
        return json.dumps({"error": "not everything was applied", "not_applied": wrong,
                           "state": state})
    return json.dumps({"result": {"item": item, "set": sorted(wanted), "state": state}})


_MAX_UNDO_STEPS = 50


# Changes to a surface, which lw_mcp_ring.py makes through the LightWave SDK.
_RING_WRITE_COMMANDS = frozenset({"add_node", "connect_nodes",
                                  "disconnect_nodes", "remove_node", "move_node",
                                  "set_node_input", "import_node_graph",
                                  "set_smoothing"})


def _undo_redo(command, steps):
    if isinstance(steps, bool) or not isinstance(steps, int) or not 1 <= steps <= _MAX_UNDO_STEPS:
        return json.dumps({"error": "steps must be a whole number from 1 to %d"
                                    % _MAX_UNDO_STEPS})
    try:
        lw = _layout()
        for number in range(steps):
            getattr(lw, command)()
            if number < steps - 1:
                time.sleep(0.3)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    time.sleep(1.0)
    result = {"sent": "%s x%d" % (command, steps)}
    if "result" in _query("ping", timeout=3.0):
        result["ring_alive"] = True
    else:
        result["ring_alive"] = False
        result["warning"] = ("the read path stopped answering after this. Layout's undo "
                             "removed the connector's ring plug-in (it undoes the ring "
                             "being added when there is nothing else to undo). Re-add "
                             "'LW MCP Ring4' under Master Plugins and tick it On.")
    return json.dumps({"result": result})


@mcp.tool()
def lw_undo(steps: int = 1) -> str:
    """Undo the last `steps` (1-50) changes in Layout (Undo, sent once per
    step). Layout's own undo stack, so it also undoes edits made by hand,
    and its depth can't be read.

    Confirmed live: undoing a move (lw_offset_item) put the position back,
    and lw_redo brought it back. Item creation (lw_create_null) and
    deletion (lw_delete_item) are NOT on the stack when sent through the
    Command Port: Undo skips them and goes on to the next older step.
    DANGER: with nothing undoable left it undoes the connector's own ring
    being added as a Master Plugin, which switches the read path off
    (seen twice). The result therefore includes `ring_alive` from a ping
    after the undo, and a warning to re-add 'LW MCP Ring4' when it is
    gone. Use one step at a time and read the scene after each.

    WHAT IS ON THE STACK (live trials, an unrelated move under each, one
    Undo, then read back): only moves and keyframes (lw_offset_item,
    lw_set_keyframe) are undone. NOT undone - Undo skips them and takes the
    older step instead: light, camera and object properties and flags,
    scene timing, render options and globals, parenting, rename, clone,
    channel limits, pivot, plug-in apply, bone add/strength/flag/mode,
    compositing image slots, surfaces, node graphs (a light's too), and keys
    of node inputs and item settings. To take one of these back, set the old
    value again. Not judged (no visible change to compare): backdrop colour,
    selection, camera diaphragm."""
    return _undo_redo("Undo", steps)


@mcp.tool()
def lw_redo(steps: int = 1) -> str:
    """Redo the last `steps` (1-50) undone changes (Redo, sent once per
    step). Confirmed live straight after an undo of a move. Any new change
    clears the redo stack. Reports `ring_alive` like lw_undo."""
    return _undo_redo("Redo", steps)


_ALERT_LEVELS = {"high": 0, "medium": 1, "low": 2}


@mcp.tool()
def lw_set_dialog_handling(alert_level: str = None, auto_confirm: bool = None) -> str:
    """Control which dialogs LightWave pops up, so a command doesn't leave
    Layout blocked on a click. Wraps AlertLevel and AutoConfirm; either
    can be given on its own.

    `alert_level` is "high", "medium" or "low" - the Alert Level dropdown
    on Edit > Preferences > Display (sent as 0/1/2, matched against Cmd
    History). Confirmed live: at "low" an error such as "This option does
    not apply to the current light type" is shown as a red message in the
    status bar instead of a blocking dialog (seen again for "This option
    only applies when one or more polygon edge options are turned on" and
    "Unknown command"); at "high" and "medium" it is a dialog that blocks
    Layout until clicked. "low" did NOT stop the "Change Content
    Directory?" question.

    `auto_confirm=True` (AutoConfirm 1) did stop that question - and it
    answers Yes for you: loading a scene from another folder then also
    moves the Content Directory there. Confirmed live; use
    lw_set_content_directory afterwards to put it back.

    Neither setting can be read back, and both are Preferences, so they
    stay until set again. Layout's default here is "medium" with
    auto-confirm off."""
    if alert_level is None and auto_confirm is None:
        return json.dumps({"error": "nothing to set"})
    if alert_level is not None and str(alert_level).lower() not in _ALERT_LEVELS:
        return json.dumps({"error": "alert_level must be high, medium or low"})
    try:
        lw = _layout()
        sent = []
        if alert_level is not None:
            value = _ALERT_LEVELS[str(alert_level).lower()]
            lw.AlertLevel(value)
            sent.append("AlertLevel %d" % value)
            time.sleep(0.3)
        if auto_confirm is not None:
            lw.AutoConfirm(1 if auto_confirm else 0)
            sent.append("AutoConfirm %d" % (1 if auto_confirm else 0))
        return json.dumps({"result": "sent " + ", ".join(sent)})
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})


@mcp.tool()
def lw_set_content_directory(path: str) -> str:
    """Set LightWave's Content Directory (ROADMAP3.md item 1). Wraps the
    native ContentDirectory(dirname) command - path must be an absolute
    directory LightWave's process can read.

    Confirmed live: this closes a real, previously-documented limitation
    (ROADMAP2.md item 3) - loading a scene from a path outside the
    configured Content Directory used to pop a blocking "Change Content
    Directory?" dialog that a one-way command couldn't dismiss (the only
    workaround was asking a human to click "No" every time). Calling
    this with the target path BEFORE lw_load_scene/lw_load_object
    eliminates the dialog entirely - confirmed by reloading the exact
    scene/path combination that previously triggered it and getting a
    silent, successful load instead, verified via lw_get_scene_info
    showing every item intact afterward. Call this once per session
    before loading from a path outside whatever Content Directory
    LightWave started with.

    See lw_set_content_type_directory for the per-content-type sub-path
    counterpart (Objects/Scenes/Images/etc.). CreateContentPath/
    RecentContentDirs also exist in the command list but weren't wrapped
    here - both look like one-shot UI actions (opening a dialog/menu)
    rather than pure setters."""
    try:
        _layout().ContentDirectory(path)
        return json.dumps({"result": "sent ContentDirectory %s" % path})
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})


@mcp.tool()
def lw_get_content_directories() -> str:
    """Read LightWave's content directories (Preferences > Paths) via
    the SDK's Directory Info global - the folder LightWave looks in
    first for each kind of file, by LightWave's internal names (e.g.
    "VertCache", "ColorTables", "Output" for the Output Directory, plus
    "Content", "Temp", "Plugins" and others). A value may be relative
    to the Content Directory, or null if unset.

    If LightWave crashed while a settings tool was reloading the scene, it
    starts with "Content" on a temporary folder; this puts it back and says so
    in `note`."""
    mended = _mend_content_directory()
    answer = _query("get_content_directories")
    if mended:
        answer = dict(answer, note="the Content Directory was still on the temporary folder of an "
                                   "interrupted scene reload; it was put back to %s" % mended)
    return json.dumps(answer)


# ContentTypeDirectory type names, all confirmed live by setting a test
# folder and reading it back (lw_get_content_directories), then restoring.
# Most match the Preferences > Paths labels; four labels differ from the
# internal name and are translated.
_CONTENT_TYPES = ("Scenes", "Objects", "Images", "Envelopes", "Motions", "Previews",
                  "Surfaces", "Nodes", "Shaders", "Dynamics", "Rigs", "Sounds", "Lights",
                  "Radiosity", "ColorTables", "VertCache", "GridCache", "Backup")
_CONTENT_TYPE_LABELS = {"Color Tables": "ColorTables", "Vertex Cache": "VertCache",
                        "Vert Cache": "VertCache", "Grid Cache": "GridCache",
                        "Backup Directory": "Backup"}
# Paths-tab entries refused before sending: LightWave silently ignores the
# command for these - except Image Cache, which pops a modal dialog that
# blocks Layout until someone clicks it (and only then applies).
_UNSETTABLE_CONTENT_TYPES = {
    "Output": "Output Directory", "Output Directory": "Output Directory",
    "Renders": "Output Directory",
    "Image Cache": "Image Cache (setting it pops a modal dialog)",
    "ImageCache": "Image Cache (setting it pops a modal dialog)",
    "Animations": "Animations", "Hierarchies": "Hierarchies (it follows Scenes)",
}


@mcp.tool()
def lw_set_content_type_directory(content_type: str, dirname: str) -> str:
    """Set one Preferences > Paths folder - where LightWave looks first
    for a kind of file. Wraps ContentTypeDirectory(type, dirname).

    `content_type` is one of: Scenes, Objects, Images, Envelopes,
    Motions, Previews, Surfaces, Nodes, Shaders, Dynamics, Rigs, Sounds,
    Lights, Radiosity, ColorTables, VertCache, GridCache, Backup - the
    panel labels "Color Tables", "Vertex Cache", "Grid Cache" and
    "Backup Directory" are accepted too and translated. All 18 confirmed
    live: set to a test folder, read back, restored. `dirname` may be
    absolute or relative to the Content Directory; Paths only take
    effect with "Use Custom Paths" ticked in that tab.

    Refused, confirmed live: Output Directory, Animations and
    Hierarchies (which follows Scenes) - the command silently ignores
    them - and Image Cache, where setting it (via ImageCacheDirectory or
    ContentTypeDirectory ImageCache) pops a modal dialog that blocks
    Layout until someone clicks it. These have to be set in the Paths
    tab by hand.

    After sending, reads the folder back (lw_get_content_directories)
    and returns it as `now`; a folder that reads back differently is an
    error. Changing a folder by hand in the Paths tab logs no command."""
    name = _CONTENT_TYPE_LABELS.get(content_type, content_type)
    if name in _UNSETTABLE_CONTENT_TYPES:
        return json.dumps({"error": "%s can't be set by command; set it in "
                                    "Preferences > Paths by hand"
                                    % _UNSETTABLE_CONTENT_TYPES[name]})
    if name not in _CONTENT_TYPES:
        return json.dumps({"error": "unknown content type %r (settable: %s)"
                                    % (content_type, ", ".join(_CONTENT_TYPES))})
    if (not isinstance(dirname, str) or not dirname.strip()
            or any(char in dirname for char in '"\r\n')):
        return json.dumps({"error": "dirname must be a folder path, without quotes or line "
                                    "breaks"})
    try:
        _layout()._send_command("ContentTypeDirectory", [name, _quoted_folder(dirname)])
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    time.sleep(0.3)
    state = _query("get_content_directories")
    directories = state.get("result", {}).get("directories")
    if not isinstance(directories, dict):
        return json.dumps({"sent": "ContentTypeDirectory %s %s" % (name, dirname),
                           "read_back_error": state})
    now = directories.get(name)
    if not now or not _same_path(now, dirname):
        return json.dumps({"error": "%s did not take the folder: it reads %r" % (name, now),
                           "content_type": name, "now": now})
    return json.dumps({"sent": "ContentTypeDirectory %s %s" % (name, dirname),
                       "content_type": name, "now": now})


def _quoted_folder(dirname):
    """A folder as ContentTypeDirectory takes it after the type name. LightWave
    splits the command at spaces, so one with spaces goes in quotes, where a
    final backslash would escape the closing quote unless it is doubled."""
    if " " not in dirname:
        return dirname
    trailing = len(dirname) - len(dirname.rstrip("\\"))
    return '"%s%s"' % (dirname, "\\" * trailing)


def _triple(value, low=None, high=None):
    """[a, b, c] of finite numbers within the limits, or None."""
    if (not isinstance(value, (list, tuple)) or len(value) != 3
            or not all(_is_number(v) and math.isfinite(v) for v in value)):
        return None
    if any((low is not None and v < low) or (high is not None and v > high) for v in value):
        return None
    return [float(v) for v in value]


@mcp.tool()
def lw_create_object(filename: str, kind: str = "box", size: Union[float, list] = 1.0,
                     sides: int = 24, color: list = None, points: list = None,
                     polygons: list = None) -> str:
    """Make a new object and load it into the scene. It is written to
    `filename` (an absolute .lwo path that doesn't exist yet; the scene keeps
    using that file, so choose somewhere permanent).

    `kind` is box, plane (flat, facing up), sphere, cylinder, cone, all centred
    on the object's origin, or mesh. `size` is metres: one number, or
    [width, height, depth] (a plane ignores the height). `sides` sets how round
    a sphere, cylinder or cone is. `color` is [r, g, b] from 0 to 1.

    For mesh give `points` [[x, y, z], ...] (Y up) and `polygons`
    [[0, 1, 2], ...] as indexes into points. A polygon is visible from the side
    where its points run clockwise.

    The surface is named after the file (for lw_set_surface and the node
    tools). Move it with lw_set_keyframe, check it with lw_get_bounds and
    lw_snapshot. Needs LightWave on this machine."""
    if not _host_is_local():
        return json.dumps({"error": "this writes a file for LightWave to load, which needs "
                                    "LightWave on the same machine as the server"})
    error = _file_target_error(filename, False)
    if error:
        return json.dumps({"error": error.replace(" (pass overwrite=True to replace it)", "")})
    if not filename.lower().endswith(".lwo"):
        return json.dumps({"error": "filename must end in .lwo"})
    if color is not None and _triple(color, 0, 1) is None:
        return json.dumps({"error": "color must be [r, g, b], each from 0 to 1"})
    kind = str(kind).strip().lower()
    if kind == "mesh":
        if (not isinstance(points, list) or not points
                or any(_triple(point) is None for point in points)):
            return json.dumps({"error": "a mesh needs points, a list of [x, y, z]"})
        if not isinstance(polygons, list) or not polygons or not all(
                isinstance(polygon, list) and 3 <= len(polygon) <= 1023
                and all(isinstance(n, int) and not isinstance(n, bool) and 0 <= n < len(points)
                        for n in polygon)
                and len(set(polygon)) == len(polygon)
                for polygon in polygons):
            return json.dumps({"error": "each polygon must be a list of 3 to 1023 different "
                                        "indexes into points"})
    elif kind in lw_mcp_lwo.SHAPES:
        if points is not None or polygons is not None:
            return json.dumps({"error": "points and polygons are for kind mesh"})
        extent = _triple([size] * 3 if _is_number(size) else size, 0)
        needed = (0, 2) if kind == "plane" else (0, 1, 2)
        if extent is None or any(extent[i] <= 0 for i in needed):
            return json.dumps({"error": "size must be a positive number or [width, height, depth]"})
        if isinstance(sides, bool) or not isinstance(sides, int) or not 3 <= sides <= 256:
            return json.dumps({"error": "sides must be a whole number from 3 to 256"})
        points, polygons = lw_mcp_lwo.shape(kind, extent, sides)
    else:
        return json.dumps({"error": "kind must be one of: %s, mesh"
                                    % ", ".join(lw_mcp_lwo.SHAPES)})
    surface = os.path.splitext(os.path.basename(filename))[0]
    data = lw_mcp_lwo.build(points, polygons, surface, color,
                            lw_mcp_lwo.SMOOTHING.get(kind, 0.0))
    try:
        with open(filename, "xb") as handle:
            handle.write(data)
    except OSError as exc:
        return json.dumps({"error": "could not write the object: %s" % exc})
    before = _scene_items()
    try:
        _layout().LoadObject(filename)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc), "file_written": filename})
    time.sleep(1.0)
    after = _scene_items()
    result = {"filename": filename, "surface": surface, "points": len(points),
              "polygons": len(polygons)}
    if before is None or after is None:
        result["warning"] = "loaded, but could not read the scene back"
        return json.dumps({"result": result})
    result.update(_scene_diff(before, after))
    if not result.get("created"):
        return json.dumps({"error": "the file was written but no item appeared - a dialog may "
                                    "be open in Layout", "file_written": filename})
    return json.dumps({"result": result})


@mcp.tool()
def lw_load_object(filename: str) -> str:
    """Load a real mesh object (.lwo file) into the current LightWave
    scene - ROADMAP2.md item 2, closing this connector's biggest
    remaining capability gap (previously only Nulls could be created
    directly in Layout; real geometry needed a separate Modeler
    round-trip). Wraps the native LoadObject(filename) command -
    filename must be an absolute path LightWave's process can read
    (this is a one-way fire-and-forget send like every other write
    here, so there is no confirmation the file was found or loaded
    successfully beyond checking lw_get_scene_info afterward)."""
    try:
        _layout().LoadObject(filename)
        return json.dumps({"result": "sent LoadObject %s" % filename})
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})


@mcp.tool()
def lw_save_scene_as(filename: str) -> str:
    """Save the current scene to a file - ROADMAP2.md item 3. Wraps
    SaveSceneAs(filename), not the bare SaveScene() (which takes no
    arguments and saves to the scene's already-known filename - not
    useful for a fresh unnamed scene, which is what every scene in this
    connector's testing has been so far). filename must be an absolute
    path LightWave's process can write to. Confirmed live: the saved
    file reflects real scene state (correct item names and
    numeric IDs), not a stub."""
    try:
        _layout().SaveSceneAs(filename)
        return json.dumps({"result": "sent SaveSceneAs %s" % filename})
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})


def _folder_for_scene(filename, found, change):
    """(Content Directory to load the scene with, None) or (None, reason). LightWave asks
    in a window about files it can't find and about a scene outside its Content Directory,
    so whatever would lead there is refused. The folder is always the one LightWave switches
    to by itself (lw_mcp_scenefile.project_of)."""
    project = lw_mcp_scenefile.project_of(filename)
    lost, relative = lw_mcp_scenefile.missing_in(found, project)
    if not relative:
        return (None, "files are missing: %s" % "; ".join(lost[:20])) if lost else (project, None)
    content = _content_directory()
    if lost:
        for folder in lw_mcp_scenefile.folders(filename, content):
            if not lw_mcp_scenefile.missing_in(found, folder)[0]:
                return None, ("the scene's files are relative to %s, but LightWave makes %s its "
                              "Content Directory when it loads this scene, and would not find "
                              "them. It works from a folder named Scenes in %s"
                              % (folder, project, folder))
        return None, "files are missing. With %s as the Content Directory: %s" % (
            project, "; ".join(lost[:20]))
    if change or (content and _same_path(project, content)):
        return project, None
    return None, ("the scene's files are relative to %s, but the Content Directory is %s. "
                  "Give change_content_directory=True to switch to it; it stays switched"
                  % (project, content))


@mcp.tool()
def lw_load_scene(filename: str, change_content_directory: bool = False,
                  attended: bool = False, timeout_seconds: float = 60) -> str:
    """Load a scene file in place of the open one, whose unsaved changes are lost, and
    wait until it is there. `filename` is an absolute path.

    The scene's objects and their pictures are looked for first: when one is missing
    nothing is loaded and the answer lists it, because LightWave would stop at a window
    that a command can't close. Files named relative to a project folder need that folder
    as the Content Directory. If it is another one now, the answer names it, and
    change_content_directory=True switches to it for good. Otherwise the Content
    Directory stays as it is.

    A scene saves its own output settings, so check lw_get_scene_output before rendering.

    attended=True checks nothing and leaves LightWave's questions to a person at the
    screen: for scenes older than LightWave 2019, which it asks about, or with files
    that are gone. LightWave also asks about unsaved changes in the open scene first.
    The Content Directory is the scene's project for the load. It is put
    back unless the scene's files are relative to it; the answer then says so. Advise No
    when LightWave offers a safe copy of an older scene: after Yes it opened the copy, which
    `loaded` then names, but crashed soon after (tried once)."""
    if not _host_is_local():
        try:
            _layout().LoadScene(filename)
            return json.dumps({"result": "sent LoadScene %s" % filename})
        except Exception as exc:  # noqa: BLE001
            return json.dumps({"error": str(exc)})
    text, found, why = _read_scene_file(filename)
    if attended and filename and os.path.isfile(filename):
        lw = _layout()
        # Switched here, not by LightWave, which would move the other folder settings too.
        before = (_query("get_scene_info", timeout=3.0).get("result") or {}).get("filename")
        content, project = _content_directory(), lw_mcp_scenefile.project_of(filename)
        moved = content is not None and not _same_path(content, project)
        if moved:
            lw.ContentDirectory(project)
            time.sleep(0.8)
        now = {"content_directory": "switched to %s, was %s" % (project, content)} if moved else {}
        lw.LoadScene(filename)
        end = time.monotonic() + timeout_seconds
        while True:
            time.sleep(1.0)
            # It has its name before its items, and may still ask about them. The ring is left
            # alone meanwhile: a safe copy is made by a Python plug-in too.
            waiting = any(title in ("Loading Scene", "Save and Load Options")
                          or title in _LOAD_QUESTIONS for title in lw_mcp_fx.window_titles() or [])
            info = {} if waiting else _query("get_scene_info", timeout=3.0).get("result") or {}
            opened = info.get("filename") or ""
            if (not waiting and os.path.isfile(opened) and not _same_path(opened, before or "")
                    and not _same_path(opened, filename)):
                return json.dumps({"result": {
                    "loaded": opened, "items": info.get("items"),
                    "content_directory": _content_directory(),
                    "warning": "LightWave opened this file instead, probably the safe copy it "
                               "offers to make of an older scene. The Content Directory was %s"
                               % content}})
            if not waiting and _same_path(info.get("filename") or "", filename):
                if moved and not why and not lw_mcp_scenefile.missing_in(found, project)[1]:
                    lw.ContentDirectory(content)
                    time.sleep(0.8)
                    now = {}
                return json.dumps({"result": {"loaded": filename, "items": info.get("items"), **now}})
            if time.monotonic() > end:
                return json.dumps({"error": "not loaded after %d seconds; a window may be waiting "
                                            "in LightWave" % timeout_seconds, **now})
    if why:
        return json.dumps({"error": why})
    if lw_mcp_scenefile.version(text) < 8:
        return json.dumps({"error": "this scene is from an older LightWave, and LightWave asks in a "
                                    "window whether to convert it. Use attended=True with someone at "
                                    "the screen; No there loads it as it is"})
    folder, why = _folder_for_scene(filename, found, change_content_directory)
    if why:
        return json.dumps({"error": "nothing was loaded: " + why})
    relative = lw_mcp_scenefile.missing_in(found, folder)[1]
    failure = _load_edited_scene(filename, folder, relative, timeout_seconds)
    if failure:
        return json.dumps({"error": failure})
    result = {"loaded": filename, "items": _scene_items()}
    if len(result["items"] or []) != len(found):
        result["warning"] = "the scene file has %d items" % len(found)
    return json.dumps({"result": result})


@mcp.tool()
def lw_list_surfaces() -> str:
    """The surfaces of every object in the scene, for the tools that take a `surface`.
    Read from the object files, so a surface added or renamed since the object was last
    saved shows as it was; an object that was never saved is not listed. `also_in` marks
    a name that several files use: the surface tools can't tell those apart."""
    text, why = _scene_text()
    if text is None:
        return json.dumps({"error": why})
    scene = (_query("get_scene_info").get("result") or {}).get("filename") or ""
    content = _content_directory()
    rows, users = [], {}
    for item_id, name in lw_mcp_snapshot.object_files(text):
        path = lw_mcp_scenefile.find(name, scene, content)
        row = {"id": item_id, "file": name}
        try:
            row["surfaces"] = lw_mcp_lwo.surface_names(_read_bytes(path)) if path else None
        except (OSError, ValueError, struct.error) as exc:
            row["surfaces"], row["note"] = None, "could not read it: %s" % exc
        if path is None:
            row["note"] = "file not found"
        for surface in row["surfaces"] or []:
            users.setdefault(surface, []).append(name)
        rows.append(row)
    shared = {surface: files for surface, files in users.items() if len(files) > 1}
    return json.dumps({"result": dict({"objects": rows}, **({"also_in": shared} if shared else {}))})


def _read_scene_file(filename):
    """(text, items, None) of a scene file, or (None, None, reason)."""
    if not _host_is_local():
        return None, None, "this reads the scene file, which needs LightWave on the same machine as the server"
    if not filename or not _is_abs_path(filename):
        return None, None, "filename must be an absolute path"
    try:
        with open(filename, encoding="utf-8", errors="replace") as handle:
            text = handle.read()
    except OSError as exc:
        return None, None, "could not read %s: %s" % (filename, exc)
    if not lw_mcp_scenefile.readable(text):
        return None, None, "not a LightWave scene of version 6 or later: %s" % filename
    return text, lw_mcp_scenefile.items(text), None


@mcp.tool()
def lw_get_scene_file_items(filename: str) -> str:
    """List what is in a scene file on disk without opening it: every object,
    light and camera with id, name, kind, layer, parent and bone count, plus
    `missing`: object files and their pictures that LightWave would not find.
    Use it before lw_load_from_scene. Objects are named after their file, so
    layers of one object share a name; tell them apart by id. LightWave isn't
    involved, except for its Content Directory."""
    _text, found, error = _read_scene_file(filename)
    if error:
        return json.dumps({"error": error})
    names = {item["id"]: item["name"] for item in found}
    rows = []
    for item in found:
        row = {"id": item["id"], "name": item["name"], "kind": item["kind"]}
        if item["layer"]:
            row["layer"] = item["layer"]
        if item["parent"]:
            row["parent"] = "%s %s" % (item["parent"], names.get(item["parent"], "?"))
        if item["bones"]:
            row["bones"] = item["bones"]
        rows.append(row)
    return json.dumps({"result": {
        "items": rows, "missing": lw_mcp_scenefile.missing(found, filename, _content_directory())}})


def _wanted_items(found, items, kinds):
    """(ids asked for, None) or (None, reason)."""
    if items is None and kinds is None:
        return {item["id"] for item in found}, None
    kinds = [str(kind).lower().rstrip("s") for kind in ([kinds] if isinstance(kinds, str) else kinds or [])]
    unknown = [kind for kind in kinds if kind not in lw_mcp_scenefile.KINDS]
    if unknown:
        return None, "kinds are objects, lights and cameras, not %s" % ", ".join(unknown)
    wanted = {item["id"] for item in found if item["kind"] in kinds}
    for name in [items] if isinstance(items, str) else items or []:
        same = [item for item in found if name in (item["id"], item["name"])]
        if not same:
            return None, "no item named %s in that scene" % name
        if len(same) > 1:
            return None, "%d items are named %s; give an id: %s" % (
                len(same), name, ", ".join(item["id"] for item in same[:20]))
        wanted.add(same[0]["id"])
    return (wanted, None) if wanted else (None, "nothing to load: the scene has none of those")


# Windows LightWave opens while loading, and the answer that carries on. AutoConfirm must be
# off: it says Yes to the second one, which then asks for a folder.
_LOAD_QUESTIONS = {"File Not Found": "No to All (the item then becomes an empty stand-in)",
                   "Load Older Scene Version": "No (Yes copies the scene and its files to another folder)",
                   "Browse For Folder": "Cancel"}


def _wait_for_items(before, count, timeout, attended):
    """Wait until `count` items more than `before` are in the scene; a reason if not.
    With `attended`, questions are left for the person at the screen."""
    end = time.monotonic() + timeout
    while True:
        question = next((title for title in lw_mcp_fx.window_titles() if title in _LOAD_QUESTIONS), None)
        if question and (not attended or time.monotonic() > end):
            return ("LightWave is waiting in its %s window. Click %s there. The items are then added, but "
                    "ones that were not asked for are not removed" % (question, _LOAD_QUESTIONS[question]))
        rows = None if question else _hierarchy_rows()
        if rows is not None and len(rows) >= before + count:
            return None
        if time.monotonic() > end:
            return "the items had not all appeared after %d seconds" % timeout
        time.sleep(0.5)


@mcp.tool()
def lw_load_from_scene(filename: str, items: list = None, kinds: list = None,
                       attended: bool = False, timeout_seconds: float = 60) -> str:
    """Add items from another scene file to the open scene, with their motion,
    surfaces, bones and settings (LoadElementsFromScene). The open scene's own
    items, frame range, render settings and backdrop stay as they are, and so
    does the Content Directory.

    `items`: names or ids from lw_get_scene_file_items. `kinds`: any of
    objects, lights, cameras. Neither: everything. An item always comes with
    its children and its parents (`brought_along`), so it keeps its place.
    Links to items that stay behind, such as a camera's target, are removed and
    listed in `lost_links`.

    LightWave stops and asks about two things, so this refuses them unless
    `attended` is true, meaning someone is at the screen to click within
    `timeout_seconds`. A scene in an older format (seen with 2015 and before): click No in "Load
    Older Scene Version". A file that is neither in the Content Directory nor in
    that scene's own project (they are listed): click No to All.
    Picking items that use files loads the whole scene and deletes the rest
    again, so that takes as long as the whole scene."""
    text, found, error = _read_scene_file(filename)
    if error:
        return json.dumps({"error": error})
    wanted, error = _wanted_items(found, items, kinds)
    if error:
        return json.dumps({"error": error})
    keep = lw_mcp_scenefile.family(found, wanted)
    whole = len(keep) == len(found)
    trim = not whole and not lw_mcp_scenefile.needs_files(text, found, keep)
    loading = [item for item in found if item["id"] in keep] if trim else found
    lost = lw_mcp_scenefile.missing(loading, filename, _content_directory())
    if lost and not attended:
        return json.dumps({"error": "nothing was loaded: LightWave would stop and ask for files it can't "
                                    "find. With someone there to click No to All, pass attended=true",
                           "missing": lost[:50], "missing_count": len(lost)})
    if lw_mcp_scenefile.version(text) < 8 and not attended:
        return json.dumps({"error": "nothing was loaded: this scene is from an older LightWave, so Layout "
                                    "would stop and ask about a safe copy. With someone there to click No, "
                                    "pass attended=true"})
    text_before, reason = _scene_text()
    if text_before is None:
        return json.dumps({"error": reason})
    old = lw_mcp_scenefile.items(text_before)
    folder = tempfile.mkdtemp(prefix="lwmcp_items_") if trim else None
    try:
        source = os.path.normpath(filename)
        if trim:
            # LightWave looks through the folder above the scene's, so not straight in Temp
            source = os.path.join(folder, "project", "Scenes", "items.lws")
            os.makedirs(os.path.dirname(source))
            with open(source, "w", encoding="utf-8", newline="\n") as handle:
                handle.write(lw_mcp_scenefile.trimmed(text, found, keep))
        numbers = {lw_mcp_scenefile.KINDS[item["kind"]] for item in loading}
        _layout()._send_command("LoadElementsFromScene", [sum(numbers), source])
        time.sleep(0.5)
        error = _wait_for_items(len(old), len(loading), timeout_seconds, attended)
        if error:
            return json.dumps({"error": error})
        text_after, reason = _scene_text()
        if text_after is None:
            return json.dumps({"error": "loaded, but the scene could not be read back: %s" % reason})
        known = {item["id"] for item in old}
        new = [item for item in lw_mcp_scenefile.items(text_after) if item["id"] not in known]
        pairs = []       # LightWave lists new items of a kind in the file's order
        for kind in lw_mcp_scenefile.KINDS:
            pairs += zip([item for item in loading if item["kind"] == kind],
                         [item for item in new if item["kind"] == kind])
        if len(pairs) != len(loading) or len(new) != len(loading) \
                or any((a["name"], a["layer"]) != (b["name"], b["layer"]) for a, b in pairs):
            return json.dumps({"error": "the items were added, but could not all be matched with the file "
                                        "(files that were not found leave stand-ins)%s"
                                        % ("" if trim or whole else ", so the ones not asked for were not "
                                           "removed again"), "added": [item["name"] for item in new]})
        spare = {b["id"] for a, b in pairs if a["id"] not in keep}
        if spare:
            for kind in lw_mcp_scenefile.KINDS:     # one kind at a time; children go with their parent
                top = [item["id"] for item in new if item["id"] in spare and item["kind"] == kind
                       and item["parent"] not in spare]
                if top:
                    _delete_together(top)
            left = {item["id"] for item in lw_mcp_scenefile.items(_scene_text()[0] or text_after)}
            kept = {b["id"] for a, b in pairs if a["id"] in keep}
            if not (kept | known) <= left or spare & left:
                return json.dumps({"error": "removing the items that were not asked for went wrong; compare "
                                            "the scene with lw_get_hierarchy", "still_there": len(spare & left),
                                   "lost": len((kept | known) - left)})
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    finally:
        if folder:
            shutil.rmtree(folder, ignore_errors=True)
    result = {"loaded": [{"id": b["id"], "name": b["name"], "kind": b["kind"]}
                         for a, b in pairs if a["id"] in keep],
              "brought_along": [item["name"] for item in found if item["id"] in keep - wanted],
              "lost_links": lw_mcp_scenefile.lost_links(found, keep)}
    rates = [lw_mcp_scenefile.frames_per_second(part) for part in (text, text_before)]
    if None not in rates and rates[0] != rates[1]:
        result["warning"] = ("that scene runs at %g frames per second, this one at %g: motion keeps its "
                             "speed, so its keys can fall between frames" % tuple(rates))
    return json.dumps({"result": result})


def _delete_together(ids):
    """Delete several items of one kind (and their children) in one step."""
    def action(lw):
        lw.SelectItem(ids[0])
        for item_id in ids[1:]:
            lw.AddToSelection(item_id)
        time.sleep(0.6)
        lw.ClearSelected()
        time.sleep(1.5)
    _run_confirmed(True, action)


def _scene_audio():
    """(path as the scene has it or None, start time, frames per second, None), or
    (None, None, None, reason)."""
    text, reason = _scene_text()
    if text is None:
        return None, None, None, reason
    path = re.search(r"^LoadAudio\s+(.+?)\s*$", text, re.M)
    start = re.search(r"^AudioStartTime\s+(\S+)", text, re.M)
    return (path.group(1).strip('"') if path else None, float(start.group(1)) if start else 0.0,
            lw_mcp_scenefile.frames_per_second(text) or 30.0, None)


def _audio_file(path):
    """The full path of the sound a scene names."""
    if _is_full_path(path):
        return _full_path(path)
    content = _content_directory()
    return os.path.join(content, path) if content else path


def _preview_sound(first, last, step):
    """(WAV of the scene's sound for these frames or None, what to report about it)."""
    path, start, fps, reason = _scene_audio()
    if reason:
        return None, {"warning": "the scene's sound could not be read: %s" % reason}
    if path is None:
        return None, None
    try:
        full = _audio_file(path)
        wave = lw_mcp_audio.excerpt(full, lw_mcp_audio.wav_info(full), first / fps - start,
                                    (last - first + step) / fps)
    except (OSError, ValueError, struct.error) as exc:
        return None, {"file": path, "warning": "left out, the file could not be read: %s" % exc}
    if wave is None:
        return None, {"file": path, "warning": "left out, it is silent for these frames: the sound is "
                                               "over or has not started"}
    return wave, {"file": path}


@mcp.tool()
def lw_load_audio(filename: str) -> str:
    """Put a sound on the scene's timeline (LoadAudio), replacing the one there.
    A scene holds one sound; it starts at time 0 and is saved with the scene.
    Absolute path to a WAV file: 8, 16 or 24 bit, or 32 bit floating point, all
    confirmed live. Others, and the "extensible" WAVs some programs write, are
    refused here, because Layout stops at an error window for them.

    To start it later, put silence in front of the sound in the file: there is no
    command for the start time. See lw_get_audio for timing animation to it."""
    if not _host_is_local():
        return json.dumps({"error": "this needs LightWave on the same machine as the MCP server"})
    if not filename or not _is_abs_path(filename):
        return json.dumps({"error": "filename must be an absolute path"})
    filename = os.path.normpath(filename)
    try:
        info = lw_mcp_audio.wav_info(filename)
    except (OSError, ValueError, struct.error) as exc:
        return json.dumps({"error": "nothing was loaded: %s" % exc})
    try:
        _layout()._send_command("LoadAudio", [filename])
        time.sleep(0.5)
        path, start, fps, reason = _scene_audio()
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    if reason:
        return json.dumps({"error": "sent, but the scene could not be read back: %s" % reason})
    if not path or ntpath.basename(path).lower() != ntpath.basename(filename).lower():
        return json.dumps({"error": "Layout did not take the sound; check it for an open window"})
    return json.dumps({"result": {"file": path, "start_seconds": start, "seconds": round(info["seconds"], 3),
                                  "frames": round(info["seconds"] * fps, 1), "fps": fps}})


@mcp.tool()
def lw_clear_audio() -> str:
    """Take the sound off the timeline (ClearAudio). The file stays."""
    try:
        _layout()._send_command("ClearAudio", [])
        time.sleep(0.5)
        path, _start, _fps, reason = _scene_audio()
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    if reason or path:
        return json.dumps({"error": reason or "the sound is still there: %s" % path})
    return json.dumps({"result": "no sound in the scene"})


@mcp.tool()
def lw_get_audio(levels: bool = False, max_frames: int = 1800) -> str:
    """The sound on the scene's timeline: file, start, length in seconds and
    frames, and `beats`: the frames where a sound starts, for putting keys on.
    `levels` adds how loud every frame is, 0 to 1 against the loudest one, first
    frame of the sound first (first channel only). Both cover at most
    `max_frames` frames."""
    path, start, fps, reason = _scene_audio()
    if reason:
        return json.dumps({"error": reason})
    if path is None:
        return json.dumps({"result": None})
    result = {"file": path, "start_seconds": start, "fps": fps}
    full = _audio_file(path)
    try:
        info = lw_mcp_audio.wav_info(full)
        loud = lw_mcp_audio.loudness(full, info, fps, max(1, int(max_frames)))
    except (OSError, ValueError, struct.error) as exc:
        return json.dumps({"result": dict(result, warning="the file could not be read: %s" % exc)})
    top = max(loud, default=0) or 1.0
    loud = [round(level / top, 2) for level in loud]
    first = int(round(start * fps))
    result.update(seconds=round(info["seconds"], 3), frames=round(info["seconds"] * fps, 1),
                  first_frame=first, beats=[first + frame for frame in lw_mcp_audio.beats(loud)])
    if levels:
        result["levels"] = loud
    if len(loud) < int(info["seconds"] * fps):
        result["note"] = "beats and levels cover the first %d frames of the sound" % len(loud)
    return json.dumps({"result": result})


@mcp.tool()
def lw_clear_scene() -> str:
    """Clear the current scene back to its default empty state (a
    default Light and Camera, no other items) - ROADMAP2.md item 3.
    Wraps the native ClearScene() command, which is one-way like every
    other write here. With unsaved changes it can open a "Save and Clear
    Options" window (seen live) and nothing is cleared until someone picks
    Clear or Cancel there, so check the result with lw_get_scene_info."""
    try:
        _layout().ClearScene()
        return json.dumps({"result": "sent ClearScene"})
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})


_BONE_MODES = {"full": 0, "full_morphed_positions": 1, "faster": 2, "limited": 3}


@mcp.tool()
def lw_set_node_key(node: str, channel: str, frame: float, value: float,
                    surface: str = "CONNECTOR") -> str:
    """Set an animation key on an animated (enveloped) node input - e.g.
    a Principled BSDF's Roughness keyed over time. If there's a key at
    `frame`, its value changes; otherwise a key is added there. `value`
    uses the same internal units as lw_get_node_values (Percent as a
    fraction: 70% = 0.7). `node` is a node_name, `channel` an input
    name. Reports every key afterwards.

    Only works on inputs that are already animated: add an envelope with
    lw_set_node_envelope (or the input's "E" button). For a plain,
    unanimated value use lw_set_node_input. Works through the SDK's
    envelope calls (createKey/keySet), not the node-graph save/load the
    other node tools use - animation isn't stored in the node graph."""
    return json.dumps(_query("set_node_key", "%s|%s|%s|%s|%s"
                             % (surface, node, channel, frame, value)))


@mcp.tool()
def lw_delete_node_key(node: str, channel: str, frame: float,
                       surface: str = "CONNECTOR") -> str:
    """Delete the animation key at `frame` on an animated node input.
    Refuses if there's no key there, and won't delete an envelope's
    last key. Reports every key afterwards."""
    return json.dumps(_query("delete_node_key", "%s|%s|%s|%s"
                             % (surface, node, channel, frame)))


# Node input envelopes (PLAN.md "Surface node envelopes"). The ring saves a
# surface's node graph as text and loads it back; the envelopes are edited here.
_GRAPH_FILE = "_mcp_node_envelope.txt"
_NODE_KEY_SHAPES = {"tcb": 0, "linear": 3, "stepped": 4}


def _block_end(lines, start):
    """The line that closes the "{ ..." block opening at `start`."""
    depth = 0
    for i in range(start, len(lines)):
        text = lines[i].strip()
        if text.startswith("{"):
            depth += 1
        elif text == "}":
            depth -= 1
            if depth == 0:
                return i
    raise ValueError("unterminated block at line %d of the node graph" % (start + 1))


def _child_blocks(lines, start, end):
    """(first line, last line, header) of each block directly inside a block."""
    i = start + 1
    while i < end:
        if lines[i].strip().startswith("{"):
            stop = _block_end(lines, i)
            yield i, stop, lines[i].strip()
            i = stop
        i += 1


def _own_lines(lines, start, end):
    """Indexes of a block's lines that aren't inside a child block."""
    inside = set()
    for first, last, _ in _child_blocks(lines, start, end):
        inside.update(range(first, last + 1))
    return [i for i in range(start + 1, end) if i not in inside]


def _attr_blocks(lines, start, end):
    for first, last, header in _child_blocks(lines, start, end):
        if header == "{ Attr":
            yield first, last
        elif header != "{ Nodes":          # a compound node's own nodes
            yield from _attr_blocks(lines, first, last)


def _keys_problem(keys):
    """What is wrong with a list of {frame, value, shape}, or None."""
    if not isinstance(keys, list) or not keys:
        return "keys must be a list of {frame, value, shape}"
    for key in keys:
        if not isinstance(key, dict) or set(key) - {"frame", "value", "shape"} \
                or not _is_number(key.get("frame")) or "value" not in key:
            return "each key needs a frame and a value, and may have a shape: %r" % (key,)
        parts = key["value"] if isinstance(key["value"], list) else [key["value"]]
        if not parts or not all(_is_number(p) for p in parts):
            return "values must be numbers: %r" % (key["value"],)
        if key.get("shape", "tcb") not in _NODE_KEY_SHAPES:
            return "shape must be tcb, linear or stepped"
    if len({float(k["frame"]) for k in keys}) != len(keys):
        return "two keys are at the same frame"
    return None


def _find_node_input(lines, node, input_name):
    """Where one input's value and envelopes are in a saved node graph:
    {"kind", "block" (the outer Value block), "numbers" (line indexes of the
    stored value), "stored", "span" (the Envelopes block or None), "curves"}.
    Raises ValueError with a message for the caller."""
    nodes = next((i for i, line in enumerate(lines) if line == "{ Nodes"), None)
    if nodes is None:
        raise ValueError("the node graph has no Nodes block")

    def named(first, last, name):
        return any(lines[i].strip() == 'Name "%s"' % name for i in _own_lines(lines, first, last))

    tag = next(((a, b) for a, b, header in _child_blocks(lines, nodes, _block_end(lines, nodes))
                if header == "{ Tag" and named(a, b, node)), None)
    if tag is None:
        raise ValueError("node not found: %s" % node)
    attr = next(((a, b) for a, b in _attr_blocks(lines, *tag) if named(a, b, input_name)), None)
    if attr is None:
        simple = lw_mcp_nodevalues.find(lines, node, input_name)
        if simple is None:
            raise ValueError("no stored value for input %s on %s" % (input_name, node))
        if simple["type"] not in lw_mcp_nodevalues.SIZES:
            raise ValueError("%s on %s is not a value that can have an envelope"
                             % (input_name, node))
        return {"kind": simple["type"], "stored": simple["value"], "curves": simple["curves"],
                "simple": simple}
    return _attr_value(lines, attr, "%s on %s" % (input_name, node))


def _attr_value(lines, attr, label):
    """The value and envelopes of one Attr block, as _find_node_input returns them."""
    block = next(((a, b) for a, b, header in _child_blocks(lines, *attr) if header == "{ Value"), None)
    kind = None
    if block is not None:
        kind = next((lines[i].strip().strip('"') for i in _own_lines(lines, *block)), None)
    if kind not in ("vparam", "vparam3"):
        raise ValueError("%s is not a value that can have an envelope" % label)
    found = {"kind": kind, "block": block, "span": None, "curves": []}
    for first, last, header in _child_blocks(lines, *block):
        if header == "{ Value":
            found["numbers"] = list(range(first + 2, last))
            found["stored"] = [float(w) for i in found["numbers"] for w in lines[i].split()]
        elif header == "{ Envelopes":
            found["span"] = (first, last)
            for data_first, data_last, _ in _child_blocks(lines, first, last):
                for env_first, env_last, _ in _child_blocks(lines, data_first, data_last):
                    rows = [lines[i].split() for i in range(env_first + 1, env_last)]
                    keys = [{"value": float(r[1]), "time": float(r[2]), "shape": int(r[3])}
                            for r in rows if r and r[0] == "Key"]
                    behaviors = next(r for r in rows if r and r[0] == "Behaviors")
                    found["curves"].append({"keys": keys,
                                            "behaviors": (int(behaviors[1]), int(behaviors[2]))})
    if "numbers" not in found:
        raise ValueError("no stored value for input %s" % label)
    return found


def _with_envelopes(lines, found, curves, stored=None):
    """The graph's lines with one input's envelopes replaced by `curves`
    (none removes them) and, optionally, its stored value rewritten."""
    if "simple" in found:
        return lw_mcp_nodevalues.with_numbers(lines, found["simple"], stored or found["stored"],
                                              curves)
    lines = list(lines)
    if stored is not None:
        first = found["numbers"][0]
        indent = lines[first][:len(lines[first]) - len(lines[first].lstrip())]
        lines[first] = indent + " ".join("%.17g" % v for v in stored)
    end = found["block"][1]
    if found["span"]:
        first, last = found["span"]
        del lines[first:last + 1]
        end -= last - first + 1
    if curves:
        pad = lines[end][:len(lines[end]) - len(lines[end].lstrip())] + "  "
        out = [pad + "{ Envelopes"]
        for curve in curves:
            out += [pad + "  { EnvelopeData", pad + "    { Envelope",
                    pad + "      %d" % len(curve["keys"])]
            out += [pad + "      Key %r %r %d 0 0 0 0 0 0" % (k["value"], k["time"], k["shape"])
                    for k in curve["keys"]]
            out += [pad + "      Behaviors %d %d" % tuple(curve["behaviors"]), pad + "    }",
                    pad + "  }"]
        lines[end:end] = out + [pad + "}"]
    return lines


def _node_graph(surface, direction, text=None):
    """Export a surface's node graph as text, or import `text` into it.
    Returns (text, None) or (None, error). Old shaders keep raw bytes in the text,
    so what isn't UTF-8 is carried through as it is."""
    owner = next((name for name in re.findall(r'^ *RefObject "([^"\n]*)"', text or "", re.M)
                  if name not in ("", "(none)")), None)
    if owner:
        return None, ("a texture layer of this surface has the reference object %s, which "
                      "LightWave drops when a graph is loaded - not changed" % owner)
    path = lw_mcp_config.exchange_path(_GRAPH_FILE)
    raw = {"encoding": "utf-8", "errors": "surrogateescape", "newline": ""}
    try:
        if text is not None:
            with open(path, "w", **raw) as handle:
                handle.write(text.replace("\n", "\r\n"))
        reply = _query("%s_node_graph" % direction, "%s|%s|ascii" % (surface, _GRAPH_FILE),
                       timeout=10.0)
        result = reply.get("result")
        if not isinstance(result, dict) or "error" in result:
            return None, (result or reply).get("error", "no reply")
        if direction == "export":
            with open(path, **raw) as handle:
                return handle.read().replace("\r\n", "\n"), None
        return text, None
    except OSError as exc:
        return None, str(exc)
    finally:
        try:
            os.remove(path)
        except OSError:
            pass


def _node_envelope_context(surface, node, input_name):
    """(lines, found, fps, None) or (None, None, None, error reply)."""
    def fail(message):
        return None, None, None, json.dumps({"error": message})
    if not _host_is_local():
        return fail("this exchanges the node graph as a file, which needs LightWave on the "
                    "same machine as the server")
    timing = _timing()
    if timing is None or not timing.get("fps"):
        return fail("could not read the frame rate")
    text, why = _node_graph(surface, "export")
    if text is None:
        return fail(why)
    lines = text.split("\n")
    try:
        found = _find_node_input(lines, node, input_name)
    except (ValueError, StopIteration, IndexError) as exc:
        return fail(str(exc) or "could not parse the node graph")
    return lines, found, timing["fps"], None


def _load_node_graph(surface, after):
    """Load the edited lines, export again and check nothing else moved.
    Returns (the lines LightWave now gives, None) or (None, error)."""
    _, why = _node_graph(surface, "import", "\n".join(after))
    if why:
        return None, why
    text, why = _node_graph(surface, "export")
    if text is None:
        return None, "loaded, but could not read the graph back: %s" % why
    lines = text.split("\n")

    def outline(graph):
        return sum(line.strip() == "{ Envelope" for line in graph), lw_mcp_maps.wires_of(graph)

    if outline(lines) != outline(after):
        return None, ("loaded, but the graph's envelope count or wiring is not what was sent; "
                      "check the surface")
    return lines, None


def _apply_node_graph(surface, node, input_name, before, after):
    """_load_node_graph, then the input as LightWave now holds it: (input, None)
    or (None, error)."""
    lines, why = _load_node_graph(surface, after)
    if why:
        return None, why
    try:
        return _find_node_input(lines, node, input_name), None
    except (ValueError, StopIteration, IndexError) as exc:
        return None, "loaded, but could not find the input again: %s" % exc


@mcp.tool()
def lw_set_node_envelope(node: str, input_name: str, keys: list = None,
                         surface: str = "CONNECTOR", pre_behavior: str = None,
                         post_behavior: str = None) -> str:
    """Animate a surface node input - e.g. a Principled BSDF's Color or
    Roughness, or a value with the type vparam or vparam3 on a simple node
    (Color, Scalar, a texture's Scale...). `keys` is a list such as
    [{"frame": 0, "value": 0.1}, {"frame": 30, "value": 0.8, "shape": "linear"}]
    and REPLACES all the input's keys, adding the envelope if it has none.
    `value` is a number, or [r, g, b] for a colour or other three-part input,
    in the units lw_get_node_values reports (percent as a fraction). `shape`
    is tcb (default), linear or stepped, for the segment arriving at that key.
    With no `keys`, an input without an envelope gets one key at frame 0
    holding its present value. `pre_behavior` / `post_behavior`: reset,
    constant (default), repeat, oscillate, offset_repeat or linear. `node` is
    a node_name from lw_get_surface_nodes.

    Works by saving the surface's node graph as text, editing it and loading
    it back, so it needs LightWave on this machine; the result is read back.
    Confirmed live on a Principled BSDF."""
    for behavior in (pre_behavior, post_behavior):
        if behavior is not None and behavior not in _CURVE_BEHAVIORS:
            return json.dumps({"error": "behaviors are: %s" % ", ".join(_CURVE_BEHAVIORS)})
    if keys is not None:
        why = _keys_problem(keys)
        if why:
            return json.dumps({"error": why})
    lines, found, fps, error = _node_envelope_context(surface, node, input_name)
    if error:
        return error
    size = 3 if found["kind"] == "vparam3" else 1
    old = found["curves"]
    if keys is None and old and pre_behavior is None and post_behavior is None:
        return json.dumps({"error": "%s already has an envelope; give keys to replace them"
                                    % input_name})
    behaviors = []
    for index in range(size):
        pre, post = old[index]["behaviors"] if old else (1, 1)
        if pre_behavior is not None:
            pre = _CURVE_BEHAVIORS.index(pre_behavior)
        if post_behavior is not None:
            post = _CURVE_BEHAVIORS.index(post_behavior)
        behaviors.append((pre, post))
    if keys is None:
        curve_keys = [old[i]["keys"] if old else
                      [{"value": found["stored"][i], "time": 0.0, "shape": 0}]
                      for i in range(size)]
    else:
        ordered = sorted(keys, key=lambda k: float(k["frame"]))
        rows = [k["value"] if isinstance(k["value"], list) else [k["value"]] for k in ordered]
        if any(len(row) != size for row in rows):
            return json.dumps({"error": "%s takes %s" % (
                input_name, "[r, g, b] values" if size == 3 else "a single number per key")})
        curve_keys = [[{"value": float(row[i]), "time": float(key["frame"]) / fps,
                        "shape": _NODE_KEY_SHAPES[key.get("shape", "tcb")]}
                       for key, row in zip(ordered, rows)] for i in range(size)]
    curves = [{"keys": curve_keys[i], "behaviors": behaviors[i]} for i in range(size)]
    got, why = _apply_node_graph(surface, node, input_name, lines,
                                 _with_envelopes(lines, found, curves))
    if why:
        return json.dumps({"error": why})

    def close(a, b):
        return abs(a - b) <= 1e-5 * max(1.0, abs(a))

    same = len(got["curves"]) == size and all(
        tuple(g["behaviors"]) == tuple(c["behaviors"]) and len(g["keys"]) == len(c["keys"])
        and all(close(x["value"], y["value"]) and close(x["time"], y["time"])
                and x["shape"] == y["shape"] for x, y in zip(c["keys"], g["keys"]))
        for c, g in zip(curves, got["curves"]))
    if not same:
        return json.dumps({"error": "loaded, but the envelope read back is not what was sent",
                           "read": got["curves"]})
    names = {code: name for name, code in _NODE_KEY_SHAPES.items()}
    out = []
    for n, first in enumerate(got["curves"][0]["keys"]):
        values = [curve["keys"][n]["value"] for curve in got["curves"]]
        out.append({"frame": round(first["time"] * fps, 4),
                    "value": [round(v, 6) for v in values] if size == 3 else round(values[0], 6),
                    "shape": names.get(first["shape"], _CURVE_SHAPES.get(first["shape"]))})
    pre, post = got["curves"][0]["behaviors"]
    return json.dumps({"result": {"surface": surface, "node": node, "input": input_name,
                                  "keys": out, "pre_behavior": _CURVE_BEHAVIORS[pre],
                                  "post_behavior": _CURVE_BEHAVIORS[post]}})


@mcp.tool()
def lw_remove_node_envelope(node: str, input_name: str, surface: str = "CONNECTOR",
                            value: Union[float, list] = None) -> str:
    """Stop animating a surface node input. The input is left at `value`
    (a number, or [r, g, b]), or at its first key's value if you give none.
    Saves the node graph as text, removes the envelope and loads it back, so
    it needs LightWave on this machine; the result is read back."""
    parts = None
    if value is not None:
        parts = value if isinstance(value, list) else [value]
        if not parts or not all(_is_number(p) for p in parts):
            return json.dumps({"error": "value must be a number or [r, g, b]"})
    lines, found, _, error = _node_envelope_context(surface, node, input_name)
    if error:
        return error
    if not found["curves"]:
        return json.dumps({"error": "%s on %s has no envelope" % (input_name, node)})
    if parts is None:
        parts = [curve["keys"][0]["value"] for curve in found["curves"]]
    if len(parts) != len(found["stored"]):
        return json.dumps({"error": "%s takes %d value(s)" % (input_name, len(found["stored"]))})
    got, why = _apply_node_graph(surface, node, input_name, lines,
                                 _with_envelopes(lines, found, [], stored=[float(p) for p in parts]))
    if why:
        return json.dumps({"error": why})
    if got["curves"] or any(abs(a - float(b)) > 1e-5 for a, b in zip(got["stored"], parts)):
        return json.dumps({"error": "loaded, but the input is not as sent",
                           "read": {"envelopes": len(got["curves"]), "value": got["stored"]}})
    return json.dumps({"result": {"surface": surface, "node": node, "input": input_name,
                                  "animated": False, "value": got["stored"]}})


@mcp.tool()
def lw_get_bone_mode(item: str) -> str:
    """Read an object's bone mode (Bones panel, the dropdown under
    Falloff Type) via LWObjectInfo.boneMode: `bone_mode` is "full",
    "full_morphed_positions", "faster" or "limited" (`bone_mode_raw` 0-3,
    the same numbering as the BoneMode command - confirmed live for all
    four, although the SDK header lists only three). Also
    `limited_bones`, the Limited Bones Number. `item` is the object's
    name."""
    return json.dumps(_query("get_bone_mode", item))


@mcp.tool()
def lw_set_bone_mode(item: str, mode: str) -> str:
    """Set an object's bone mode - the Bones panel dropdown under
    Falloff Type, which applies to every bone on the object. `mode` is
    "full", "full_morphed_positions", "faster" or "limited"; `item` is
    the object's name.

    "full_morphed_positions" is LightWave's "Use Morphed Positions":
    bones deform the mesh after its morphs instead of before. It isn't
    a separate checkbox in 2019 but one of the four modes - which is why
    the UseMorphedPositions command (a toggle between Full Bones and
    Full Bones (Morphed Positions)) is refused with "not supported with
    the current bone mode" from Faster or Limited Bones.

    Sends `BoneMode <n>` (Full 0, Full (Morphed Positions) 1, Faster 2,
    Limited 3 - all four confirmed live via Cmd History, the dropdown
    and the read-back) after selecting the object by ID, then reads the
    mode back (lw_get_bone_mode) and returns it as `state`."""
    if mode not in _BONE_MODES:
        return json.dumps({"error": "mode must be one of %s" % sorted(_BONE_MODES)})
    item_id, id_resp = _resolve_item_id(item)
    if not item_id:
        return json.dumps({"error": "could not resolve object: %s" % item, "detail": id_resp})
    lw = _layout()
    try:
        lw.SelectItem(item_id)
        lw._send_command("BoneMode", [_BONE_MODES[mode]])
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    time.sleep(0.3)
    state = _query("get_bone_mode", item)
    return json.dumps({"item": item, "id": item_id, "sent": "BoneMode %d" % _BONE_MODES[mode],
                       "state": state.get("result", state)})


@mcp.tool()
def lw_save_object(name: str, filename: str) -> str:
    """Save one object to its own file - ROADMAP2.md item 3. Wraps the
    native SaveObject(filename) command, which operates on the
    "current object" the same way several other single-argument
    commands in this connector do (see lw_set_keyframe).

    SaveObject also renames the object in the scene after the file (seen
    live); to write a copy and leave the object alone, use lw_export_object.

    KNOWN LIMITATION, confirmed live, not yet solved: for a real
    multi-layer object loaded via lw_load_object, SelectItem(name)
    does NOT reliably switch the current object - unlike every other
    case in this connector (PLAN.md's "Second finding" established
    this for Camera/Light; it now also applies here). Resolving to the
    item's numeric ID (like every other lw_set_* tool does) is closer
    but still not sufficient on its own the FIRST time a freshly-loaded
    object is selected this session - Cmd History showed a real
    manual click sends a second, differently-scoped SelectItem call
    first (e.g. "SelectItem 40010000", not the object's own ID from
    lw_get_item_id) before the object's own numeric ID reliably takes
    effect afterward. That scoped ID's exact derivation is unconfirmed
    from a single data point, so it is NOT reproduced here - baking in
    an unverified formula would be worse than a known limitation. If
    this silently saves the wrong object (check lw_get_selection
    before relying on the result), click the target object once in
    Layout's Scene Editor or viewport first, then retry - this appears
    to be a one-time per-object-per-session activation, not a
    per-call requirement, once the manual selection touches the object
    a single time. Note: SaveObject behaves like "Save As" - afterwards
    the object in the scene is renamed after the new file and points at
    it, so saving a copy elsewhere redirects the scene to that copy. See PLAN.md 'Scene file I/O' for the full
    investigation. filename must be an absolute path LightWave's
    process can write to."""
    item_id, id_resp = _resolve_item_id(name)
    if item_id is None and "is a bone" in str(id_resp.get("error")):
        return json.dumps(id_resp)
    lw = _layout()
    try:
        lw.SelectItem(item_id or name)
        lw.SaveObject(filename)
        return json.dumps({"result": "saved %s to %s" % (name, filename), "resolved_id": item_id})
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})


def _driven_channels(name, **values):
    """["rotation H (ik)", ...]: channels among the `values` given that something other
    than their keys decides. Empty when that can't be read."""
    motion = _read_motion(name) or {}
    driven = []
    for kind, labels in (("position", "XYZ"), ("rotation", "HPB"), ("scale", "XYZ")):
        if values.get(kind) is not None:
            driven += ["%s %s (%s)" % (kind, label, how) for label, how
                       in zip(labels, (motion.get(kind) or {}).get("controller") or [])
                       if how != "keyframes"]
    return driven


@mcp.tool()
def lw_set_keyframe(name: str, frame: int, position: list = None, rotation: list = None, scale: list = None) -> str:
    """Create a keyframe for an item or a bone (its name or id) at a given
    frame, optionally setting
    its position/rotation/scale first. Wraps the common by-hand animation
    sequence (ROADMAP.md item 4) - select the item, go to the frame, set
    the transform, create the key - into one call instead of chaining
    4+ separate lw_run_command calls. Any of position/rotation/scale left
    as None (the default) is not touched - the item keeps whatever value
    it currently has at this frame, so you can create a key on just one
    channel type if that's all you want. position and scale are each
    [x, y, z] triples; rotation is [heading, pitch, bank] in degrees,
    matching Layout's UI and command-line convention (confirmed live:
    values entered here appear in the Motion Options panel unchanged, and
    lw_get_transform reads them back in the same unit).
    `warning` names channels that IK, a target or another controller drives: a
    key there is made, but the item doesn't follow it.
    Uses the native SelectItem/GoToFrame/Position/Rotation/Scale/CreateKey
    commands - all proven-reachable via lw_run_command already.

    CreateKey takes SECONDS, not a frame (confirmed live with Auto Key
    off: CreateKey 30 made a key at 30 s = frame 900, CreateKey 1.0 made the
    frame-30 key), so the frame is converted with the scene's frame rate.
    Earlier versions passed the frame straight through, which left a stray
    key at `frame` seconds on every channel. The item is selected by
    numeric ID, with short pauses so the one-way commands arrive in order."""
    timing = _timing()
    if timing is None or not timing.get("fps"):
        return json.dumps({"error": "could not read the frame rate"})
    item_id, id_resp = _resolve_item_id(name, bones=True)
    if item_id is None:
        return json.dumps({"error": "could not resolve item", "detail": id_resp})
    seconds = float(frame) / timing["fps"]
    lw = _layout()
    try:
        lw.SelectItem(item_id)
        time.sleep(0.3)
        lw.GoToFrame(frame)
        time.sleep(0.3)
        if position is not None:
            lw.Position(*position)
            time.sleep(0.2)
        if rotation is not None:
            lw.Rotation(*rotation)
            time.sleep(0.2)
        if scale is not None:
            lw.Scale(*scale)
            time.sleep(0.2)
        lw.CreateKey(seconds)
        reply = {"result": "keyframed %s at frame %d" % (name, frame), "key_time_seconds": seconds}
        driven = _driven_channels(name, position=position, rotation=rotation, scale=scale)
        if driven:
            reply["warning"] = ("the keys are there but do not show, because these channels don't "
                                "follow keys: %s. Move what drives them (the IK goal, the target), "
                                "or change it with lw_set_channel_controller" % ", ".join(driven))
        return json.dumps(reply)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})


RING_TOPIC = "MCP"


def _query(command, arg="", timeout=5.0):
    """Ask the ring. If a crash left the Content Directory on a temporary
    folder, that is put right first."""
    if not _content_guard["busy"] and (_content_record() or {}).get("away"):
        _mend_content_directory()
    return _with_known_names(_ask_ring(command, arg, timeout))


_NOT_FOUND = re.compile(r"^(item|object|light|camera|surface) not found: ")
_NAMES_LISTED = 40


def _with_known_names(reply):
    """Add what there is to a "not found" answer, so a wrong or default name can be
    put right without another call."""
    result = reply.get("result") if isinstance(reply, dict) else None
    if not isinstance(result, dict):
        return reply
    match = _NOT_FOUND.match(str(result.get("error") or ""))
    if match and match.group(1) == "surface":
        result["error"] += " (lw_list_surfaces lists them)"
    elif match:
        rows = (_ask_ring("get_hierarchy").get("result") or {}).get("items") or []
        kind = match.group(1).upper()
        names = [row.get("name") for row in rows if kind in ("ITEM", row.get("type"))]
        if len(names) > _NAMES_LISTED:
            names = names[:_NAMES_LISTED] + ["... %d more" % (len(names) - _NAMES_LISTED)]
        result["available"] = names
    return reply


def _file_version(path):
    """Changes whenever the file is written anew, even twice within one tick of the
    clock: the ring's answer is a new file each time. None when it isn't there, as in
    the moment the ring replaces it."""
    try:
        found = os.stat(path)
    except OSError:
        return None
    return found.st_mtime_ns, found.st_ino, found.st_size


_OLD_RING = ("Layout has an older lw_mcp_ring.py loaded. Reload it: in Master Plugins remove the "
             "listener, add the file through Add Plugins, then add LW MCP Ring4 again")


def _ask_ring(command, arg="", timeout=5.0):
    """Read path over LWComRing. Requires lw_mcp_ring.py to be loaded AND
    activated (Utilities > Master Plugins) in the current Layout session -
    see lw_mcp_ring.py's docstring for the two-step setup. Sends
    "{MCP} <command> <arg>" via the (bug-fixed) Ring() method, then polls
    _mcp_response.json for the plug-in's answer."""
    if command in _RING_WRITE_COMMANDS:
        # Layout opens an Error window at a plug-in command it doesn't know.
        ready = _ask_ring("graph_ready")
        if ready.get("result") is not True:
            return ({"error": _OLD_RING}
                    if "unknown command" in str(ready.get("error")) else ready)
    _settle()
    before = _file_version(RESPONSE_PATH)
    # The ring answers in about 2 ms. Commands that change nodes keep a slower pace, from
    # before the cause of the crashes after them was known.
    pause = 0.1 if command in _RING_WRITE_COMMANDS else 0.005

    missing = "timed out - is lw_mcp_ring.py loaded AND activated in Master Plugins this session?"
    if command in _RING_WRITE_COMMANDS:
        # These go to the generic plug-in in the same file, which can tell LightWave
        # the surface changed; see _announce_change there.
        with open(GRAPH_REQUEST_PATH, "w", encoding="utf-8") as f:
            json.dump({"command": command, "arg": arg}, f)
        _layout()._send_command("Generic_LW_MCP_Graph", [])
        missing = "timed out - Layout did not finish changing the node graph; is it busy?"
    else:
        cmd_string = ("%s %s" % (command, arg)).strip()
        try:
            _layout().Ring(RING_TOPIC, cmd_string)
        except ValueError as exc:       # too long
            return {"error": str(exc)}

    deadline = time.time() + timeout
    while time.time() < deadline:
        if _file_version(RESPONSE_PATH) not in (None, before):
            try:
                with open(RESPONSE_PATH) as f:
                    return json.load(f)
            except (ValueError, OSError):
                pass
        time.sleep(pause)

    if command in _RING_WRITE_COMMANDS:
        try:  # so that nothing runs it later
            os.remove(GRAPH_REQUEST_PATH)
        except OSError:
            pass
    return {"error": missing}


@mcp.tool()
def lw_ping() -> str:
    """Round-trip check that the read path (LWComRing) is alive. Returns
    "pong" if lw_mcp_ring.py is loaded and activated in the current Layout
    session, otherwise a timeout error explaining the two-step setup."""
    resp = _query("ping")
    return resp.get("result") or resp.get("error", "no response")


@mcp.tool()
def lw_get_scene_info() -> str:
    """Get the current scene name, filename, and item list (objects,
    lights, cameras) from the live LightWave scene via the LWComRing read
    path (see lw_mcp_ring.py)."""
    return json.dumps(_query("get_scene_info"))


@mcp.tool()
def lw_get_selection() -> str:
    """Get every item's name/type and whether it's currently selected in
    Layout, plus a convenience list of just the selected names. Confirmed
    live against LWItemInfo().selected() - note that flags() &
    LWITEMF_SELECTED does NOT reliably reflect selection state despite
    the name (tested, returned the same value for every item)."""
    return json.dumps(_query("get_selection"))


@mcp.tool()
def lw_add_to_selection(item: str) -> str:
    """Add an item to the current multi-selection without replacing it
    (ROADMAP2.md item 6) - unlike lw_set_parent's SelectItem-then-command
    shape, AddToSelection(itemid) IS the command, so this just resolves
    the numeric ID and sends it directly, no preceding SelectItem.

    Confirmed live end to end: after SelectItem on one Object then this
    on a second, lw_get_selection correctly showed BOTH as
    selected: true, and a Scene Editor screenshot confirmed both rows
    highlighted - not just an artifact of the read side. This
    closes out the original suspicion that AddToSelection "does
    nothing" (see PLAN.md "Multi-item / bulk selection investigation")
    - that read used the unreliable flags() & LWITEMF_SELECTED check
    lw_get_selection's own docstring warns about, not
    LWItemInfo().selected().

    IMPORTANT real limitation, also confirmed live: multi-selection
    does NOT make write commands apply to every selected item. Sending
    AddPosition(1, 0, 0) with two Objects selected this way only moved
    the second (the one most recently touched by AddToSelection) -
    the first, still shown as selected: true, did not move. Write
    commands sent over the Command Port act on a single "current item"
    pointer, not the highlighted selection set - this tool is for
    building a visual/selection-state result, not for batching writes
    across multiple items in one call. Every other write tool in this
    connector still needs its own per-item SelectItem/resolve-and-send
    loop."""
    item_id, id_resp = _resolve_item_id(item)
    if not item_id:
        return json.dumps({"error": "could not resolve item: %s" % item, "detail": id_resp})
    lw = _layout()
    try:
        lw.AddToSelection(item_id)
        return json.dumps({"result": "added %s (id %s) to selection" % (item, item_id)})
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})


@mcp.tool()
def lw_remove_from_selection(item: str) -> str:
    """Remove one item from the current multi-selection without
    affecting the rest (ROADMAP2.md item 6) - the inverse of
    lw_add_to_selection, same shape. Confirmed live: removing one of
    two Objects added via lw_add_to_selection correctly dropped it back
    to selected: false in lw_get_selection while the other stayed
    selected: true."""
    item_id, id_resp = _resolve_item_id(item)
    if not item_id:
        return json.dumps({"error": "could not resolve item: %s" % item, "detail": id_resp})
    lw = _layout()
    try:
        lw.RemoveFromSelection(item_id)
        return json.dumps({"result": "removed %s (id %s) from selection" % (item, item_id)})
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})


def _camera_in_degrees(result):
    """A camera reply with its angles in degrees."""
    out = _in_degrees(result, "fov_angles", "fov_angles_h_v")
    if "fov_angles" in result or "fov_angles_h_v" in result:
        out["fov_unit"] = "degrees"
    diaphragm = result.get("diaphragm")
    if isinstance(diaphragm, list) and len(diaphragm) == 2:
        out["diaphragm"] = [diaphragm[0], _degrees(diaphragm[1])]
    return out


@mcp.tool()
def lw_get_camera_info(name: str = "Camera") -> str:
    """Get a camera's (name or id) resolution, focal length, f-stop, field of view
    (`fov_angles_h_v`, horizontal and vertical, in degrees), zoom factor, shutter open time, shutter efficiency, and rolling
    shutter skew. Animatable values (focal length, f-stop, fov, zoom,
    and the shutter fields) are evaluated at LightWave's actual live
    playhead position (ROADMAP.md's long-standing "querying current
    time" limitation is solved - see lw_get_current_time), not a
    hardcoded time - the response's evaluated_at_time field reports
    exactly what time was used. The shutter_* fields (ROADMAP2.md item
    4, added as the read-side companion to lw_set_camera) use
    LWCameraInfo signatures not independently confirmed against NewTek
    docs the way the other fields were - if one is missing from a
    response, look for a "<field>_error" key instead; it degrades
    gracefully rather than breaking the whole query."""
    return _reply_in_degrees(_query("get_camera_info", name), _camera_in_degrees)


@mcp.tool()
def lw_get_antialiasing(camera: str = "Camera") -> str:
    """Read a camera's antialiasing/sampling settings: `min_samples`,
    `max_samples`, `filter_radius` (Camera Properties' "Filter Radius")
    and `noise_sampler` for that camera, plus `adaptive_sampling` (1/0),
    `adaptive_threshold` and the render's `reconstruction_filter` (e.g.
    "Gaussian"; `filter_raw` is the underlying bitfield) from the scene,
    which LightWave reports for the render camera."""
    return json.dumps(_query("get_antialiasing", camera))


@mcp.tool()
def lw_get_light_info(name: str = "Light") -> str:
    """Get a light's type, falloff, color (RGB), intensity, and range. `name` can be an id.
    Same live-playhead evaluation as lw_get_camera_info for the
    animatable values. `falloff` is the Intensity Falloff setting:
    0 = Off, 1 = Inv Distance^2 - the only two options LightWave 2019
    has, matching the SDK's LWLFALL_OFF/LWLFALL_ON. Confirmed live to
    follow both hand changes and lw_set_light writes - provided Light
    Properties is closed when a write arrives: with the panel open the
    reading stays stale (see lw_set_light). color_rgb is
    intensity-multiplied, not the raw light color - LWLightInfo.color()
    behaves that way; there's a separate rawColor() accessor this
    doesn't use."""
    return json.dumps(_query("get_light_info", name))


@mcp.tool()
def lw_get_transform(name: str) -> str:
    """Get the position, rotation, and scale of an item or a bone from the live
    scene, by name or id ("1000001a"; bones too, see lw_get_bones); a name that
    bones of several objects share is refused with their ids. Position is
    relative to the parent (for a bone: the parent bone, or the object);
    `world_position` is where it is in the scene. For the rest pose see lw_get_bones.
    Rotation is [heading, pitch, bank] in degrees, as lw_set_keyframe takes it.
    Uses LWItemInfo().param() - confirmed via NewTek's C SDK docs and
    real-world Python plugin code, NOT the LWChannelInfo/nextGroup path
    that crashed Layout during development (see PLAN.md). Same
    live-playhead evaluation as lw_get_camera_info/lw_get_light_info -
    confirmed live on an animated item: correctly returned the
    interpolated frame-15 position, not the frame-0 default, when
    queried after GoToFrame(15)."""
    return _reply_in_degrees(
        _query("get_transform", name),
        lambda result: dict(_in_degrees(result, "rotation"), rotation_unit="degrees"))


@mcp.tool()
def lw_get_current_time() -> str:
    """Get the time (seconds) and frame LightWave's live playhead is
    currently at - the same value lw_get_camera_info/lw_get_light_info/
    lw_get_transform now evaluate animatable channels at. Useful to
    confirm what time a read will use without needing an animated item,
    or to check the playhead position without moving it via GoToFrame.
    Uses lwsdk.LWTimeInfo() - a plain-attribute class in the same style
    as LWSceneInfo, found via a widened keyword search after the
    original introspection pass never looked for time/frame-related
    names at all. See PLAN.md 'live playhead time query' for the full
    investigation."""
    return json.dumps(_query("get_current_time"))


@mcp.tool()
def lw_get_surface_info(name: str) -> str:
    """Get a surface/material's color, diffuse, luminosity, specularity,
    glossiness, reflection, transparency, and smoothing by surface name.
    Uses LWSurfaceFuncs(), confirmed via real-world Python plugin code
    for calling conventions. Confirmed live against a real textured
    surface (ROADMAP2.md item 8): a loaded object's "CONNECTOR" surface
    read back color_rgb [0.784, 0.784, 0.784] (matching the Surface
    Editor's 200/200/200 - colors are 0.0-1.0 fraction here, 0-255 in
    the UI, same convention as lw_set_light's LightColor), glossiness
    0.4 (40%), diffuse 1.0 (100%), everything else 0.0 - exact match to
    the visible UI panel.

    `smoothing` is the largest angle in degrees between two polygons that are
    still shaded as one curve (`smoothing_unit`); 0 or less means facets."""
    reply = _query("get_surface_info", name)
    found = reply.get("result")
    if isinstance(found, dict) and _is_number(found.get("smoothing")):
        reply = dict(reply, result=dict(found, smoothing=round(math.degrees(found["smoothing"]), 4),
                                        smoothing_unit="degrees"))
    return json.dumps(reply)


# Which input of each shader holds a flat surface property. Setting these through
# LWSurfaceFuncs.setFlt, as this tool used to, crashes Layout (PLAN.md
# "lw_set_surface without the crash").
_SHADER_INPUTS = {
    "Standard": {"color": "Color", "diffuse": "Diffuse", "luminosity": "Luminosity",
                 "specularity": "Specular", "glossiness": "Glossiness",
                 "reflection": "Reflection", "transparency": "Transparency"},
    "Principled BSDF": {"color": "Color", "luminosity": "Luminous",
                        "specularity": "Specular", "transparency": "Transparency"},
}


def _surface_shader(lines):
    """The node wired into the surface's Material input, or None."""
    text = "\n".join(lines)
    start = text.find("{ Connections")
    if start < 0:
        return None
    wires = re.findall(r'NodeName "([^"]*)"\s+InputName "([^"]*)"\s+InputNodeName "([^"]*)"',
                       text[start:])
    return next((source for node, name, source in wires
                 if (node, name) == ("Surface", "Material")), None)


@mcp.tool()
def lw_set_surface(surface: str, color: list = None, diffuse: float = None,
                   luminosity: float = None, specularity: float = None,
                   glossiness: float = None, reflection: float = None,
                   transparency: float = None, smoothing: float = None) -> str:
    """Set a surface's basic properties, the ones lw_get_surface_info reads.
    `color` is [r, g, b], each 0-1; the others are fractions (0.4 is 40%), except
    `smoothing`, an angle in degrees: polygons that meet at less than that are
    shaded as one curve. 89.5 suits round shapes, 40 keeps the rims of a cylinder
    sharp, and 0 gives facets. Any surface has it, whatever its shader.

    The rest are inputs of the surface's shader node, and that is what this sets, all
    in one step. A Standard shader has them all. A Principled BSDF has color,
    luminosity (its Luminous), specularity and transparency; it has no diffuse,
    glossiness or reflection, so use lw_set_node_input with its Roughness or
    Metallic for those looks. For any other shader use lw_set_node_input.

    Nothing is changed when any of the inputs is missing or animated. Reports the
    values LightWave holds afterwards, with a `warning` when a wire feeds one of
    the inputs, since the wire then decides it. The change is not saved to the
    object file until lw_save_object."""
    def fail(message):
        return json.dumps({"error": message})

    if smoothing is not None and not (_is_number(smoothing) and -180 <= smoothing <= 180):
        return fail("smoothing must be an angle in degrees, 0 to 180")
    props = {key: value for key, value in (
        ("color", color), ("diffuse", diffuse), ("luminosity", luminosity),
        ("specularity", specularity), ("glossiness", glossiness),
        ("reflection", reflection), ("transparency", transparency)) if value is not None}
    if not props and smoothing is None:
        return fail("nothing to set")
    if not props:
        why = _set_smoothing(surface, math.radians(smoothing))
        return fail(why) if why else json.dumps(
            {"result": {"surface": surface, "values": {"smoothing": smoothing}}})
    wanted = {}
    for key, value in props.items():
        numbers = list(value) if key == "color" and isinstance(value, (list, tuple)) else [value]
        if (len(numbers) != (3 if key == "color" else 1)
                or not all(isinstance(n, (int, float)) and not isinstance(n, bool)
                           and math.isfinite(n) for n in numbers)):
            return fail("%s must be %s" % (key, "[r, g, b]" if key == "color" else "a number"))
        wanted[key] = [float(n) for n in numbers]
    if not _host_is_local():
        return fail("this exchanges the node graph as a file, which needs LightWave on the "
                    "same machine as the server")
    text, why = _node_graph(surface, "export")
    if text is None:
        return fail(why)
    lines = text.split("\n")
    shader = _surface_shader(lines)
    if shader is None:
        return fail("no shader node is wired to the surface's Material input")
    kind = re.sub(r" \(\d+\)$", "", shader)
    inputs = _SHADER_INPUTS.get(kind)
    if inputs is None:
        return fail("the surface's shader is %s; set its inputs with lw_set_node_input" % shader)
    missing = [key for key in props if key not in inputs]
    if missing:
        return fail("nothing was changed: a %s shader has no %s. See lw_get_node_values for the "
                    "inputs it has (Roughness and Metallic, for example) and set them with "
                    "lw_set_node_input" % (kind, ", ".join(missing)))
    after = list(lines)
    try:
        for key, numbers in wanted.items():
            found = _find_node_input(lines, shader, inputs[key])
            if found["span"]:
                return fail("nothing was changed: %s is animated, which overrides a plain value. "
                            "Use lw_set_node_envelope, or lw_remove_node_envelope first" % key)
            row = found["numbers"][0]
            indent = lines[row][:len(lines[row]) - len(lines[row].lstrip())]
            after[row] = indent + " ".join("%.17g" % n for n in numbers)
        _, why = _node_graph(surface, "import", "\n".join(after))
        if why:
            return fail(why)
        text, why = _node_graph(surface, "export")
        if text is None:
            return fail("sent, but could not read the surface back: %s" % why)
        held = {key: _find_node_input(text.split("\n"), shader, inputs[key])["stored"]
                for key in wanted}
    except (ValueError, StopIteration, IndexError) as exc:
        return fail(str(exc) or "could not parse the node graph")
    result = {"surface": surface, "shader": shader,
              "values": {key: value if key == "color" else value[0]
                         for key, value in held.items()}}
    wrong = [key for key in wanted
             if any(abs(x - y) > 1e-5 for x, y in zip(held[key], wanted[key]))]
    if wrong:
        return json.dumps({"error": "LightWave did not keep %s" % ", ".join(wrong),
                           "values": result["values"]})
    wires = text[text.find("{ Connections"):] if "{ Connections" in text else ""
    fed = [key for key in wanted
           if re.search(r'NodeName "%s"\s+InputName "%s"' % (re.escape(shader),
                                                             re.escape(inputs[key])), wires)]
    if fed:
        result["warning"] = ("a wire feeds %s, so it overrides the value set here"
                             % ", ".join(fed))
    if smoothing is not None:
        why = _set_smoothing(surface, math.radians(smoothing))
        if why:
            return json.dumps({"error": "smoothing was not set: %s. The rest was" % why,
                               "values": result["values"]})
        result["values"]["smoothing"] = smoothing
    return json.dumps({"result": result})


@mcp.tool()
def lw_probe_channels(name: str = "TransformTest") -> str:
    """DIAGNOSTIC, temporary: probes lwsdk.LWChannelInfo() group/channel
    traversal against the named item, routed through the proven
    lw_mcp_ring.py listener (the dedicated diag4/5/6 Master plugins never
    received ring_event callbacks at all - root-caused to a stale/GC'd
    instance, see PLAN.md). Will be replaced by lw_get_transform once the
    real API shape is known."""
    return json.dumps(_query("probe_channels", name))


@mcp.tool()
def lw_get_channels(name: str) -> str:
    """Get the real keyframe/envelope structure of an item or bone (its
    name or id) - which channels exist (Position.X, Rotation.H, etc.), and for each, every keyframe's
    frame/time, value, and interpolation shape (ROADMAP2.md item 9).
    Rotation.H/P/B values are in degrees (those channels say `unit`); other
    angle settings, such as a light's ConeAngle, stay in radians, which is what
    lw_set_envelope_key takes.
    Closes the gap lw_get_transform's single-point-in-time evaluation
    always had: that tool only ever reports the value at one instant,
    this reports the actual underlying keyframe data.

    Built on LWChannelInfo/LWEnvelopeFuncs, the exact SDK area with this
    project's one other confirmed real crash (LWChannelInfo().nextGroup
    called with an item's own ID - see PLAN.md 'LWChannelInfo crash').
    That crash is NOT re-triggered here: this uses
    LWItemInfo().chanGroup(item) (confirmed live to directly enumerate
    an item's own channels via nextChannel, no nextGroup() call needed
    at all for this purpose) plus nextKey/keyGet on each channel's
    envelope - every one of these calls was explicitly tested live, with
    user approval given the crash history, before this real bounded loop
    was written; see PLAN.md 'Keyframe/envelope reading' for the full
    staged investigation. "shape" is the raw LWKEY_SHAPE integer
    (LightWave's own interpolation-curve type, as seen in the Graph
    Editor) - not translated to a name, since no confirmed mapping was
    established this session. "frame" is derived from the raw seconds
    value via LWSceneInfo().framesPerSecond, the same convention
    lw_get_current_time already uses; "time_seconds" is also included.

    Confirmed live two ways: a static, never-keyframed Null correctly
    showed all 9 channels with exactly one implicit key each at frame 0
    (Position 0.0, Rotation 0.0, Scale 1.0 - LightWave's real defaults).
    A Null keyframed via lw_set_keyframe at frames 0 and 30 (position
    only) correctly showed the real multi-key data - and surfaced a
    odd result: every channel also had a key at frame 900, and the
    Rotation/Scale channels had ONLY that one. That was not LightWave
    bookending the scene range: lw_set_keyframe passed the frame to
    CreateKey, which takes seconds, so CreateKey 30 keyed every channel at
    30 s (frame 900 at 30 fps); the frame-30 key on Position came from
    Auto Key, which only keys channels that changed. Fixed in
    lw_set_keyframe (PLAN.md "Animation and motion, part 2"). This was
    invisible before this tool existed, since lw_get_transform can only
    sample a value, never see whether a real key exists at a given frame."""
    def convert(result):
        return dict(result, channels=[
            dict(channel, unit="degrees",
                 keys=[_in_degrees(key, "value") for key in channel.get("keys", [])])
            if channel.get("name") in _ROTATION_CHANNELS else channel
            for channel in result.get("channels", [])])
    return _reply_in_degrees(_query("get_channels", name), convert)


@mcp.tool()
def lw_get_surface_nodes(surface: str = "CONNECTOR") -> str:
    """List every node in a surface's node graph (ROADMAP3.md item 2) -
    e.g. "Surface", "Input", "Standard (1)", "Principled BSDF (1)" for a
    surface with a Principled BSDF added. Each entry has node_name (the
    specific instance, with a "(N)" suffix when more than one of the
    same type exists) and server_user_name (the plain node-type name,
    e.g. "Principled BSDF", without that suffix) - use server_user_name
    to find a node type regardless of instance count, node_name to
    address one specific instance in lw_get_node_inputs/
    lw_get_node_channel.

    Confirmed live: even a "Standard"-material surface that was never
    manually node-edited already has an implicit 3-node graph ("Surface"/
    "Input"/"Standard (1)") - LightWave's nodal architecture underlies
    every surface, not just ones built by hand in the Node Editor.

    LIGHTS HAVE NODES TOO: this and every other node tool take
    `surface="light:<light's name>"`. A light starts with "Light Shader" (the
    root, in place of "Surface") and "Input"; what is wired into the shader's
    Illumination Color, Luminaire Color (the visible light source) or Volumetric
    Color takes effect while lw_set_light_flag "use_nodes" is on. To project a
    picture use lw_set_light_projection."""
    return json.dumps(_query("get_surface_nodes", surface))


@mcp.tool()
def lw_get_node_inputs(surface: str = "CONNECTOR", node: str = "Principled BSDF (1)") -> str:
    """List a specific node's input parameter names (ROADMAP3.md item 2)
    - e.g. Principled BSDF's "Color"/"Roughness"/"Metallic"/etc. `node`
    must match a node_name from lw_get_surface_nodes exactly. Confirmed
    live to correctly enumerate all 27 real Principled BSDF parameters,
    exactly matching the Surface Editor panel.

    Does NOT report each input's current value - LightWave's
    LWNodeInputFuncs.evaluate_scalar/evaluate_vector both failed live
    needing extra shading context this connector has no way to supply
    outside an active render. Use lw_get_node_values for the values
    (read from the saved graph instead), and lw_get_node_channel for an
    enveloped parameter's keyframes."""
    return json.dumps(_query("get_node_inputs", "%s|%s" % (surface, node)))


@mcp.tool()
def lw_get_node_channel(surface: str = "CONNECTOR", node: str = "Principled BSDF (1)",
                         channel: str = "Roughness") -> str:
    """Read a node parameter's real keyframe data (ROADMAP3.md item 2) -
    frame/time, value, and interpolation shape, the same shape
    lw_get_channels already reports for item transform channels. `node`
    must match lw_get_surface_nodes' node_name, `channel` must match one
    of lw_get_node_inputs' parameter names.

    This was the core question of a full staged investigation (see
    PLAN.md "Node Editor / PrincipledBSDF nodes" for the complete
    writeup): the real path mirrors ROADMAP2.md item 9's item-channel
    discovery almost exactly. LWSurfaceFuncs().chanGrp(surf) is a
    surface's own top-level channel group; one nextGroup() hop reaches a
    "Nodes" container; a second nextGroup() hop within "Nodes", matched
    by name, reaches the specific node's own group; nextChannel() within
    THAT group finds the parameter - but only once the input has an envelope
    (lw_set_node_envelope, or its "E" button). An un-enveloped
    parameter's group has zero channels (confirmed live: not a crash,
    legitimately empty), and the exact same parameter appears the
    instant an envelope is added. Once found, channelEnvelope()/
    nextKey()/keyGet() are the identical, already-proven-safe calls
    lw_get_channels already uses.

    Confirmed live end to end: after enveloping Principled BSDF's
    "Roughness", this correctly read back value 0.1 at frame 0, matching
    the UI's "10.0%" exactly. Reports "channel not found" for any
    parameter that hasn't been enveloped - the current boundary,
    not a bug."""
    return json.dumps(_query("get_node_channel", "%s|%s|%s" % (surface, node, channel)))


@mcp.tool()
def lw_probe_surf() -> str:
    """DIAGNOSTIC, temporary: lists SURF_* constants from lwsdk, routed
    through lw_mcp_ring.py. Will be replaced by lw_get_surface_info."""
    return json.dumps(_query("probe_surf"))


@mcp.tool()
def lw_probe_node_write() -> str:
    """DIAGNOSTIC, temporary: safe dir() scan (zero risk) of the
    node-related SDK classes found during ROADMAP3.md item 2's read-side
    investigation (LWNodeFuncs/LWNodeEditorFuncs/LWNodeInputFuncs/
    LWNodeOutputFuncs/LWNodeUtilityFuncs/LWNodeDrawFuncs/
    LWNodeMenuFuncs), filtered for write-suggestive method names
    (add/create/new/insert/remove/delete/connect/set/etc.). Step 1 of
    the Node Editor writing investigation - no live SDK calls beyond
    constructing fresh instances and introspecting them, following the
    same staged discipline the read-side investigation used. Will be
    removed once the real write API shape is known and permanent tools
    are shipped."""
    return json.dumps(_query("probe_node_write"))


@mcp.tool()
def lw_probe_node_write_sigs() -> str:
    """DIAGNOSTIC, temporary: step 2 of the Node Editor writing
    investigation. Calls each write-candidate method found by
    lw_probe_node_write with zero arguments and captures the resulting
    Python TypeError message - the same safe signature-discovery
    technique already used for evaluate_scalar/evaluate_vector during
    the read-side investigation. Cannot touch scene state: a bad
    argument count fails in Python before any native LightWave call is
    made."""
    return json.dumps(_query("probe_node_write_sigs"))


# LightWave's own node types, by the name it stores (not always the one it shows:
# "Vec Mul" is shown as Multiply), read from object files it saved.
_NODE_TYPES = ("Add", "Add Materials", "Bump Layer", "Clamp", "Color", "Color Layer",
               "Conductor", "Crackle", "Crumple", "Dielectric", "Fresnel", "Gradient", "Honeycomb", "Image", "Incidence",
               "Multiply Material", "NormalMap", "Occlusion", "Principled BSDF", "SSS", "Scalar",
               "Scalar Layer", "Standard", "Turbulence", "Turbulence2D", "Turbulent Noise",
               "Vec Add", "Vec Add 4", "Vec Mul", "Vertex Color")


@mcp.tool()
def lw_add_node(surface: str = "CONNECTOR", node_type: str = "Principled BSDF",
                x: int = 0, y: int = 0, unlisted: bool = False) -> str:
    """Create a new, unconnected node in a surface's node graph (Node
    Editor writing, step 1). Returns the new node's node_name (e.g.
    "Principled BSDF (2)" - one past the highest existing instance) and
    server_user_name, ready for lw_connect_nodes / lw_get_node_inputs.
    `x`/`y` place it in the Node Editor's graph view (default 0, 0 - the
    origin, where it can overlap other nodes); larger values go left/up,
    roughly a pixel per unit - see lw_move_node for the details.

    `node_type` is one of LightWave's stored type names; a wrong one is refused
    with the list of known ones (Multiply is "Vec Mul", Constant is a category:
    use "Color" or "Scalar"). A type that is already in the graph is accepted
    too. For another one, such as a plug-in's, set `unlisted`, but only with a
    server_user_name that lw_get_surface_nodes gave for a real node.

    **CRITICAL, confirmed live: an invalid `node_type` freezes Layout.**
    An unknown type pops a modal "Plug-in Missing: No plug-in of type
    NodeHandler found..." dialog that freezes Layout's main thread until
    a human clicks "No" - the same failure shape as the Content
    Directory dialog from ROADMAP2.md item 3.

    Uses the same save/rewrite/load route as lw_connect_nodes: saves
    the graph as ASCII, appends a minimal node block (empty data, so
    the node starts from its own defaults), loads it back, and confirms
    the node exists afterwards. It does NOT use LWNodeEditorFuncs.addNode
    any more: nodes made by addNode look normal but poison the graph -
    a later load of it never returns and wedges the connector until
    Layout restarts (confirmed live twice; the identical load over a
    hand-added node worked), and they plausibly caused every
    LWNodeEditorFuncs.connect freeze too. A graph that still contains
    an addNode-made node from an older version of this tool will hang
    here as well - restart Layout without saving first.

    Close and reopen an open Surface Editor to see changes; safest with
    the Node Editor closed. See PLAN.md "Node Editor writing"."""
    if not unlisted and node_type not in _NODE_TYPES:
        graph = _query("get_surface_nodes", surface)
        nodes = (graph.get("result") or {}).get("nodes")
        if nodes is None:
            return json.dumps(graph)
        if node_type not in [node["server_user_name"] for node in nodes]:
            return json.dumps({"error": "%s is not a known node type, and a wrong one freezes "
                                        "Layout" % node_type, "known": list(_NODE_TYPES)})
    return json.dumps(_query("add_node", "%s|%s|%d|%d" % (surface, node_type, x, y)))


@mcp.tool()
def lw_connect_nodes(surface: str = "CONNECTOR", from_node: str = "Principled BSDF (1)",
                     to_node: str = "Surface", input_name: str = "Material",
                     output_name: str = "") -> str:
    """Wire one node's output into another node's input in a surface's
    node graph (Node Editor writing, step 2), replacing whatever fed
    that input before.

    `from_node`/`to_node` are node_name values from lw_get_surface_nodes
    (e.g. "Principled BSDF (1)"); `to_node="Surface"` is the root output
    node; on a light (`surface="light:<name>"`) that is "Light Shader". `input_name` is an input on `to_node` as listed by
    lw_get_node_inputs (for "Surface": Material, Normal, Bump,
    Displacement, Clip - its OpenGL input can't currently be addressed).
    `output_name` selects an output on `from_node`; empty means its
    first output (Principled BSDF has exactly one, "Material"). Unknown
    node/socket names return an error listing what's available, and
    nothing changes. To wire in a node that isn't in the graph yet, add
    it with lw_add_node first.

    Does NOT call LWNodeEditorFuncs.connect: that made the connection
    but froze Layout's UI in all three live runs (it had to be killed
    from Task Manager each time). Instead it saves the surface's whole
    graph as ASCII, rewrites the file's "{ Connections }" block (which
    names every wire by node and socket name), and loads it back -
    confirmed live to replace the graph exactly with Layout staying
    responsive. The graph is then saved again and the result reports
    the connections LightWave actually has afterwards (`connected`:
    true/false), plus the `before` list.

    An open Surface Editor does not refresh: close and reopen it to see
    the new Material. Safest with the Node Editor closed - the load
    route has only been tested that way. See PLAN.md "Node Editor
    writing" for the full investigation."""
    return json.dumps(_query("connect_nodes", "%s|%s|%s|%s|%s"
                             % (surface, from_node, to_node, input_name, output_name)))


@mcp.tool()
def lw_disconnect_nodes(surface: str = "CONNECTOR", to_node: str = "Surface",
                        input_name: str = "Material") -> str:
    """Remove the wire feeding one input in a surface's node graph -
    the counterpart of lw_connect_nodes, using the same save/rewrite/
    load route (not LWNodeEditorFuncs.connect/disconnect). `to_node` is
    a node_name from lw_get_surface_nodes ("Surface" for the root
    output node) and `input_name` an input on it. Returns an error if
    nothing is connected there. Reports `disconnected` and the
    connections LightWave has afterwards. Close and reopen an open
    Surface Editor to see the change; safest with the Node Editor
    closed."""
    return json.dumps(_query("disconnect_nodes", "%s|%s|%s" % (surface, to_node, input_name)))


@mcp.tool()
def lw_remove_node(node: str, surface: str = "CONNECTOR") -> str:
    """Delete a node from a surface's node graph, together with every
    wire to or from it. `node` is a node_name from lw_get_surface_nodes
    (e.g. "Principled BSDF (1)"); "Surface" and "Input" are built into
    every surface and are refused. Reports `removed`, the wires that
    went with it (`wires_removed`), and the nodes and connections
    LightWave has afterwards.

    Removing the node that feeds Surface > Material leaves the surface
    with no material - connect another one first (lw_connect_nodes) if
    that isn't intended.

    Uses the same save/rewrite/load route as lw_add_node and
    lw_connect_nodes (drops the node's block and its wires from the
    saved graph text, then loads it back), not
    LWNodeEditorFuncs.destroyNode - the node SDK's direct mutators have
    proven unsafe here (see lw_add_node). Close and reopen an open
    Surface Editor to see the change; safest with the Node Editor
    closed."""
    return json.dumps(_query("remove_node", "%s|%s" % (surface, node)))


@mcp.tool()
def lw_move_node(node: str, x: int, y: int, surface: str = "CONNECTOR") -> str:
    """Reposition a node in the Node Editor's graph view - purely
    cosmetic, no effect on shading. `node` is a node_name from
    lw_get_surface_nodes (any node, including "Surface" and "Input").
    `x`/`y` are the graph's own stored coordinates, as they appear in
    LightWave's saved node data. Reports `before`, the `coordinates`
    LightWave has afterwards, and `moved`.

    Confirmed live: both axes run BACKWARDS - a larger x moves a node
    left, a larger y moves it up - at roughly 1 screen pixel per unit at
    100% zoom (1.5-1.9 before the Node Editor has ever been opened).
    Exact screen placement isn't predictable: opening the Node Editor
    makes LightWave rewrite the stored coordinates in its own frame
    (a node set to -200, 100 read back as -421, -185 afterwards), so use
    this to space nodes apart - a few hundred units is plenty - and the
    Node Editor's own "Tidy Nodes" button for a proper layout. The
    Surface node is stored almost on top of Input and can hide behind
    it; move it clear if needed.

    Same save/rewrite/load route as the other node tools (rewrites the
    node's Coordinates line), not LWNodeEditorFuncs.setXY. Close and
    reopen the Node Editor to see the change."""
    return json.dumps(_query("move_node", "%s|%s|%d|%d" % (surface, node, x, y)))


@mcp.tool()
def lw_get_node_values(node: str, surface: str = "CONNECTOR") -> str:
    """Read every stored input value of a node - e.g. a Principled
    BSDF's Color, Roughness, Metallic - which lw_get_node_inputs can't
    (LWNodeInputFuncs' evaluate calls only work during a render). Each
    input reports `name`, `format`, `type` and `value` (a list).

    Values are in LightWave's internal units: "Percent" is a fraction
    (Roughness 10% = 0.1), "Color" is 0-1 per channel (200/255 =
    0.784), "Distance" is in metres, "Float" is a plain number. `type`
    is "vparam" (one number), "vparam3" (three) or "int" (a whole
    number); "unsupported" means a shape this connector doesn't parse
    (none seen yet), with no value. Inputs that only take a wire (e.g.
    Principled's Projection, Normal, Bump) have no stored value and
    aren't listed.

    Each input also reports `enveloped`. An animated (enveloped) input's
    animation is NOT in the saved graph - confirmed live, Roughness
    keyed 10% -> 50% still showed its plain stored 0.1 there - so its
    `value` is only the static base value, which the envelope
    overrides. For those, `envelope` holds the real keys (frame, value,
    shape) from the surface's animation channels, the same data
    lw_get_node_channel reads.

    SIMPLE NODES (Color, Scalar, Image, Gradient, the textures...) have more
    types: "number" (a setting such as Axis or Blending), "text" (a name, such as
    UV), "image" (a file path, "" for none; <UDIM> stands for the number in a tile
    set) and "keys" (a Gradient's colors: a list of {position, color, alpha, shape}). They have no `format`; colors are 0-1 and
    angles radians. Reading these needs LightWave on this machine.

    COLOR LAYER, SCALAR LAYER and BUMP LAYER nodes hold the older layered textures
    and answer with `layers`, the lowest first. Each has type (image, procedural or
    gradient), on, blend, opacity (a fraction), inverted, and what its type has:
    image, projection, uv_map and wrap; pattern, value and settings; or input and
    keys. Rotation is in degrees here. `animated` holds the keys of animated values,
    which override the plain ones. lw_set_texture_layer, lw_add_texture_layer and
    lw_remove_texture_layer change them.

    Works by saving the surface's graph as ASCII and parsing the node's
    block - read-only, nothing is loaded back."""
    reply = _query("get_node_values", "%s|%s" % (surface, node))
    result = reply.get("result")
    if isinstance(result, dict) and result.get("inputs") == [] and _host_is_local():
        text, why = _node_graph(surface, "export")
        try:
            found = lw_mcp_nodevalues.values(text.split("\n"), node) if text else []
            layers = lw_mcp_nodevalues.layers(text.split("\n"), node) if text else None
        except ValueError as exc:
            found, layers, why = [], None, str(exc)
        if why:
            result["simple_values_error"] = why
        moving = any(v["curves"] for v in found + (layers or []))
        fps = (_timing() or {}).get("fps") if moving else None
        if layers is not None:
            result["layers"] = [_public_layer(layer, fps) for layer in layers]
        for value in found:
            entry = {"name": value["name"], "format": None, "type": value["type"],
                     "value": _simple_public(value), "enveloped": bool(value["curves"])}
            if value["curves"]:
                entry["envelope"] = _simple_curves(value, fps)
            result["inputs"].append(entry)
    return json.dumps(reply)


# How a gradient gets to a key from the one before it, by the number LightWave
# stores (measured in renders).
_GRADIENT_SHAPES = ("spline", "linear", "stepped")


def _simple_public(found):
    value = found["value"]
    if found["type"] == "keys":
        return [{"position": key["position"], "color": key["color"], "alpha": key["alpha"],
                 "shape": _GRADIENT_SHAPES[key["mode"]] if 0 <= key["mode"] < 3 else key["mode"]}
                for key in value]
    if found["type"] == "image" and value:
        return _full_path(value)
    if found["type"] == "number" and value == int(value):
        return int(value)
    return value


def _tidy(value):
    """0.6 for the 0.60000002 LightWave writes, in lists and dicts too."""
    if isinstance(value, float):
        return round(value, 6)
    if isinstance(value, list):
        return [_tidy(part) for part in value]
    if isinstance(value, dict):
        return {name: _tidy(part) for name, part in value.items()}
    return value


def _public_layer(layer, fps):
    """A texture layer as lw_get_node_values shows it."""
    out = {name: _tidy(value) for name, value in layer.items() if name != "curves"}
    if out.get("image"):
        out["image"] = _full_path(out["image"])
    if "keys" in out:
        out["keys"] = _simple_public({"type": "keys", "value": out["keys"]})
    if "rotation" in out:
        out["rotation"] = [round(math.degrees(angle), 4) for angle in layer["rotation"]]
    if layer["curves"]:
        out["animated"] = {}
        for name, curves in layer["curves"].items():
            turn = 180 / math.pi if name == "rotation" else 1
            for curve in curves:
                for key in curve["keys"]:
                    key["value"] = round(key["value"] * turn, 5)
            out["animated"].update(_simple_curves({"name": name, "curves": curves}, fps))
    return out


def _simple_curves(found, fps):
    """{channel: keys}, with the channel names LightWave uses (Color.R, Rotation.H)."""
    name, plain = found["name"], found["name"].lower()
    parts = ("RGB" if "color" in plain else "HPB" if "rotation" in plain else "XYZ")
    names = [name] if len(found["curves"]) == 1 else ["%s.%s" % (name, part) for part in parts]
    return {channel: [{"frame": round(key["time"] * fps, 4) if fps else None,
                       "time_seconds": key["time"], "shape": key["shape"], "value": key["value"]}
                      for key in curve["keys"]]
            for channel, curve in zip(names, found["curves"])}


def _simple_value(found, value):
    """`value` in the form lw_mcp_nodevalues writes. Raises ValueError."""
    kind, name = found["type"], found["name"]
    if kind in lw_mcp_nodevalues.SIZES:
        size = lw_mcp_nodevalues.SIZES[kind]
        parts = value if isinstance(value, list) else [value]
        if len(parts) != size or not all(_is_number(p) for p in parts):
            raise ValueError("%s takes %s" % (name, "one number" if size == 1 else "three numbers"))
        return [float(p) for p in parts]
    if kind == "number":
        parts = value if isinstance(value, list) else [value]
        if len(parts) != 1 or not _is_number(parts[0]):
            raise ValueError("%s takes one number" % name)
        return parts[0]
    if kind in ("text", "image"):
        if not isinstance(value, str) or re.search(r'["\r\n]', value):
            raise ValueError("%s takes a text without quotes" % name)
        if kind == "image" and value and not _is_abs_path(value):
            raise ValueError("%s takes the absolute path of a picture, or \"\" for none" % name)
        return value
    if kind != "keys":
        raise ValueError("%s has a form this tool doesn't handle" % name)
    if not isinstance(value, list):
        raise ValueError("Keys takes a list of {position, color, alpha, shape}")
    keys = []
    for key in value:
        if not isinstance(key, dict) or set(key) - {"position", "color", "alpha", "shape"}:
            raise ValueError("each gradient key is {position, color, alpha, shape}: %r" % (key,))
        color = key.get("color")
        if (not _is_number(key.get("position")) or not isinstance(color, list) or len(color) != 3
                or not all(_is_number(p) for p in color) or not _is_number(key.get("alpha", 1))
                or key.get("shape", "linear") not in _GRADIENT_SHAPES):
            raise ValueError("a gradient key needs a position and a color [r, g, b]; alpha is a "
                             "number and shape spline, linear or stepped: %r" % (key,))
        keys.append({"position": key["position"], "color": color, "alpha": key.get("alpha", 1),
                     "mode": _GRADIENT_SHAPES.index(key.get("shape", "linear"))})
    return sorted(keys, key=lambda k: k["position"])


def _simple_same(kind, sent, held):
    def close(a, b):
        return abs(a - b) <= 1e-5 * max(1.0, abs(a))
    if kind == "keys":
        return len(sent) == len(held) and all(
            close(a["position"], b["position"]) and close(a["alpha"], b["alpha"])
            and a["mode"] == b["mode"] and all(map(close, a["color"], b["color"]))
            for a, b in zip(sent, held))
    if kind == "image" and sent and held:
        return _same_path(sent, _full_path(held))
    if kind in ("text", "image"):
        return sent == held
    if kind == "number":
        return close(sent, held)
    return len(sent) == len(held) and all(map(close, sent, held))


def _picture_to_set(path, found, every, lines):
    """({"linear", "tile"} for lw_mcp_nodevalues.with_value, tiles, error) for a picture.
    A normal map has to be linear, and a linear mark on the old picture stays."""
    normal = any(entry["name"] == "InvertY" for entry in every)
    linear = normal or lw_mcp_nodevalues.marked_linear(lines, found)
    tiles, first = [], path
    if lw_mcp_nodevalues.TILES in path:
        first = path.replace(lw_mcp_nodevalues.TILES, "1001")
        if os.path.isdir(os.path.dirname(first)):
            tiles = lw_mcp_maps.tiles_beside(first)
        if not tiles:
            return None, [], "no tiles found for %s" % path
    elif linear:
        # It is loaded with the graph: lw_load_image would give it the color space for files.
        if not os.path.isfile(path):
            return None, [], "file does not exist: %s" % path
    else:
        loaded = json.loads(lw_load_image(path))
        if "error" in loaded:
            return None, [], loaded["error"]
    return {"linear": linear, "tile": tiles[0] if tiles else 1001}, tiles, None


def _files_are_linear():
    """Whether pictures without a color space of their own are taken as linear."""
    slots = (_query("get_color_space").get("result") or {}).get("slots", {})
    return {slots.get(slot) for slot in ("8bit_files", "float_files", "palette_files")} <= {"Linear"}


def _set_simple_input(surface, node, input_name, value):
    """Set a value of a simple node: a reply, or None if the node has none."""
    text, why = _node_graph(surface, "export")
    if text is None:
        return None
    lines = text.split("\n")
    try:
        every = lw_mcp_nodevalues.values(lines, node)
        if not every:
            return None
        found = lw_mcp_nodevalues.find(lines, node, input_name)
        if found is None:
            return {"error": "%s has no value called %s" % (node, input_name),
                    "available": [entry["name"] for entry in every]}
        if found["curves"]:
            return {"error": "%s is animated, so its stored value is overridden - not changed. "
                             "Use lw_set_node_envelope or lw_remove_node_envelope" % input_name}
        block = [line.strip() for line in lines[found["block"][0]:found["block"][1]]]
        if found["type"] == "keys" and "ShowInput 1" in block:
            return {"error": "this gradient has keys that are open for wiring; replacing them "
                             "would lose the wires - not changed"}
        new = _simple_value(found, value)
        picture, tiles, before = {}, [], lines
        if found["type"] == "image" and new:
            picture, tiles, why = _picture_to_set(new, found, every, lines)
            if why:
                return {"error": why}
        lines, why = _load_node_graph(
            surface, lw_mcp_nodevalues.with_value(lines, found, new, **picture))
        if why:
            return {"error": why}
        now = lw_mcp_nodevalues.find(lines, node, found["name"])
    except ValueError as exc:
        return {"error": str(exc)}
    if now is None or now["type"] != found["type"] or not _simple_same(found["type"], new,
                                                                       now["value"]):
        reply = {"error": "loaded, but the value read back is not what was sent",
                 "read": now and _simple_public(now)}
        if found["type"] == "image":
            _, why = _load_node_graph(surface, before)
            reply["error"] = ("LightWave uses the picture it has loaded already (`read`), a tile set "
                              "instead of one tile or the reverse; remove that one with "
                              "lw_remove_image first. " + ("The old picture could not be put back: %s"
                                                           % why if why else "Not changed"))
        return reply
    result = {"surface": surface, "node": node, "input": found["name"],
              "before": _simple_public(found), "value": _simple_public(now), "set": True}
    wires = re.findall(r'NodeName "([^"]*)"\s+InputName "([^"]*)"\s+InputNodeName "([^"]*)"',
                       "\n".join(lines[lines.index("{ Connections"):]))
    plain = lw_mcp_nodevalues.plain
    feeding = next((c for a, b, c in wires if a == node and plain(b) == plain(found["name"])), None)
    if tiles:
        result["tiles"] = tiles
    if feeding:
        result["warning"] = "a wire feeds this input (from %s), so it overrides this value" % feeding
    elif picture.get("linear") and not lw_mcp_nodevalues.marked_linear(lines, now) \
            and not _files_are_linear():
        result["warning"] = ("this picture was loaded before, so it keeps its color space; set its "
                             "RGB space to Linear in the Image Editor")
    return {"result": result}


@mcp.tool()
def lw_set_node_input(node: str, input_name: str, value: Union[float, str, list],
                      surface: str = "CONNECTOR") -> str:
    """Set one input value on a node - e.g. a Principled BSDF's
    Roughness or Color. `node` is a node_name from lw_get_surface_nodes;
    `input_name` one listed by lw_get_node_values.

    `value` uses LightWave's internal units, exactly as
    lw_get_node_values reports them: one number for a "vparam" or "int"
    input (Percent as a fraction - 25% is 0.25; Distance in metres), and
    a list of three 0-1 numbers for a "vparam3" Color (e.g. [1, 0, 0]
    for red). The wrong count, or a fraction for an "int" input, is
    refused without changing anything.

    SIMPLE NODES (Color, Scalar, Image, Gradient, the textures...) take what their
    `type` in lw_get_node_values says: "number" one number, "text" a name, "image"
    a picture's absolute path (loaded into the Image Editor if needed; "" clears
    it; "rock_Color.<UDIM>.png" is a whole tile set, listed in `tiles`), and "keys" a Gradient's whole list of [{"position": 0, "color": [1, 0, 0],
    "alpha": 1, "shape": "linear"}], alpha and shape being optional; `shape` (spline,
    linear or stepped) is the way to that key from the one before. Names may
    be written with or without spaces. A NormalMap node takes its picture the same way,
    marked as linear color; set its Mapping to 5 and its UV to the UV map's name. These need LightWave on this machine.

    Same save/rewrite/load route as the other node tools: rewrites that
    input's value line in the saved graph, loads it back, then re-saves
    and reports `before`, the `value` LightWave actually holds, and
    `set`. Adds a `warning` when a wire feeds the input, since the wire
    then overrides the value. Refuses an animated (enveloped) input,
    listing its keys instead - its stored value is overridden by the
    envelope, so changing it would do nothing. Also refuses, like every tool that
    loads a graph, a surface with a texture layer that has a reference object, since
    LightWave would drop it. Close and reopen an open Surface Editor to see the
    change."""
    parts = value if isinstance(value, list) else [value]
    reply = {"result": {"error": "%s on %s doesn't take such a value" % (input_name, node)}}
    if parts and all(_is_number(part) for part in parts):
        reply = _query("set_node_input", "%s|%s|%s|%s"
                       % (surface, node, input_name, json.dumps(value)))
    held = reply.get("result")
    if isinstance(held, dict) and "error" in held and _host_is_local():
        simple = _set_simple_input(surface, node, input_name, value)
        if simple is not None:
            return json.dumps(simple)
    return json.dumps(reply)


# --- Material from texture maps (PLAN.md "Material from texture maps") ---

def _surface_files(surface):
    """(paths of the scene's object files with this surface, None) or (None, error)"""
    listed = json.loads(lw_list_surfaces())
    if "error" in listed:
        return None, listed["error"]
    scene = (_query("get_scene_info").get("result") or {}).get("filename") or ""
    content = _content_directory()
    found = []
    for row in listed["result"]["objects"]:
        if surface in (row.get("surfaces") or []):
            path = lw_mcp_scenefile.find(row["file"], scene, content)
            if path and path not in found:
                found.append(path)
    return found, None


def _displacement_base(surface):
    """What moves when the surface is displaced: ({"objects": [(id, switched on, its
    distance)], "distance": the one to keep or None, "polygons", "subpatches"}, None) or
    (None, error). The distance counts for all surfaces of an object, so one in use is kept.
    Copies and layers are objects of their own here."""
    text, why = _scene_text()
    if text is None:
        return None, why
    scene = (_query("get_scene_info").get("result") or {}).get("filename") or ""
    content, files, objects, counts = _content_directory(), {}, [], [0, 0]
    for item in lw_mcp_scenefile.items(text):
        name = item["file"]
        if not name:
            continue
        if name not in files:
            path = lw_mcp_scenefile.find(name, scene, content)
            files[name] = lw_mcp_lwo.polygons(_read_bytes(path), surface) if path else {}
            counts = [sum(row) for row in zip(counts, *files[name].values())]
        if item["layer"] in files[name]:
            now = _object_properties(item["id"])
            if now is None:
                return None, "could not read object %s" % item["id"]
            objects.append((item["id"], bool(now["flags"]["bump_enable"]), now["bump_distance"]))
    if not objects:
        return None, "no object in the scene has polygons with this surface"
    used = sorted({distance for _, on, distance in objects if on and distance})
    if len(used) > 1:
        return None, ("objects with this surface have different bump distances (%s), so they can't "
                      "move alike; set one with lw_set_object_properties first"
                      % ", ".join("%.4g" % distance for distance in used))
    return {"objects": objects, "distance": used[0] if used else None,
            "polygons": counts[0], "subpatches": counts[1]}, None


def _switch_displacement(item, on, distance):
    """Set an object's displacement switch and distance. None, or what went wrong."""
    now = _object_properties(item)
    if now is None:
        return "could not read object %s" % item
    lw = _layout()
    lw.SelectItem(item)
    lw.BumpDisplacementDistance(distance)
    if bool(now["flags"]["bump_enable"]) != on:
        lw.BumpDisplacement()
    deadline = time.monotonic() + 3
    while True:
        now = _object_properties(item)
        if now and bool(now["flags"]["bump_enable"]) == on and abs(
                now["bump_distance"] - distance) <= 1e-5 * max(1, distance):
            return None
        if time.monotonic() > deadline:
            return "object %s did not take its displacement switch and distance" % item
        time.sleep(0.1)


def _uv_map(surface, files, wanted):
    """The UV map to use, or ValueError with what there is to choose from."""
    every, used = [], []
    for path in files:
        names, best = lw_mcp_lwo.uv_maps(_read_bytes(path), surface)
        every += [name for name in names if name not in every]
        used += [name for name in best if name not in used]
    if wanted is not None:
        if files and wanted not in every:
            raise ValueError("the object has no UV map called %s; it has: %s"
                             % (wanted, ", ".join(every) or "none"))
        return wanted
    if not files:
        raise ValueError("no saved object file has the surface %s, so its UV map can't be looked "
                         "up; name it with uv" % surface)
    if len(used) == 1:
        return used[0]
    if not every:
        raise ValueError("the object has no UV map, which texture maps need; make one in Modeler")
    raise ValueError("%s; name the one to use with uv"
                     % ("the surface is in several UV maps: %s" % ", ".join(used) if used else
                        "the surface is in none of the object's UV maps: %s" % ", ".join(every)))


def _pick_set(found, folder, material, surface):
    """The set of maps to use, by name or because only one fits the surface."""
    def flat(name):
        return re.sub(r"[^a-z0-9]", "", name.lower())
    names = ", ".join(one["name"] or "(no name)" for one in found)
    if not found:
        raise ValueError("no file in %s has a name that ends like a texture map (BaseColor, "
                         "Roughness, Normal...); give the files as {map: path} or say how the "
                         "names end with naming" % folder)
    if material is not None:
        fits = [one for one in found if flat(one["name"]) == flat(material)]
        fits = fits or [one for one in found if flat(one["name"]).endswith(flat(material))]
        fits = fits or [one for one in found if flat(material) in flat(one["name"])]
        if len(fits) != 1:
            raise ValueError("%s maps here fit the name %s; there are: %s"
                             % ("several" if fits else "no", material, names))
        return fits[0]
    if len(found) == 1:
        return found[0]
    fits = [one for one in found if flat(surface) and flat(one["name"]).endswith(flat(surface))]
    if len(fits) != 1:
        raise ValueError("the folder has maps of several materials, name one with material: %s"
                         % names)
    return fits[0]


def _texture_sets(folder, naming):
    if not isinstance(folder, str) or not _is_abs_path(folder) or not os.path.isdir(folder):
        raise ValueError("there is no folder %s (give an absolute path)" % folder)
    return lw_mcp_maps.sets([os.path.join(folder, name).replace("\\", "/")
                             for name in os.listdir(folder)
                             if os.path.isfile(os.path.join(folder, name))], naming)


@mcp.tool()
def lw_find_texture_maps(folder: str, naming: dict = None) -> str:
    """Which texture maps are in a folder, by how their file names end: BaseColor, Roughness,
    Normal_OpenGL, AO... with or without a size (4K) and a tile number (.1001). Reads the
    names only and changes nothing. Returns the `sets`, one for each material, with `maps`
    {map: file and tiles}, and `not_recognised` pictures. `also` lists files that are a second
    one of the same map; they are not used.

    Maps: color, ao, roughness, gloss, metallic, specular, orm (occlusion, roughness and
    metallic packed in red, green and blue), normal, height, opacity, emissive. `naming` adds
    endings of your own: {"color": ["Farbe"], "roughness": ["rau"]}. Put a material on a
    surface with lw_set_texture_maps."""
    if not _host_is_local():
        return json.dumps({"error": "this reads a folder of the machine LightWave runs on, which "
                                    "must be this one"})
    try:
        found, other = _texture_sets(folder, naming)
    except (ValueError, OSError) as exc:
        return json.dumps({"error": str(exc)})
    for one in found:
        one["also"] = [os.path.basename(path) for path in one["also"]]
        if not one["also"]:
            del one["also"]
        for entry in one["maps"].values():
            entry["file"] = os.path.basename(entry["file"])
            if entry["green"] is None:
                del entry["green"]
            if not entry["tiles"]:
                del entry["tiles"]
    return json.dumps({"result": {"folder": folder, "sets": found,
                                  "not_recognised": [os.path.basename(p) for p in other]}})


@mcp.tool()
def lw_set_texture_maps(surface: str, maps: Union[str, dict], material: str = None,
                        uv: str = None, shader: str = "Principled BSDF", leave_out: list = None,
                        opacity: str = "clip", normal_green: str = None, bump: float = None,
                        repeat: bool = True, naming: dict = None, replace: bool = False,
                        displace: float = None, displace_zero: float = 0.5) -> str:
    """Build a surface's material from texture maps: one picture node for each map, wired to
    the shader, in one step.

    `maps` is a folder (see lw_find_texture_maps for what is recognised) or {map: file}, e.g.
    {"color": "C:/tex/a.png", "roughness": "C:/tex/b.png"}. When a folder has several
    materials, the one named like the surface is taken; otherwise name it with `material`.
    Tiles (UDIM, .1001 .1002) are loaded as one picture. `uv` is the object's UV map, needed
    only when the surface is in several. `leave_out` names maps not to use.

    `shader` is Principled BSDF (the one made for such maps) or Standard. Color is multiplied
    by ao. `opacity` "clip" cuts the surface away where the map is black; "transparency" makes
    it see-through by degrees. `normal_green` "up" (OpenGL) or "down" (DirectX) is read from
    the file name if it says so, and taken as up if not: when bumps look like dents, set
    "down". `repeat` False shows the picture once.

    A height map only shades the surface, with the strength `bump` (1). `displace` really
    moves it: the metres between black and white, e.g. 0.05 (negative pushes in).
    `displace_zero` is the grey that stays where it is: 0.5 (mid grey, usual), or 0 when black
    is the flat part. Only points move, so the surface needs many polygons or subpatches
    (Object Properties `patch_level` [display, render] sets how fine); `warnings` says when there
    are few. Then `bump` is 0 unless given. The switch for it is the object's and is saved with
    the scene. lw_get_bounds measures the moved shape.

    Maps that are blank all over are left out. The result says what every map feeds, what was
    not used and why, and `warnings`. A surface that already has texture nodes is refused
    unless `replace` is True: the old nodes are gone then. Inputs without a map keep their
    values. Not saved until lw_save_object; close and reopen an open Surface Editor to see it.
    Look at the result with lw_snapshot."""
    def fail(message, **more):
        return json.dumps(dict({"error": message}, **more))

    if not _host_is_local():
        return fail("this exchanges files with LightWave, which must be on this machine")
    if shader not in lw_mcp_maps.SHADERS:
        return fail("shader must be %s" % " or ".join(lw_mcp_maps.SHADERS))
    if opacity not in ("clip", "transparency"):
        return fail("opacity must be clip or transparency")
    if normal_green not in (None, "up", "down"):
        return fail("normal_green must be up or down")
    if bump is None:
        bump = 1.0 if displace is None else 0
    if not _is_number(bump) or not math.isfinite(bump):
        return fail("bump must be a number")
    if displace is not None and not (_is_number(displace) and math.isfinite(displace) and displace):
        return fail("displace must be a distance in metres, not 0")
    if not _is_number(displace_zero) or not 0 <= displace_zero <= 1:
        return fail("displace_zero must be from 0 (black) to 1 (white)")
    for name in (surface, uv or ""):
        if re.search(r'["\r\n]', name):
            return fail("a name can't have quotes in it")
    unused, warnings, chosen = {}, [], None
    try:
        if isinstance(maps, str):
            found, _ = _texture_sets(maps, naming)
            chosen = _pick_set(found, maps, material, surface)
            entries = chosen["maps"]
            if chosen["also"]:
                warnings.append("a map was there twice; not used: %s"
                                % ", ".join(os.path.basename(path) for path in chosen["also"]))
        elif isinstance(maps, dict) and maps:
            entries, names = {}, lw_mcp_maps.table(naming)
            for kind, path in maps.items():
                if kind not in lw_mcp_maps.KINDS:
                    return fail("there is no map called %s; known: %s"
                                % (kind, ", ".join(lw_mcp_maps.KINDS)))
                if not isinstance(path, str) or not _is_abs_path(path) or not os.path.isfile(path):
                    return fail("the %s map must be the absolute path of a file: %s" % (kind, path))
                path = path.replace("\\", "/")
                entries[kind] = {"file": path, "tiles": lw_mcp_maps.tiles_beside(path),
                                 "green": lw_mcp_maps.read_name(path, names)["green"]}
        else:
            return fail("maps must be a folder or {map: file}")
        for kind in leave_out or []:
            if kind not in lw_mcp_maps.KINDS:
                return fail("leave_out: there is no map called %s" % kind)
            if entries.pop(kind, None):
                unused[kind] = "left out as asked"
        files, why = _surface_files(surface)
        if why:
            return fail(why)
        uv = _uv_map(surface, files, uv)
        by_file = {kind: [entry["file"]] if not entry["tiles"] else
                   [re.sub(r"1\d{3}(\.[^.]+)$", lambda m: str(tile) + m.group(1), entry["file"])
                    for tile in entry["tiles"]] for kind, entry in entries.items()}
        matt = shader == lw_mcp_maps.SHADERS[0] and any(
            lw_mcp_lwo.glossy_reflections(_read_bytes(path), surface) is False for path in files)
        looked = lw_mcp_maps.ranges([path for kind in lw_mcp_maps.CAN_BE_BLANK
                                     for path in by_file.get(kind, [])])
    except (ValueError, OSError, IndexError, struct.error) as exc:
        return fail(str(exc))
    blank = set()
    for kind in list(entries):
        if all(path in looked for path in by_file[kind]):
            why = lw_mcp_maps.blank(kind, [looked[path] for path in by_file[kind]])
            if why:
                unused[kind] = why
                blank.add(kind)
                del entries[kind]
    if not entries:
        return fail("none of the maps would do anything - nothing was changed", not_used=unused)
    if "normal" in entries:
        if normal_green:
            entries["normal"]["green"] = normal_green
        elif entries["normal"]["green"] is None:
            warnings.append("the normal map's name doesn't tell which way its green goes; taken as "
                            "up (OpenGL). If bumps look like dents, use normal_green=\"down\"")
    tiles = sorted({tile for entry in entries.values() for tile in entry["tiles"]})
    for kind, entry in entries.items():
        gone = [tile for tile in tiles if tile not in entry["tiles"]]
        if gone and entry["tiles"]:
            warnings.append("%s has no picture for tile %s, so %s there" % (
                kind, ", ".join(map(str, gone)), "nothing is cut away"
                if kind == "opacity" else "it is black"))
    if matt:
        warnings.append("Glossy Reflections was off when the object was last saved (an older "
                        "object has it off), so metal and shine reflect nothing without radiosity. "
                        "No command sets it: turn it on in the Surface Editor")
    objects, factors, moved, switched = [], None, None, []
    if displace is not None:
        if "height" not in entries:
            return fail("displace needs a height map, and there is none%s - nothing was changed" % (
                ": " + unused["height"] if "height" in unused else ""), not_used=unused)
        try:
            found, why = _displacement_base(surface)
        except (ValueError, OSError, IndexError, struct.error) as exc:
            found, why = None, str(exc)
        if why:
            return fail(why)
        objects, base = found["objects"], found["distance"] or abs(displace)
        factors = (displace / base, -displace_zero * displace / base)
        moved = {"metres": sorted(round(grey * displace, 6) + 0.0
                                  for grey in (-displace_zero, 1 - displace_zero)),
                 "objects": [item for item, _, _ in objects],
                 "polygons": found["polygons"], "subpatches": found["subpatches"]}
        if found["subpatches"] <= found["polygons"] < 1000:
            warnings.append("only points move, and this surface has %d polygons that Layout can't "
                            "divide, so small shapes of the map are lost. Divide them in Modeler, or "
                            "make them subpatches" % found["polygons"])
    if len(files) > 1:
        warnings.append("several objects have a surface called %s and the surface tools can't tell "
                        "them apart; check which one changed" % surface)

    text, why = _node_graph(surface, "export")
    if text is None:
        return fail(why)
    before = text.split("\n")
    wired = _surface_shader(before)
    node = wired if wired and re.match(re.escape(shader) + r" \(\d+\)$", wired) else shader + " (1)"
    try:
        losing = lw_mcp_maps.other_nodes(before)
        if losing and not replace:
            return fail("the surface already has nodes that this would remove; pass replace=True "
                        "to do it", nodes=losing)
        nodes, wires, values, used, skipped = lw_mcp_maps.plan(
            entries, uv, shader, node, opacity, bump, repeat, factors)
        unused.update(skipped)
        if "metallic" in blank and "Metallic" not in [wire[1] for wire in wires] \
                and shader == lw_mcp_maps.SHADERS[0]:
            values["Metallic"] = 0.0
        after = lw_mcp_maps.graph(before, shader, node, nodes, wires)
    except (ValueError, StopIteration) as exc:
        return fail("could not read the surface's nodes: %s" % exc)

    def undo(message):
        _, why = _node_graph(surface, "import", text)
        for item, on, distance in switched:
            why = _switch_displacement(item, on, distance) or why
        return fail(message + (" - and the old material could not be put back: %s" % why if why
                               else " - the old material was put back"))

    # Before the nodes: Layout works out the new shape when those change, not for the switch.
    for item, on, distance in objects:
        if not on or distance != base:
            switched.append((item, on, distance))
            why = _switch_displacement(item, True, base)
            if why:
                return undo(why)
    lines, why = _load_node_graph(surface, after)
    if why:
        return undo(why)
    try:
        for name, value in values.items():
            lines, why = _load_node_graph(surface, _with_envelopes(
                lines, _find_node_input(lines, node, name), [], [value]))
            if why:
                return undo(why)
    except (ValueError, StopIteration, IndexError) as exc:
        return undo("could not set a value of the shader: %s" % exc)
    now = lw_mcp_maps.held(lines)
    linear = _files_are_linear()
    for kind, entry in entries.items():
        if kind not in used:
            continue
        got = next((picture for picture in now.values()
                    if _same_path(_full_path(picture["file"]), entry["file"])), None)
        if got is None:
            return undo("LightWave did not keep the %s picture" % kind)
        if len(entry["tiles"]) > 1 and not got["tiled"]:
            return undo("the %s picture is already loaded as a single one, so its other tiles would "
                        "be missing; remove it with lw_remove_image first" % kind)
        if kind not in ("color", "emissive") and not got["linear"] and not linear:
            warnings.append("%s was loaded before, so it keeps its color space; set its RGB space to "
                            "Linear in the Image Editor" % kind)
    result = {"surface": surface, "shader": node, "uv": uv,
              "maps": {kind: dict({"file": entries[kind]["file"], "feeds": feeds},
                                  **({"tiles": entries[kind]["tiles"]} if entries[kind]["tiles"]
                                     else {})) for kind, feeds in used.items()},
              "not_used": unused}
    if chosen:
        result["material"] = chosen["name"]
    if losing:
        result["removed_nodes"] = losing
    if moved:
        result["displacement"] = moved
    if warnings:
        result["warnings"] = warnings
    return json.dumps({"result": result})


def _same_layer(a, b):
    """Whether two layers as shown by _public_layer are alike, but for rounding."""
    if isinstance(a, dict) and isinstance(b, dict):
        return set(a) == set(b) and all(_same_layer(a[name], b[name]) for name in a)
    if isinstance(a, list) and isinstance(b, list):
        return len(a) == len(b) and all(map(_same_layer, a, b))
    if _is_number(a) and _is_number(b):
        return abs(a - b) <= 1e-4 * max(1.0, abs(a))
    return a == b


def _edit_layers(surface, node, picture, edit):
    """Change a layer node: `edit(lines)` gives (the new lines, the layer's number or
    None). `picture` is loaded first. Checks every layer after the load."""
    if not _host_is_local():
        return {"error": "this exchanges the node graph as a file, which needs LightWave on the "
                         "same machine as the server"}
    text, why = _node_graph(surface, "export")
    if text is None:
        return {"error": why}
    lines = text.split("\n")
    try:
        new, number = edit(lines)
        wanted = lw_mcp_nodevalues.layers(new, node)
        if picture:
            loaded = json.loads(lw_load_image(picture))
            if "error" in loaded:
                return loaded
        new, why = _load_node_graph(surface, new)
        if why:
            return {"error": why}
        held = lw_mcp_nodevalues.layers(new, node)
    except ValueError as exc:
        return {"error": str(exc)}
    wanted, held = ([_public_layer(layer, None) for layer in some or []]
                    for some in (wanted, held))
    result = {"surface": surface, "node": node, "layers": len(held)}
    if number is not None and number < len(held):
        result.update(layer=number, now=held[number])
    if len(wanted) != len(held):
        return {"error": "loaded, but the node now has %d layers, not %d" % (
            len(held), len(wanted)), "read": held}
    off = {}
    for n, (a, b) in enumerate(zip(wanted, held)):
        for name in sorted(set(a) | set(b)):
            same = _same_layer(a.get(name), b.get(name))
            if name == "image" and a.get(name) and b.get(name):
                same = _same_path(a[name], b[name])
            if not same:
                off["layer %d %s" % (n, name)] = {"sent": a.get(name), "held": b.get(name)}
    if off:
        return {"error": "loaded, but LightWave did not keep everything", "different": off}
    return {"result": result}


def _layer_picture(settings):
    """The picture to load for a layer's settings. Raises ValueError."""
    if not isinstance(settings, dict):
        raise ValueError("settings takes {name: value}, named as lw_get_node_values shows them")
    picture = settings.get("image")
    if picture and (not isinstance(picture, str) or not _is_abs_path(picture)):
        raise ValueError('image takes the absolute path of a picture, or "" for none')
    return picture


@mcp.tool()
def lw_set_texture_layer(node: str, layer: int, settings: dict,
                         surface: str = "CONNECTOR") -> str:
    """Change settings of one texture layer in a Color Layer, Scalar Layer or Bump
    Layer node. `layer` is its number in lw_get_node_values' `layers`, 0 being the
    lowest. Only the settings you name change, and they are named and written as
    shown there:

    - every layer: on, blend (normal, subtractive, difference, multiply, divide,
      alpha, texture displacement, additive), opacity (a fraction), inverted;
    - image: image (absolute path, "" for none), projection (planar, cylindrical,
      spherical, cubic, front, uv), uv_map, wrap [width, height] (reset, repeat,
      mirror, edge), wrap_amount, antialiasing (0 is off), pixel_blending, and
      bump_amplitude in a Bump Layer;
    - procedural: value (a color in a Color Layer, else a number), pattern
      (Turbulence, Fractal Noise, fBm, Crumple, Crust, Dots, Grid, Brick, Honeycomb,
      Bump Array, Wood, Smoky1, Smoky3) and settings ({name: number}, or all as a list);
      a new pattern starts with usual settings;
    - image and procedural: axis (x, y, z), position, size, rotation (degrees),
      falloff {"shape": "linear x", "amount": [x, y, z]}, world_coordinates;
    - gradient: input (such as "Previous Layer", "Incidence Angle", "Slope"),
      input_item, start, end, and keys (the whole list).

    An animated setting is refused. A reference object can't be set, and a surface with
    one is not changed, since LightWave would drop it. Saves the surface's graph, edits it, loads it back
    and compares every layer: anything LightWave didn't keep is an error that lists it.
    Needs LightWave on this machine. Reopen an open Surface Editor to see it."""
    try:
        picture = _layer_picture(settings)
        if not settings:
            raise ValueError("no settings given")
    except ValueError as exc:
        return json.dumps({"error": str(exc)})
    return json.dumps(_edit_layers(surface, node, picture, lambda lines: (
        lw_mcp_nodevalues.with_layer_changed(lines, node, layer, settings), layer)))


@mcp.tool()
def lw_add_texture_layer(node: str, type: str, settings: dict = None, at: int = None,
                         surface: str = "CONNECTOR") -> str:
    """Add a texture layer (`type`: image, procedural or gradient) to a Color Layer,
    Scalar Layer or Bump Layer node, on top of the others or as number `at` (0 is the
    lowest). `settings` are as for lw_set_texture_layer; the rest starts plain: normal
    blend at 100%, size 1 m, a planar image along z, the pattern Turbulence, or a
    gradient from black to white over the previous layer. The node comes from
    lw_add_node ("Color Layer"...) and does nothing until lw_connect_nodes wires it."""
    settings = {} if settings is None else settings
    try:
        picture = _layer_picture(settings)
    except ValueError as exc:
        return json.dumps({"error": str(exc)})
    return json.dumps(_edit_layers(surface, node, picture, lambda lines: (
        lw_mcp_nodevalues.with_layer_added(lines, node, type, settings, at))))


@mcp.tool()
def lw_remove_texture_layer(node: str, layer: int, surface: str = "CONNECTOR") -> str:
    """Remove one texture layer from a Color Layer, Scalar Layer or Bump Layer node.
    `layer` is its number in lw_get_node_values' `layers`; the ones above it move down
    by one. There is no undo; to only hide it, set `on` to false."""
    return json.dumps(_edit_layers(surface, node, None, lambda lines: (
        lw_mcp_nodevalues.with_layer_removed(lines, node, layer), None)))


@mcp.tool()
def lw_set_camera_resolution(width: int, height: int) -> str:
    """Set the render resolution (ROADMAP.md item 6 camera setup half).
    Wraps the native FrameSize(width, height) command - this is a
    scene-wide render global in LightWave, not a per-camera setting
    (LightWave only renders through one camera at a time, selected via
    SelectItem), despite the name suggesting otherwise."""
    try:
        _layout().FrameSize(width, height)
        return json.dumps({"result": "sent FrameSize %d %d" % (width, height)})
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})


@mcp.tool()
def lw_set_render_globals(threads: int = None, tile_size: int = None) -> str:
    """Set scene-wide render quality/performance settings (ROADMAP3.md
    item 3) - the biggest remaining "can trigger renders but can't
    configure them" gap this connector had. Wraps RenderThreads(threads)
    and RenderTileSize(tilesize), both already correctly taking real
    arguments in the stub.

    Confirmed live: `tile_size` directly updated Render Properties >
    Render > "Render Tile Size" (64 -> 32), no precondition. `threads`
    directly updated "Multithreading Limit" (e.g. 4 -> "4 Threads") AND
    correctly auto-unchecked "Automatic Multithreading" as a side
    effect, with no separate precondition command needed - a cleaner
    result than lw_set_camera's MotionBlur precondition."""
    lw = _layout()
    sent = []
    try:
        if threads is not None:
            lw.RenderThreads(threads)
            sent.append("RenderThreads")
        if tile_size is not None:
            lw.RenderTileSize(tile_size)
            sent.append("RenderTileSize")
        return json.dumps({"result": "set %s" % sent})
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})


_POLYGON_INTERSECTION = {"fastest": 0, "watertight": 1, "double_precision": 2}
# "On - GPU" is NoiseFilter 2, deliberately not offered: on a machine
# without a supported GPU, LightWave pops a modal "A supported GPU is not
# available for Noise Filtering" error that blocks Layout until someone
# clicks OK (confirmed live).
_NOISE_FILTER = {"off": 0, "cpu": 1}


@mcp.tool()
def lw_get_color_space() -> str:
    """Read LightWave's colour space settings: each slot's current
    colour space by name (`slots`: viewer, surface_color, light_color,
    palette/8bit/float/alpha files, output, output_alpha, output_vpr,
    output_vpr_alpha, output_buffer), the four checkboxes (`flags`:
    auto_sense, correct_opengl, affect_picker, 8bit_to_float), and the
    names available to choose from (`available`: rgb, alpha - the alpha
    slots only take Linear/sRGB/rec709). Uses LWColorSpaceFuncs'
    read-only calls; changes nothing.

    Confirmed live against the CS tab. `output_buffer` (Default Buffer)
    always reads null even though the tab shows a value - LightWave's
    reader returns nothing for it - so a Default Buffer change can't be
    confirmed here. `output_vpr`/`output_vpr_alpha` read null too and
    aren't on the tab at all. These are preferences, not scene
    settings, and in testing they did NOT survive a Layout restart."""
    return json.dumps(_query("get_color_space"))


@mcp.tool()
def lw_get_camera_properties(name: str = "Camera") -> str:
    """Read a camera's properties through LWCameraInfo: `zoom_factor`,
    `focal_length`, `focal_distance`, `f_stop`, `blur_length`, `flags`
    (stereo, limited_region, depth_of_field, particle_blur, field...),
    `resolution`, `pixel_aspect`, `film_size`,
    `fov_angles` [horizontal, vertical] in degrees,
    `eye_separation`, `region_limits`, `motion_blur_mode`,
    `motion_blur_passes`, `field_rendering`, `noise_sampler`,
    `antialiasing`, `oversampling`, `diaphragm` [sides, rotation in degrees],
    `convergence_point`, `using_convergence_point`, `convergence_toe_in` and
    the shutter values. Animatable values are read at the playhead; a field
    that fails comes back as `<field>_error`. Read-only. Confirmed live."""
    return _reply_in_degrees(_query("get_camera_properties", name), _camera_in_degrees)


@mcp.tool()
def lw_get_light_properties(name: str) -> str:
    """Read a light's Light Properties through LWLightInfo: `type`,
    `shadow_type` (off / raytrace / map), `flags` (no_diffuse, no_specular,
    no_caustics, lens_flare, volumetric, no_opengl, fit_cone,
    cache_shadow_map, visible_to_camera, cast_shadows), `intensity`,
    `range`, `falloff`, `quality`, `shadow_color`, `shadow_map_size`,
    `shadow_map_angle`, `shadow_map_fuzziness`, `cone_angles` ([cone, edge] in
    degrees, as lw_set_light and lw_set_light_properties take them),
    `nodes_enabled`, `volumetric_samples`, `volumetric_intensity` and
    `projection_image`. Animatable values are read at the playhead; a field
    that fails comes back as `<field>_error`. Read-only. Confirmed live."""
    def convert(result):
        if "cone_angles" not in result:
            return result
        return dict(_in_degrees(result, "cone_angles"), cone_angle_unit="degrees")
    return _reply_in_degrees(_query("get_light_properties", name), convert)


@mcp.tool()
def lw_get_object_properties(name: str) -> str:
    """Read an object's (name or id) Object Properties through LWObjectInfo:
    `shadow_options` (self/cast/receive), `flags` (unseen by camera/rays/
    radiosity, unaffected by fog, matte, distance dissolve, bump enable,
    morph options...), `dissolve`, `fog_level`, `max_dissolve_distance`,
    `bump_distance`/`bump_order`, `displacement_map_order`,
    `subdivision_order`, `shadow_offset`, `edge_options`, `edge_z_scale`,
    `shrink_edges_nominal_distance`, `polygon_size`, `matte_color`,
    `edge_color`, `thickness` per edge/line/particle type, `patch_level` and
    `metaball_resolution`. Animatable values are read at the playhead; a
    field that fails comes back as `<field>_error`. Read-only. Confirmed live."""
    return json.dumps(_query("get_object_properties", name))


@mcp.tool()
def lw_get_scene_timing() -> str:
    """Read the scene's timing: `fps`, `first_frame`, `last_frame`,
    `frame_step` (the Step field) and the live playhead (`time` in seconds,
    `frame`). Read-only, from LWSceneInfo and LWTimeInfo. Confirmed live."""
    return json.dumps(_query("get_scene_timing"))


@mcp.tool()
def lw_get_render_outputs() -> str:
    """Read Render Properties > Output tab: every buffer (Final_Render,
    Alpha, the extra buffers...) with its `flags` (save, render,
    use_preferences_output, use_custom_name), `output_path`, `filename`,
    `format` and `color_space`. Read-only, through LWBufferSetGlobal.

    Confirmed live: values matched the Output tab exactly. A null
    `output_path`, `format` or `color_space` means the buffer is using
    the default (the Preferences output path, no format picked yet)."""
    return json.dumps(_query("get_render_outputs"))


@mcp.tool()
def lw_set_render_output(buffer: str = "Final_Render", output_path: str = None,
                         filename: str = None, file_format: str = None,
                         save: bool = None, use_preferences_output: bool = None,
                         notify: bool = False) -> str:
    """Set one buffer's Render Properties > Output settings through
    LWBufferSetGlobal: where it's saved (`output_path`, `filename` with
    %buffername% / %###% tokens), its `file_format` (e.g. "LW_PNG24(.png)"),
    whether it's saved at all, and whether the Preferences output path is
    used. Returns the buffer read back (`now`).

    Confirmed live on Final_Render: path, filename and format read back
    correctly, and `lw_render_scene` then wrote 96 valid numbered PNGs
    (`mcp_test_000.png`...) to the chosen folder. Things worth knowing:
    - Only a scene render saves files. `lw_render_frame` (Render Frame)
      renders to the viewer and writes nothing, even with Save on.
    - The older `SaveRGB`/`SaveRGBPrefix` commands do nothing here: sent
      with arguments they changed no setting and logged nothing, and
      editing the Output tab by hand logs no command either. This SDK
      call is the only route found.
    - A buffer with no `file_format` set saves nothing; pass one exactly
      as the tab shows it, e.g. "LW_PNG24(.png)" or "LW_PNG32(.png)".
    - Pass empty strings to put a path or format back to the default.
    - Close Render Properties first: an open panel may not follow the
      change (not tested; `notify` sends a refresh event, also untested)."""
    spec = {}
    for key, value in (("output_path", output_path), ("filename", filename),
                       ("file_format", file_format), ("save", save),
                       ("use_preferences_output", use_preferences_output)):
        if value is not None:
            spec[key] = value
    if notify:
        spec["notify"] = True
    if not spec:
        return json.dumps({"error": "nothing to set"})
    return json.dumps(_query("set_render_output", "%s|%s" % (buffer, json.dumps(spec))))


# (parameter, command, lw_get_color_space slot key, layer of names it takes)
_COLOR_SPACE_SETTINGS = (
    ("display", "ColorSpaceViewer", "viewer", "rgb"),
    ("picked_colors", "ColorSpaceSurfaceColor", "surface_color", "rgb"),
    ("light_color", "ColorSpaceLightColor", "light_color", "rgb"),
    ("palette_files", "ColorSpacePaletteFiles", "palette_files", "rgb"),
    ("eight_bit_files", "ColorSpace8BitFiles", "8bit_files", "rgb"),
    ("float_files", "ColorSpaceFloatFiles", "float_files", "rgb"),
    ("alpha", "ColorSpaceAlpha", "alpha_files", "alpha"),
    ("final_render", "ColorSpaceOutput", "output", "rgb"),
    ("buffer", "ColorSpaceOutputBuffer", "output_buffer", "rgb"),
    ("embedded_alpha", "ColorSpaceOutputAlpha", "output_alpha", "alpha"),
)
_COLOR_SPACE_FLAG_COMMANDS = (
    ("auto_sense", "ColorSpaceAutoSense"),
    ("correct_opengl", "ColorSpaceCorrectOpenGL"),
    ("affect_picker", "ColorSpaceAffectPicker"),
    ("convert_8bit_to_float", "ColorSpace8BitToFloat"),
)


@mcp.tool()
def lw_set_color_space(display: str = None, picked_colors: str = None,
                       light_color: str = None, palette_files: str = None,
                       eight_bit_files: str = None, float_files: str = None,
                       alpha: str = None, final_render: str = None, buffer: str = None,
                       embedded_alpha: str = None, auto_sense: bool = None,
                       correct_opengl: bool = None, affect_picker: bool = None,
                       convert_8bit_to_float: bool = None) -> str:
    """Set LightWave's colour spaces (Edit > General Options > CS tab).
    Any parameter left as None is not touched. Parameters follow the
    tab's labels: "Convert Color Space to Linear" - `picked_colors`,
    `light_color`, `palette_files`, `eight_bit_files`, `float_files`,
    `alpha`; "Apply Color Space" - `display`, `final_render` (the
    rendered output), `buffer`, `embedded_alpha`; and the four
    checkboxes `auto_sense`, `correct_opengl`, `affect_picker`,
    `convert_8bit_to_float`.

    A colour space is given by name - the built-ins are "Linear",
    "sRGB", "rec709", "Cineon" and "ciexyz"; lw_get_color_space lists
    what this install has (`available`). Names are matched without
    regard to case against that live list BEFORE anything is sent, and
    an unknown name is refused with the valid choices - LightWave's own
    reaction to a bad name is untested and could be a modal dialog.

    Command names are from Cmd History while each control was changed
    by hand; they don't all match their labels: Picked Colors is
    ColorSpaceSurfaceColor, Display is ColorSpaceViewer, Default Final
    Render is ColorSpaceOutput, Default Buffer is
    ColorSpaceOutputBuffer, Embedded Alpha Channel is
    ColorSpaceOutputAlpha. Every one takes its value as an argument
    (checkboxes 1/0, not toggles) although the stubs declare none, so
    they're sent raw. After sending, reads everything back and returns
    it as `state` (except Default Buffer, which can't be read - see
    lw_get_color_space). Confirmed live: Display and Final Render set
    to sRGB (from "srgb" - case-insensitive) and Auto Sense on, all
    matching the CS tab and Cmd History, then restored; an unknown name
    was refused with nothing sent."""
    values = {"display": display, "picked_colors": picked_colors,
              "light_color": light_color, "palette_files": palette_files,
              "eight_bit_files": eight_bit_files, "float_files": float_files,
              "alpha": alpha, "final_render": final_render, "buffer": buffer,
              "embedded_alpha": embedded_alpha}
    flags = {"auto_sense": auto_sense, "correct_opengl": correct_opengl,
             "affect_picker": affect_picker, "convert_8bit_to_float": convert_8bit_to_float}
    commands = []
    if any(v is not None for v in values.values()):
        current = _query("get_color_space").get("result")
        if not isinstance(current, dict) or not isinstance(current.get("available"), dict):
            return json.dumps({"error": "couldn't read the available colour spaces, "
                                        "so nothing was sent", "detail": current})
        for param, command, _slot, layer in _COLOR_SPACE_SETTINGS:
            value = values[param]
            if value is None:
                continue
            names = current["available"].get(layer)
            if not isinstance(names, list):
                return json.dumps({"error": "couldn't read the %s colour space list" % layer})
            match = [n for n in names if n.lower() == value.strip().lower()]
            if not match:
                return json.dumps({"error": "%s: unknown colour space %r (available: %s); "
                                            "nothing was sent" % (param, value, names)})
            if " " in match[0]:
                return json.dumps({"error": "%s: %r contains a space, which this "
                                            "connector can't send safely" % (param, match[0])})
            commands.append((command, match[0]))
    for param, command in _COLOR_SPACE_FLAG_COMMANDS:
        if flags[param] is not None:
            commands.append((command, int(flags[param])))
    lw = _layout()
    sent = []
    try:
        for command, value in commands:
            lw._send_command(command, [value])
            sent.append("%s %s" % (command, value))
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc), "sent": sent})
    time.sleep(0.3)
    state = _query("get_color_space")
    return json.dumps({"sent": sent, "state": state.get("result", state)})


@mcp.tool()
def lw_get_render_globals() -> str:
    """Read the global render settings LightWave exposes (LWSceneInfo and
    LWBackdropInfo): `flags` (the whole render-options word as names -
    raytrace_*, zbuffer_aa, limit_dynamic_range, cache_radiosity,
    use_ambient, ...), `light_samples`, `light_threshold`, `ray_cutoff`,
    `dynamic_range_min/max`, `saturation`, `use_z_min_max`, `z_min`,
    `z_max`, `pixel_filters_multithreaded`, `mipmap_multiplier`, caustics
    and radiosity values, lens flare values, and `backdrop` (`type`,
    `zenith_color`, `sky_color`, `ground_color`, `nadir_color`,
    `sky_squeeze`, `ground_squeeze`). A field that fails comes back as
    `<field>_error`. Read-only. Confirmed live except the backdrop colour
    names, which are a reading of the binding's return shape."""
    return json.dumps(_query("get_render_globals"))


@mcp.tool()
def lw_get_render_options() -> str:
    """Read the Render Properties > Render tab settings LightWave
    exposes: `raytrace_shadows`/`_reflection`/`_refraction` (plus
    `_transparency`/`_occlusion`), `ray_recursion_limit`,
    `transparency_/reflection_/refraction_recursion_limit`,
    `reflection_/refraction_/subsurface_samples`, and
    `indirect_bounce_count`, which is Diffuse Bounces (confirmed live).
    `ray_cutoff` is reported too but is NOT Ray Precision - it stayed
    0.01 when Ray Precision changed. Ray precision, polygon intersection
    mode, noise filter and despike can't be read back - LightWave
    doesn't expose them."""
    return json.dumps(_query("get_render_options"))


@mcp.tool()
def lw_set_render_options(raytrace_shadows: bool = None, raytrace_reflection: bool = None,
                          raytrace_refraction: bool = None, ray_recursion_limit: int = None,
                          transparency_recursion_limit: int = None,
                          reflection_recursion_limit: int = None,
                          refraction_recursion_limit: int = None, diffuse_bounces: int = None,
                          reflection_samples: int = None, refraction_samples: int = None,
                          subsurface_samples: int = None, ray_precision: float = None,
                          polygon_intersection: str = None, noise_filter: str = None,
                          despike: bool = None, despike_tolerance: float = None) -> str:
    """Set Render Properties > Render tab quality settings. Any
    parameter left as None is not touched. This install's renderer
    dropdown only offers VPR, so there is no engine to switch - these
    are the settings that trade speed for quality instead (raytracing,
    recursion/bounce limits, sample counts, noise filtering).

    `polygon_intersection` is "fastest", "watertight" (the default) or
    "double_precision"; `noise_filter` is "off" or "cpu". The GPU noise
    filter is deliberately not offered: on a machine without a supported
    GPU it pops a modal error that blocks Layout until someone clicks OK.

    Command names are from Cmd History while each control was changed by
    hand, and every one was confirmed live: the Raytrace checkboxes take
    an explicit 0/1 (not toggles); Polygon Intersection Mode logs as
    RenderAlgorithm (NOT a render engine choice) - Fastest 0, Watertight
    1, Double Precision 2; Noise Filter logs `NoiseFilter <n>` - Off 0,
    On-CPU 1 - and its stub takes no arguments, so every command here
    is sent raw.

    After sending, reads the tab back (lw_get_render_options) and
    returns it as `state` - the Command Port is one-way UDP, so trust
    that. Ray precision, polygon intersection, noise filter and despike
    aren't in it; check those in the UI."""
    for name, value, table in (("polygon_intersection", polygon_intersection, _POLYGON_INTERSECTION),
                               ("noise_filter", noise_filter, _NOISE_FILTER)):
        if value is not None and value not in table:
            return json.dumps({"error": "%s must be one of %s" % (name, sorted(table))})
    commands = []
    for value, command, convert in (
        (raytrace_shadows, "RayTraceShadows", int),
        (raytrace_reflection, "RayTraceReflection", int),
        (raytrace_refraction, "RayTraceRefraction", int),
        (ray_recursion_limit, "RayRecursionLimit", int),
        (transparency_recursion_limit, "TransparencyRecursionLimit", int),
        (reflection_recursion_limit, "ReflectionRecursionLimit", int),
        (refraction_recursion_limit, "RefractionRecursionLimit", int),
        (diffuse_bounces, "DiffuseBounces", int),
        (reflection_samples, "ReflectionSamples", int),
        (refraction_samples, "RefractionSamples", int),
        (subsurface_samples, "SubsurfaceScatteringSamples", int),
        (ray_precision, "RayPrecision", float),
        (despike, "EnableDespike", int),
        (despike_tolerance, "DespikeTolerance", float),
    ):
        if value is not None:
            commands.append((command, convert(value)))
    if polygon_intersection is not None:
        commands.append(("RenderAlgorithm", _POLYGON_INTERSECTION[polygon_intersection]))
    if noise_filter is not None:
        commands.append(("NoiseFilter", _NOISE_FILTER[noise_filter]))
    lw = _layout()
    sent = []
    try:
        for command, value in commands:
            lw._send_command(command, [value])
            sent.append("%s %s" % (command, value))
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc), "sent": sent})
    time.sleep(0.3)
    state = _query("get_render_options")
    return json.dumps({"sent": sent, "state": state.get("result", state)})


@mcp.tool()
def lw_toggle_global_illumination() -> str:
    """Flip the "Enable GI" checkbox (Render Properties > Global
    Illumination) (ROADMAP3.md item 3). Wraps EnableRadiosity0 -
    confirmed live to be a real argument-less TOGGLE (Cmd History
    logged it bare, repeatedly, after clicking the real checkbox
    on/off several times) - same limitation as every other confirmed
    toggle in this connector (lw_toggle_ik_flag, lw_toggle_object_
    visibility): it flips rather than sets. To see the current state,
    read `gi_enabled` from lw_get_object_gi (any object).

    A sibling command, EnableRadiosity1, was found in the same survey
    and definitively resolved this follow-up sweep: calling it live
    popped LightWave's own error dialog, "Unknown command:
    'EnableRadiosity1'" - proof, not a guess, that this command simply
    doesn't exist in LightWave 2019.1.5's command parser at all, despite
    being defined in the bundled lwcommandport stub (likely generated
    against a different LightWave version). Left permanently unwrapped -
    there is nothing real underneath it to wrap."""
    try:
        _layout().EnableRadiosity0()
        return json.dumps({"result": "toggled EnableRadiosity0 (Enable GI)"})
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})


@mcp.tool()
def lw_set_gi_interpolated(enabled: int) -> str:
    """Set whether Global Illumination uses Interpolated mode (Render
    Properties > Global Illumination > "Interpolated" checkbox, under
    Monte Carlo) (ROADMAP3.md item 3). Wraps RadiosityInterpolation
    (enabled) - confirmed correctly taking a real argument in the stub
    already. Confirmed live: RadiosityInterpolation(1) correctly checked
    the "Interpolated" checkbox. `enabled=0` was not independently
    confirmed live this session, only inferred from the command's own
    name and argument-count requirement - treat with slightly less
    confidence than the confirmed `1` case.

    This is the scene-wide "Interpolated" checkbox. It is NOT the
    "Monte Carlo Interpolated" mode that per-object angular tolerance
    needs - that's the object's own Global Illumination Mode, set with
    lw_set_object_gi(mode="interpolated")."""
    try:
        _layout().RadiosityInterpolation(enabled)
        return json.dumps({"result": "sent RadiosityInterpolation %s" % enabled})
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})


_OBJECT_GI_MODES = {"global": 0, "brute_force": 1, "interpolated": 2}


@mcp.tool()
def lw_set_object_gi(item: str, mode: str = None, angular_tolerance: float = None,
                     brute_force_rays: int = None, primary_rays: int = None,
                     secondary_rays: int = None, min_pixel_spacing: float = None,
                     max_pixel_spacing: float = None) -> str:
    """Set an object's own global illumination settings - Object
    Properties > Global Illum. Any parameter left as None is not
    touched; `item` is the object's name.

    `mode` is the "Global Illumination Mode" dropdown: "global" (Use
    Global), "brute_force" (Monte Carlo Brute Force) or "interpolated"
    (Monte Carlo Interpolated). `angular_tolerance` is in degrees.

    Preconditions, checked before anything is sent (LightWave answers a
    violation with a modal error dialog that blocks Layout): the scene's
    Enable GI must be on for any setting except `mode` - confirmed live,
    "This option only applies when Enable Radiosity is turned on" - and
    the interpolated settings (`angular_tolerance`, `primary_rays`,
    `secondary_rays`, `min/max_pixel_spacing`) need mode "interpolated", `brute_force_rays` mode "brute_force"
    (those fields are greyed out in the other modes). Turn Enable GI on
    with lw_toggle_global_illumination.

    The mode logs `ObjGIUseGlobal <n>` in Cmd History: Use Global 0,
    Monte Carlo Brute Force 1, Monte Carlo Interpolated 2 (all three
    confirmed live by read-back). Angular tolerance is sent in plain
    degrees: Cmd History shows a hand-set 30 as `ObjGIRadiosityTolerance
    0.1339746` (1 - cos 30), but that's only how it's logged - sending
    0.234 stored 0.234, sending 40 stored 40. Every value here was
    confirmed by read-back (`ObjGIRaysPerEvaluation` is Primary Rays,
    `ObjGISecondaryBounceRays` Secondary Rays). Not offered:
    `ObjGIMissingSampleRays` - sending it changed nothing, and the
    setting isn't on the object's GI tab. Each command is preceded by
    SelectItem with the object's numeric ID. After sending, reads
    everything back (lw_get_object_gi) and returns it as `state`."""
    if mode is not None and mode not in _OBJECT_GI_MODES:
        return json.dumps({"error": "mode must be one of %s" % sorted(_OBJECT_GI_MODES)})
    settings = [(angular_tolerance, "ObjGIRadiosityTolerance", "interpolated"),
                (primary_rays, "ObjGIRaysPerEvaluation", "interpolated"),
                (secondary_rays, "ObjGISecondaryBounceRays", "interpolated"),
                (min_pixel_spacing, "ObjGIMinPixelSpacing", "interpolated"),
                (max_pixel_spacing, "ObjGIMaxPixelSpacing", "interpolated"),
                (brute_force_rays, "ObjGIBruteForceRays", "brute_force")]
    wanted = [(v, c, m) for v, c, m in settings if v is not None]
    item_id, id_resp = _resolve_item_id(item)
    if not item_id:
        return json.dumps({"error": "could not resolve object: %s" % item, "detail": id_resp})
    if wanted:
        current = _query("get_object_gi", item).get("result", {})
        if "gi_mode_name" not in current or "gi_enabled" not in current:
            return json.dumps({"error": "couldn't read the object's GI state, so nothing "
                                        "was sent", "detail": current})
        if not current["gi_enabled"]:
            return json.dumps({"error": "Enable GI is off - turn it on first "
                                        "(lw_toggle_global_illumination); nothing was sent"})
        effective = mode if mode is not None else current["gi_mode_name"]
        blocked = [c for _v, c, m in wanted if m != effective]
        if blocked:
            return json.dumps({"error": "%s need(s) a different mode than %r "
                                        "(interpolated settings need 'interpolated', "
                                        "brute_force_rays needs 'brute_force'); nothing was sent"
                                        % (blocked, effective)})
    lw = _layout()
    sent = []
    try:
        lw.SelectItem(item_id)
        if mode is not None:
            lw._send_command("ObjGIUseGlobal", [_OBJECT_GI_MODES[mode]])
            sent.append("ObjGIUseGlobal %d" % _OBJECT_GI_MODES[mode])
        for value, command, _m in wanted:
            lw._send_command(command, [value])
            sent.append("%s %s" % (command, value))
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc), "sent": sent})
    time.sleep(0.3)
    state = _query("get_object_gi", item)
    return json.dumps({"item": item, "id": item_id, "sent": sent,
                       "state": state.get("result", state)})


def _backdrop_warning(flat, gradient):
    """Why colours just set won't show, or None. `flat` and `gradient` say
    which kind was set; only one kind is drawn, by the Gradient checkbox."""
    backdrop = (_query("get_render_globals").get("result") or {}).get("backdrop") or {}
    kind = backdrop.get("type")  # LWBACK_SOLID 0, LWBACK_GRADIENT 1
    if kind not in (0, 1):
        return "could not read whether Gradient Backdrop is on, so the colour may not show"
    if flat and kind == 1:
        return ("the flat color is set but not visible: Gradient Backdrop is on. "
                "lw_toggle_gradient_backdrop turns it off")
    if gradient and kind == 0:
        return ("the gradient colors are set but not visible: Gradient Backdrop is off. "
                "lw_toggle_gradient_backdrop turns it on")
    return None


@mcp.tool()
def lw_set_backdrop(color: list = None, zenith_color: list = None, sky_color: list = None,
                     ground_color: list = None, nadir_color: list = None) -> str:
    """Set the scene's backdrop/environment colors (ROADMAP3.md item 4,
    Effects > Backdrop panel). `color` is the flat Backdrop Color
    (visible when Gradient Backdrop is off); `zenith_color`/`sky_color`/
    `ground_color`/`nadir_color` are the four gradient stops (visible
    when it's on - see lw_toggle_gradient_backdrop). Each is [r, g, b],
    0.0-1.0. `warning` says so when a colour was set but is not the kind
    being drawn; the checkbox itself is not changed.

    All five confirmed live with zero precondition: `BackdropColor(1, 0,
    0)` showed red; `SkyColor(0, 1, 0)` showed green; with Gradient
    Backdrop on, `ZenithColor(1, 1, 0)`/`GroundColor(1, 0, 1)`/
    `NadirColor(0, 1, 1)` sent together correctly showed yellow/magenta/
    cyan respectively, exactly matching. The four gradient colours (and
    the sky/ground squeeze) can be read back through lw_get_render_globals'
    `backdrop`; the flat `color` has no read."""
    lw = _layout()
    sent = []
    try:
        if color is not None:
            lw.BackdropColor(*color)
            sent.append("BackdropColor")
        if zenith_color is not None:
            lw.ZenithColor(*zenith_color)
            sent.append("ZenithColor")
        if sky_color is not None:
            lw.SkyColor(*sky_color)
            sent.append("SkyColor")
        if ground_color is not None:
            lw.GroundColor(*ground_color)
            sent.append("GroundColor")
        if nadir_color is not None:
            lw.NadirColor(*nadir_color)
            sent.append("NadirColor")
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    result = {"result": "set %s" % sent}
    if sent:
        warning = _backdrop_warning("BackdropColor" in sent, sent != ["BackdropColor"])
        if warning:
            result["warning"] = warning
    return json.dumps(result)


@mcp.tool()
def lw_toggle_gradient_backdrop() -> str:
    """Flip the "Gradient Backdrop" checkbox (Effects > Backdrop)
    (ROADMAP3.md item 4). Wraps GradientBackdrop - confirmed live to be
    a real argument-less TOGGLE (Cmd History logged it bare after
    clicking the real checkbox on and off), so this flips rather than sets.
    The state is lw_get_render_globals' `backdrop` `type`: 1 on, 0 off.

    Also found live: `Backdrop()` (no relation to this toggle despite
    the similar name) is NOT a setting at all - opening the Effects >
    Backdrop panel itself logged a bare `Backdrop` command, meaning it's
    a panel-opener like `SurfaceEditor`/`ItemProperties`, not wrapped
    here."""
    try:
        _layout().GradientBackdrop()
        return json.dumps({"result": "toggled GradientBackdrop"})
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})


@mcp.tool()
def lw_toggle_volumetrics() -> str:
    """Flip the "Enable Volumetrics" checkbox (Render Properties >
    Volumetrics) (ROADMAP3.md item 4). Wraps EnableVolumetrics -
    confirmed live to be a real argument-less TOGGLE. No way to read
    current state back, so this flips rather than sets.

    Fog (lw_set_fog) is only rendered while this is on; lw_set_fog warns when
    it is off."""
    try:
        _layout().EnableVolumetrics()
        return json.dumps({"result": "toggled EnableVolumetrics"})
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})


@mcp.tool()
def lw_toggle_volumetric_lights() -> str:
    """Flip the scene-wide "Enable Volumetric Lights" toggle
    (ROADMAP3.md item 4/6). Wraps EnableVolumetricLights - confirmed
    live to be a real argument-less TOGGLE via the definitive test
    (passing an explicit argument raises a clean Python arg-count error
    from the stub: "takes 1 positional argument but 2 were given").

    Worth noting as a methodology finding: Cmd History displayed this
    particular toggle's calls as "EnableVolumetricLights 0"/"...1"
    alternating with each click, even though no argument was ever
    actually sent - LightWave apparently echoes some toggle commands'
    resulting boolean state into Cmd History for readability, purely as
    a display convention unrelated to what's on the wire. Do not treat a
    numeric suffix in Cmd History alone as proof a command takes an
    argument - the arg-count test above is the reliable signal, and it
    confirms this one doesn't. No way to read current state back, so
    this flips rather than sets. Distinct from lw_toggle_volumetrics'
    scene Volumetrics/Fog panel and from lw_set_light's
    volumetric_samples/volumetric_intensity, which are per-light."""
    try:
        _layout().EnableVolumetricLights()
        return json.dumps({"result": "toggled EnableVolumetricLights"})
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})


@mcp.tool()
def lw_get_fog() -> str:
    """Read the scene fog (Render Properties > Volumetrics) via
    LWFogInfo: `type` and `type_name` (0 Off, 1 Linear, 2 Nonlinear 1,
    3 Nonlinear 2, 4 Realistic - lwrender.h's LWFOG_* values),
    `min_distance`, `max_distance`, `min_amount`, `max_amount` and
    `color` ([r, g, b], 0-1), evaluated at the live playhead.

    Confirmed live to follow the Volumetrics panel: setting Fog Type to
    Linear by hand read back as type 1. lw_set_fog changes it;
    lw_get_scene_values shows its keys."""
    return json.dumps(_query("get_fog"))


# DELIBERATELY NOT REGISTERED as an MCP tool: in LightWave 2019 the Fog*
# commands are accepted and logged in Cmd History but change nothing -
# confirmed live against lw_get_fog, both with and without "Use Legacy
# Volumetrics". See PLAN.md "Fog commands have no effect". Kept for
# reference; use lw_get_fog to read the fog and the UI to set it.
# Scene-wide settings that can be animated (PLAN.md "Scene-wide settings"). Fog and
# the radiosity intensity belong to plug-ins the scene always has, and are inputs in
# their settings; the dynamic range limits are lines of the scene.
# name -> (plug-in block or None, input or scene line, lowest, highest)
_VOLUMES = "VolumeIntegratorHandler 1 VolumeIntegrator"
_SCENE_VALUES = {
    "fog_type": (_VOLUMES, "Fog Type", 0, 4),
    "fog_min_distance": (_VOLUMES, "Min Distance", 0, None),
    "fog_max_distance": (_VOLUMES, "Max Distance", 0, None),
    "fog_min_amount": (_VOLUMES, "Min Amount", 0, 1),
    "fog_max_amount": (_VOLUMES, "Max Amount", 0, 1),
    "fog_color": (_VOLUMES, "Fog Color", 0, None),
    "fog_use_backdrop_color": (_VOLUMES, "Use Backdrop Color", 0, 1),
    "radiosity_intensity": ("GlobalIlluminationHandler 1 MonteCarlo", "Intensity", 0, None),
    "caustics": ("GlobalIlluminationHandler 1 MonteCarlo", "Caustics", 0, 1),
    "dynamic_range_min": (None, "DynamicRangeMin", 0, None),
    "dynamic_range_max": (None, "DynamicRangeLimit", 0, None),
    "foreground_dissolve": (None, "FGDissolve", 0, 1),
}
_FOG_TYPES = ("off", "linear", "nonlinear1", "nonlinear2", "realistic")
_SCENE_CHOICES = ("fog_type", "fog_use_backdrop_color", "caustics")      # whole numbers, no envelope


def _scene_value_place(lines, name):
    """Where one of _SCENE_VALUES is in a scene's lines, as _attr_value returns it;
    kind "int" and "line" have "at", the line that holds the value."""
    plugin, label = _SCENE_VALUES[name][:2]
    if plugin is None:
        at = next((i for i, line in enumerate(lines) if line.split(" ")[0] == label), None)
        if at is None and label == "FGDissolve":
            # Left out while it is 0; it belongs before the key, which only a scene
            # with a foreground image has.
            at = next((i for i, line in enumerate(lines) if line.startswith("ForegroundKey ")), None)
            if at is None:
                raise ValueError("there is no foreground image to dissolve "
                                 "(lw_set_compositing_image)")
            return {"kind": "line", "at": at, "end": at - 1, "curves": [], "stored": [0.0]}
        if at is None:
            raise ValueError("the scene has no %s" % label)
        found = {"kind": "line", "at": at, "end": at, "curves": []}
        if lines[at].endswith("(envelope)"):
            found["end"] = _block_end(lines, at + 1)
            rows = [line.split() for line in lines[at + 2:found["end"]]]
            found["curves"] = [{"keys": [{"value": float(r[1]), "time": float(r[2]),
                                          "shape": int(r[3])} for r in rows if r[0] == "Key"],
                                "behaviors": next((int(r[1]), int(r[2])) for r in rows
                                                  if r[0] == "Behaviors")}]
        else:
            found["stored"] = [float(lines[at].split()[1])]
        return found
    start = next((i for i, line in enumerate(lines) if line == "Plugin " + plugin), None)
    if start is None:
        raise ValueError("the scene has no %s settings" % plugin.split()[-1])
    end = lines.index("EndPlugin", start)
    attr = next(((a, b) for a, b in _attr_blocks(lines, start, end)
                 if any(lines[i].strip() == 'Name "%s"' % label for i in _own_lines(lines, a, b))),
                None)
    if attr is None:
        raise ValueError("%s has no %s" % (plugin.split()[-1], label))
    if name in _SCENE_CHOICES:
        block = next((a for a, _, header in _child_blocks(lines, *attr) if header == "{ Value"), None)
        if block is None or lines[block + 1].strip() != '"int"':
            raise ValueError("%s is not stored as expected" % label)
        return {"kind": "int", "at": block + 2, "stored": [int(lines[block + 2])], "curves": []}
    return _attr_value(lines, attr, label)


def _scene_value(lines, name, fps):
    """A setting as the tools report it: a number, [r, g, b], or {"keys": [...]}."""
    found = _scene_value_place(lines, name)
    curves = found["curves"]

    def plain(parts):
        return list(parts) if len(parts) > 1 else parts[0]
    if not curves:
        value = plain(found["stored"])
        return _FOG_TYPES[value] if name == "fog_type" else \
            bool(value) if name in _SCENE_CHOICES else value
    names = {code: shape for shape, code in _NODE_KEY_SHAPES.items()}
    if len({tuple(key["time"] for key in curve["keys"]) for curve in curves}) > 1:
        return {"curves": curves}            # the parts of a colour were keyed apart by hand
    return {"keys": [{"frame": round(keys[0]["time"] * fps, 4),
                      "value": plain([key["value"] for key in keys]),
                      "shape": names.get(keys[0]["shape"], keys[0]["shape"])}
                     for keys in zip(*(curve["keys"] for curve in curves))]}


def _scene_value_problem(name, value):
    """What is wrong with a new value, or None."""
    low, high = _SCENE_VALUES[name][2:]
    if name in _SCENE_CHOICES:
        if name == "fog_type" and value not in _FOG_TYPES:
            return "type must be one of: " + ", ".join(_FOG_TYPES)
        return None if name == "fog_type" or isinstance(value, bool) else "%s must be true or false" % name
    keyed = isinstance(value, list) and any(isinstance(part, dict) for part in value)
    if keyed:
        why = _keys_problem(value)
        if why:
            return "%s: %s" % (name, why)
    size = 3 if name == "fog_color" else 1
    for one in ([key["value"] for key in value] if keyed else [value]):
        parts = one if isinstance(one, list) else [one]
        if isinstance(one, list) != (size == 3) or len(parts) != size \
                or not all(_is_number(part) for part in parts):
            return "%s takes %s, or a list of keys {frame, value, shape}" % (
                name, "[r, g, b]" if size == 3 else "a number")
        if any(part < low or (high is not None and part > high) for part in parts):
            return "%s must be %s" % (name, "%s or more" % low if high is None
                                      else "from %s to %s" % (low, high))
    return None


def _with_scene_value(lines, name, value, fps):
    """The scene's lines with one setting changed. A plain value removes the keys."""
    found = _scene_value_place(lines, name)
    if found["kind"] == "int":
        at, lines = found["at"], list(lines)
        number = _FOG_TYPES.index(value) if name == "fog_type" else int(value)
        lines[at] = lines[at][:len(lines[at]) - len(lines[at].lstrip())] + str(number)
        return lines
    keyed = isinstance(value, list) and isinstance(value[0], dict)
    ordered = sorted(value, key=lambda key: float(key["frame"])) if keyed else []
    rows = [key["value"] if isinstance(key["value"], list) else [key["value"]] for key in ordered]
    curves = [{"behaviors": (1, 1),
               "keys": [{"value": float(part), "time": float(key["frame"]) / fps,
                         "shape": _NODE_KEY_SHAPES[key.get("shape", "tcb")]}
                        for key, part in zip(ordered, parts)]} for parts in zip(*rows)]
    if found["kind"] != "line":
        return _with_envelopes(lines, found, curves,
                               rows[0] if keyed else value if isinstance(value, list) else [value])
    label = _SCENE_VALUES[name][1]
    if keyed:
        new = [label + " (envelope)", "{ Envelope", "  %d" % len(ordered)]
        new += ["  Key %r %r %d 0 0 0 0 0 0" % (key["value"], key["time"], key["shape"])
                for key in curves[0]["keys"]]
        new += ["  Behaviors 1 1", "}"]
    else:
        new = ["%s %r" % (label, value)]
    return lines[:found["at"]] + new + lines[found["end"] + 1:]


def _same_scene_value(wanted, got):
    """Whether a value read back is the one asked for."""
    if isinstance(wanted, (str, bool)):
        return wanted == got
    if isinstance(wanted, list) and wanted and isinstance(wanted[0], dict):
        keys = got.get("keys") if isinstance(got, dict) else None
        ordered = sorted(wanted, key=lambda key: float(key["frame"]))
        return bool(keys) and len(keys) == len(ordered) and all(
            abs(a["frame"] - b["frame"]) < 0.01 and a.get("shape", "tcb") == b["shape"]
            and _same_scene_value(a["value"], b["value"]) for a, b in zip(ordered, keys))
    if isinstance(got, dict) or isinstance(wanted, list) != isinstance(got, list):
        return False
    pairs = zip(wanted, got) if isinstance(wanted, list) else [(wanted, got)]
    return all(abs(a - b) <= 1e-5 * max(1.0, abs(a)) for a, b in pairs)


def _change_scene_values(changes):
    """Write settings {name: value or keys} into the scene, all with one reload."""
    if not changes:
        return json.dumps({"error": "give at least one setting"})
    for name, value in changes.items():
        why = _scene_value_problem(name, value)
        if why:
            return json.dumps({"error": why})
    if not _host_is_local():
        return json.dumps({"error": "this edits a scene copy and loads it, which needs "
                                    "LightWave on the same machine as the server"})

    def edit(text):
        ending = "\r\n" if "\r\n" in text else "\n"
        lines, fps = text.split(ending), lw_mcp_scenefile.frames_per_second(text) or 30.0
        try:
            if all(_same_scene_value(value, _scene_value(lines, name, fps))
                   for name, value in changes.items()):
                return None, {"result": {"changed": False, "note": "already so; nothing was loaded"}}
            for name, value in changes.items():
                lines = _with_scene_value(lines, name, value, fps)
        except (ValueError, IndexError, StopIteration) as exc:
            return None, {"error": "nothing was changed: %s" % exc}
        return ending.join(lines), None

    stopped, warning = _reload_edited_copy(edit)
    if stopped is not None:
        return json.dumps(stopped)
    values, switches, why = _read_scene_values()
    if why:
        return json.dumps({"error": "loaded, but could not read it back: %s" % why})
    now = {name: values.get(name) for name in changes}
    wrong = sorted(name for name in changes if not _same_scene_value(changes[name], now[name]))
    if wrong:
        return json.dumps({"error": "loaded, but read back differently: " + ", ".join(wrong),
                           "read_back": now, "warning": warning})
    notes = []
    if any(name.startswith("fog_") for name in changes):
        if not switches["volumetrics"]:
            notes.append("fog does not show: Enable Volumetrics is off (lw_toggle_volumetrics)")
        elif values.get("fog_type") == "off":
            notes.append("fog does not show: its type is off")
    lit = [label for name, label in (("radiosity_intensity", "the radiosity intensity does"),
                                     ("caustics", "caustics do")) if name in changes]
    if lit and not switches["global_illumination"]:
        notes.append("%s nothing while global illumination is off "
                     "(lw_toggle_global_illumination)" % " and ".join(lit))
    if any(name.startswith("dynamic_range") for name in changes) and not switches["limit_dynamic_range"]:
        notes.append("the limits do nothing while limit_dynamic_range is off (lw_set_render_flag)")
    result = {"changed": True, "values": now, "warning": warning}
    if notes:
        result["not_visible"] = notes
    return json.dumps({"result": result})


def _read_scene_values():
    """({name: value}, {switch: on}, None) from a saved copy, or (None, None, reason)."""
    text, why = _scene_text()
    if text is None:
        return None, None, why
    lines, fps = text.splitlines(), lw_mcp_scenefile.frames_per_second(text) or 30.0
    values = {}
    for name in _SCENE_VALUES:
        try:
            values[name] = _scene_value(lines, name, fps)
        except (ValueError, IndexError, StopIteration):
            pass                                  # not in this scene
    return values, {"volumetrics": "EnableVolumetric 1" in lines,
                    "global_illumination": "RadiosityEnable0 1" in lines,
                    "limit_dynamic_range": "LimitDynamicRange 1" in lines}, None


@mcp.tool()
def lw_get_scene_values() -> str:
    """Read the scene-wide settings that lw_set_fog and lw_set_scene_values
    change: fog, radiosity intensity, caustics, the dynamic range limits and,
    with a foreground image, its dissolve, each as its value or its `keys`, and whether the switches they
    need are on. From a saved scene copy."""
    values, switches, why = _read_scene_values()
    if why:
        return json.dumps({"error": why})
    return json.dumps({"result": {"values": values, "switches": switches}})


@mcp.tool()
def lw_set_fog(type: str = None, min_distance: Union[float, list] = None,
               max_distance: Union[float, list] = None, min_amount: Union[float, list] = None,
               max_amount: Union[float, list] = None, color: list = None,
               use_backdrop_color: bool = None) -> str:
    """Set or animate the scene's fog (Render Properties > Volumetrics). `type`
    is off, linear, nonlinear1, nonlinear2 or realistic. Fog goes from
    `min_amount` at `min_distance` to `max_amount` at `max_distance` (metres from
    the camera; amounts 0-1). `color` is [r, g, b], 0-1. Leave out what should stay.

    To animate a distance, amount or the color, give a list of keys instead:
    [{"frame": 0, "value": 20}, {"frame": 30, "value": 5, "shape": "linear"}]
    (shape tcb, linear or stepped). They replace its keys; a plain value removes
    them. Needs Enable Volumetrics on; `not_visible` says so if it is off.

    LightWave has no working command for this, so it reloads the scene from an
    edited copy, like lw_set_plugin_settings: unsaved work is kept, but the
    scene's filename becomes a deleted temporary copy (use lw_save_scene_as) and
    the undo history is lost. Give all changes in one call: one reload."""
    given = {"fog_type": type, "fog_min_distance": min_distance, "fog_max_distance": max_distance,
             "fog_min_amount": min_amount, "fog_max_amount": max_amount, "fog_color": color,
             "fog_use_backdrop_color": use_backdrop_color}
    return _change_scene_values({name: v for name, v in given.items() if v is not None})


@mcp.tool()
def lw_set_scene_values(radiosity_intensity: Union[float, list] = None,
                        dynamic_range_min: Union[float, list] = None,
                        dynamic_range_max: Union[float, list] = None,
                        foreground_dissolve: Union[float, list] = None,
                        caustics: bool = None) -> str:
    """Set or animate the radiosity intensity (1 = 100%), the dynamic range
    limits and the foreground image's dissolve (0 shows it, 1 hides it). Each is a
    number or a list of keys, as in lw_set_fog, and like it this reloads the
    scene from an edited copy. For values that do not change over time
    lw_set_global_render_settings (limits) and lw_set_foreground_options
    (dissolve) need no reload. A plain dissolve here removes its keys.

    `caustics` switches on the bright patches of light gathered by glass or
    shiny surfaces; it can't be animated and needs global illumination on. It
    was seen with light from a glowing object, not tried with each light type.

    LightWave applies animated dynamic range limits one rendered frame late.
    The backdrop colours cannot be animated: LightWave 2019 ignores the
    envelope it accepts for them. The old glow, color saturation and caustic
    intensity settings do nothing in its renders at all."""
    given = {"radiosity_intensity": radiosity_intensity, "dynamic_range_min": dynamic_range_min,
             "dynamic_range_max": dynamic_range_max, "foreground_dissolve": foreground_dissolve,
             "caustics": caustics}
    return _change_scene_values({name: v for name, v in given.items() if v is not None})


@mcp.tool()
def lw_set_antialiasing(camera: str = "Camera", min_samples: int = None,
                        max_samples: int = None, adaptive_sampling: bool = None,
                        adaptive_threshold: float = None,
                        filter_radius: float = None) -> str:
    """Set a camera's antialiasing (Camera Properties' sampling block):
    `min_samples`/`max_samples` (Minimum/Maximum Samples),
    `adaptive_sampling` (on/off), `adaptive_threshold` (Threshold) and
    `filter_radius` (Filter Radius). Any parameter left as None is not
    touched. Higher samples and a lower threshold mean a cleaner, slower
    render - e.g. a draft pass at 1/4 samples, a final at 8/64. With
    adaptive sampling OFF, LightWave renders every pixel at
    `min_samples` - confirmed live, the scene's effective maximum
    dropped to the minimum - so `max_samples` and `adaptive_threshold`
    only matter with it on.

    Command names are from Cmd History while the controls were changed
    by hand, NOT the obvious stub names: Minimum/Maximum Samples log as
    MinAntialiasing/MaxAntialiasing (the MinimumSamples/MaximumSamples
    stubs are something else), Filter Radius logs as Oversampling, and
    the Adaptive Sampling checkbox logs a bare AdaptiveSampling - a
    toggle. So `adaptive_sampling` reads the current state first and
    toggles only if it differs. The camera is selected by numeric ID,
    never by name (see lw_set_camera).

    The Command Port is one-way UDP, so after sending, this reads every
    value back (lw_get_antialiasing) and returns it as `state` -
    trust that, not just the "sent" list. The reconstruction filter
    (Render Properties > Buffers) is not settable here: changing it by
    hand logs no command at all."""
    camera_id, id_resp = _resolve_item_id(camera, kind="camera")
    if not camera_id:
        return json.dumps({"error": "could not resolve camera: %s" % camera, "detail": id_resp})
    lw = _layout()
    sent = []
    try:
        lw.SelectItem(camera_id)
        if min_samples is not None:
            lw.MinAntialiasing(int(min_samples))
            sent.append("MinAntialiasing %d" % int(min_samples))
        if max_samples is not None:
            lw.MaxAntialiasing(int(max_samples))
            sent.append("MaxAntialiasing %d" % int(max_samples))
        if adaptive_sampling is not None:
            current = _query("get_antialiasing", camera).get("result", {}).get("adaptive_sampling")
            if current is None:
                return json.dumps({"error": "couldn't read adaptive_sampling state, so "
                                            "didn't toggle it", "sent": sent})
            if bool(current) != bool(adaptive_sampling):
                lw.AdaptiveSampling()
                sent.append("AdaptiveSampling")
        if adaptive_threshold is not None:
            lw.AdaptiveThreshold(float(adaptive_threshold))
            sent.append("AdaptiveThreshold %s" % adaptive_threshold)
        if filter_radius is not None:
            lw.Oversampling(float(filter_radius))
            sent.append("Oversampling %s" % filter_radius)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc), "sent": sent})
    time.sleep(0.3)
    state = _query("get_antialiasing", camera)
    return json.dumps({"camera": camera, "id": camera_id, "sent": sent,
                       "state": state.get("result", state)})


@mcp.tool()
def lw_set_camera(camera: str, zoom_factor: float = None, f_stop: float = None,
                   aperture_height: float = None, shutter_open: float = None,
                   shutter_efficiency: float = None, rolling_shutter: float = None) -> str:
    """Set camera properties - ROADMAP2.md item 4, the write-side
    counterpart to lw_get_camera_info (which has been read-only until
    now). Wraps ZoomFactor/LensFStop/ApertureHeight/ShutterOpen/
    ShutterEfficiency/RollingShutter, following lw_set_keyframe's
    pattern: any parameter left as None (the default) is not touched,
    so a single call can set just one property or several at once.

    Resolves `camera` to its numeric ID before calling SelectItem,
    rather than trusting SelectItem(name) - PLAN.md's "Second finding"
    already established SelectItem(name) is not reliable for Camera/
    Light the way it is for Objects, and every camera/light-targeting
    tool in this connector (lw_set_target, etc.) resolves to numeric
    IDs unconditionally for exactly this reason.

    CONFIRMED LIVE: zoom_factor and aperture_height take effect
    immediately (aperture_height's effect on focal_length_mm, given a
    fixed zoom_factor, is a real physical relationship, not a
    coincidence). f_stop ALSO confirmed live, but only after Depth of
    Field is enabled on the camera (native DepthOfField() command, a
    toggle with no direct read-back) - LightWave pops "This option only
    applies when Depth of Field is turned on" and silently no-ops
    otherwise. shutter_open/shutter_efficiency/rolling_shutter have the
    same kind of precondition (LightWave pops "This option only applies
    when Particle Blur or Motion Blur is turned on") - RESOLVED (see
    PLAN.md "Camera property writes" for the full story): the wrapped
    MotionBlur() was missing its argument entirely (fixed in
    lwcommandport/layout/__init__.py, same class of bug as the earlier
    Ring()/SetRenderDisplay() fixes) - it's a real enable/disable
    command (MotionBlur(1)/MotionBlur(0)), not the argument-less toggle
    it looked like from its own docstring. Confirmed live: after
    sending MotionBlur(1), all three shutter properties correctly read
    back the values previously set (they'd been silently accepted but
    not yet visible, the same way f_stop is before DepthOfField() is
    on - the underlying value sticks even while the precondition
    blocks it from taking visible effect). Call
    lw_run_command("MotionBlur", [1]) once per session before relying
    on these three properties, the same way lw_run_command
    ("DepthOfField", []) is needed once before f_stop."""
    camera_id, id_resp = _resolve_item_id(camera, kind="camera")
    if not camera_id:
        return json.dumps({"error": "could not resolve camera: %s" % camera, "detail": id_resp})
    lw = _layout()
    sent = []
    try:
        lw.SelectItem(camera_id)
        if zoom_factor is not None:
            lw.ZoomFactor(zoom_factor)
            sent.append("ZoomFactor")
        if f_stop is not None:
            lw.LensFStop(f_stop)
            sent.append("LensFStop")
        if aperture_height is not None:
            lw.ApertureHeight(aperture_height)
            sent.append("ApertureHeight")
        if shutter_open is not None:
            lw.ShutterOpen(shutter_open)
            sent.append("ShutterOpen")
        if shutter_efficiency is not None:
            lw.ShutterEfficiency(shutter_efficiency)
            sent.append("ShutterEfficiency")
        if rolling_shutter is not None:
            lw.RollingShutter(rolling_shutter)
            sent.append("RollingShutter")
        return json.dumps({"result": "set %s on %s (id %s)" % (sent, camera, camera_id)})
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})


@mcp.tool()
def lw_set_light(light: str, intensity: float = None, color: list = None,
                  falloff_type: int = None, cone_angle: float = None,
                  volumetric_samples: int = None, volumetric_intensity: float = None) -> str:
    """Set light properties - ROADMAP2.md item 5, the write-side
    counterpart to lw_get_light_info. Wraps LightIntensity/LightColor
    (color is [r, g, b], each 0.0-1.0)/LightFalloffType/LightConeAngle,
    following lw_set_camera's bundled-optional-params shape. Same
    numeric-ID SelectItem fix as lw_set_camera/lw_set_target. Confirmed
    live: intensity and color take effect immediately.

    `volumetric_samples`/`volumetric_intensity` (ROADMAP3.md item 4,
    Light Properties > Basic > "Volumetric Samples"/"Volumetric
    Intensity", gated by "Affect Volumetrics") confirmed live with zero
    precondition beyond that checkbox already being on:
    `volumetric_samples=8` showed "8"; `volumetric_intensity=0.5` showed
    "50.0%", both exact matches.

    `falloff_type` is the Intensity Falloff dropdown: 0 = Off, 1 = Inv
    Distance^2 - the only two options in LightWave 2019 (Cmd History logs
    LightFalloffType 0/1); anything else is refused. Confirmed live, and
    read back correctly by lw_get_light_info - but close Light Properties before changing falloff. If that panel is open
    when the command arrives, the light does change, but the open panel
    gets out of step - it stops responding and can't be closed normally
    (reopening it from the Scene Editor shows the real value) - and
    lw_get_light_info keeps reporting the old value. Confirmed live.
    It only applies to Point/Spot lights, confirmed via LightWave's own
    error dialog ("This option does not apply to the current light
    type") when tried on a Distant light. cone_angle only matters for spot/cone-type lights - not
    independently visually confirmed the way falloff_type was.

    Deliberately does NOT cover LightVisibleToCamera/LightCastsShadows.
    Both are confirmed-live, real argument-less TOGGLES (Cmd History
    shows a bare "LightVisibleToCamera"/"LightCastsShadows" with no
    following number after clicking their checkboxes - unlike
    MotionBlur, which looked the same way but turned out to take a real
    argument; this pair does not). They can now be read back, through
    lw_get_light_properties' `flags`, so lw_set_light_flag sets them to a
    known state (visible_to_camera, cast_shadows); this tool still does not
    wrap them. Also
    confirmed live: "Visible to Camera" is itself grayed out/disabled
    in the UI for Point lights - only Spot and Distant lights can use
    it at all, the mirror image of falloff_type's Point/Spot-only
    restriction.

    Also fixed a real bug found while building this: lwcommandport's
    LightFalloffType was defined TWICE (once correctly taking a `type`
    argument, then again with no arguments right after it) - Python
    silently keeps only the second definition, so the argument version
    was completely unreachable before this fix."""
    if falloff_type is not None and falloff_type not in (0, 1):
        return json.dumps({"error": "falloff_type must be 0 (Off) or 1 (Inv Distance^2)"})
    light_id, id_resp = _resolve_item_id(light, kind="light")
    if not light_id:
        return json.dumps({"error": "could not resolve light: %s" % light, "detail": id_resp})
    lw = _layout()
    sent = []
    try:
        lw.SelectItem(light_id)
        if intensity is not None:
            lw.LightIntensity(intensity)
            sent.append("LightIntensity")
        if color is not None:
            lw.LightColor(*color)
            sent.append("LightColor")
        if falloff_type is not None:
            lw.LightFalloffType(falloff_type)
            sent.append("LightFalloffType")
        if cone_angle is not None:
            lw.LightConeAngle(cone_angle)
            sent.append("LightConeAngle")
        if volumetric_samples is not None:
            lw.LightVolumetricSamples(volumetric_samples)
            sent.append("LightVolumetricSamples")
        if volumetric_intensity is not None:
            lw.LightVolumetricIntensity(volumetric_intensity)
            sent.append("LightVolumetricIntensity")
        return json.dumps({"result": "set %s on %s (id %s)" % (sent, light, light_id)})
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})


@mcp.tool()
def lw_render_frame(frame: int = None) -> str:
    """Render a single frame (ROADMAP.md item 6). If frame is given,
    goes to that frame first (GoToFrame), then sends RenderFrame - both
    proven-reachable native commands. This call returns immediately once
    the command is sent, same one-way-fire-and-forget limitation as
    every other command here (see lwcommandport/__init__.py's
    _send_command) - it does NOT wait for the render to finish. Poll
    lw_get_render_status() afterward to know when it's actually done;
    see that tool's docstring for the required one-time setup.

    When the frame is done LightWave can stay at its Render Status window until
    someone clicks Continue; the other tools refuse to send commands until then.
    To see the scene yourself use lw_snapshot, which opens no window."""
    lw = _layout()
    try:
        if frame is not None:
            lw.GoToFrame(frame)
        lw.RenderFrame()
        return json.dumps({"result": "sent RenderFrame%s" % (" (frame %d)" % frame if frame is not None else "")})
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})


def _object_ids(names):
    """([item id], None) for a list of object names, or (None, reason)."""
    if not isinstance(names, list) or not names or not all(
            isinstance(name, str) and name for name in names):
        return None, "give a list of object names"
    ids = []
    for name in names:
        item_id = (_query("get_item_id", name).get("result") or {}).get("id")
        if not item_id or item_id[0] != "1":
            return None, "no object named %s" % name
        if item_id not in ids:
            ids.append(item_id)
    return ids, None


@mcp.tool()
def lw_render_selected(objects: list, frame: int = None) -> str:
    """Render only some objects in Layout itself, on the user's screen
    (RenderSelected). `objects` is a list of names; lights and backdrop stay.
    They are left selected.

    To look at objects yourself use lw_snapshot with `only` instead: this one
    returns no picture and saves no file, and when it is done LightWave's Render
    Status window stays open until someone clicks Continue in it (or presses
    Enter). Until then no command reaches Layout, so the other tools refuse to send
    any."""
    if frame is not None and (isinstance(frame, bool) or not isinstance(frame, int)):
        return json.dumps({"error": "frame must be a whole number"})
    ids, why = _object_ids(objects)
    if why:
        return json.dumps({"error": why})
    try:
        lw = _layout()
        if frame is not None:
            lw.GoToFrame(frame)
        lw.SelectItem(ids[0])
        for item_id in ids[1:]:
            lw.AddToSelection(item_id)
        chosen = (_query("get_selection").get("result") or {}).get("items")
        if chosen is None:
            return json.dumps({"error": "could not read the selection back; nothing rendered"})
        held = sorted(row["name"] for row in chosen
                      if row["selected"] and row["type"] == "OBJECT")
        if len(held) != len(ids):
            return json.dumps({"error": "the selection is not what was asked for; nothing "
                                        "rendered", "selected": held})
        lw._send_command("RenderSelected", [])
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    result = {"sent": "RenderSelected", "objects": held}
    if _host_is_local():
        window = None
        for _ in range(12):
            time.sleep(0.25)
            window = _render_window()
            if window:
                break
        result["window"] = window
        if window and not window.startswith("Render Status"):
            result["note"] = ("nothing is rendered yet: LightWave asks a question in the '%s' "
                              "window (whether to turn on its Image Viewer), which someone has "
                              "to answer" % window)
            return json.dumps({"result": result})
    result["note"] = ("LightWave waits at its Render Status window until someone clicks Continue; "
                      "no other command works before that")
    return json.dumps({"result": result})


@mcp.tool()
def lw_render_scene(auto_frame_advance: bool = None) -> str:
    """Render the full configured frame range to disk/animation output
    (native RenderScene command). Same fire-and-forget caveat as
    lw_render_frame - use lw_get_render_status() to track progress and
    completion.

    With Auto Frame Advance off (LightWave's default here) the render
    stops after frame 0 at a status window with Abort/Continue buttons,
    and nothing more is saved until someone clicks. Pass
    `auto_frame_advance=True` to turn it on first (AutoFrameAdvance 1, a
    setting that stays on); False turns it off. Left as None, the
    setting isn't touched. Where the frames are saved is set with
    lw_set_render_output.

    With Auto Frame Advance on and Layout's render display set, a
    "Turn off render display?" Yes/No dialog can appear before the render
    starts (seen live, at Alert Level Low too); nothing renders until it is
    answered."""
    try:
        lw = _layout()
        if auto_frame_advance is not None:
            lw.AutoFrameAdvance(1 if auto_frame_advance else 0)
            time.sleep(0.3)
        lw.RenderScene()
        return json.dumps({"result": "sent RenderScene"})
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})


@mcp.tool()
def lw_abort_render() -> str:
    """Abort an in-progress render (native AbortRender command)."""
    try:
        _layout().AbortRender()
        return json.dumps({"result": "sent AbortRender"})
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})


@mcp.tool()
def lw_get_render_status() -> str:
    """Get the live render state - whether a render is in progress, the
    resolution, and a frame_count (see lw_mcp_render_monitor.py).
    Solves the actual problem in ROADMAP.md item 6: lw_render_frame/
    lw_render_scene are one-way fire-and-forget commands with no
    built-in completion signal, so this reads real callback-driven
    state over the LWComRing read path instead of guessing based on
    elapsed time.

    Multi-frame lw_render_scene progress tracking confirmed live and
    working: frame_count correctly climbs across a multi-frame render
    rather than jumping straight to done or stalling (not once per
    whole render session - open()/close() fire only once for the
    entire sequence; the real per-frame signal is IFrameBuffer.begin(),
    found via NewTek's own bundled sample plug-in after this project's
    own code had never overridden it). One real subtlety: begin() fires
    once per ENABLED RENDER BUFFER per frame (Render Properties >
    Buffers), not once per frame alone - confirmed live with
    Final_Render+Alpha both enabled (frame_count reached 8 for a
    4-frame render) vs. Final_Render alone (a clean 4). Divide
    frame_count by the number of enabled Render-column buffers if an
    exact frame count matters for a given scene. Also fixed a real bug
    in the same investigation: frame_count was continuing to climb
    across separate lw_render_scene calls within one Layout session
    instead of resetting - now resets on each new render.

    Requires a ONE-TIME manual setup step beyond the usual Add Plugins +
    Master Plugins dance: lw_mcp_render_monitor.py must additionally be
    selected as the active Render Display (Render Globals > Render
    Display tab). This can now also be done over the network via
    lw_run_command("SetRenderDisplay", ["LW MCP Render Monitor"]) -
    contrary to this tool's own earlier assumption, the native command
    does take an argument (confirmed via Cmd History showing a real
    "SetRenderDisplay LW MCP Render Monitor" entry); the wrapped
    lwcommandport method was just missing it (fixed). Before the
    display is set, or before any render has been triggered this
    session, rendering will be null, not a real in-progress/done state.
    Also: the Render Display dropdown selection appears to persist as a
    UI preference across sessions even though the underlying plug-in
    class needs re-loading via Add Plugins each fresh session, AND that
    reload can lock if the plugin is currently the active display -
    switch the display away first (e.g. to "Image Viewer"), reload,
    then switch back."""
    return json.dumps(_query("get_render_status"))


def _restore_selection(names):
    ids = [item_id for item_id, _ in map(_resolve_item_id, names) if item_id]
    if ids:
        lw = _layout()
        lw.SelectItem(ids[0])
        for item_id in ids[1:]:
            lw.AddToSelection(item_id)


def _copy_scene_objects(text, folder, only=None):
    """Save a copy of every object in the scene (or of the paths in `only`),
    with the changes that haven't been saved: surfaces live in the object file.
    Returns ({path in the scene: copy}, None) or (None, reason); the selection
    is put back."""
    files = [(item_id, path) for item_id, path in lw_mcp_snapshot.object_files(text)
             if only is None or path in only]
    if not files:
        return {}, None
    selected = (_query("get_selection").get("result") or {}).get("selected") or []
    copies = {}
    lw = _layout()
    try:
        for number, (item_id, path) in enumerate(files):
            target = os.path.join(folder, "objects", str(number), ntpath.basename(path))
            os.makedirs(os.path.dirname(target))
            lw.SelectItem(item_id)
            lw.SaveObjectCopy(target)
            if _written_object(target, time.monotonic() + _SHAPE_SECONDS) is None:
                return None, ("no copy of %s appeared - a dialog may be open in Layout"
                              % path)
            copies[path] = target
    finally:
        _restore_selection(selected)
    return copies, None


def _boxes_overlap(a, b, tolerance=1e-4):
    """True when two boxes share volume; merely touching doesn't count."""
    return all(min(a["max"][i], b["max"][i]) - max(a["min"][i], b["min"][i]) > tolerance
               for i in range(3))


def _measure_objects(folder, wanted):
    """The world bounding box of each (item id, name) in `wanted`, from a
    SaveTransformed export of it. Returns (entries, None) or (None, reason);
    the selection is put back."""
    selected = (_query("get_selection").get("result") or {}).get("selected") or []
    entries = []
    try:
        for number, (item_id, name) in enumerate(wanted):
            target = os.path.join(folder, "%d.lwo" % number)

            def action(lw):
                lw.SelectItem(item_id)
                time.sleep(0.5)
                lw.SaveTransformed(target)

            if not _write_file(target, False, action).get("written"):
                return None, "nothing was exported for %s - a dialog may be open in Layout" % name
            with open(target, "rb") as handle:
                found = lw_mcp_lwo.points(handle.read())
            entry = {"item": name, "points": len(found)}
            if found:
                low, high = lw_mcp_lwo.bounds(found)
                entry.update(
                    min=[round(v, 4) for v in low], max=[round(v, 4) for v in high],
                    size=[round(h - l, 4) for l, h in zip(low, high)],
                    center=[round((l + h) / 2, 4) for l, h in zip(low, high)])
            else:
                entry["note"] = ("LightWave exported no points for it (seen with a curve "
                                 "object), so it could not be measured")
            entries.append(entry)
    finally:
        _restore_selection(selected)
    return entries, None


@mcp.tool()
def lw_get_bounds(items: list = None) -> str:
    """How big objects are and where they are: each object's bounding box in
    WORLD coordinates (metres, Y up) at the current frame - `min`, `max`,
    `size` [x, y, z] and `center`. Use it to place things next to or on top of
    each other: an object rests on another when its min y equals the other's
    max y. `items` are object names or IDs; without it every object with
    geometry is measured (nulls, lights and cameras have no size).

    Position, rotation, scale, pivot, parents and physics are all included.
    `overlaps` lists pairs whose boxes share volume; boxes are axis-aligned, so
    for tilted or hollow shapes a listed pair may not actually intersect. Each
    layer of an object is its own item. An object with `points` 0 and a `note`
    could not be measured (curve objects export empty). Takes about a second
    per object and changes the selection while it works. Needs LightWave on
    this machine."""
    if items is not None and (not isinstance(items, list) or not items):
        return json.dumps({"error": "items must be a non-empty list of object names"})
    text, why = _scene_text()
    if text is None:
        return json.dumps({"error": why})
    matches = map(lw_mcp_snapshot.OBJECT_LINE.match, text.splitlines())
    loaded = [match.group(2) for match in matches if match]
    sections = _scene_sections(text)
    if items is None:
        wanted = [(item_id, _name_for_id(sections, item_id)) for item_id in loaded]
    else:
        wanted, by_id = [], {item_id.upper(): item_id for item_id in loaded}
        for item in items:
            item_id, id_resp = _resolve_item_id(str(item))
            if item_id is None:
                return json.dumps({"error": "could not resolve %s" % item, "detail": id_resp})
            # Exporting with a light or camera selected opens a dialog, so only
            # ids the scene loads geometry for are ever selected.
            if str(item_id).upper() not in by_id:
                return json.dumps({"error": "%s has no geometry to measure" % item})
            wanted.append((by_id[str(item_id).upper()], str(item)))
    folder = tempfile.mkdtemp(prefix="lwmcp_")
    try:
        entries, why = _measure_objects(folder, wanted)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    if why:
        return json.dumps({"error": why})
    boxed = [entry for entry in entries if "min" in entry]
    frame = next((int(float(line.split()[1])) for line in text.splitlines()
                  if line.startswith("CurrentFrame ")), None)
    return json.dumps({"result": {
        "frame": frame, "objects": entries,
        "overlaps": [[a["item"], b["item"]] for i, a in enumerate(boxed)
                     for b in boxed[i + 1:] if _boxes_overlap(a, b)]}})


def _written_object(path, deadline):
    """The bytes of an object file LightWave is writing, once it is complete;
    None if that hasn't happened by `deadline`."""
    while True:
        try:
            data = _read_bytes(path)
            if len(data) >= 12 and len(data) >= int.from_bytes(data[4:8], "big") + 8:
                return data
        except OSError:
            pass
        if time.monotonic() > deadline:
            return None
        time.sleep(0.01)


# Longest wait for Layout to write one object once.
_SHAPE_SECONDS = 30


def _fx_shapes(text, folder, copies, frames, timeout_seconds):
    """Take the shape of every FX-deformed object from Layout at each of
    `frames`, since the renderer can't calculate it. Returns (caches, meshes,
    names shown, {name: why it can't be shown}, None), the first two as
    lw_mcp_snapshot.use_point_caches takes them, or (None, None, None, None,
    reason). The playhead and selection are put back."""
    wanted = {}
    for block in _parse_scene_plugins(text):
        if block["name"] in _FX_DISPLACEMENTS and block["enabled"] and block["item_id"]:
            wanted.setdefault(block["item_id"], block["first_line"])
    if not wanted:
        return {}, {}, [], {}, None
    timing = _timing()
    if timing is None:
        return None, None, None, None, "could not read the scene timing"
    loaded = {}
    for line in text.splitlines():
        match = lw_mcp_snapshot.OBJECT_LINE.match(line)
        if match:
            loaded[match.group(2)] = (int(line.split()[1]), copies.get(match.group(3)))
    sections = _scene_sections(text)
    selected = (_query("get_selection").get("result") or {}).get("selected") or []
    deadline = time.monotonic() + timeout_seconds
    caches, meshes, shown, skipped = {}, {}, [], {}
    lw = _layout()
    try:
        for number, (item_id, first_line) in enumerate(wanted.items()):
            name = _name_for_id(sections, item_id)
            if item_id not in loaded:
                skipped[name] = "it has no geometry of its own"
                continue
            lw.SelectItem(item_id)
            time.sleep(0.5)
            shapes = []
            for frame in frames:
                path = os.path.join(folder, "shape_%d_%d.lwo" % (number, frame))
                lw.GoToFrame(frame)
                lw.SaveTransformed(path)
                data = _written_object(path, min(deadline, time.monotonic() + _SHAPE_SECONDS))
                if data is None:
                    return None, None, None, None, (
                        "Layout did not export %s at frame %d in time - a dialog may be open, "
                        "or raise timeout_seconds" % (name, frame))
                if shapes:
                    os.remove(path)         # the first one may be needed as the mesh
                else:
                    mesh = path
                shapes.append(lw_mcp_lwo.points(data))
            if not shapes[0] or len({len(shape) for shape in shapes}) > 1:
                skipped[name] = "Layout exports it with no points, or a changing number"
                continue
            layer, copy = loaded[item_id]
            if not copy or lw_mcp_lwo.layer_sizes(_read_bytes(copy)).get(layer) != len(shapes[0]):
                # A subdivided object is exported as the finished polygons.
                sizes = lw_mcp_lwo.layer_sizes(_read_bytes(mesh))
                if len(sizes) != 1:
                    skipped[name] = "Layout exports it in more than one layer"
                    continue
                meshes[item_id] = (next(iter(sizes)), mesh)
            cache = os.path.join(folder, "shape_%d.mdd" % number)
            with open(cache, "wb") as handle:
                handle.write(lw_mcp_snapshot.point_cache(
                    [frame / timing["fps"] for frame in frames], shapes))
            caches[(item_id, first_line)] = cache
            shown.append(name)
    finally:
        lw.GoToFrame(int(timing["frame"]))
        _restore_selection(selected)
    return caches, meshes, shown, skipped, None


# Particles are drawn as balls: at most this many a picture, evenly picked.
_PARTICLES_DRAWN = 1000
# The radius of a ball whose emitter has no size, as a part of the picture's width.
_PARTICLE_RADIUS = 0.007


def _emitters(text, only=None):
    """[(item id, whether its particles have a size)] of the scene's emitters."""
    found = []
    for block in _parse_scene_plugins(text):
        if block["name"] == "FX_Emitter" and block["enabled"] and block["item_id"] \
                and (only is None or block["item_id"] in only):
            try:
                sized = bool(lw_mcp_fx.decode("particles", block["body"])["output_size"])
            except (ValueError, KeyError, IndexError):
                sized = False
            found.append((block["item_id"], sized))
    return found


def _read_particles(item, limit):
    """(the ring's answer, None) or (None, reason)."""
    reply = _query("get_particles", "%s|%d" % (item, limit), timeout=15.0)
    result = reply.get("result")
    if isinstance(result, dict) and "error" not in result:
        return result, None
    why = (result or reply).get("error", "no reply")
    if "unknown command" in why:
        why = "the loaded lw_mcp_ring.py is an older one; load it again"
    return None, why


def _picture_width_at(camera, point):
    """How many metres wide the camera's picture is at the distance of `point`, or None."""
    where = (_query("get_transform", camera).get("result") or {}).get("world_position")
    view = (_query("get_camera_info", camera).get("result") or {}).get("fov_angles_h_v")
    if not where or not view or not 0 < view[0] < math.pi:
        return None
    return 2 * math.dist(where, point) * math.tan(view[0] / 2) or None


def _channel_values(name, before):
    """An item's nine channel values at the current frame as Layout has it, or None.
    Angles are kept within half a turn of `before`, the values one frame earlier."""
    result = _query("get_transform", name).get("result") or {}
    try:
        values = [float(v) for key in ("position", "rotation", "scale") for v in result[key]]
    except (KeyError, TypeError, ValueError):
        return None
    if len(values) != 9:
        return None
    for n in range(3, 6) if before else ():
        values[n] -= 2 * math.pi * round((values[n] - before[n]) / (2 * math.pi))
    return values


def _read_fx_frames(text, frames, camera, timeout_seconds, only=None):
    """What the renderer can't calculate, read from Layout at each of `frames`:
    ({"alive": {emitter: most at once}, "share": most read of each emitter,
    "seen": [[(position, size or None)] per frame], "width": of the picture at
    their distance, "fps", "motions": as lw_mcp_snapshot.use_motions takes them,
    "linked": the names of those items}, None) or (None, reason). The playhead is
    put back."""
    emitters = _emitters(text, only)
    linked = list(dict.fromkeys(
        block["item_id"] for block in _parse_scene_plugins(text)
        if block["name"] in _FX_MOTIONS and block["enabled"] and block["item_id"]))
    share = max(1, _PARTICLES_DRAWN // max(1, len(emitters)))
    alive, seen, motions = {}, [], {item: [] for item in linked}
    read = {"alive": alive, "share": share, "seen": seen, "width": None, "fps": None,
            "motions": motions, "linked": []}
    if not emitters and not linked:
        return read, None
    timing = _timing()
    if timing is None:
        return None, "could not read the scene timing"
    read["fps"] = timing["fps"]
    sections = _scene_sections(text)
    names = {item: _name_for_id(sections, item) for item in linked}
    read["linked"] = list(names.values())
    deadline = time.monotonic() + timeout_seconds
    lw, width = _layout(), None
    try:
        for frame in frames:
            if time.monotonic() > deadline:
                return None, (
                    "reading the particles and linked items took longer than %d seconds, about "
                    "one per frame - raise timeout_seconds or step" % timeout_seconds)
            lw.GoToFrame(frame)
            for item, name in names.items():
                values = _channel_values(name, motions[item] and motions[item][-1][1])
                if values is None:
                    return None, "could not read where %s is at frame %d" % (name, frame)
                motions[item].append((frame / timing["fps"], values))
            here = []
            for item, sized in emitters:
                result, why = _read_particles(item, share)
                if why:
                    return None, "could not read the particles: " + why
                name = _name_for_id(sections, item)
                alive[name] = max(alive.get(name, 0), result["alive"])
                here += [(position, size if sized and size else None)
                         for position, size in zip(result["positions"], result["sizes"])]
            if here and width is None:
                middle = [sum(p[axis] for p, _ in here) / len(here) for axis in range(3)]
                read["width"] = width = _picture_width_at(camera, middle)
            seen.append(here)
    finally:
        lw.GoToFrame(int(timing["frame"]))
    return read, None


def _particle_object(read, folder, frames):
    """Make an object of balls from what _read_fx_frames found: (mesh file, point
    cache file, note), all None if there are no particles."""
    seen, alive, share = read["seen"], read["alive"], read["share"]
    room = max(map(len, seen), default=0)
    if not room:
        return None, None, None
    plain = (read["width"] or 5.0) * _PARTICLE_RADIUS
    balls = [[(position, size or plain) for position, size in here] for here in seen]
    points, polygons = lw_mcp_lwo.shape("sphere", (2, 2, 2), 12 if room <= 200 else 8)
    shapes = [lw_mcp_snapshot.ball_cloud(here, room, points) for here in balls]
    mesh, cache = (os.path.join(folder, "particles" + end) for end in (".lwo", ".mdd"))
    with open(mesh, "wb") as handle:
        handle.write(lw_mcp_lwo.build(
            shapes[max(range(len(seen)), key=lambda n: len(seen[n]))],
            [[len(points) * n + corner for corner in polygon]
             for n in range(room) for polygon in polygons],
            "particles", (1.0, 1.0, 1.0), 89.5))
    with open(cache, "wb") as handle:
        handle.write(lw_mcp_snapshot.point_cache([frame / read["fps"] for frame in frames],
                                                 shapes))
    note = "drawn as plain white balls"
    if any(size is None for here in seen for _, size in here):
        note += ", %.3g m in radius where the emitter gives no size" % plain
    if any(count > share for count in alive.values()):
        note += "; only %d of each emitter's, evenly picked" % share
    return mesh, cache, note


def _render_copy(folder, renderer, content, frames, camera, width, timeout_seconds, only=None,
                 quick=False, height=None):
    """Render `frames` (first, last, step; None for the current frame) from a
    copy of the scene. Returns ({frame: path}, info, None) or (None, None,
    error reply); the pictures are in `folder`."""
    def failed(why, **more):
        return None, None, json.dumps(dict({"error": why}, **more))

    if camera is not None:
        camera, why = _shown_name(camera, "camera")
        if why:
            return failed(why)
    program, config, plugin_configs = renderer
    source = os.path.join(folder, "source.lws")
    report = _write_file(source, False, lambda lw: lw.SaveSceneCopy(source))
    if not report.get("written"):
        return failed(report.get("warning") or "the scene copy was not written")
    with open(source, encoding="utf-8", errors="replace") as handle:
        text = handle.read()
    if quick:
        text = lw_mcp_snapshot.draft(text)
    out_dir = os.path.join(folder, "out")
    os.makedirs(out_dir)
    # Check the request before asking Layout to save any object.
    _, info, why = lw_mcp_snapshot.edit_scene(text, out_dir, width, camera, height=height)
    if why:
        return failed(why)
    copies, why = _copy_scene_objects(text, folder)
    if why:
        return failed(why)
    current = info["current_frame"]
    first, last, step = frames or (current, current, 1)
    caches, meshes, shaped, skipped, why = _fx_shapes(
        text, folder, copies, range(first, last + 1, step), timeout_seconds)
    if why:
        return failed(why)
    if caches:
        text = lw_mcp_snapshot.use_point_caches(text, _parse_scene_plugins(text), caches,
                                                meshes)
    read, why = _read_fx_frames(text, range(first, last + 1, step), info["camera"],
                                timeout_seconds, only)
    if why:
        return failed(why)
    if read["motions"]:
        text = lw_mcp_snapshot.use_motions(text, _parse_scene_plugins(text), read["motions"])
    mesh, cache, how = _particle_object(read, folder, range(first, last + 1, step))
    edited, info, why = lw_mcp_snapshot.edit_scene(text, out_dir, width, camera, copies, only,
                                                   height)
    if why:
        return failed(why)
    if mesh:
        edited, _ = lw_mcp_snapshot.add_cached_object(edited, mesh, cache)
    if read["linked"]:
        info["fx_motions"] = read["linked"]
    if read["alive"]:
        info["particles"] = read["alive"]
    if how:
        info["particles_note"] = how
    if quick:
        info["quick"] = "no radiosity and few samples: darker and rougher than the real render"
    # The dynamic range limits come from the frame before, at first the current one.
    edited = re.sub(r"(?m)^CurrentFrame .*$", "CurrentFrame %d" % first, edited)
    scene = os.path.join(folder, "scene.lws")
    with open(scene, "w", encoding="utf-8") as handle:
        handle.write(edited)
    # The renderer gets copies of the configuration, never the user's files.
    config_dir = os.path.join(folder, "config")
    os.makedirs(config_dir)
    config = lw_mcp_snapshot.copy_config(config, plugin_configs, config_dir, out_dir)
    del info["current_frame"]
    started = time.monotonic()
    try:
        done = subprocess.run(
            [program, "-3", "-c" + config,
             "-d" + content, scene, str(first), str(last), str(step)],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
            cwd=folder, timeout=timeout_seconds,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except subprocess.TimeoutExpired:
        wanted = len(range(first, last + 1, step))
        return failed("the render took longer than %d seconds%s - raise timeout_seconds, "
                      "use quick=True or lower the width%s" % (
                          timeout_seconds,
                          " (%d of %d frames were done)" % (
                              len(lw_mcp_snapshot.pictures(out_dir)), wanted) if wanted > 1 else "",
                          " or the number of frames" if wanted > 1 else ""))
    output = done.stdout.decode("utf-8", errors="replace")
    pictures = lw_mcp_snapshot.pictures(out_dir)
    if not pictures:
        return failed("the renderer wrote no picture (exit code %d)" % done.returncode,
                      output=output.strip().splitlines()[-12:])
    info["seconds"] = round(time.monotonic() - started, 1)
    if shaped:
        info["fx_shapes"] = shaped
    if skipped:
        info["not_shown"] = ("FX deformation of %s - drawn at rest, measure with lw_get_bounds"
                             % "; ".join("%s (%s)" % pair for pair in skipped.items()))
    warnings = lw_mcp_snapshot.problems(output)
    if warnings:
        info["renderer_warnings"] = warnings
    return pictures, info, None


def _read_bytes(path):
    with open(path, "rb") as handle:
        return handle.read()


def _with_renderer(width, timeout_seconds, action):
    """Check what every offline render needs, then return
    action(temporary folder, renderer, content directory)."""
    if not _host_is_local():
        return json.dumps({"error": "this renders on this machine, which needs LightWave "
                                    "on the same machine as the server"})
    if isinstance(width, bool) or not isinstance(width, int) or not 16 <= width <= 1920:
        return json.dumps({"error": "width must be a whole number from 16 to 1920"})
    if not 5 <= timeout_seconds <= 3600:
        return json.dumps({"error": "timeout_seconds must be from 5 to 3600"})
    renderer, why = lw_mcp_snapshot.find_renderer()
    if renderer is None:
        return json.dumps({"error": why})
    content = ((_query("get_content_directories").get("result") or {})
               .get("directories") or {}).get("Content")
    if not content:
        return json.dumps({"error": "could not read LightWave's Content Directory"})
    folder = tempfile.mkdtemp(prefix="lwmcp_")
    try:
        return action(folder, renderer, content)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    finally:
        shutil.rmtree(folder, ignore_errors=True)


@mcp.tool()
def lw_snapshot(frame: int = None, camera: str = None, width: int = 480,
                timeout_seconds: int = 180, only: list = None, quick: bool = False):
    """See the scene: render one frame and return the picture. Use it to check
    what a change actually looks like; lw_preview_animation does a range of
    frames. `frame` defaults to the current one, `camera` (name or id) to the current camera
    (name another to look from elsewhere), `width` is in pixels and the height
    follows the camera's shape. `only` is a list of object names to draw alone:
    the others are left out, their shadows and reflections too. Lights and
    backdrop stay. An object's children are not included unless named.

    The picture is small, but it has the scene's own quality settings. On a heavy
    scene `quick`=True leaves out radiosity and takes few samples: enough to check
    places, poses and framing (one scene took 37 seconds instead of 136), not to
    judge light or materials.

    The render happens in LightWave's command line renderer (lwsn) on a copy of
    the scene and its objects, so unsaved changes show, Layout stays usable and
    no render setting, output file or configuration of yours is touched. It
    loads the whole scene each time: seconds for a small scene, much longer for
    a heavy one (raise `timeout_seconds`). Needs LightWave on this machine; the
    renderer is found beside the running Layout (or LW_MCP_LWSN and
    LW_MCP_LWSN_CONFIG).

    Cloth, soft and hard FX objects are drawn in the shape Layout has them in,
    as last calculated (run lw_calculate_fx first, or they are flat);
    `fx_shapes` lists them. The playhead moves while their shapes are read and
    is put back. Any that can't be drawn that way are in `not_shown`.

    Items that FX_Link and its relatives move, such as a box on a particle, are
    drawn where Layout has them (`fx_motions`).

    Particles of FX emitters are drawn as plain balls, whatever is meant to
    render them later; `particles` says how many are alive (for a range, the most
    at once)."""
    ids = None
    if only is not None:
        ids, why = _object_ids(only)
        if why:
            return json.dumps({"error": why})

    def render(folder, renderer, content):
        pictures, info, error = _render_copy(
            folder, renderer, content, None if frame is None else (frame, frame, 1), camera,
            width, timeout_seconds, ids, quick)
        if error:
            return error
        if only is not None:
            info["only"] = only
        number, path = next(iter(pictures.items()))
        info["frame"] = number
        return [json.dumps({"result": info}), Image(data=_read_bytes(path), format="png")]
    return _with_renderer(width, timeout_seconds, render)


# Cameras that draw straight lines from one point, which is what lw_mcp_view works out.
_PLAIN_CAMERAS = ("Perspective", "Classic", "", None)


def _placement(item):
    """(the ring's get_placement of an item, None) or (None, why)."""
    reply = _query("get_placement", item or "", timeout=15.0)
    result = reply.get("result")
    if isinstance(result, dict) and "error" not in result:
        return result, None
    why = str((result or reply).get("error") or reply)
    return None, _OLD_RING if "unknown command" in why else why


def _camera_view(camera):
    """(placement, view for lw_mcp_view, None) of a camera, or (None, None, why)."""
    place, why = _placement(camera)
    if why:
        return None, None, why
    if "fov" not in place:
        return None, None, "%s is not a camera" % place["name"]
    if place["camera_type"] not in _PLAIN_CAMERAS:
        return None, None, ("%s is a camera of type %s, and only Perspective and Classic are worked out "
                            "here" % (place["name"], place["camera_type"]))
    try:
        return place, lw_mcp_view.view(place, place["fov"]), None
    except ValueError as exc:
        return None, None, str(exc)


def _to_frame(frame):
    """Move the playhead and wait until it is there; whether it got there."""
    _layout().GoToFrame(int(frame) if frame == int(frame) else frame)
    deadline = time.monotonic() + 20
    while True:
        now = _timing()
        if now and abs(now["frame"] - frame) < 1e-3:
            return True
        if time.monotonic() > deadline:
            return False


def _shapes_at(ids, frames, deadline, also=(), read=lw_mcp_lwo.points):
    """({frame: {object id: its points in the world, or what `read` makes of the file}}, {frame: {id: placement}} for the items in
    `also`, None) or (None, None, why). Goes through the frames once, as each step redraws."""
    folder = tempfile.mkdtemp(prefix="lwmcp_")
    found, places = {frame: {} for frame in frames}, {frame: {} for frame in frames}
    lw, selected, last = _layout(), None, {}
    try:
        for number, frame in enumerate(frames):
            if len(frames) > 1 and not _to_frame(frame):
                return None, None, "Layout did not go to frame %g" % frame
            for item_id in also:
                places[frame][item_id], why = _placement(item_id)
                if why:
                    return None, None, why
            for item_id in reversed(ids) if number % 2 else ids:    # there and back: fewer selections
                if item_id != selected:
                    lw.SelectItem(item_id)
                    time.sleep(0.5)
                    selected = item_id
                path = os.path.join(folder, "%s_%d.lwo" % (item_id, number))
                lw.SaveTransformed(path)
                data = _written_object(path, min(deadline, time.monotonic() + _SHAPE_SECONDS))
                if data is None:
                    return None, None, ("Layout did not export %s at frame %g in time - a dialog may be open, "
                                        "or raise timeout_seconds" % (item_id, frame))
                if last.get(item_id, (None,))[0] != data:   # what stands still is read once
                    last[item_id] = (data, read(data))
                found[frame][item_id] = last[item_id][1]
                os.remove(path)
    finally:
        shutil.rmtree(folder, ignore_errors=True)
    return found, places, None


def _family_shapes(items, children, frames, deadline, also=(), faces=False):
    """Where items are at each of `frames`: ([(placement, {frame: points})], {frame: {id:
    placement}} of the ids in `also`, None) or (None, None, why). Without `children` what is
    parented to an item is left out. An item with nothing to measure, such as a null, counts as
    the one point it stands at. With `faces` there are polygons instead of points, and the later
    items leave out what belongs to the first: a cup on a table may be parented to it."""
    places = []
    for item in items:
        place, why = _placement(str(item))
        if why:
            return None, None, why
        places.append(place)
    parts = [[part for part, points in place["family"] if points and (children or part == place["id"])]
             for place in places]
    if faces:
        first = {part for part, _ in places[0]["family"]}
        parts[1:] = [[part for part in own if part not in first] for own in parts[1:]]
    shapes, there, why = _shapes_at(list(dict.fromkeys(part for own in parts for part in own)), frames,
                                    deadline, list(dict.fromkeys(list(also) + [place["id"] for place in places])),
                                    lw_mcp_lwo.faces if faces else lw_mcp_lwo.points)
    if why:
        return None, None, why
    found = []
    for place, own in zip(places, parts):
        here = {}
        for frame in frames:
            alone = there[frame][place["id"]]["world_position"]
            here[frame] = [one for part in own for one in shapes[frame][part]] or [[alone] if faces else alone]
        found.append((place, here))
    return found, there, None


def _standing(item, on, children, frame, timeout_seconds):
    """(placement of the item, its polygons, those of what it is to stand on) at `frame`."""
    names = [on] if isinstance(on, str) else on
    if not isinstance(names, list) or not names:
        raise ValueError("on must be an object's name or a list of names")
    found = _or_raise(_family_shapes([item] + names, children, [frame], time.monotonic() + timeout_seconds,
                                     faces=True))[0]
    place, shape = found[0]
    for other, polygons in found[1:]:
        if other["id"] == place["id"]:
            raise ValueError("%s can't stand on itself" % place["name"])
        if len(polygons[frame][0]) < 3:
            raise ValueError("%s has no polygons to stand on" % other["name"])
    return place, shape[frame], [polygon for _, polygons in found[1:] for polygon in polygons[frame]]


def _moved(shape, move):
    return [[[p + m for p, m in zip(point, move)] for point in polygon] for polygon in shape]


def _base(shape, place, leans):
    """The middle of an item's base: of its box in the world, or if it may lean that of its own box,
    which stays the same spot of the item whichever way it leans."""
    points = [point for polygon in shape for point in polygon]
    if not leans:
        low, high = lw_mcp_lwo.bounds(points)
        return [(low[0] + high[0]) / 2, low[1], (low[2] + high[2]) / 2]
    low, high = lw_mcp_lwo.bounds([point for polygon in _inside(shape, place) for point in polygon])
    tall = [lw_mcp_view.unit(axis)[1] for axis in place["axes"]]
    down = 1 if tall[1] > .5 else max(range(3), key=lambda k: abs(tall[k]))
    middle = [(a + b) / 2 for a, b in zip(low, high)]
    middle[down] = (low if place["axes"][down][1] > 0 else high)[down]
    return lw_mcp_view.along(place["world_position"], *zip(place["axes"], middle))


def _set_down(shape, ground, ceiling, base, tilt):
    """(metres up, how it turns about `base` or None, what to tell about it) for `shape` to stand
    on `ground`, all None with nothing under it."""
    def rounded(point):
        return [round(v, 5) + 0.0 for v in point]
    if not tilt:
        found = lw_mcp_contact.rest(shape, ground, ceiling)
        return (found[0], None, {"contact": rounded(found[1])}) if found else (None, None, None)
    found = lw_mcp_contact.settle(shape, ground, ceiling, base)
    if found is None:
        return None, None, None
    turn, up, contacts, why = found
    told = {"tilted": round(math.degrees(math.acos(min(1, turn[1][1]))), 2), "contact": [
        rounded(one) for one in contacts]}
    if why:
        told["not_tilted"] = why
    return up, None if why else turn, told


def _position_keys(item_id, first, last, kinds=("Position.",)):
    """(the frames to key when an item is put somewhere from `first` to `last`, whether it
    moves, None) or (None, None, why). One that stands still keeps doing so: the keys it has
    are changed. `kinds` adds its rotation to what counts."""
    channels, error = _channel_keys(item_id)
    if channels is None:
        return None, None, "could not read its keys: %s" % json.loads(error).get("error")
    keys = [keys for name, keys in channels.items() if name.startswith(kinds) and keys]
    frames = {key["frame"] for own in keys for key in own}
    if any(abs(key["value"] - own[0]["value"]) > 1e-6 for own in keys for key in own):
        return sorted({first, last} | {frame for frame in frames if first < frame < last}), True, None
    return sorted(frames) or [first], False, None


def _put_in_world(place, goal, frame, last=None, turn=None):
    """Move an item so that it stands at `goal` at `frame`, or from there to frame `last`,
    whatever it is parented to. `turn` (matrix rows) also turns it, as seen in the world.
    (its placement as read back, frames keyed, whether it moves, None) or (None, .., why)."""
    driven = _driven_channels(place["id"], position=True, rotation=True if turn else None)
    if driven:
        return None, None, None, ("%s doesn't follow keys here: %s. Move what drives it, or change that "
                                  "with lw_set_channel_controller" % (place["name"], ", ".join(driven)))
    keys, moves, why = _position_keys(place["id"], frame, frame if last is None else last,
                                      ("Position.", "Rotation.") if turn else ("Position.",))
    if why:
        return None, None, None, why
    rotation = axes = None
    if turn:
        try:
            angles = lw_mcp_view.turned_angles(
                _query("get_transform", place["id"])["result"]["rotation"], place["parent_axes"],
                lambda way: lw_mcp_contact.turned(turn, way),
                (_read_motion(place["id"]) or {}).get("pivot_rotation") or (0, 0, 0))
        except (ValueError, KeyError) as exc:
            return None, None, None, "%s can't be tilted: %s" % (place["name"], exc)
        rotation = [math.degrees(v) for v in angles]
        axes = [lw_mcp_contact.turned(turn, axis) for axis in place["axes"]]
    turn_left = True
    for tries in range(4):
        move = [g - w for g, w in zip(goal, place["world_position"])]
        if max(map(abs, move)) <= 1e-5 * (1 + max(map(abs, goal))) and not (rotation and turn_left):
            if axes and any(math.dist(a, b) > 1e-3 * math.hypot(*a) for a, b in zip(axes, place["axes"])):
                return None, None, None, ("%s was keyed, but is not turned as it should be: something else "
                                          "turns it as well" % place["name"])
            return place, keys if tries else [], moves, None
        if tries == 3:
            break
        try:
            position = [p + m for p, m in zip(place["position"],
                                              lw_mcp_view.into(place["parent_axes"], move))]
        except ValueError as exc:
            return None, None, None, str(exc)
        for key in keys:
            reply = json.loads(lw_set_keyframe(place["id"], key, position=position, rotation=rotation))
            if "error" in reply:
                return None, None, None, reply["error"]
        turn_left = False
        _to_frame(frame)
        place, why = _placement(place["id"])
        if why:
            return None, None, None, why
    return None, None, None, ("%s was keyed, but stands %.4g m from where it should: something else, such as "
                              "dynamics or a motion plug-in, moves it as well"
                              % (place["name"], max(map(abs, move))))


def _rotation_of(item_id):
    """Heading, pitch and bank in degrees as read back."""
    found = (_query("get_transform", item_id).get("result") or {}).get("rotation")
    return [round(math.degrees(v), 4) + 0.0 for v in found] if found else None


def _path(item_id, frames):
    """Where an item is at each of `frames`, as the ring's get_path gives it; ValueError if not."""
    found, rest = [], ["%.6g" % frame for frame in frames]
    while rest:
        now = [rest.pop(0)]
        while rest and len(",".join(now)) < 180:
            now.append(rest.pop(0))
        reply = _query("get_path", "%s|%s" % (item_id, ",".join(now)), timeout=15.0)
        result = reply.get("result")
        if not isinstance(result, dict) or "places" not in result:
            why = str((result or reply).get("error") or reply)
            raise ValueError(_OLD_RING if "unknown command" in why else why)
        found += result["places"]
    return found


def _inside(shape, place):
    """A shape in the axes of an item, to put it elsewhere with _outside."""
    return [[lw_mcp_view.into(place["axes"], [p - w for p, w in zip(point, place["world_position"])])
             for point in polygon] for polygon in shape]


def _outside(shape, place):
    return [[lw_mcp_view.along(place["world_position"], *zip(place["axes"], point)) for point in polygon]
            for polygon in shape]


def _same_shape(one, other):
    """Whether two readings of a shape are the same, give or take the rounding in the files."""
    if one == other:
        return True
    points = [[point for polygon in shape for point in polygon] for shape in (one, other)]
    size = max(1e-3, max(abs(v) for point in points[0] for v in point))
    return len(points[0]) == len(points[1]) and all(
        abs(a - b) <= 1e-4 * size for p, q in zip(*points) for a, b in zip(p, q))


def _with_keys(text, channels, first, last):
    """A motion file's text with the keys from `first` to `last` (seconds) of some channels replaced:
    {channel: [(time, value)]}. Keys before and after stay."""
    curves, lines = _parse_motion(text), text.split("\n")
    for name in sorted(channels, key=lambda one: -curves[one]["behaviors"][2]):     # from the end
        end = curves[name]["behaviors"][2]
        old = curves[name]["keys"]
        before = [lines[key["line"]] for key in old if key["time"] < first - 1e-6]
        after = [lines[key["line"]] for key in old if key["time"] > last + 1e-6]
        new = ["  Key %r %r 0 0 0 0 0 0 0" % (value, time) for time, value in channels[name]]
        start = end - len(old)
        lines[start - 1:end] = ["  %d" % len(before + new + after)] + before + new + after
    return "\n".join(lines)


def _on_ground(shape, place, ground, ceiling, height, tilt, pivot):
    """How an item has to stand at one frame: {"position", "rotation", "world_position", "why"}
    (its own position and rotation, `why` it was not tilted), or None with no ground there."""
    rotation, aim, why = list(place["rotation"]), list(place["world_position"]), None
    base = _base(shape, place, tilt)
    parent = lw_mcp_view.own_parent(place["parent_axes"], pivot) if tilt else None
    upright = lw_mcp_view.unit(place["axes"][1])[1] > .5

    def turn_to(angles):
        """(shape, aim) with the item turned about its base from `rotation` to these angles."""
        old, new = ([lw_mcp_view.along([0, 0, 0], *zip(parent, axis)) for axis in lw_mcp_view.own_axes(one)]
                    for one in (rotation, angles))
        turn = [[sum(n[i] * o[j] for n, o in zip(new, old)) for j in range(3)] for i in range(3)]
        return ([[lw_mcp_contact.turned(turn, point, base) for point in polygon] for polygon in shape],
                list(lw_mcp_contact.turned(turn, aim, base)))
    if tilt and upright:    # from level, so that a second run ends where the first did
        angles = lw_mcp_view.lean_angles(rotation, parent, [0, 1, 0])
        (shape, aim), rotation = turn_to(angles), angles
    under = ground.near(base, max(math.dist(point, base) for polygon in shape for point in polygon) + 1e-3)
    for _ in range(6 if tilt and under else 0):     # again, as keeping the heading turns it a little more
        found = lw_mcp_contact.settle(shape, under, ceiling, base)
        why = found[3] if found else None
        if not found or why:
            break
        if upright:
            up = lw_mcp_view.along([0, 0, 0], *zip(parent, lw_mcp_view.own_axes(rotation)[1]))
            angles = lw_mcp_view.lean_angles(rotation, parent, lw_mcp_contact.turned(found[0], up))
        else:           # stood up by its pitch or bank: its heading is another turn then
            angles = lw_mcp_view.turned_angles(rotation, place["parent_axes"], lambda way: (
                lw_mcp_contact.turned(found[0], way)), pivot)
        (shape, aim), rotation = turn_to(angles), angles
        if found[0][1][1] > 1 - 1e-7:
            break
    found = lw_mcp_contact.rest(shape, under, ceiling) if under else None
    if found is None:
        return None
    aim[1] += found[0] + height
    move = lw_mcp_view.into(place["parent_axes"], [a - w for a, w in zip(aim, place["world_position"])])
    return {"position": [p + m for p, m in zip(place["position"], move)], "rotation": rotation,
            "world_position": aim, "why": why}


def _view_call(frame, work):
    """Run work(frame), at the present frame if None, then put the playhead and the selection
    back. work returns a result or raises ValueError."""
    if not _host_is_local():
        return json.dumps({"error": "this measures objects through files, which needs LightWave on the "
                                    "same machine as the server"})
    timing = _timing()
    if timing is None:
        return json.dumps({"error": "could not read the scene timing"})
    start = timing["frame"]
    if frame is not None and not (_is_number(frame) and math.isfinite(frame)):
        return json.dumps({"error": "frame must be a number"})
    selected = (_query("get_selection").get("result") or {}).get("selected") or []
    try:
        if frame is not None and frame != start and not _to_frame(frame):
            raise ValueError("Layout did not go to frame %g" % frame)
        return json.dumps({"result": work(start if frame is None else frame)})
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})
    finally:
        if (_timing() or {}).get("frame") != start:
            _to_frame(start)
        _restore_selection(selected)


def _or_raise(answer):
    """The values of an (..., why) answer, or ValueError(why)."""
    if answer[-1]:
        raise ValueError(answer[-1])
    return answer[0] if len(answer) == 2 else answer[:-1]


@mcp.tool()
def lw_locate_in_view(items: list, camera: str = None, frame: int = None, children: bool = True,
                      timeout_seconds: int = 120) -> str:
    """Where items are in a camera's picture, without rendering. For each: `left`, `right`, `top`,
    `bottom` as parts of the picture (0 left/top edge, 1 right/bottom), `where` (inside, partly
    outside, outside, behind the camera) and how far ahead its `nearest` and `farthest` points are,
    in metres. Things that hide each other are not worked out.

    Items are names or ids; what is parented to them counts too unless `children` is False. A null,
    light or camera counts as a point. `camera` is the one that renders if left out, `frame` the
    present one. Perspective and Classic cameras. About a second per object."""
    def work(at):
        if not isinstance(items, list) or not items:
            raise ValueError("items must be a list of names or ids")
        place, view = _or_raise(_camera_view(camera))
        found = _or_raise(_family_shapes(items, children, [at], time.monotonic() + timeout_seconds))[0]
        return {"camera": place["name"], "frame": at, "items": [
            dict({"item": one["name"]}, **lw_mcp_view.outline(view, points[at])) for one, points in found]}
    return _view_call(frame, work)


@mcp.tool()
def lw_place_in_view(item: str, x: float, y: float, distance: float = None, ground: float = None,
                     on: Union[str, list] = None, tilt: bool = False, anchor: str = None, camera: str = None, frame: int = None,
                     children: bool = True, timeout_seconds: int = 120) -> str:
    """Put an item at a spot of the camera's picture: `x` from 0 (left edge) to 1 (right), `y` from 0
    (top) to 1 (bottom). Only its position changes, and what is parented to it comes along.

    How far away is one of: `distance`, in metres straight ahead of the camera; `ground`, a height (0 is
    the grid): it stands on that level where the spot shows it; `on`, an object or a list of them
    (terrain, stairs, a table): it stands on their surface where the spot shows it, other things
    that may hide it not counted; or none, and it stays as far away as it is.

    With `on` it is set down until it touches, so nothing of it is inside the surface and on a slope
    it stands on one point (`stands`: the `spot` and its `slope` in degrees, the `contact` point, and how
    much higher than the spot its underside is, `raised`). `tilt` lets it lean with the ground
    as in lw_stand_on. `anchor` is the part that goes to the spot: "center" of its box, "base" (middle of the
    box's underside, the default with `ground`) or "pivot"; with `on` these put that part on the spot
    itself instead of setting it down. Spots outside 0 to 1 are out of the picture.

    The position is keyed. An item that stands still stays still: its own keys are changed. One that
    moves gets a key at `frame` (the present one if left out), and its other keys stay. The answer is
    read back: `in_picture` as from lw_locate_in_view. Not for items whose position IK, a parent's
    scale of 0 or dynamics decides."""
    def work(at):
        if not all(_is_number(v) and math.isfinite(v) for v in (x, y)):
            raise ValueError("x and y must be numbers, parts of the picture from 0 to 1")
        if sum(one is not None for one in (distance, ground, on)) > 1:
            raise ValueError("give only one of distance, ground and on")
        if distance is not None and not (_is_number(distance) and 0 < distance < math.inf):
            raise ValueError("distance must be metres in front of the camera")
        if ground is not None and not (_is_number(ground) and math.isfinite(ground)):
            raise ValueError("ground must be a height in metres")
        if tilt and (on is None or anchor is not None):
            raise ValueError("tilt goes with on, and without anchor")
        part = anchor or ("base" if ground is not None or on is not None else "center")
        if part not in ("center", "base", "pivot"):
            raise ValueError("anchor must be center, base or pivot")
        eye, view = _or_raise(_camera_view(camera))
        stands = turn = None
        if on is not None:
            place, solid, under = _standing(item, on, children, at, timeout_seconds)
            shape = {at: [point for polygon in solid for point in polygon]}
        else:
            place, shape = _or_raise(_family_shapes([item], children, [at],
                                                    time.monotonic() + timeout_seconds))[0][0]
        if place["id"] in [eye["id"]] + eye["parents"]:
            raise ValueError("%s carries the camera, so moving it moves the picture too" % place["name"])
        low, high = lw_mcp_lwo.bounds(shape[at])
        held = list(place["world_position"]) if part == "pivot" else [
            (a + b) / 2 for a, b in zip(low, high)]
        if part == "base":
            held = _base(solid, place, True) if tilt else [held[0], low[1], held[2]]
        if ground is not None:
            goal = lw_mcp_view.on_height(view, x, y, ground)
            if goal is None:
                raise ValueError("the level at height %g is not seen at that spot: it is at or beyond the "
                                 "horizon. Take a spot nearer the %s of the picture"
                                 % (ground, "bottom" if eye["world_position"][1] > ground else "top"))
        elif on is not None:
            found = lw_mcp_contact.hit(under, view["eye"], lw_mcp_view.ray(view, x, y))
            if found is None:
                raise ValueError("%s is not seen at that spot of the picture; lw_locate_in_view tells where it "
                                 "is" % (on if isinstance(on, str) else " or ".join(map(str, on))))
            goal = found[0]
            stands = {"spot": [round(v, 5) for v in goal], "slope": round(found[1], 1)}
            if anchor is None:
                set_at = _moved(solid, [g - h for g, h in zip(goal, held)])
                up, turn, told = _set_down(set_at, under, goal[1] + max(high[1] - low[1], .001), goal, tilt)
                if up is not None:
                    goal[1] += up
                    stands.update(told, raised=round(up, 5) + 0.0)
        else:
            depth = distance if distance is not None else lw_mcp_view.seen(view, held)[2]
            if depth <= 0:
                raise ValueError("%s is behind the camera, so give a distance or ground" % place["name"])
            goal = lw_mcp_view.at_depth(view, x, y, depth)
        def after(point):
            point = lw_mcp_contact.turned(turn, point, held) if turn else point
            return [p + g - h for p, g, h in zip(point, goal, held)]
        aim = after(place["world_position"])
        now, keys, moves = _or_raise(_put_in_world(place, aim, at, turn=turn))
        off = [b - a for a, b in zip(aim, now["world_position"])]
        points = [[p + m for p, m in zip(after(point), off)] for point in shape[at]]
        result = {"item": place["name"], "camera": eye["name"], "frame": at, "anchor": part,
                  "position": [round(v, 5) for v in now["position"]],
                  "world_position": [round(v, 5) for v in now["world_position"]],
                  "keyed_frames": keys, "in_picture": lw_mcp_view.outline(view, points)}
        if turn:
            result["rotation"] = _rotation_of(now["id"])
        if stands:
            result["stands"] = stands
            if stands["slope"] > 60:
                result["warning"] = ("the surface is steep at that spot (%g degrees), more a wall than a floor; "
                                     "see lw_snapshot" % stands["slope"])
        if moves:
            result["note"] = ("it has keys with other positions, so it is at this spot only at frame %g" % at)
        return result
    return _view_call(frame, work)


@mcp.tool()
def lw_stand_on(item: str, on: Union[str, list], x: float = None, z: float = None, below: float = None,
                tilt: bool = False, frame: int = None, children: bool = True, timeout_seconds: int = 120) -> str:
    """Set an item down on other objects: terrain, stairs, a table. It goes straight down, or up when
    it is partly inside them, until it just touches. Without `tilt` it isn't turned, so on a slope it
    stands on one point. With it, it leans until it lies still, mostly on three, as a crate, a rock or a car would:
    `tilted` is by how many degrees, and `not_tilted` says why it was left as it was (its middle is
    over an edge). For people, trees and houses leave it off. `on` is an object or a list of them, with all that is parented to them.

    `x` and `z` are where in the world the middle of its base goes first; left out, it stays above
    the place it is at. Only what is lower than the height `below` counts, such as 2.4 for the floor
    of a room with its ceiling at 2.5. Left out, that is the item's top where it is now, or no limit
    with x or z: then it comes from above everything, roofs too. The real polygons are used as
    Layout shows them, height maps and subpatches included.

    `moved` is how far the middle of its base went, `contact` where it touches. The position is keyed as in
    lw_place_in_view, for the present frame or `frame`. What is parented to the item comes along
    and is measured with it, unless `children` is False."""
    def work(at):
        if any(v is not None and not (_is_number(v) and math.isfinite(v)) for v in (x, z, below)):
            raise ValueError("x, z and below must be numbers, in metres")
        place, solid, under = _standing(item, on, children, at, timeout_seconds)
        base = _base(solid, place, tilt)
        aside = [0 if x is None else x - base[0], 0, 0 if z is None else z - base[2]]
        top = (below if below is not None else math.inf if x is not None or z is not None
               else max(point[1] for polygon in solid for point in polygon))
        base = [b + a for b, a in zip(base, aside)]
        up, turn, told = _set_down(_moved(solid, aside), under, top, base, tilt)
        if up is None:
            raise ValueError("there is nothing of %s under %s%s" % (
                on if isinstance(on, str) else " or ".join(map(str, on)), place["name"],
                " there" if top == math.inf else " lower than height %.4g" % top))
        move = [aside[0], up, aside[2]]
        aim = [w + a for w, a in zip(place["world_position"], aside)]
        aim = list(lw_mcp_contact.turned(turn, aim, base)) if turn else aim
        aim[1] += up
        now, keys, moves = _or_raise(_put_in_world(place, aim, at, turn=turn))
        result = dict({"item": place["name"], "frame": at, "position": [round(v, 5) for v in now["position"]],
                       "world_position": [round(v, 5) for v in now["world_position"]],
                       "moved": [round(v, 5) + 0.0 for v in move], "keyed_frames": keys}, **told)
        if turn:
            result["rotation"] = _rotation_of(now["id"])
        if moves:
            result["note"] = "it has keys with other positions, so it stands there only at frame %g" % at
        return result
    return _view_call(frame, work)


@mcp.tool()
def lw_follow_ground(item: str, on: Union[str, list], frames: list, tilt: bool = False, step: int = 5,
                     height: float = 0.0, below: float = None, children: bool = True,
                     timeout_seconds: int = 120) -> str:
    """Make an item that already moves follow the ground: a car driving over terrain, a figure walking up
    stairs. Key its way over the ground first, seen from above, at any height; this then sets how high
    it is, every `step` frames from first to last of `frames` [first, last]. Its heading stays as it is.

    With `tilt` it leans with the ground as in lw_stand_on, for vehicles. `height` keeps it that many
    metres above the ground (a hovercraft), or sinks it with a minus. `on` is an object or a list, moving
    ones too. Only ground lower than the height `below` counts, to go under a bridge.

    The keys of the changed channels between first and last are replaced, others stay. Between keys it may
    sink in or float a little: `between_keys` tells the most of both, in metres, and the frames. Use a smaller
    `step` for rougher ground, a larger one for a calmer ride. Running it again, as after changing the
    way, starts afresh. `off_ground` lists frames with no ground
    under it, where it stays as it was. Takes 10 to 60 seconds; a character that changes its shape, or
    ground that moves, one to two seconds for every key."""
    if not (isinstance(frames, list) and len(frames) == 2 and all(
            isinstance(one, int) and not isinstance(one, bool) for one in frames) and frames[0] < frames[1]):
        return json.dumps({"error": "frames must be [first, last], whole frame numbers"})
    if not isinstance(step, int) or isinstance(step, bool) or step < 1 or (frames[1] - frames[0]) / step > 1000:
        return json.dumps({"error": "step must be a whole number of frames, for at most 1000 keys"})

    def work(at):
        if not _is_number(height) or not math.isfinite(height) or not (
                below is None or _is_number(below) and math.isfinite(below)):
            raise ValueError("height and below must be numbers, in metres")
        names = [on] if isinstance(on, str) else on
        if not isinstance(names, list) or not names:
            raise ValueError("on must be an object's name or a list of names")
        first, last = frames
        deadline = time.monotonic() + timeout_seconds
        keyed = list(range(first, last, step)) + [last]

        def measure(when):
            found = _or_raise(_family_shapes([item] + names, children, when, deadline, faces=True))[0]
            for other, polygons in found[1:]:
                if other["id"] == found[0][0]["id"]:
                    raise ValueError("%s can't stand on itself" % other["name"])
                if len(polygons[when[0]][0]) < 3:
                    raise ValueError("%s has no polygons to stand on" % other["name"])
            return found[0][0], {one: (found[0][1][one], [polygon for _, polygons in found[1:]
                                                          for polygon in polygons[one]]) for one in when}
        # Three looks tell whether shape and ground stay the same, which saves looking at every key.
        looks = sorted({first, (first + last) // 2, last})
        place, seen = measure(looks)
        path = dict(zip(keyed, _path(place["id"], keyed)))
        there = dict(zip(looks, _path(place["id"], looks)))
        own = _inside(seen[first][0], there[first])
        rigid = all(_same_shape(_outside(own, there[one]), seen[one][0]) for one in looks)
        still = all(_same_shape(seen[first][1], seen[one][1]) for one in looks)
        if not rigid or not still:
            _, seen = measure(keyed)
        level = lw_mcp_contact.Ground(seen[first][1]) if still else None
        ceiling = math.inf if below is None else below
        pivot = (_read_motion(place["id"]) or {}).get("pivot_rotation") or (0, 0, 0)

        stands = {one: _on_ground(
            _outside(own, path[one]) if rigid else seen[one][0], path[one],
            level or lw_mcp_contact.Ground(seen[one][1]), ceiling, height, tilt, pivot) for one in keyed}
        off = [one for one in keyed if stands[one] is None]
        if len(off) == len(keyed):
            raise ValueError("there is nothing of %s under %s at any of these frames" % (
                " or ".join(map(str, names)), place["name"]))
        new = {name: [] for name in "XYZHPB"}
        for one in keyed:
            now = stands[one] or path[one]
            for name, value in zip("XYZHPB", list(now["position"]) + list(now["rotation"])):
                if name in "HPB" and new[name]:     # the short way from key to key
                    value -= 2 * math.pi * round((value - new[name][-1]) / (2 * math.pi))
                new[name].append(value)
        # A key of the old height between two of these would bend the way in between.
        old = _channel_keys(place["id"])[0] or {}
        bent = {name for name, channel in (("Y", "Position.Y"), ("P", "Rotation.P"), ("B", "Rotation.B")) if any(
            first < key["frame"] < last and min(abs(key["frame"] - one) for one in keyed) > 1e-3
            for key in old.get(channel) or []) and (tilt or name == "Y")}
        changed = {name: values for n, (name, values) in enumerate(new.items()) if name in bent or any(
            abs(value - (path[one]["position"] + path[one]["rotation"])[n]) > 1e-5
            for one, value in zip(keyed, values))}
        result = {"item": place["name"], "frames": [first, last], "keys": len(keyed), "channels": list(changed)}
        if off:
            result["off_ground"] = off
        why = {one: stands[one]["why"] for one in keyed if stands[one] and stands[one]["why"]}
        if why:
            result["not_tilted"] = {"frames": list(why), "why": sorted(set(why.values()))}
        if not changed:
            return dict(result, keys=0, note="it stands on the ground at all of these frames already")
        driven = [one for one in _driven_channels(place["id"], position=True, rotation=True)
                  if one.split(" (")[0].split()[1] in changed
                  and (one.startswith("position")) == (one.split()[1] in "XYZ")]
        if driven:
            raise ValueError("%s doesn't follow keys here: %s. Change that with lw_set_channel_controller"
                             % (place["name"], ", ".join(driven)))

        fps = _timing()["fps"]
        folder = tempfile.mkdtemp(prefix="lwmcp_")

        def load(text):
            edited = os.path.join(folder, "edited.mot")
            with open(edited, "w", encoding="utf-8", newline="\r\n") as handle:
                handle.write(text)
            _layout().SelectItem(place["id"])
            time.sleep(0.5)
            _layout().LoadMotion(edited)
            time.sleep(1.2)
        try:
            text, why = _motion_text(place["id"], folder, "before")
            if text is None:
                raise ValueError(why)
            load(_with_keys(text, {name: [(one / fps, value) for one, value in zip(keyed, values)]
                                   for name, values in changed.items()}, first / fps, last / fps))
            between = sorted(set(range(first, last)) - set(keyed))
            between = between[::len(between) // 150 + 1]
            after = dict(zip(keyed + between, _path(place["id"], keyed + between)))
            wrong = next((one for one in keyed if stands[one] and math.dist(
                after[one]["world_position"], stands[one]["world_position"]) > 1e-3 * (
                    1 + max(map(abs, stands[one]["world_position"])))), None)
            if wrong is not None:
                load(text)
                raise ValueError("%s was keyed but is not where it should be at frame %g: something else, such as "
                                 "dynamics or a motion plug-in, moves it as well. Its old motion was put back"
                                 % (place["name"], wrong))
        finally:
            shutil.rmtree(folder, ignore_errors=True)
        if rigid and still and between:
            gaps = []
            for one in between:
                shape = _outside(own, after[one])
                low, high = lw_mcp_lwo.bounds([point for polygon in shape for point in polygon])
                found = lw_mcp_contact.rest(shape, level.near(
                    [(a + b) / 2 for a, b in zip(low, high)], math.dist(low, high)), ceiling)
                if found:
                    gaps.append((found[0] + height, one))
            if gaps:
                sunk, floating = max(gaps), min(gaps)
                result["between_keys"] = {"sunk": round(max(0, sunk[0]), 4), "sunk_at": sunk[1],
                                          "floating": round(max(0, -floating[0]), 4), "floating_at": floating[1]}
        return result
    return _view_call(None, work)


@mcp.tool()
def lw_fit_camera(items: list, camera: str = None, frames: list = None, margin: float = 0.05,
                  children: bool = True, samples: int = 5, timeout_seconds: int = 120) -> str:
    """Move a camera so that items just fill its picture. It keeps looking the same way and keeps its
    lens, so turn it first (lw_set_keyframe rotation, lw_set_target). A camera that aims at a target
    only moves towards or away from it.

    `margin` is the part of the picture left free on each side (0 to 0.45). `frames` [first, last] fits
    everything the items do in between, looked at on `samples` frames spread evenly (or every frame
    when there are fewer); without it, the present frame. Something that swings out between two of those
    can still leave the picture: raise `samples`. The camera must stand still over `frames`.

    Items are names or ids, with all that is parented to them unless `children` is False. The fit is
    to their real points, not to boxes. Position is keyed as in lw_place_in_view. The answer
    says where each item then is in the picture, over all frames looked at. Things in
    between may still hide them: see lw_snapshot. With `frames` it takes one to two seconds per frame
    looked at, and half a second more for each further object."""
    def work(at):
        if not isinstance(items, list) or not items:
            raise ValueError("items must be a list of names or ids")
        if not _is_number(margin) or not 0 <= margin <= .45:
            raise ValueError("margin must be from 0 to 0.45")
        looked = [at]
        if frames is not None:
            if not isinstance(samples, int) or not 2 <= samples <= 200:
                raise ValueError("samples must be from 2 to 200")
            count = min(samples, frames[1] - frames[0] + 1)
            looked = sorted({round(frames[0] + (frames[1] - frames[0]) * n / max(1, count - 1))
                             for n in range(count)})
        eye, view = _or_raise(_camera_view(camera))
        turning = (_read_motion(eye["id"]) or {}).get("rotation", {}).get("controller") or []
        aims = "targeting" in turning[:2]

        def still(places):
            for one in looked[1:]:
                first, now = places[looked[0]][eye["id"]], places[one][eye["id"]]
                if any(abs(a - b) > 1e-4 * (1 + abs(a)) for a, b in zip(
                        first["world_position"] + sum(first["axes"], []) + first["fov"],
                        now["world_position"] + sum(now["axes"], []) + now["fov"])):
                    return ("%s moves, turns or zooms between frames %g and %g, so no one place fits them all. "
                            "Fit single frames instead" % (eye["name"], looked[0], one))
            return None
        found, places = _or_raise(_family_shapes(items, children, looked,
                                                 time.monotonic() + timeout_seconds, [eye["id"]]))
        if still(places):
            raise ValueError(still(places))
        if len(looked) > 1:
            _to_frame(at)
        inside = {part for place, _ in found for part, _ in place["family"]}
        if inside & set([eye["id"]] + eye["parents"]):
            raise ValueError("%s is parented to one of these items, or is one of them" % eye["name"])
        points = [point for _, shape in found for frame in looked for point in shape[frame]]
        goal = lw_mcp_view.fit(view, points, margin, straight=aims)
        if aims:
            reached = lw_mcp_view.seen(view, goal)[2]
            target = _query("get_hierarchy").get("result") or {}
            target = next((row.get("target") for row in target.get("items") or []
                           if row.get("id") == eye["id"]), None)
            if target and lw_mcp_view.seen(view, _or_raise(_placement(target))["world_position"])[2] \
                    <= reached:
                raise ValueError("to fit these the camera would pass its target %s and turn round. Aim it at "
                                 "the items first" % target)
        now, keys, moves = _or_raise(_put_in_world(eye, goal, at, looked[-1]))
        now, view = _or_raise(_camera_view(eye["id"]))
        result = {"camera": now["name"], "frames": looked,
                  "position": [round(v, 5) for v in now["position"]],
                  "world_position": [round(v, 5) for v in now["world_position"]], "keyed_frames": keys,
                  "in_picture": lw_mcp_view.outline(view, points), "items": [
                      dict({"item": place["name"]}, **lw_mcp_view.outline(
                          view, [point for frame in looked for point in shape[frame]]))
                      for place, shape in found]}
        if moves:
            result["note"] = ("the camera has keys with other positions, so this holds only for frames %g to %g"
                              % (looked[0], looked[-1]))
        if result["in_picture"]["where"] != "inside":
            raise ValueError("the camera was moved, but the items do not fit as worked out: %s"
                             % json.dumps(result))
        if moves and len(looked) > 1:       # its other keys may still bend the way in between
            why = still(_or_raise(_shapes_at([], looked, 0, [eye["id"]]))[1])
            if why:
                result["warning"] = "after the move, " + why
        return result
    if frames is not None and not (isinstance(frames, list) and len(frames) == 2 and all(
            isinstance(one, int) and not isinstance(one, bool) for one in frames) and frames[0] <= frames[1]):
        return json.dumps({"error": "frames must be [first, last], whole frame numbers"})
    return _view_call(frames[0] if frames else None, work)


@mcp.tool()
def lw_compare_image(image: str, render: str = None, frame: int = None, camera: str = None,
                     size: int = 480, only: list = None, quick: bool = False,
                     timeout_seconds: int = 180, save_as: str = None, overwrite: bool = False):
    """Compare a picture (a photo, painting, screenshot or earlier render) with the
    scene, to rebuild it in Layout. Returns one sheet of four parts of the same
    size: the picture and the scene above; both blended over each other, and
    their outlines, below: the picture's orange, the scene's blue, white where
    they meet.

    `image` is the absolute path of any picture Windows can read (jpg, png, bmp,
    tif, gif...). `render` is a picture file to compare it with instead of the
    scene, such as a finished render: it is stretched to the image's shape.
    `size` is the longer side of each part in pixels, 64 to 960.

    The scene is rendered in the image's shape, whatever the camera's own is, as
    the two cannot be laid over each other otherwise. Only the width of the view
    changes for that. If the shapes differ, `shape_note` says what resolution to
    give the camera (lw_set_camera_resolution) before a real render.

    The numbers are for telling whether a change brought the scene closer, not
    marks: `brightness` is 0 to 100 in 3 x 3 parts, top row first, and
    `outlines` how much of the one's outlines lie near the other's (100 all, 0 no
    more than by chance). Texture, shadows and things missing from either count as
    outlines too, so expect far less than 100. Work in this order: camera and placement by the outlines, light
    by the brightness, then materials.

    `frame`, `camera`, `only`, `quick` and `timeout_seconds` are as in
    lw_snapshot, and so is how it renders: a copy, with unsaved changes, and
    nothing of yours touched. `save_as` also writes the sheet to a .png file."""
    if not _host_is_local():
        return json.dumps({"error": "this reads the picture on this machine, which needs "
                                    "LightWave on the same machine as the server"})
    for label, path in (("image", image), ("render", render)):
        if path is None and label == "render":
            continue
        if not path or not _is_abs_path(str(path)):
            return json.dumps({"error": "%s must be an absolute path" % label})
        if not os.path.isfile(path):
            return json.dumps({"error": "no such file: %s" % path})
    if isinstance(size, bool) or not isinstance(size, int) or not 64 <= size <= 960:
        return json.dumps({"error": "size must be a whole number from 64 to 960"})
    if render is not None and (frame is not None or camera is not None or only is not None or quick):
        return json.dumps({"error": "frame, camera, only and quick are for rendering the scene; "
                                    "leave them out with render"})
    if save_as is not None:
        why = (_file_target_error(save_as, overwrite) if str(save_as).lower().endswith(".png")
               else "save_as must end in .png")
        if why:
            return json.dumps({"error": why})
    ids = None
    if only is not None:
        ids, why = _object_ids(only)
        if why:
            return json.dumps({"error": why})

    def compare(folder, renderer=None, content=None):
        picture, full, why = lw_mcp_compare.read_picture(image, folder, size=size)
        if why:
            return json.dumps({"error": why})
        width, height = len(picture[0]) // 3, len(picture)
        if min(width, height) < 16:
            return json.dumps({"error": "the picture is too narrow to compare (%d x %d)" % full})
        info = {"image": image, "image_size": list(full)}
        path = render
        if render is not None:
            info["render"] = render
        else:
            pictures, shown, error = _render_copy(
                folder, renderer, content, None if frame is None else (frame, frame, 1), camera,
                width, timeout_seconds, ids, quick, height)
            if error:
                return error
            number, path = next(iter(pictures.items()))
            info.update(shown, frame=number)
            if only is not None:
                info["only"] = only
        scene, other, why = lw_mcp_compare.read_picture(path, folder, width=width, height=height)
        if why:
            return json.dumps({"error": why})
        wide, tall = info.pop("camera_size", other)
        if abs((wide / tall) / (full[0] / full[1]) - 1) > .01:
            info["shape_note"] = (
                "render was stretched from %d x %d to the image's shape" % (wide, tall)
                if render is not None else
                "the camera is %d x %d; for the image's shape set it to %d x %d" % (
                    wide, tall, max(1, round(tall * full[0] / full[1])), tall))
        numbers, lines = lw_mcp_compare.measure(picture, scene)
        info.update(numbers, width=width, height=height)
        data = lw_mcp_compare.png(lw_mcp_compare.sheet(picture, scene, lines))
        if save_as is not None:
            with open(save_as, "wb") as handle:
                handle.write(data)
            info["saved"] = save_as
        return [json.dumps({"result": info}), Image(data=data, format="png")]

    if render is None:
        return _with_renderer(size, timeout_seconds, compare)
    with tempfile.TemporaryDirectory(prefix="lwmcp_") as folder:
        return compare(folder)


def _open_catalog(catalog):
    """(its contents, None) or (None, error reply)."""
    if not _host_is_local():
        return None, json.dumps({"error": "catalogs are kept on the server's own machine"})
    if not catalog or not _is_abs_path(str(catalog)):
        return None, json.dumps({"error": "catalog must be an absolute folder path"})
    try:
        found = lw_mcp_catalog.load(catalog)
    except (OSError, ValueError) as exc:
        return None, json.dumps({"error": "could not read the catalog: %s" % exc})
    if found is None:
        return None, json.dumps({"error": "no catalog in %s - make one with lw_catalog_objects"
                                          % catalog})
    return found, None


@mcp.tool()
def lw_catalog_objects(folder: str, catalog: str, pictures: bool = True,
                       older_versions: bool = False, seconds: int = 240) -> str:
    """Catalog the object files in `folder` and below, to know which models there
    are before building a scene. Only reads the objects, and neither needs nor
    touches the open scene. `catalog` is a folder to keep the result in (made if
    needed, outside `folder`): catalog.json, pictures, and index.html to browse.

    For each object: size and centre in metres, layers with pivots and parents
    (a model in many parts is often one file of named layers), points and
    polygons, surfaces, UV, weight and morph maps, its images and which of them
    are missing, and the Content Directory its image names fit. `faces` is a
    guess from layers called front, back, left and right; correct it with
    lw_note_in_catalog. Files that differ only in a version number (head_v003) are
    one family: the one saved last is current, the others are marked as older.
    Objects of the same shape, such as color variants, name each other.

    `pictures` renders each from four sides (three-quarter, front, side, above)
    with LightWave's command line renderer, about 5 to 15 seconds an object and
    three at once. After `seconds` no more are started and `pictures_left` says
    how many are missing: call again with the same arguments to go on. Calling
    again later reads and renders only what changed, and keeps your notes.
    Older versions get no picture unless `older_versions` is true.

    Look things up with lw_find_in_catalog."""
    if not _host_is_local():
        return json.dumps({"error": "this reads the files on the server's own machine"})
    for label, path in (("folder", folder), ("catalog", catalog)):
        if not path or not _is_abs_path(str(path)):
            return json.dumps({"error": "%s must be an absolute path" % label})
    if not os.path.isdir(folder):
        return json.dumps({"error": "folder does not exist: %s" % folder})
    if isinstance(seconds, bool) or not isinstance(seconds, int) or not 10 <= seconds <= 3600:
        return json.dumps({"error": "seconds must be a whole number from 10 to 3600"})
    inside = os.path.normcase(os.path.abspath(catalog)) + os.sep
    if inside.startswith(os.path.normcase(os.path.abspath(folder)).rstrip(os.sep) + os.sep):
        return json.dumps({"error": "keep the catalog outside the folder of the objects"})
    try:
        found = lw_mcp_catalog.load(catalog) or {}
    except (OSError, ValueError) as exc:
        return json.dumps({"error": "could not read the catalog there: %s" % exc})
    source = os.path.normcase(os.path.abspath(folder))
    if found and os.path.normcase(os.path.abspath(found["source"])) != source:
        return json.dumps({"error": "that catalog is of %s - use another folder" % found["source"]})
    if os.path.isdir(catalog) and not found and os.listdir(catalog):
        return json.dumps({"error": "%s is not empty and holds no catalog" % catalog})
    renderer = None
    if pictures:
        renderer, why = lw_mcp_snapshot.find_renderer()
        if renderer is None:
            return json.dumps({"error": why + " - or pass pictures=False"})
    counts = lw_mcp_catalog.update(found, folder)
    if not found["objects"]:
        return json.dumps({"error": "no object files LightWave 2019 can read in %s" % folder,
                           "unreadable": counts["unreadable"]})
    os.makedirs(catalog, exist_ok=True)
    lw_mcp_catalog.save(catalog, found)
    entries = found["objects"].values()
    result = {"catalog": catalog, "page": os.path.join(catalog, "index.html"),
              "objects": len(entries),
              "older_versions": sum("older_version_of" in entry for entry in entries)}
    result.update({key: value for key, value in counts.items() if value})
    missing = [name for name, entry in found["objects"].items()
               if entry["missing_images"] and "older_version_of" not in entry]
    if missing:
        result["with_missing_images"] = missing[:20] + (["..."] if len(missing) > 20 else [])
    if pictures:
        names = lw_mcp_catalog.wanting_pictures(found, catalog, older_versions)
        made, failed = lw_mcp_catalog.make_pictures(
            found, catalog, names, renderer, folder, seconds)
        lw_mcp_catalog.save(catalog, found)
        result["pictures_made"] = made
        result["pictures_left"] = len(names) - made - len(failed)
        if failed:
            result["pictures_failed"] = failed
    return json.dumps({"result": result})


@mcp.tool()
def lw_find_in_catalog(catalog: str, words: str = None, object: str = None,
                       older_versions: bool = False, limit: int = 20):
    """Look up models in a catalog made by lw_catalog_objects. `words` finds the
    objects in which every word occurs, in the path, the names of parts and
    surfaces, the images or the notes; without it, all are listed. `object`, a path
    as listed, gives everything known of that one and its picture: three-quarter,
    front, side and top view. Load a model with lw_load_object, by its `file`."""
    found, error = _open_catalog(catalog)
    if error:
        return error
    if object is not None:
        entry = found["objects"].get(str(object).replace("\\", "/"))
        if entry is None:
            return json.dumps({"error": "not in the catalog: %s" % object,
                               "similar": lw_mcp_catalog.search(
                                   found, os.path.splitext(os.path.basename(str(object)))[0], True)[:5]})
        name = str(object).replace("\\", "/")
        shown = {key: value for key, value in entry.items()
                 if key not in ("shape", "picture_key", "modified")}
        shown.update(object=name, file="%s/%s" % (found["source"], name))
        if found["notes"].get(name):
            shown["notes"] = found["notes"][name]
        text = json.dumps({"result": shown})
        picture = os.path.join(catalog, entry.get("picture") or "-")
        if not os.path.isfile(picture):
            return text
        return [text, Image(data=_read_bytes(picture), format="png")]
    if isinstance(limit, bool) or not isinstance(limit, int) or not 1 <= limit <= 200:
        return json.dumps({"error": "limit must be a whole number from 1 to 200"})
    names = lw_mcp_catalog.search(found, words, older_versions)
    rows = []
    for name in names[:limit]:
        entry = found["objects"][name]
        row = {"object": name, "size": entry.get("size"), "polygons": entry["polygons"],
               "layers": len(entry["layers"])}
        row.update({key: entry[key] for key in ("faces", "older_versions", "older_version_of",
                                                "same_shape_as") if key in entry})
        row.update(found["notes"].get(name, {}))
        rows.append(row)
    return json.dumps({"result": {"source": found["source"], "found": len(names), "objects": rows}})


@mcp.tool()
def lw_note_in_catalog(catalog: str, object: str, title: str = None, note: str = None,
                       tags: list = None, faces: str = None) -> str:
    """Write down what a file can't tell about a model in a catalog: a `title` (what
    it is), a `note` (which one to use, what it goes with), `tags`, and the side
    it `faces` ("+Z" or "-Z"), which the next pictures follow. Only what you pass
    changes; an empty text or list removes it. Notes are searched too, and stay
    when the catalog is made again. Nothing is written to the object."""
    found, error = _open_catalog(catalog)
    if error:
        return error
    name = str(object).replace("\\", "/")
    if name not in found["objects"]:
        return json.dumps({"error": "not in the catalog: %s" % object})
    if faces not in (None, "", "+Z", "-Z"):
        return json.dumps({"error": 'faces must be "+Z" or "-Z"'})
    if tags is not None and not (isinstance(tags, list) and all(isinstance(t, str) for t in tags)):
        return json.dumps({"error": "tags must be a list of words"})
    notes = found["notes"].setdefault(name, {})
    for key, value in (("title", title), ("note", note), ("tags", tags), ("faces", faces)):
        if value:
            notes[key] = value
        elif value is not None:
            notes.pop(key, None)
    if faces:
        found["objects"][name].update(faces=faces, faces_because="your note")
    if not notes:
        del found["notes"][name]
    lw_mcp_catalog.save(catalog, found)
    return json.dumps({"result": {"object": name, "notes": notes}})


# One page holds every picture, so this bounds its size as well as the wait.
_PREVIEW_MAX_FRAMES = 300
# Without a step, the range is thinned to this many intervals (0 to 60 keeps
# all of its 61 frames).
_PREVIEW_USUAL_INTERVALS = 60
# How many of them come back as pictures in the reply.
_PREVIEW_SHOWN = 5


@mcp.tool()
def lw_preview_animation(filename: str, first: int = None, last: int = None, step: int = None,
                         camera: str = None, width: int = 480, timeout_seconds: int = 600,
                         overwrite: bool = False, only: list = None, sound: bool = True,
                         quick: bool = False):
    """See the animation: render a range of frames into one web page that plays
    them at the scene's speed, with a pause button and a frame slider, and
    return up to five of the frames, evenly spaced. `filename` is an absolute
    .html path; the page is complete in itself and opens in any browser.

    If the scene has a sound (lw_load_audio), the part for these frames goes into
    the page. It starts silent, as browsers want a click first: "Sound on" plays
    it from the start. `sound=False` leaves it out.

    `first` and `last` default to the scene's range, both included. `step`
    renders every nth frame (the speed stays right); left out, it is chosen to
    give at most 61 pictures. At most 300 at once. `camera`, `width`, `only` and
    `quick` are as in lw_snapshot, and so is the rest: it renders a copy with LightWave's
    command line renderer, shows unsaved changes and calculated FX shapes, and
    touches none of your render settings. The scene is loaded once, so
    this is much quicker than a snapshot per frame; try a small `width` or a
    larger `step` on a heavy scene."""
    if not str(filename).lower().endswith((".html", ".htm")):
        return json.dumps({"error": "filename must end in .html"})
    why = _file_target_error(filename, overwrite)
    if why:
        return json.dumps({"error": why})
    for label, value in (("first", first), ("last", last), ("step", step)):
        if value is not None and (isinstance(value, bool) or not isinstance(value, int)):
            return json.dumps({"error": "%s must be a whole number" % label})
    if step is not None and step < 1:
        return json.dumps({"error": "step must be 1 or more"})
    timing = _timing()
    if timing is None:
        return json.dumps({"error": "could not read the scene timing"})
    first = int(timing["first_frame"]) if first is None else first
    last = int(timing["last_frame"]) if last is None else last
    if last < first:
        return json.dumps({"error": "last (%d) is before first (%d)" % (last, first)})
    if step is None:
        step = max(1, -(-(last - first) // _PREVIEW_USUAL_INTERVALS))
    wanted = range(first, last + 1, step)
    if len(wanted) > _PREVIEW_MAX_FRAMES:
        return json.dumps({"error": "that is %d frames; at most %d at once - raise step or "
                                    "shorten the range" % (len(wanted), _PREVIEW_MAX_FRAMES)})

    ids = None
    if only is not None:
        ids, why = _object_ids(only)
        if why:
            return json.dumps({"error": why})

    def render(folder, renderer, content):
        pictures, info, error = _render_copy(folder, renderer, content, (first, last, step),
                                             camera, width, timeout_seconds, ids, quick)
        if error:
            return error
        frames = {number: _read_bytes(path) for number, path in pictures.items()}
        rate = timing["fps"] / step
        wave, about_sound = _preview_sound(first, last, step) if sound else (None, None)
        page = lw_mcp_snapshot.player(frames, rate, os.path.basename(filename), info["width"],
                                      info["height"], wave)
        with open(filename, "w", encoding="utf-8") as handle:
            handle.write(page)
        shown = lw_mcp_snapshot.spread(list(frames), _PREVIEW_SHOWN)
        info.update(file=filename, size=os.path.getsize(filename), first=first, last=last,
                    step=step, frames=len(frames), pictures_per_second=round(rate, 3),
                    shown=shown)
        if about_sound:
            info["sound"] = about_sound
        missing = [number for number in wanted if number not in frames]
        if missing:
            info["missing_frames"] = missing
        return [json.dumps({"result": info})] + [Image(data=frames[number], format="png")
                                                 for number in shown]
    return _with_renderer(width, timeout_seconds, render)


@mcp.tool()
def lw_get_item_id(name: str) -> str:
    """Get an item's or a bone's numeric ID; for a bone `bone_of` is its object.
    It is the plain string (e.g. "10000000") LightWave's
    native item-reference commands (ParentItem, TargetItem, GoalItem,
    PoleItem) actually expect as their argument over the Command Port -
    NOT the item's name, despite their docstrings saying "(itemid)" the
    same way SelectItem's does. Root-caused by comparing Cmd History's
    log of a real, working UI-driven reparent (logged as literally
    "ParentItem 10000000") against this connector's failed attempts with
    a name string (logged as "TargetItem 0" - silently coerced to a
    no-op ID, no error, no dialog). SelectItem is the one exception that
    really does resolve names internally. See lw_set_parent for the
    wrapped fix; use this directly only if you need the raw ID for a
    command lw_set_parent doesn't cover yet (TargetItem/GoalItem/
    PoleItem)."""
    return json.dumps(_query("get_item_id", name))


def _is_id(text):
    """True for an item id as LightWave writes it: hexadecimal, 1 to 4 for the kind and
    seven more digits. The eleventh object of a scene is 1000000a."""
    return re.match(r"[1-4][0-9A-Fa-f]{7}\Z", str(text)) is not None


_KIND_DIGIT = {"object": "1", "light": "2", "camera": "3"}
_NOT_THAT_KIND = "%s is not the ID of any %s"


def _shown_name(name, kind):
    """(the name Layout shows, None) for a name or id, or (None, reason), for what is
    looked up by name in a scene file. `kind` is what the id must belong to."""
    if not _is_id(name):
        return name, None
    if name[0] != _KIND_DIGIT[kind]:
        return None, _NOT_THAT_KIND % (name, kind)
    result = _query("get_item_id", name).get("result") or {}
    if not result.get("id"):
        return None, "%s not found: %s" % (kind, name)
    return result["name"], None


def _resolve_item_id(name, bones=False, kind=None):
    """Shared by lw_set_parent/lw_set_target/lw_set_goal/lw_set_pole/
    lw_set_ik_options/lw_toggle_ik_flag - all these native commands
    share the same "wants a numeric ID, not a name" quirk (see
    lw_get_item_id's docstring), so they share this
    resolve-then-select-then-send shape too.

    An id as `name` (e.g. "40000000" or "1000001a") is passed through as-is
    rather than looked up by name, which is how every tool can take a bone.
    A bone's NAME is accepted only with `bones`, for the tools that do the
    same thing to a bone as to any item; elsewhere the answer names the id, so
    a command meant for an object never lands on a bone by accident.

    With `kind` ("object", "light" or "camera") the answer is an item of that kind
    or nothing: an object "Lamp" is no light, but a light of that name is found."""
    if _is_id(name):
        if kind and name[0] != _KIND_DIGIT[kind]:
            return None, {"error": _NOT_THAT_KIND % (name, kind)}
        return name, {"result": {"name": name, "id": name}}
    id_resp = _query("get_item_id", name)
    result = id_resp.get("result") or {}
    if result.get("bone_of") and not bones:
        return None, {"error": "%s is a bone of %s. To use this tool on it anyway, give its "
                               "id: %s" % (name, result["bone_of"], result.get("id"))}
    item_id = result.get("id")
    if kind and item_id and item_id[0] != _KIND_DIGIT[kind]:
        # The ring's lookup stops at the first item of that name, objects first.
        row = next((row for row in _hierarchy_rows() or [] if row.get("name") == name
                    and row.get("type") == kind.upper() and row.get("id")), None)
        if row is None:
            return None, {"error": "no %s is called %s (%s is)" % (kind, name, item_id)}
        return row["id"], {"result": {"name": name, "id": row["id"]}}
    return item_id, id_resp


def _set_reference_item(command, item, reference):
    """Common body for lw_set_parent/lw_set_target/lw_set_goal/
    lw_set_pole. Resolves BOTH item and reference to numeric IDs -
    confirmed live that SelectItem(name) only reliably switches the
    "current item" pointer this command family reads for Objects.
    Tested targeting a Camera by name ("SelectItem Camera"): the
    current OBJECT (an unrelated Null) got the target applied instead
    of the Camera. Cmd History of the equivalent manual action (select
    Camera, Motion Options, set Target Item) showed the real working
    sequence uses SelectItem on the Camera's own numeric ID (e.g.
    "SelectItem 30000000" - Camera/Light/Object each have their own ID
    range, confirmed 10000000/20000000/30000000 respectively), not its
    name. See PLAN.md 'ParentItem argument format' for the original
    numeric-ID finding this extends."""
    item_id, item_resp = _resolve_item_id(item)
    if not item_id:
        return json.dumps({"error": "could not resolve item: %s" % item, "detail": item_resp})
    ref_id, ref_resp = _resolve_item_id(reference)
    if not ref_id:
        return json.dumps({"error": "could not resolve item: %s" % reference, "detail": ref_resp})
    lw = _layout()
    try:
        lw.SelectItem(item_id)
        getattr(lw, command)(ref_id)
        return json.dumps({"result": "%s(%s) -> %s (ids %s -> %s)" % (command, item, reference, item_id, ref_id)})
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})


@mcp.tool()
def lw_set_parent(child: str, parent: str) -> str:
    """Reparent one item to another (ROADMAP.md's previously-unsolved
    write gap - see PLAN.md 'ParentItem argument format'). Confirmed
    root cause: ParentItem (and this whole command family - TargetItem/
    GoalItem/PoleItem) silently no-ops when given a name string instead
    of the numeric item ID it actually expects, AND relying on
    SelectItem(name) to pick the item being modified is only reliable
    for Objects - resolves both child and parent to their numeric IDs
    before sending, rather than trusting SelectItem's name resolution
    at all. Confirmed live: lw_get_hierarchy correctly showed the new
    parent afterward, matching ground truth from the Motion Options
    panel, on a fresh untouched pair of Nulls."""
    return _set_reference_item("ParentItem", child, parent)


@mcp.tool()
def lw_set_target(item: str, target: str) -> str:
    """Set an item's target and make it aim there (e.g. point a Camera or
    Light at a Null).

    TargetItem on its own only records the target: the item turns once its
    H and P channels are on the "targeting" controller, which Layout's own
    Target Item field sets and the command does not. So this also switches H
    and P from keyframes to targeting; `aiming` lists the channels that
    follow the target. A channel on another controller (IK, align to path...)
    is left alone and listed in `left_alone`. B is never touched. Give names:
    for an item given by ID (a bone) the controllers can't be read, so only
    the target is set, and `note` says so.

    The target itself uses the same fix as lw_set_parent. Confirmed live for
    all three categories: targeting by Camera name alone
    (SelectItem("Camera")) applied the target to an unrelated,
    already-current Object instead of the Camera - Cmd History of the
    equivalent manual action showed the real working sequence selects
    the Camera by its own numeric ID (e.g. "SelectItem 30000000", not
    "SelectItem Camera"). Object/Light/Camera IDs live in separate
    numeric ranges (confirmed 10000000/20000000/30000000 respectively).
    Fixed by resolving both `item` and `target` to numeric IDs first.
    Confirmed live after the fix: both Camera.target and Light.target
    correctly showed the new target via lw_get_hierarchy. See PLAN.md
    'ParentItem argument format' for the full history."""
    reply = json.loads(_set_reference_item("TargetItem", item, target))
    if "error" in reply:
        return json.dumps(reply)
    result = {"item": item, "target": target, "sent": reply["result"]}
    before = _read_motion(item)
    if before is None:
        result["note"] = ("the target is set, but the H and P controllers of this item can't "
                          "be read, so they were not changed: it turns only if they are on "
                          "targeting")
        return json.dumps({"result": result})
    codes = before["rotation"]["controller_codes"]
    keyed = [channel for channel, code in zip("HP", codes)
             if code == _MOTION_CONTROLLER_CODES["keyframes"]]
    if keyed:
        try:
            lw, failure = _select_for_motion(item)
            if lw is None:
                return json.dumps({"error": "could not resolve item", "detail": failure})
            for channel in keyed:
                lw._send_command(channel + "Controller", [_MOTION_CONTROLLER_CODES["targeting"]])
        except Exception as exc:  # noqa: BLE001
            return json.dumps({"error": str(exc)})
        time.sleep(0.8)
    after = _read_motion(item) if keyed else before
    if after is None:
        return json.dumps({"error": "the target is set, but the controllers could not be read "
                                    "back", "read": result})
    codes = after["rotation"]["controller_codes"]
    result["aiming"] = [channel for channel, code in zip("HP", codes)
                        if code == _MOTION_CONTROLLER_CODES["targeting"]]
    left_alone = {channel: name
                  for channel, code, name in zip("HP", codes, after["rotation"]["controller"])
                  if code != _MOTION_CONTROLLER_CODES["targeting"]}
    if left_alone:
        result["left_alone"] = left_alone
    if any(channel in left_alone for channel in keyed):
        return json.dumps({"error": "the target is set, but the item did not take the targeting "
                                    "controller", "read": result})
    return json.dumps({"result": result})


@mcp.tool()
def lw_set_goal(item: str, goal: str) -> str:
    """Set an item's IK goal (GoalItem) - same numeric-ID-for-both-
    arguments fix as lw_set_parent/lw_set_target. Confirmed live: no
    bones/true IK chain needed to test, since goal()/pole() are
    generic per-item properties in the SDK (lw_get_hierarchy already
    queries them for every item type) - set on a plain Null,
    lw_get_hierarchy correctly showed the new goal afterward."""
    return _set_reference_item("GoalItem", item, goal)


@mcp.tool()
def lw_set_pole(item: str, pole: str) -> str:
    """Set an item's IK pole (PoleItem) - same fix as lw_set_goal.
    Confirmed live the same way, set alongside a goal on the same
    plain Null with lw_get_hierarchy correctly showing both
    afterward."""
    return _set_reference_item("PoleItem", item, pole)


@mcp.tool()
def lw_set_ik_options(item: str, goal_strength: float = None, ik_fk_blending: float = None) -> str:
    """Set an item's chain-level IK numeric properties (ROADMAP2.md item
    7, the piece lw_set_goal/lw_set_pole don't cover - those handle
    which item is the goal/pole, this handles how strongly the chain
    follows it). Wraps GoalStrength/IKFKBlending, following
    lw_set_camera/lw_set_light's bundled-optional-params shape and the
    same numeric-ID SelectItem pattern. Both already took a real
    argument in lwcommandport - no stub bug found here, unlike several
    other commands surveyed this phase.

    Confirmed live on a real bone (Bone1, in an actual BoneTestObject
    chain, with a Goal Object already assigned via lw_set_goal): sent
    goal_strength=0.5, ik_fk_blending=0.3, and a Motion Options
    screenshot showed "Goal Strength: 0.5" and "IK/FK Blending: 30.0%"
    immediately. ik_fk_blending is a 0.0-1.0 fraction displayed as a
    percentage, the same convention as lw_set_camera's
    shutter_efficiency - 0.3 shows as 30.0%, not 0.3%. Neither property
    showed a precondition the way FullTimeIK does (see
    lw_toggle_ik_flag) - both were visible and settable in Motion
    Options before any Goal Object was assigned."""
    item_id, id_resp = _resolve_item_id(item)
    if not item_id:
        return json.dumps({"error": "could not resolve item: %s" % item, "detail": id_resp})
    lw = _layout()
    sent = []
    try:
        lw.SelectItem(item_id)
        if goal_strength is not None:
            lw.GoalStrength(goal_strength)
            sent.append("GoalStrength")
        if ik_fk_blending is not None:
            lw.IKFKBlending(ik_fk_blending)
            sent.append("IKFKBlending")
        return json.dumps({"result": "set %s on %s (id %s)" % (sent, item, item_id)})
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})


@mcp.tool()
def lw_toggle_ik_flag(item: str, flag: str) -> str:
    """Flip FullTimeIK or UnaffectedByIK for an item's IK chain
    (ROADMAP2.md item 7). flag must be "full_time_ik" or
    "unaffected_by_ik".

    Both are confirmed live to be real argument-less TOGGLES, same
    situation as lw_set_light's deliberately-unwrapped
    LightVisibleToCamera/LightCastsShadows: Cmd History showed a bare
    "FullTimeIK"/"UnaffectedByIK" with no argument following after
    clicking each real checkbox in Motion Options > IK and Modifiers on
    a live bone. There is no way to read either flag's current state
    back, so this FLIPS whatever it currently is rather than setting a
    known value - call it once, then check the Motion Options panel (or
    just call it again to flip back) if the direction matters.

    Real precondition confirmed live: "Full-time IK" is grayed out and
    unclickable in the UI until the item has a Goal Object assigned
    (lw_set_goal) - LightWave auto-checked it as a side effect of
    assigning the goal, before this tool was ever called, rather than
    requiring a separate command. "Unaffected by IK of Descendants" had
    no such precondition - it was clickable immediately."""
    item_id, id_resp = _resolve_item_id(item)
    if not item_id:
        return json.dumps({"error": "could not resolve item: %s" % item, "detail": id_resp})
    command = {"full_time_ik": "FullTimeIK", "unaffected_by_ik": "UnaffectedByIK"}.get(flag)
    if not command:
        return json.dumps({"error": "flag must be 'full_time_ik' or 'unaffected_by_ik', got %r" % flag})
    lw = _layout()
    try:
        lw.SelectItem(item_id)
        getattr(lw, command)()
        return json.dumps({"result": "toggled %s on %s (id %s)" % (command, item, item_id)})
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})


@mcp.tool()
def lw_get_object_gi(item: str) -> str:
    """Read an object's own global illumination settings (Object
    Properties): `gi_mode`, `brute_force_rays`, `primary_rays`,
    `secondary_rays`, `missing_sample_rays`, `angular_tolerance`,
    `min_pixel_spacing`, `max_pixel_spacing` - via LWObjectInfo's
    per-object GI getters. `item` is the object's name."""
    return json.dumps(_query("get_object_gi", item))


@mcp.tool()
def lw_toggle_object_visibility(item: str, flag: str) -> str:
    """Flip a per-object render-visibility flag (ROADMAP3.md item 5).
    flag must be one of "unseen_by_rays", "unseen_by_camera",
    "unseen_by_radiosity", "unaffected_by_fog".

    All four confirmed live to be real argument-less TOGGLES, same
    shape and same finding as lw_toggle_ik_flag's FullTimeIK/
    UnaffectedByIK: Cmd History showed each command bare, no argument
    following, after clicking every one of the four real "Object
    Properties > Render" buttons on a live object. There is no way to
    read any of these flags' current state back, so this FLIPS whatever
    it currently is - call it once, then check Object Properties (or
    call it again to flip back) if the direction matters.

    Deliberately different from ROADMAP2.md item 1's light/object
    illumination linking (lw_include_light/lw_exclude_light etc., which
    control which objects a light lights) - these four are about
    whether the object is visible to the camera, reflection/refraction
    rays, radiosity calculations, or fog at all, a distinct
    render-visibility axis found by surveying the command list, not by
    extending the light-linking work.

    Deliberately does NOT include "unseen_by_alpha_channel" - that
    command turned out NOT to be a boolean visibility flag at all (see
    lw_set_alpha_channel_mode) despite matching this exact bare-call
    shape in the stub before it was fixed."""
    item_id, id_resp = _resolve_item_id(item)
    if not item_id:
        return json.dumps({"error": "could not resolve item: %s" % item, "detail": id_resp})
    command = {
        "unseen_by_rays": "UnseenByRays",
        "unseen_by_camera": "UnseenByCamera",
        "unseen_by_radiosity": "UnseenByRadiosity",
        "unaffected_by_fog": "UnaffectedByFog",
    }.get(flag)
    if not command:
        return json.dumps({"error": "flag must be one of 'unseen_by_rays', 'unseen_by_camera', "
                                     "'unseen_by_radiosity', 'unaffected_by_fog', got %r" % flag})
    lw = _layout()
    try:
        lw.SelectItem(item_id)
        getattr(lw, command)()
        return json.dumps({"result": "toggled %s on %s (id %s)" % (command, item, item_id)})
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})


@mcp.tool()
def lw_set_alpha_channel_mode(item: str, mode: int) -> str:
    """Set an object's Alpha Channel mode (ROADMAP3.md item 5). Wraps
    UnseenByAlphaChannel(mode) - a real, confirmed bug found while
    investigating this: the native command takes an argument
    (confirmed live via Cmd History: "UnseenByAlphaChannel 1"), but the
    bundled lwcommandport stub had it wrapped with no way to pass one at
    all, the same class of bug as Ring()/SetRenderDisplay()/MotionBlur()
    from earlier roadmaps - fixed here.

    Despite its name suggesting a boolean "unseen by alpha channel"
    toggle (and matching the exact bare-call shape lw_toggle_object_
    visibility's four real toggles use), this is actually the Object
    Properties "Alpha Channel" dropdown's underlying command - an enum,
    not a boolean. Only two values confirmed live via that dropdown in
    this LightWave 2019.1.5 install: 0 = "Use Surface Settings" (the
    default), 1 = "Constant Value" (pairs with the separate AlphaValue
    command/field). Other LightWave versions' docs mention additional
    options (e.g. Shadow Density) that were NOT independently confirmed
    in this dropdown - pass an unconfirmed value at your own risk, this
    tool does not validate the range."""
    item_id, id_resp = _resolve_item_id(item)
    if not item_id:
        return json.dumps({"error": "could not resolve item: %s" % item, "detail": id_resp})
    lw = _layout()
    try:
        lw.SelectItem(item_id)
        lw.UnseenByAlphaChannel(mode)
        return json.dumps({"result": "set UnseenByAlphaChannel(%s) on %s (id %s)" % (mode, item, item_id)})
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})


_BONE_TYPES = {"z_axis": 0, "joint": 1}


@mcp.tool()
def lw_set_bone(item: str, strength: float = None, rest_length: float = None,
                 rest_position: list = None, rest_rotation: list = None,
                 weight_map_name: str = None, falloff_type: int = None,
                 min_range: float = None, max_range: float = None,
                 bone_type: str = None) -> str:
    """Set a bone's rigging properties (ROADMAP3.md item 6, Modify >
    Properties > "Bones for <object>" panel, opened while a bone is the
    current item). `item` must be a bone's numeric ID (e.g. "40000000")
    from lw_get_hierarchy's bone `id` field - `_resolve_item_id` passes
    a purely numeric string straight through (see ROADMAP2.md item 7),
    the same mechanism this whole family of bone tools relies on since
    bones have no name lw_get_item_id can resolve.

    `falloff_type` is object-wide (the "Falloff Type" dropdown at the
    TOP of the Bones panel, above "Current Bone" - it applies to every
    bone on the object, not just the selected one), everything else is
    per-bone. `rest_position`/`rest_rotation` are [x,y,z]/[h,p,b]
    triples.

    Confirmed live on a real bone (Bone1): `strength=0.5` showed
    "Strength: 50.0%"; `rest_length=2` showed "Rest Length: 2m";
    `falloff_type=2` changed the object-wide dropdown from "Inverse
    Distance ^16" to "Inverse Distance ^2" (exact enum values for other
    dropdown entries not confirmed). `min_range=0.5`/`max_range=3`
    correctly showed "Min: 500mm"/"Max: 3m" once `lw_toggle_bone_flag`'s
    "limited_range" was enabled first (these fields are grayed out
    otherwise, matching the DOF/Motion-Blur precondition shape from
    earlier roadmaps). `rest_position=[1,2,3]`/`rest_rotation=[10,20,30]`
    confirmed live via a real UI discovery: clicking the "Rest Position"/
    "Rest Rotation" buttons (they look like plain buttons, not value
    fields) opens a "Set Bone Rest Position/Rotation" requester
    pre-populated with the already-written value - X:1m/Y:2m/Z:3m and
    Heading:10/Pitch:20/Bank:30 respectively, both exact matches.
    `weight_map_name` confirmed live on a real weight-mapped mesh
    (test_assets/WeightTest_rig.lws): with WT_Upper rotated 45 deg and
    lw_toggle_bone_flag's "weight_map_only" on, the "Upper" map (0 at
    the bottom, 1 at the top) made the top of the column lean with the
    bone, and switching to "Lower" (the reverse) straightened it again -
    so the name selects the map that drives the bone.

    `bone_type` is the Bone Type dropdown: "z_axis" or "joint" - the
    only two options in 2019 (Cmd History logs `BoneType 0` / `BoneType
    1`; 1 confirmed live, 0 by list order). Twist only works on Joint
    bones: with Joint chosen, the Twist checkbox (lw_toggle_bone_flag
    "twist") and amount (lw_set_bone_deform twist=) become available,
    confirmed live (BoneTwistAmount 0.5 showed "Twist: 50.0%"); on a
    Z axis bone LightWave refuses twist with a modal error dialog."""
    item_id, id_resp = _resolve_item_id(item)
    if not item_id:
        return json.dumps({"error": "could not resolve item: %s" % item, "detail": id_resp})
    if bone_type is not None and bone_type not in _BONE_TYPES:
        return json.dumps({"error": "bone_type must be one of %s" % sorted(_BONE_TYPES)})
    lw = _layout()
    sent = []
    try:
        lw.SelectItem(item_id)
        if bone_type is not None:
            lw._send_command("BoneType", [_BONE_TYPES[bone_type]])
            sent.append("BoneType %d" % _BONE_TYPES[bone_type])
        if strength is not None:
            lw.BoneStrength(strength)
            sent.append("BoneStrength")
        if rest_length is not None:
            lw.BoneRestLength(rest_length)
            sent.append("BoneRestLength")
        if rest_position is not None:
            lw.BoneRestPosition(*rest_position)
            sent.append("BoneRestPosition")
        if rest_rotation is not None:
            lw.BoneRestRotation(*rest_rotation)
            sent.append("BoneRestRotation")
        if weight_map_name is not None:
            lw.BoneWeightMapName(weight_map_name)
            sent.append("BoneWeightMapName")
        if falloff_type is not None:
            lw.BoneFalloffType(falloff_type)
            sent.append("BoneFalloffType")
        if min_range is not None:
            lw.BoneMinRange(min_range)
            sent.append("BoneMinRange")
        if max_range is not None:
            lw.BoneMaxRange(max_range)
            sent.append("BoneMaxRange")
        return json.dumps({"result": "set %s on %s (id %s)" % (sent, item, item_id)})
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})


@mcp.tool()
def lw_toggle_bone_flag(item: str, flag: str) -> str:
    """Flip a bone's argument-less toggle flag (ROADMAP3.md item 6).
    `flag` is `"active"`, `"limited_range"`, `"weight_map_only"`,
    `"strength_multiply"`, `"joint_comp"`, `"joint_comp_parent"`,
    `"muscle_flex"`, `"muscle_flex_parent"`, `"bulge"`, `"bulge_parent"`,
    or `"twist"`. `item` must be a bone's numeric ID (see lw_set_bone's
    docstring for why).

    The first four confirmed live to be real argument-less TOGGLES (a
    definitive test, not just a UI guess: passing an explicit argument
    to any of them raises a clean Python arg-count error from the stub
    itself, e.g. "takes 1 positional argument but 2 were given" -
    proving the real command underneath takes none). No way to
    read current state back for any of them, so this flips rather than
    sets. `BoneActive` (Bone Active checkbox) defaulted to unchecked on
    a freshly-created bone in this test rig - a bone can exist and be
    parented into a chain while still "inactive". `BoneLimitedRange`
    gates the "Limited Range" Min/Max fields lw_set_bone's `min_range`/
    `max_range` write to - confirmed live those fields are grayed out
    until this is checked. `BoneWeightMapOnly` has a real precondition,
    confirmed live via LightWave's own error dialog: "This option only
    applies when using a weight map" - call after lw_set_bone's
    `weight_map_name` has assigned a real map. `BoneStrengthMultiply`
    maps to the "Multiply Strength by Rest Length" checkbox - confirmed
    live via a later full-panel screenshot showing it checked after
    this toggle was flipped, resolving what an earlier pass had left as
    an unpinned candidate.

    The remaining seven are the muscle/joint-compensation family's own
    enable checkboxes (see lw_set_bone_deform's docstring for the
    matching amount setters). All confirmed live via the Bones panel's
    "Bone Displacement"/"Parent Displacement" section: `joint_comp`
    ("Joint Compensation") and `bulge`/`bulge_parent` ("Muscle
    Bulge"/"Parental Muscle Bulge") are each independent
    checkboxes - toggling one leaves the other's checked state alone,
    confirmed by toggling only `joint_comp` and seeing only that row
    checked. `muscle_flex` (`BoneMuscleFlex`, "Muscle Flexing") and
    `muscle_flex_parent` (`BoneMuscleFlexParent`, "Parental Muscle
    Flexing") are independent too - confirmed via Cmd History (each
    checkbox logs its own command) and by toggling each through this
    tool, which flipped only its own box. An earlier note that
    `muscle_flex` ticked both was wrong.
    `twist` (`BoneTwist`) has a real precondition, confirmed live via
    LightWave's own error dialog: "This option does not apply to the
    current bone type" - consistent with its "Twist" row appearing
    grayed out for this test rig's Z-axis bones; a different Bone Type
    may be required."""
    item_id, id_resp = _resolve_item_id(item)
    if not item_id:
        return json.dumps({"error": "could not resolve item: %s" % item, "detail": id_resp})
    command = {
        "active": "BoneActive",
        "limited_range": "BoneLimitedRange",
        "weight_map_only": "BoneWeightMapOnly",
        "strength_multiply": "BoneStrengthMultiply",
        "joint_comp": "BoneJointComp",
        "joint_comp_parent": "BoneJointCompParent",
        "muscle_flex": "BoneMuscleFlex",
        "muscle_flex_parent": "BoneMuscleFlexParent",
        "bulge": "BoneBulge",
        "bulge_parent": "BoneBulgeParent",
        "twist": "BoneTwist",
    }.get(flag)
    if not command:
        return json.dumps({"error": "flag must be one of 'active', 'limited_range', "
                                     "'weight_map_only', 'strength_multiply', 'joint_comp', "
                                     "'joint_comp_parent', 'muscle_flex', 'muscle_flex_parent', "
                                     "'bulge', 'bulge_parent', 'twist', got %r" % flag})
    lw = _layout()
    try:
        lw.SelectItem(item_id)
        getattr(lw, command)()
        return json.dumps({"result": "toggled %s on %s (id %s)" % (command, item, item_id)})
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})


@mcp.tool()
def lw_set_bone_deform(item: str, joint_comp: float = None, joint_comp_parent: float = None,
                        muscle_flex: float = None, muscle_flex_parent: float = None,
                        bulge: float = None, bulge_parent: float = None,
                        twist: float = None) -> str:
    """Set the muscle/joint-compensation family's amount fields (Bones
    panel, "Bone Displacement"/"Parent Displacement" section) - the
    counterpart to lw_toggle_bone_flag's `joint_comp`/`joint_comp_parent`/
    `muscle_flex`/`muscle_flex_parent`/`bulge`/`bulge_parent`/`twist`
    enable checkboxes, which gate whether each of these has any visible
    effect. `item` must be a bone's numeric ID (see lw_set_bone's
    docstring for why). All amounts are 0.0-1.0 (percent/100).

    `joint_comp`/`joint_comp_parent` are sent TOGETHER via the native
    BoneJointCompAmounts(self, parent) - it takes both at once, so
    passing only one sends 0.0 for the other; call again with both
    explicit values if you don't want to reset the omitted side.
    Confirmed live: `joint_comp=0.3, joint_comp_parent=0.6` showed
    "Joint Compensation: 30.0%"/"Joint Comp for Parent: 60.0%" exactly.
    `muscle_flex`/`muscle_flex_parent` work the same way via
    BoneMuscleFlexAmounts(self, parent) - confirmed live with
    `muscle_flex=0.4, muscle_flex_parent=0.7` showing "40.0%"/"70.0%".
    `bulge`/`bulge_parent`/`twist` are each independent single-argument
    setters (BoneBulgeAmount/BoneBulgeParentAmount/BoneTwistAmount) -
    confirmed live for bulge (`0.55`/`0.8` matched exactly) and twist
    (`0.5` showed "Twist: 50.0%"). Twist needs a Joint bone (lw_set_bone
    bone_type="joint") with its Twist checkbox on (lw_toggle_bone_flag
    "twist"); on a Z axis bone LightWave refuses it with a modal error
    dialog, "This option does not apply to the current bone type"."""
    item_id, id_resp = _resolve_item_id(item)
    if not item_id:
        return json.dumps({"error": "could not resolve item: %s" % item, "detail": id_resp})
    lw = _layout()
    sent = []
    try:
        lw.SelectItem(item_id)
        if joint_comp is not None or joint_comp_parent is not None:
            lw.BoneJointCompAmounts(joint_comp or 0.0, joint_comp_parent or 0.0)
            sent.append("BoneJointCompAmounts")
        if muscle_flex is not None or muscle_flex_parent is not None:
            lw.BoneMuscleFlexAmounts(muscle_flex or 0.0, muscle_flex_parent or 0.0)
            sent.append("BoneMuscleFlexAmounts")
        if bulge is not None:
            lw.BoneBulgeAmount(bulge)
            sent.append("BoneBulgeAmount")
        if bulge_parent is not None:
            lw.BoneBulgeParentAmount(bulge_parent)
            sent.append("BoneBulgeParentAmount")
        if twist is not None:
            lw.BoneTwistAmount(twist)
            sent.append("BoneTwistAmount")
        return json.dumps({"result": "set %s on %s (id %s)" % (sent, item, item_id)})
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})


@mcp.tool()
def lw_set_morph(item: str, target: str = None, amount: float = None) -> str:
    """Set an object's Morph target/amount (ROADMAP3.md item 7, the
    classic object-to-object morph - assigns a whole other item's shape
    as a blend target, distinct from vmap-based Endomorphs on a single
    object). Wraps MorphTarget(itemid)/MorphAmount(morph), both already
    correctly taking real arguments in the stub. `target` is resolved to
    a numeric ID like `lw_set_goal`/`lw_set_parent` (this command family
    shares the same "wants a numeric ID, not a name" quirk).

    Real precondition confirmed live: `MorphAmount` alone pops "This
    option only applies when the current object has a morph target" -
    LightWave's own error dialog, not a stub bug. Set `target` first (or
    in the same call - `target` is applied before `amount` here) to
    satisfy it. Confirmed live end to end: sending `MorphTarget` then
    `MorphAmount(0.5)` no longer raised the error and both logged
    cleanly.

    The morph only shows while the object's `_Morphing` step is on, and it can be
    off; this switches it on. Confirmed live on a mesh: amounts 0.5 and 1 moved it
    half and all of the way to the target."""
    item_id, id_resp = _resolve_item_id(item)
    if not item_id:
        return json.dumps({"error": "could not resolve item: %s" % item, "detail": id_resp})
    lw = _layout()
    sent = []
    try:
        lw.SelectItem(item_id)
        if target is not None:
            target_id, target_resp = _resolve_item_id(target)
            if not target_id:
                return json.dumps({"error": "could not resolve target: %s" % target, "detail": target_resp})
            lw.MorphTarget(target_id)
            sent.append("MorphTarget")
        if amount is not None:
            lw.MorphAmount(amount)
            sent.append("MorphAmount")
        reply = {"result": "set %s on %s (id %s)" % (sent, item, item_id)}
        # The morph is a step of its own in the object's list, and it can be switched off.
        time.sleep(0.5)
        step = next((p for p in _plugins_on(item_id, "DisplacementHandler") or []
                     if p["name"] == "_Morphing"), None)
        if step and step["flags"]["disabled"]:
            lw._send_command("EnableServerByItemID", [item_id, "DisplacementHandler", step["index"], 1])
            time.sleep(0.6)
            now = next((p for p in _plugins_on(item_id, "DisplacementHandler") or []
                        if p["name"] == "_Morphing"), None)
            if now and not now["flags"]["disabled"]:
                reply["switched_on"] = "the object's morph step, which was off"
            else:
                reply["warning"] = "the object's morph step is off, so the morph does not show"
        elif step is None:
            reply["warning"] = "could not read whether the object's morph step is on"
        return json.dumps(reply)
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})


@mcp.tool()
def lw_save_endomorph(item: str, name: str) -> str:
    """Bake `item`'s current deformed point positions into a new
    Endomorph vmap named `name`. Wraps the native SaveEndomorph(name)
    command - `item` is selected via SelectItem first, matching every
    other per-item command in this file.

    Real, confirmed precondition found via LightWave's own error
    dialog: "Null objects are automatically saved with the scene" -
    SaveEndomorph refuses Null objects outright; only a real mesh
    object can have an Endomorph baked onto it. This project's current
    test rigs (e.g. BoneTestObject) are Nulls, so the actual successful
    bake - a new named Endomorph appearing with correct deformed
    positions - is NOT independently confirmed end to end, only that
    the command exists, takes a name argument, and enforces this real
    precondition.

    Confirmed end to end on a real mesh (test_assets/WeightTest_rig.lws,
    WT_Upper bent 45 deg): SaveEndomorph Bent logged with no dialog, and
    a copy of the object saved afterwards (lw_save_object) contained a
    new MORF vmap "Bent" whose per-point offsets follow the bend - ~0 at
    the bottom, up to (+0.31, -0.05) m near the top. Points that didn't
    move are left out of the map. The morph lives on the object in
    memory; save the object to keep it."""
    item_id, id_resp = _resolve_item_id(item)
    if not item_id:
        return json.dumps({"error": "could not resolve item: %s" % item, "detail": id_resp})
    lw = _layout()
    try:
        lw.SelectItem(item_id)
        lw.SaveEndomorph(name)
        return json.dumps({"result": "sent SaveEndomorph %s on %s (id %s)" % (name, item, item_id)})
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})


@mcp.tool()
def lw_toggle_use_morphed_positions() -> str:
    """Flip "Use Morphed Positions": bones deform the mesh after its
    morphs instead of before. Wraps the native UseMorphedPositions()
    command, a bare toggle. Prefer lw_set_bone_mode, which sets the mode
    directly and reads it back.

    In LightWave 2019 this isn't a separate checkbox but one of the four
    bone modes in the Bones panel dropdown: the command switches between
    Full Bones and Full Bones (Morphed Positions) - confirmed live, no
    dialog, the dropdown then showing "Full Bones (Morphed Positions)".
    From Faster or Limited Bones it's refused with a modal "Use Morphed
    Positions not supported with the current bone mode" - the refusal
    every earlier test hit, since the test rigs were in Faster Bones."""
    try:
        _layout().UseMorphedPositions()
        return json.dumps({"result": "toggled UseMorphedPositions"})
    except Exception as exc:  # noqa: BLE001
        return json.dumps({"error": str(exc)})


@mcp.tool()
def lw_include_light(light: str, obj: str) -> str:
    """Add an object to a light's inclusion list (Light Properties >
    Objects tab, "Include" mode - unchecked "Exclude" column) - the
    light will only illuminate objects on this list once that mode is
    set. ROADMAP2.md item 1. Same numeric-ID-for-both-arguments fix as
    lw_set_parent/lw_set_target - confirmed live this generalizes
    cleanly to this command pair too (Cmd History showed the correctly
    resolved numeric IDs, e.g. "IncludeObject 10000000", not a raw
    name). Confirmed live end to end via the actual UI panel, not just
    the command log. The same relationship is also visible, and
    settable, from the object's own side - see lw_include_object_light -
    via its Item Properties > Lights tab (opened with the native
    ItemProperties command); both panels stay in sync since it's the
    same underlying data, not two separate lists."""
    return _set_reference_item("IncludeObject", light, obj)


@mcp.tool()
def lw_exclude_light(light: str, obj: str) -> str:
    """Add an object to a light's exclusion list (Light Properties >
    Objects tab, "Exclude" mode - checked "Exclude" column) - the light
    will illuminate every object except those on this list once that
    mode is set. Same fix as lw_include_light. Confirmed live: toggling
    an object from Include to Exclude (or vice versa) correctly updates
    the same list entry's checkbox rather than creating a duplicate."""
    return _set_reference_item("ExcludeObject", light, obj)


@mcp.tool()
def lw_include_object_light(obj: str, light: str) -> str:
    """Add a light to an object's inclusion list - the same
    relationship as lw_include_light, set from the object's side via
    the native IncludeLight command instead of IncludeObject. Confirmed
    live: visible on the object's own Item Properties > Lights tab
    (open via the native ItemProperties command with the object
    selected), which stays in sync with the light's own Objects tab -
    the same underlying data either way, not two separate lists."""
    return _set_reference_item("IncludeLight", obj, light)


@mcp.tool()
def lw_exclude_object_light(obj: str, light: str) -> str:
    """Add a light to an object's exclusion list - the ExcludeLight
    counterpart to lw_include_object_light, same relationship as
    lw_exclude_light set from the object's side. Confirmed live: after
    calling this, both the object's own Item Properties > Lights tab
    AND the light's own Properties > Objects tab correctly showed the
    "Exclude" checkbox checked for each other."""
    return _set_reference_item("ExcludeLight", obj, light)


@mcp.tool()
def lw_get_hierarchy() -> str:
    """Get parent/child and IK (target/goal/pole) relationships for every
    object, light, and camera in the scene - e.g. before rigging on top
    of an object that's already parented to something else. Each item
    reports its own name/type/id plus the name of its parent (None if it
    has none), and its IK target/goal/pole items if any are set. Uses
    LWItemInfo.parent()/target()/goal()/pole(), confirmed via NewTek's
    official SDK docs - the same LWItemInfo class already proven safe
    elsewhere in this connector (lw_get_transform), not the LWChannelInfo
    path that crashed Layout during development (see PLAN.md).

    Also walks bone chains within each object (STATUS.md's last real
    open item, now closed) - LWItemInfo.first(LWI_BONE, object)/next(),
    confirmed live and safe against a real 2-bone chain (unlike
    LWChannelInfo/nextGroup, which crashed Layout outright - see
    PLAN.md). Bones don't need a real mesh object to test against:
    AddBone/AddChildBone attach directly to a Null. Each object's
    entry gets a "bones" list (only present if non-empty) with the
    same name/parent/target/goal/pole shape as every other item here."""
    return json.dumps(_query("get_hierarchy"))


if __name__ == "__main__":
    mcp.run()
