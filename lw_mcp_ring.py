"""
lw_mcp_ring.py

Read-path Master plug-in for the Claude <-> LightWave MCP connector, built
on the *real* mechanism for receiving Command Port traffic: LWComRing.

Why this replaces lw_mcp_master.py (LWEVNT_COMMAND approach): that was a
confirmed, empirically-tested dead end - event() never fired for Command
Port traffic no matter what. The correct mechanism, found in NewTek's own
bundled example (support/plugins/scripts/Python/Layout/Master/
command_port_test.py, shipped with every LightWave 2019.1.5 install), is:

  1. Hold an lwsdk.LWComRing() instance.
  2. In inst_acquire(), call self._comring.ringAttach(
       lwsdk.LW_PORT_COMMAND_PORT, self, self.ring_event)
  3. Command Port traffic arrives at the ring_event(client_data, port_data,
     event_code, event_data) callback, event_code 0.
  4. Decode the raw bytes with self._comring.decodeData(('s:256',),
     event_data) -> a 1-tuple containing the string.
  5. Messages are expected in the form "{Topic} rest of message" - this
     matches the Ring(topic, command) method already present in the
     bundled lwcommandport client library's CommandPort base class, which
     formats exactly that: "{%s} %s" % (topic, command).

So the external client calls lw.Ring("MCP", "ping") (or "get_scene_info"),
which sends "{MCP} ping" over the same UDP Command Port used for AddNull
etc. This plug-in listens for the "MCP" topic specifically and writes its
answer to _mcp_response.json, which server.py polls (unchanged protocol
from the old, non-working attempt - only the delivery mechanism changes).

SETUP (must be done every fresh Layout session, same as the Command Port
itself):
  1. Utilities > Plugins > Add Plugins > lw_mcp_ring.py (registers the
     class - unlike the old single-shot enable script, this ships a
     ServerRecord so it needs a second step below).
  2. Utilities > Master Plugins > "Add Layout or Scene Master" dropdown >
     select "LW MCP Ring" > make sure its "On" checkbox is ticked.
     (Confirmed in earlier testing: LWMAST_LAYOUT-flagged masters still
     need this explicit activation step - just loading via Add Plugins is
     not enough to get inst_acquire() called.)
"""
import ctypes
import json
import os
import re

import lwsdk

__lwver__ = "11"

import sys

_HERE = os.path.dirname(os.path.abspath(__file__))
if _HERE not in sys.path:  # in case LightWave hasn't put this folder on sys.path
    sys.path.insert(0, _HERE)
import lw_mcp_config  # noqa: E402 - shared ports/exchange folder, see .env.example

RESPONSE_PATH = lw_mcp_config.exchange_path("_mcp_response.json")
DEBUG_LOG_PATH = lw_mcp_config.exchange_path("_mcp_ring_debug.log")
GRAPH_REQUEST_PATH = lw_mcp_config.exchange_path("_mcp_graph_request.json")
RENDER_STATUS_PATH = lw_mcp_config.exchange_path("_mcp_render_status.json")

TOPIC = "MCP"
# ROADMAP2.md item 8: this was originally r"^\{(.+)\}\s*(.*)$" - a GREEDY
# (.+) matches from the first "{" all the way to the LAST "}" in the whole
# message, not the first one. Every command before this item happened to
# have no braces in its own payload, so this bug was invisible until
# set_surface's JSON-encoded arg (e.g. '{MCP} set_surface X|{"diffuse": 0.5}')
# introduced a second pair. Confirmed via a standalone regex test: the old
# pattern parsed topic as 'MCP} set_surface X|{"diffuse": 0.5' (garbage,
# != "MCP") and rest as "" - so `if topic != TOPIC: return` silently dropped
# the message before _handle_query ever ran. This was misdiagnosed the first
# time as LWSurfaceFuncs().setFlt() hanging forever (the debug log looked
# identical either way: the incoming message logs, then nothing) - setFlt()
# was never actually reached. Fixed with a non-greedy (.+?) so topic stops
# at the FIRST "}" instead of the last one.
_TOPIC_RE = re.compile(r"^\{(.+?)\}\s*(.*)$")


def _log(line):
    try:
        with open(DEBUG_LOG_PATH, "a") as f:
            f.write(line + "\n")
    except Exception:
        pass


def _write_response(payload):
    tmp_path = RESPONSE_PATH + ".tmp"
    with open(tmp_path, "w") as f:
        json.dump(payload, f)
    try:
        os.remove(RESPONSE_PATH)
    except OSError:
        pass
    os.rename(tmp_path, RESPONSE_PATH)


_ITEM_KINDS = ("object", "light", "camera")
_ITEM_ID = re.compile(r"[1-3][0-9A-Fa-f]{7}\Z")


def _each_item(kinds):
    """(kind, item) for every item of these kinds, in scene order."""
    ii = lwsdk.LWItemInfo()
    for kind in kinds:
        it = ii.first(getattr(lwsdk, "LWI_" + kind.upper()), lwsdk.LWITEM_NULL)
        while it != lwsdk.LWITEM_NULL:
            yield kind, it
            it = ii.next(it)


def _find_item(name, kinds=_ITEM_KINDS):
    """The item with this id ("1000001a") or name, or None. A reader for one kind of
    item must say which, so that LightWave's light calls, say, never get an object."""
    if _ITEM_ID.match(name):
        for _, it in _each_item(kinds):
            if lwsdk.itemid_to_str(it).upper() == name.upper():
                return it
    ii = lwsdk.LWItemInfo()
    for _, it in _each_item(kinds):
        if ii.name(it) == name:
            return it
    return None


def _item_name(item):
    return lwsdk.LWItemInfo().name(item)


def _find_bone(name):
    """(bone id, name of its object) for a bone's name or numeric id, or (None,
    None). Bones of different objects can share a name; that raises, listing the
    ids, instead of picking one."""
    ii = lwsdk.LWItemInfo()
    found = []
    obj = ii.first(lwsdk.LWI_OBJECT, lwsdk.LWITEM_NULL)
    while obj != lwsdk.LWITEM_NULL:
        bone = ii.first(lwsdk.LWI_BONE, obj)
        count = 0
        while bone != lwsdk.LWITEM_NULL and count < _MAX_BONES_PER_OBJECT:
            if lwsdk.itemid_to_str(bone).upper() == name.upper():
                return bone, ii.name(obj)
            if ii.name(bone) == name:
                found.append((bone, ii.name(obj)))
            bone = ii.next(bone)
            count += 1
        obj = ii.next(obj)
    if len(found) > 1:
        raise ValueError("%d bones are called %s, use an id: %s" % (
            len(found), name, ", ".join("%s (in %s)" % (lwsdk.itemid_to_str(bone), owner)
                                        for bone, owner in found)))
    return found[0] if found else (None, None)


def _find_item_or_bone(name):
    """_find_item, then the bones. Only for reads that make sense on a bone: the
    light, camera and object readers must never be handed one."""
    item = _find_item(name)
    return _find_bone(name)[0] if item is None else item


def _vec_to_list(v):
    """Best-effort conversion of a PCore::Vector SWIG object to a plain
    list, since it isn't JSON-serializable directly. Confirmed live that
    LWLightInfo().color() returns this type."""
    try:
        return [v.x, v.y, v.z]
    except AttributeError:
        pass
    try:
        return list(v)
    except TypeError:
        pass
    return str(v)


def _get_selection():
    """Every item's name/type and whether it's currently selected.
    Confirmed live: LWItemInfo().selected(item) is the reliable signal -
    flags() & LWITEMF_SELECTED was tested and does NOT reflect actual
    selection state (returned the same value for every item regardless)."""
    ii = lwsdk.LWItemInfo()
    items = []
    for label, item_type in (
        ("OBJECT", lwsdk.LWI_OBJECT),
        ("LIGHT", lwsdk.LWI_LIGHT),
        ("CAMERA", lwsdk.LWI_CAMERA),
    ):
        it = ii.first(item_type, lwsdk.LWITEM_NULL)
        while it != lwsdk.LWITEM_NULL:
            items.append({
                "name": ii.name(it),
                "type": label,
                "selected": bool(ii.selected(it)),
            })
            it = ii.next(it)
    return {"items": items, "selected": [i["name"] for i in items if i["selected"]]}


def _current_time():
    """ROADMAP.md's long-standing "querying LightWave's live playhead
    from Python is unsolved" limitation - solved. lwsdk.LWTimeInfo() is
    a plain-attribute class in the same style as LWSceneInfo (already
    proven safe elsewhere in this file) - found via a widened
    introspection pass (_probe_time, kept below) after the original
    _introspect() never searched for time/frame-related keywords at
    all. `.time` is the live playhead position in seconds, exactly the
    unit every animatable call in this file already expects (they used
    to hardcode 0.0 here). Confirmed live: GoToFrame(30) via the write
    path followed by this returning the corresponding non-zero seconds
    value, and an item keyframed at frame 0/30 correctly reading back
    its frame-30 value here instead of the frame-0 default."""
    return lwsdk.LWTimeInfo().time


def _get_scene_timing():
    """Frame range, step, rate and playhead from LWSceneInfo (plain
    attributes: frameStart, frameEnd, frameStep, framesPerSecond - lwrender.h)
    plus the live playhead from LWTimeInfo."""
    info = lwsdk.LWSceneInfo()
    fps = info.framesPerSecond
    t = _current_time()
    return {"fps": fps, "first_frame": info.frameStart, "last_frame": info.frameEnd,
            "frame_step": info.frameStep, "time": t,
            "frame": t * fps if fps else None}


def _get_camera_info(name):
    """Confirmed live signatures: resolution(id) takes just the item ID;
    focalLength/fStop/fovAngles/zoomFactor are animatable channels and
    need a second (time) argument - now the real live playhead time via
    _current_time(), not a hardcoded 0.0 (see _current_time's
    docstring).

    shutterOpen/shutterEfficiency/rollingShutter added for ROADMAP2.md
    item 4 (lw_set_camera, the write-side counterpart) - needed a way
    to verify those writes actually took effect. Signatures not
    independently confirmed against NewTek docs like the fields above
    were; tried with the same (id, time) shape as the rest of this
    function, each wrapped separately so a wrong guess for one doesn't
    break the others or the whole query."""
    cam_id = _find_item(name, ("camera",))
    if cam_id is None:
        return {"error": "camera not found: %s" % name}
    name = _item_name(cam_id)
    ci = lwsdk.LWCameraInfo()
    t = _current_time()
    result = {
        "name": name,
        "resolution": list(ci.resolution(cam_id)),
        "focal_length_mm": ci.focalLength(cam_id, t),
        "f_stop": ci.fStop(cam_id, t),
        "fov_angles_h_v": list(ci.fovAngles(cam_id, t)),
        "zoom_factor": ci.zoomFactor(cam_id, t),
        "evaluated_at_time": t,
    }
    for key, getter in (
        ("shutter_open", ci.shutterOpen),
        ("shutter_efficiency", ci.shutterEfficiency),
        ("rolling_shutter", ci.rollingShutter),
    ):
        try:
            result[key] = getter(cam_id, t)
        except Exception as exc:  # noqa: BLE001
            result[key + "_error"] = str(exc)
    return result


_RECONSTRUCTION_FILTERS = {
    1: "Box", 2: "Box (sharp)", 3: "Box (soft)",
    4: "Gaussian", 5: "Gaussian (sharp)", 6: "Gaussian (soft)",
    7: "Mitchell", 8: "Mitchell (sharp)", 9: "Mitchell (soft)",
    10: "Lanczos", 11: "Lanczos (sharp)", 12: "Lanczos (soft)",
}


def _get_antialiasing(name):
    """Camera antialiasing/sampling state, for lw_set_antialiasing to
    verify its writes against. Per camera, from LWCameraInfo:
    minSamples/maxSamples/overSampling (the Camera Properties "Filter
    Radius"), each (id, time). Scene-wide, from LWSceneInfo (lwrender.h
    documents these as render-camera values): adaptiveSampling,
    adaptiveThreshold, min/maxSamplesPerPixel, and `filter`, whose bits
    1-5 the header documents as the reconstruction filter (1-3 Box,
    4-6 Gaussian, 7-9 Mitchell, 10-12 Lanczos; standard/sharp/soft).
    Each field is read separately so one failing doesn't hide the rest."""
    cam_id = _find_item(name, ("camera",))
    if cam_id is None:
        return {"error": "camera not found: %s" % name}
    name = _item_name(cam_id)
    ci = lwsdk.LWCameraInfo()
    t = _current_time()
    result = {"name": name}
    for key, getter in (
        ("min_samples", lambda: ci.minSamples(cam_id, t)),
        ("max_samples", lambda: ci.maxSamples(cam_id, t)),
        ("filter_radius", lambda: ci.overSampling(cam_id, t)),
        ("noise_sampler", lambda: ci.noiseSampler(cam_id)),
    ):
        try:
            result[key] = getter()
        except Exception as exc:  # noqa: BLE001
            result[key + "_error"] = str(exc)
    scene = lwsdk.LWSceneInfo()
    for key, attr in (
        ("adaptive_sampling", "adaptiveSampling"),
        ("adaptive_threshold", "adaptiveThreshold"),
        ("scene_min_samples", "minSamplesPerPixel"),
        ("scene_max_samples", "maxSamplesPerPixel"),
        ("filter_raw", "filter"),
    ):
        try:
            result[key] = getattr(scene, attr)
        except Exception as exc:  # noqa: BLE001
            result[key + "_error"] = str(exc)
    if "filter_raw" in result:
        code = (int(result["filter_raw"]) >> 1) & 0x1F
        result["reconstruction_filter"] = _RECONSTRUCTION_FILTERS.get(code, "unknown (%d)" % code)
    return result


def _get_render_options():
    """Render Properties > Render tab state, for lw_set_render_options
    to verify its writes against - every field LWSceneInfo exposes for
    it (lwrender.h): the LWROPT_* bits of renderOpts for the raytrace
    checkboxes, recursionDepth and the LW2018 transparency/reflection/
    refractionDepth and *samples fields, and radiosityIndirectBounceCount
    (confirmed live to be Diffuse Bounces). raycutoff is reported but is
    NOT Ray Precision (it didn't change when Ray Precision did). Ray
    precision, polygon intersection mode, noise filter and despike have
    no LWSceneInfo field and can't be read back. Each field is read
    separately so one failing doesn't hide the rest."""
    scene = lwsdk.LWSceneInfo()
    result = {}
    try:
        opts = int(scene.renderOpts)
        result["render_opts_raw"] = opts
        for key, bit in (("raytrace_shadows", 0), ("raytrace_reflection", 1),
                         ("raytrace_refraction", 2), ("raytrace_transparency", 14),
                         ("raytrace_occlusion", 17)):
            result[key] = bool(opts & (1 << bit))
    except Exception as exc:  # noqa: BLE001
        result["render_opts_error"] = str(exc)
    for key, attr in (
        ("ray_recursion_limit", "recursionDepth"),
        ("transparency_recursion_limit", "transparencyDepth"),
        ("reflection_recursion_limit", "reflectionDepth"),
        ("refraction_recursion_limit", "refractionDepth"),
        ("reflection_samples", "reflectionsamples"),
        ("refraction_samples", "refractionsamples"),
        ("subsurface_samples", "scatteringsamples"),
        ("ray_cutoff", "raycutoff"),
        ("indirect_bounce_count", "radiosityIndirectBounceCount"),
        ("render_type", "renderType"),
    ):
        try:
            result[key] = getattr(scene, attr)
        except Exception as exc:  # noqa: BLE001
            result[key + "_error"] = str(exc)
    return result


_COLOR_SPACE_SLOTS = (
    ("viewer", "lwcst_viewer"),
    ("surface_color", "lwcst_surface_color"),
    ("light_color", "lwcst_light_color"),
    ("palette_files", "lwcst_palette_files"),
    ("8bit_files", "lwcst_8bit_files"),
    ("float_files", "lwcst_float_files"),
    ("alpha_files", "lwcst_alpha_files"),
    ("output", "lwcst_output"),
    ("output_alpha", "lwcst_output_alpha"),
    ("output_vpr", "lwcst_output_vpr"),
    ("output_vpr_alpha", "lwcst_output_alpha_vpr"),
    ("output_buffer", "lwcst_output_buffer"),
)
_COLOR_SPACE_FLAGS = (
    ("auto_sense", "ColorSpaceAutoSense"),
    ("correct_opengl", "ColorSpaceCorrectOpenGL"),
    ("affect_picker", "ColorSpaceAffectPicker"),
    ("8bit_to_float", "ColorSpace8BitToFloat"),
)


def _get_color_space():
    """Colour space settings via LWColorSpaceFuncs (lwcolorspace.h) -
    read-only calls only: colorSpaceName(type) for each of the twelve
    LWCOLORSPACETYPES slots, getColorSpaceBoolean(name) for the four
    checkboxes, and numberOfColorSpaces/nameOfColorSpaces per layer
    (RGB, Alpha) for the names a slot can be set to. The header's own
    setColorSpace/setColorSpaceBoolean are deliberately not used. Each
    call is wrapped separately so one failing doesn't hide the rest."""
    cs = lwsdk.LWColorSpaceFuncs()
    result = {"slots": {}, "flags": {}, "available": {}}
    for key, const in _COLOR_SPACE_SLOTS:
        try:
            result["slots"][key] = cs.colorSpaceName(getattr(lwsdk, const))
        except Exception as exc:  # noqa: BLE001
            result["slots"][key] = "error: %s" % exc
    for key, name in _COLOR_SPACE_FLAGS:
        try:
            result["flags"][key] = cs.getColorSpaceBoolean(name)
        except Exception as exc:  # noqa: BLE001
            result["flags"][key] = "error: %s" % exc
    for key, const in (("rgb", "lwcsl_RGB"), ("alpha", "lwcsl_Alpha")):
        try:
            layer = getattr(lwsdk, const)
            count = cs.numberOfColorSpaces(layer)
            result["available"][key] = [cs.nameOfColorSpaces(layer, i)
                                        for i in range(min(count, 64))]
        except Exception as exc:  # noqa: BLE001
            result["available"][key] = "error: %s" % exc
    return result


_BUFFER_FLAGS = (("render", "LWBUFFERSETFLAG_RENDER"), ("save", "LWBUFFERSETFLAG_SAVE"),
                 ("use_custom_name", "LWBUFFERSETFLAG_USECUSTOMNAME"),
                 ("use_preferences_output", "LWBUFFERSETFLAG_USEPREFOUTPUT"))


def _get_render_outputs():
    """Render Properties > Output tab via LWBufferSetGlobal (lwbufferset.h),
    read-only: each buffer's name, flags, output path, filename, save
    format and colour space. Layout's own buffer set is reached with
    create(-1) and must never be destroyed. Confirmed live against the
    tab. Each call is wrapped separately."""
    glob = lwsdk.LWBufferSetGlobal()
    bset = glob.create(lwsdk.BufferSet_INTERNAL)
    result = {"groups": glob.numberOfGroups(bset)}
    buffers = []
    for g in range(min(result["groups"], 16)):
        try:
            group_name = glob.groupName(bset, g)
            count = glob.numberOfItems(bset, g)
        except Exception as exc:  # noqa: BLE001
            buffers.append({"group": g, "error": str(exc)})
            continue
        for i in range(min(count, 64)):
            entry = {"group": group_name, "index": i}
            try:
                rec = glob.bufferRecord(bset, g, i)
                entry["name"] = glob.getBufferName(rec)
                flags = glob.getBufferFlags(rec)
                entry["flags"] = {key: bool(flags & getattr(lwsdk, const))
                                  for key, const in _BUFFER_FLAGS}
                entry["output_path"] = glob.getOutputPath(rec)
                entry["filename"] = glob.getFilename(rec)
                entry["format"] = glob.getSaveFormat(rec)
                entry["color_space"] = glob.getColorSpace(rec)
            except Exception as exc:  # noqa: BLE001
                entry["error"] = str(exc)
            buffers.append(entry)
    result["buffers"] = buffers
    return result


def _find_buffer(glob, bset, name):
    for g in range(glob.numberOfGroups(bset)):
        for i in range(glob.numberOfItems(bset, g)):
            rec = glob.bufferRecord(bset, g, i)
            if glob.getBufferName(rec) == name:
                return rec
    return None


def _set_render_output(arg):
    """Write one buffer's Output tab settings via LWBufferSetGlobal.
    `arg` is "<buffer name>|<json object>"; the object may hold
    output_path, filename, file_format, save, use_preferences_output and
    notify (send LWBEVENT_CHANGED afterwards, to see if the open panel
    follows). Flags are read, changed and written back, since
    setBufferFlags replaces the whole set. Returns the buffer read back."""
    name, _, spec = arg.partition("|")
    spec = json.loads(spec)
    glob = lwsdk.LWBufferSetGlobal()
    bset = glob.create(lwsdk.BufferSet_INTERNAL)
    rec = _find_buffer(glob, bset, str(name))
    if rec is None:
        return {"error": "no buffer named %r" % name}
    applied = {}
    if "output_path" in spec:
        applied["output_path"] = glob.setOutputPath(rec, str(spec["output_path"]))
    if "filename" in spec:
        applied["filename"] = glob.setFilename(rec, str(spec["filename"]))
    if "file_format" in spec:
        applied["file_format"] = glob.setSaveFormat(rec, str(spec["file_format"]))
    flags = glob.getBufferFlags(rec)
    for key, const in (("save", "LWBUFFERSETFLAG_SAVE"),
                       ("use_preferences_output", "LWBUFFERSETFLAG_USEPREFOUTPUT")):
        if key in spec:
            bit = getattr(lwsdk, const)
            flags = (flags | bit) if spec[key] else (flags & ~bit)
    if "save" in spec or "use_preferences_output" in spec:
        applied["flags"] = glob.setBufferFlags(rec, flags)
    if spec.get("notify"):
        applied["notify"] = glob.sendBufferEvent(bset, 1)
    flags = glob.getBufferFlags(rec)
    return {"buffer": name, "applied": applied,
            "now": {"output_path": glob.getOutputPath(rec),
                    "filename": glob.getFilename(rec),
                    "format": glob.getSaveFormat(rec),
                    "save": bool(flags & lwsdk.LWBUFFERSETFLAG_SAVE),
                    "use_preferences_output": bool(flags & lwsdk.LWBUFFERSETFLAG_USEPREFOUTPUT)}}


_OBJECT_GI_MODES = {0: "global", 1: "brute_force", 2: "interpolated"}


_BONE_MODES = {0: "full", 1: "full_morphed_positions", 2: "faster", 3: "limited"}


# The names LWDirInfoFunc recognises (confirmed live): lwhost.h's LWFTYPE_*
# strings, the extra ones its docs list, and ColorTables/ImageCache/Backup.
# The Preferences > Paths labels with spaces ("Vertex Cache", "Color
# Tables", "Output Directory"...) are not recognised and return nothing.
_DIR_TYPES = (
    "Content", "Scenes", "Hierarchies", "Objects", "Images", "Envelopes",
    "Motions", "Previews", "Animations", "Surfaces", "Nodes", "Shaders",
    "Dynamics", "Rigs", "Sounds", "Lights", "Radiosity", "ColorTables",
    "ImageCache", "VertCache", "GridCache", "Output", "Backup",
    "Plug-ins", "Plugins", "Settings", "Install", "Command", "Temp",
    "Licenses", "PSFonts",
)


def _get_content_directories():
    """LightWave's directory list via the Directory Info global
    (LWDirInfoFunc in lwhost.h: dirinfo(type) -> path, possibly relative
    to the Content Directory, possibly NULL). Read-only. Reports what
    each candidate name in _DIR_TYPES returns; how the Python wrapper
    exposes the function is unverified, so a failing call shape is
    reported rather than guessed past."""
    func = getattr(lwsdk, "LWDirInfoFunc", None)
    if func is None:
        return {"error": "lwsdk has no LWDirInfoFunc"}
    result = {}
    for dir_type in _DIR_TYPES:
        try:
            value = func(dir_type)
        except Exception as exc:  # noqa: BLE001
            return {"error": "LWDirInfoFunc(%r) failed: %s" % (dir_type, exc),
                    "partial": result}
        result[dir_type] = value if value is None else str(value)
    return {"directories": result}


def _get_bone_mode(name):
    """An object's bone mode via LWObjectInfo.boneMode (lwrender.h, v13).
    The header defines only LWBONEMODE_FULL 0 / FASTER 1 / LIMITED 2, but
    that's out of date: confirmed live, the value uses the same 0-3
    numbering as the BoneMode command and the Bones panel's four-entry
    dropdown - 0 Full, 1 Full (Morphed Positions), 2 Faster, 3 Limited.
    Also reports numLimitedBones."""
    obj_id = _find_item(name, ("object",))
    if obj_id is None:
        return {"error": "object not found: %s" % name}
    name = _item_name(obj_id)
    oi = lwsdk.LWObjectInfo()
    result = {"name": name}
    for key, attr in (("bone_mode_raw", "boneMode"), ("limited_bones", "numLimitedBones")):
        try:
            result[key] = int(getattr(oi, attr)(obj_id))
        except Exception as exc:  # noqa: BLE001
            result[key + "_error"] = str(exc)
    if "bone_mode_raw" in result:
        result["bone_mode"] = _BONE_MODES.get(result["bone_mode_raw"], "unknown")
    return result


def _get_object_gi(name):
    """Per-object global illumination settings (Object Properties) via
    LWObjectInfo's version-12 getters in lwrender.h: giMode,
    bruteForceRays, primaryRays, secondaryRays, missingSampleRays,
    angularTolerance, minimumPixelSpacing, maximumPixelSpacing - one
    per command in the ObjGI* family. giMode is the Object Properties
    > Global Illum "Global Illumination Mode" dropdown: 0 Use Global,
    1 Monte Carlo Brute Force, 2 Monte Carlo Interpolated (all confirmed
    live). angularTolerance is in degrees, the same unit the
    ObjGIRadiosityTolerance command takes. Also reports `gi_enabled`, the scene-wide Enable GI
    (LWSceneInfo renderOpts' LWROPT_RADIOSITY bit), which every ObjGI*
    setting needs. Each field is read separately so one failing doesn't
    hide the rest."""
    obj_id = _find_item(name, ("object",))
    if obj_id is None:
        return {"error": "object not found: %s" % name}
    name = _item_name(obj_id)
    oi = lwsdk.LWObjectInfo()
    result = {"name": name}
    try:
        result["gi_enabled"] = bool(int(lwsdk.LWSceneInfo().renderOpts) & (1 << 15))
    except Exception as exc:  # noqa: BLE001
        result["gi_enabled_error"] = str(exc)
    for key, attr in (
        ("gi_mode", "giMode"),
        ("brute_force_rays", "bruteForceRays"),
        ("primary_rays", "primaryRays"),
        ("secondary_rays", "secondaryRays"),
        ("missing_sample_rays", "missingSampleRays"),
        ("angular_tolerance", "angularTolerance"),
        ("min_pixel_spacing", "minimumPixelSpacing"),
        ("max_pixel_spacing", "maximumPixelSpacing"),
    ):
        try:
            result[key] = getattr(oi, attr)(obj_id)
        except Exception as exc:  # noqa: BLE001
            result[key + "_error"] = str(exc)
    if "gi_mode" in result:
        result["gi_mode_name"] = _OBJECT_GI_MODES.get(result["gi_mode"], "unknown")
    return result


# Object Properties reads (ROADMAP4 category 4) - bit tables from lwrender.h.
_OBJECT_FLAG_BITS = (
    ("unseen_by_camera", 0), ("unseen_by_rays", 1), ("unaffected_by_fog", 2),
    ("morph_mtse", 3), ("morph_surfaces", 4), ("matte", 5),
    ("alpha_constant_color", 7), ("distance_dissolve", 8), ("bump_enable", 9),
    ("faster_bones", 10), ("use_morphed_positions", 11), ("unseen_by_radiosity", 19),
)
_SHADOW_BITS = (("self", 0), ("cast", 1), ("receive", 2))
_EDGE_BITS = (("silhouette", 0), ("unshared", 1), ("crease", 2), ("surface", 3),
              ("other", 4), ("patch", 5), ("intersection", 6), ("shrink_with_distance", 8))
_THICKNESS_TYPES = ("silhouette", "unshared", "crease", "surface", "other", "line",
                    "particle_head", "particle_tail", "patch", "intersection")


def _bits(value, table):
    """{name: bool} for each named bit of an integer flag word."""
    value = int(value)
    return dict((name, bool(value & (1 << bit))) for name, bit in table)


def _get_object_properties(name):
    """Object Properties via LWObjectInfo (lwrender.h): shadow options,
    dissolve, fog level, flags, bump/displacement, subdivision order, edge
    options, matte/edge colour, thicknesses, patch and metaball levels.
    Each getter is wrapped separately so one failing (or returning an
    out-parameter shape this binding doesn't support) doesn't hide the
    rest; odd returns are reported raw. Animatable values are read at the
    live playhead."""
    obj_id = _find_item(name, ("object",))
    if obj_id is None:
        return {"error": "object not found: %s" % name}
    name = _item_name(obj_id)
    oi = lwsdk.LWObjectInfo()
    t = _current_time()
    result = {"name": name, "evaluated_at_time": t}

    def grab(key, fn):
        try:
            result[key] = fn()
        except Exception as exc:  # noqa: BLE001
            result[key + "_error"] = str(exc)

    def vec(value):
        try:
            return [float(c) for c in value]
        except TypeError:
            return _vec_to_list(value)

    grab("num_points", lambda: oi.numPoints(obj_id))
    grab("num_polygons", lambda: oi.numPolygons(obj_id))
    grab("shadow_options", lambda: _bits(oi.shadowOpts(obj_id), _SHADOW_BITS))
    grab("flags", lambda: _bits(oi.flags(obj_id), _OBJECT_FLAG_BITS))
    grab("dissolve", lambda: oi.dissolve(obj_id, t))
    grab("fog_level", lambda: oi.fog(obj_id, t))
    grab("max_dissolve_distance", lambda: oi.maxDissolveDistance(obj_id))
    grab("bump_distance", lambda: oi.bumpDistance(obj_id))
    grab("bump_order", lambda: oi.bumpOrder(obj_id))
    grab("displacement_map_order", lambda: oi.dispMapOrder(obj_id))
    grab("subdivision_order", lambda: oi.subdivOrder(obj_id))
    grab("shadow_offset", lambda: oi.shadowoffsetdistance(obj_id))
    grab("edge_options", lambda: _bits(oi.edgeOpts(obj_id), _EDGE_BITS))
    grab("edge_z_scale", lambda: oi.edgeZScale(obj_id, t))
    grab("shrink_edges_nominal_distance", lambda: oi.shrinkEdgesNominalDistance(obj_id, t))
    grab("polygon_size", lambda: oi.polygonSize(obj_id, t))
    grab("alpha_value", lambda: oi.getAlphaValue(obj_id))
    grab("matte_color", lambda: vec(oi.matteColor(obj_id, t)))
    grab("edge_color", lambda: vec(oi.edgeColor(obj_id, t)))
    grab("patch_level", lambda: list(oi.patchLevel(obj_id)))
    grab("metaball_resolution", lambda: list(oi.metaballRes(obj_id)))
    thick = {}
    for index, label in enumerate(_THICKNESS_TYPES):
        try:
            thick[label] = oi.thickness(obj_id, t, index)
        except Exception as exc:  # noqa: BLE001
            thick[label] = "error: %s" % exc
    result["thickness"] = thick
    return result


# Light Properties reads (ROADMAP4 category 5) - tables from lwrender.h.
_LIGHT_FLAG_BITS = (
    ("limited_range", 0), ("no_diffuse", 1), ("no_specular", 2), ("no_caustics", 3),
    ("lens_flare", 4), ("volumetric", 5), ("no_opengl", 6), ("fit_cone", 7),
    ("cache_shadow_map", 8), ("visible_to_camera", 9), ("cast_shadows", 10),
)
_LIGHT_SHADOW_TYPES = {0: "off", 1: "raytrace", 2: "map"}


def _get_light_properties(name):
    """Light Properties via LWLightInfo (lwrender.h): type, shadow type,
    shadow colour and map settings, flags (no diffuse/specular/caustics,
    lens flare, volumetric, no OpenGL, fit cone, visible to camera, cast
    shadows), quality, intensity, range, cone angles, node use and the
    volumetric values. Each getter is wrapped separately so one failing (or
    returning an out-parameter shape this binding handles differently)
    doesn't hide the rest. Animatable values are read at the playhead."""
    light_id = _find_item(name, ("light",))
    if light_id is None:
        return {"error": "light not found: %s" % name}
    name = _item_name(light_id)
    li = lwsdk.LWLightInfo()
    t = _current_time()
    result = {"name": name, "evaluated_at_time": t}

    def grab(key, fn):
        try:
            result[key] = fn()
        except Exception as exc:  # noqa: BLE001
            result[key + "_error"] = str(exc)

    def vec(value):
        try:
            return [float(c) for c in value]
        except TypeError:
            return _vec_to_list(value)

    grab("type", lambda: li.type(light_id))
    grab("shadow_type", lambda: li.shadowType(light_id))
    if "shadow_type" in result:
        result["shadow_type_name"] = _LIGHT_SHADOW_TYPES.get(result["shadow_type"], "unknown")
    grab("flags", lambda: _bits(li.flags(light_id), _LIGHT_FLAG_BITS))
    grab("intensity", lambda: li.intensity(light_id, t))
    grab("range", lambda: li.range(light_id, t))
    grab("falloff", lambda: li.falloff(light_id))
    grab("quality", lambda: li.quality(light_id, t))
    grab("shadow_color", lambda: vec(li.shadowColor(light_id, t)))
    grab("shadow_map_size", lambda: li.shadMapSize(light_id))
    grab("shadow_map_angle", lambda: li.shadMapAngle(light_id, t))
    grab("shadow_map_fuzziness", lambda: li.shadMapFuzz(light_id, t))
    grab("cone_angles", lambda: [float(v) for v in li.coneAngles(light_id, t)])
    grab("nodes_enabled", lambda: bool(li.nodesEnabled(light_id)))
    grab("volumetric_samples", lambda: li.numVolumetricSamples(light_id, t))
    grab("volumetric_intensity", lambda: li.volumetricIntensity(light_id, t))
    grab("projection_image", lambda: repr(li.projImage(light_id)))
    return result


# Camera Properties reads (ROADMAP4 category 6) - tables from lwrender.h.
_CAMERA_FLAG_BITS = (
    ("stereo", 0), ("limited_region", 1), ("depth_of_field", 3), ("particle_blur", 4),
    ("limited_region_no_borders", 5), ("field", 6), ("uses_camera_type", 7),
    ("supports_dof", 8), ("eye", 9), ("supports_stereo", 10), ("supports_project", 11),
)


def _get_camera_properties(name):
    """Camera Properties via LWCameraInfo (lwrender.h): zoom, focal length
    and distance, f-stop, blur length, flags (stereo, limited region, depth
    of field, particle blur...), resolution, pixel aspect, film size, eye
    separation, region limits, motion blur mode and passes, field rendering,
    noise sampler, antialiasing, oversampling, diaphragm, convergence and
    shutter values. Each getter is wrapped separately so one failing (or
    returning an out-parameter shape this binding handles differently)
    doesn't hide the rest. Animatable values are read at the playhead."""
    cam_id = _find_item(name, ("camera",))
    if cam_id is None:
        return {"error": "camera not found: %s" % name}
    name = _item_name(cam_id)
    ci = lwsdk.LWCameraInfo()
    t = _current_time()
    result = {"name": name, "evaluated_at_time": t}

    def grab(key, fn):
        try:
            result[key] = fn()
        except Exception as exc:  # noqa: BLE001
            result[key + "_error"] = str(exc)

    def pair(value):
        return [float(v) for v in value]

    grab("zoom_factor", lambda: ci.zoomFactor(cam_id, t))
    grab("focal_length", lambda: ci.focalLength(cam_id, t))
    grab("focal_distance", lambda: ci.focalDistance(cam_id, t))
    grab("f_stop", lambda: ci.fStop(cam_id, t))
    grab("blur_length", lambda: ci.blurLength(cam_id, t))
    grab("flags", lambda: _bits(ci.flags(cam_id), _CAMERA_FLAG_BITS))
    grab("resolution", lambda: list(ci.resolution(cam_id)))
    grab("pixel_aspect", lambda: ci.pixelAspect(cam_id, t))
    grab("film_size", lambda: pair(ci.filmSize(cam_id)))
    grab("fov_angles", lambda: pair(ci.fovAngles(cam_id, t)))
    grab("eye_separation", lambda: ci.separation(cam_id, t))
    grab("region_limits", lambda: list(ci.regionLimits(cam_id)))
    grab("motion_blur_mode", lambda: ci.motionBlur(cam_id))
    grab("motion_blur_passes", lambda: ci.motionBlurPasses(cam_id, t))
    grab("field_rendering", lambda: ci.fieldRendering(cam_id))
    grab("noise_sampler", lambda: ci.noiseSampler(cam_id))
    grab("antialiasing", lambda: ci.antiAliasing(cam_id, t))
    grab("oversampling", lambda: ci.overSampling(cam_id, t))
    grab("diaphragm", lambda: list(ci.diaphragm(cam_id, t)))
    grab("convergence_point", lambda: ci.convergencePoint(cam_id, t))
    grab("using_convergence_point", lambda: bool(ci.usingConvergencePoint(cam_id)))
    grab("convergence_toe_in", lambda: ci.convergenceToeIn(cam_id, t))
    grab("shutter_efficiency", lambda: ci.shutterEfficiency(cam_id, t))
    grab("shutter_open", lambda: ci.shutterOpen(cam_id, t))
    grab("rolling_shutter", lambda: ci.rollingShutter(cam_id, t))
    return result


# Global render settings reads (ROADMAP4 category 7) - bits from lwrender.h.
_RENDER_OPT_BITS = (
    ("raytrace_shadows", 0), ("raytrace_reflection", 1), ("raytrace_refraction", 2),
    ("fields", 3), ("even_fields", 4), ("motion_blur", 5), ("depth_of_field", 6),
    ("limited_region", 7), ("particle_blur", 8), ("enhanced_aa", 9),
    ("save_anim", 10), ("save_rgb", 11), ("save_alpha", 12), ("zbuffer_aa", 13),
    ("raytrace_transparency", 14), ("radiosity", 15), ("caustics", 16),
    ("raytrace_occlusion", 17), ("render_lines", 18), ("interpolated", 19),
    ("blur_background", 20), ("use_transparency", 21), ("volumetric_radiosity", 22),
    ("use_ambient", 23), ("directional_rays", 24), ("limit_dynamic_range", 25),
    ("cache_radiosity", 26), ("use_gradients", 27), ("use_behind_test", 28),
    ("caustics_cache", 29), ("render_instances", 30), ("unpremultiplied_alpha", 31),
)


def _get_render_globals():
    """Global render settings that LWSceneInfo and LWBackdropInfo expose
    (lwrender.h): the whole renderOpts word as named bits, light samples
    and threshold, ray cutoff, dynamic range, Z min/max, pixel-filter
    multithreading, mip-map multiplier, caustics and radiosity values, lens
    flares, antialiasing, and the backdrop (type, zenith/sky/ground/nadir
    colours, squeeze). Each field is read separately so one failing (or an
    out-parameter shape this binding handles differently) doesn't hide the
    rest; the backdrop's vectors are reported raw if they aren't plain
    sequences."""
    scene = lwsdk.LWSceneInfo()
    result = {}
    try:
        opts = int(scene.renderOpts)
        result["render_opts_raw"] = opts
        result["flags"] = _bits(opts, _RENDER_OPT_BITS)
    except Exception as exc:  # noqa: BLE001
        result["render_opts_error"] = str(exc)
    for key, attr in (
        ("light_samples", "lightsamples"), ("light_threshold", "lightthreshold"),
        ("ray_cutoff", "raycutoff"), ("shading_samples", "shadingsamples"),
        ("dynamic_range_min", "dynamicsRangeMin"), ("dynamic_range_max", "dynamicsRangeMax"),
        ("saturation", "saturation"), ("use_z_min_max", "useZminmax"),
        ("z_min", "zmin"), ("z_max", "zmax"),
        ("pixel_filters_multithreaded", "pixelFilterForceMT"),
        ("all_filters_multithreaded", "has_multithreaded_filters"),
        ("calculate_all_normals", "calculateallnormals"),
        ("mipmap_multiplier", "mipmapMultiplier"),
        ("antialiasing", "antialiasing"), ("enhanced_aa", "enhancedAA"),
        ("adaptive_sampling", "adaptiveSampling"), ("adaptive_threshold", "adaptiveThreshold"),
        ("filter_raw", "filter"), ("double_sided_area_lights", "dblSidedAreaLights"),
        ("enable_lens_flares", "enableLenseFlares"), ("lens_flare_intensity", "lenseFlareIntensity"),
        ("caustics_intensity", "causticsIntensity"), ("caustics_accuracy", "causticsAccuracy"),
        ("caustics_softness", "causticsSoftness"),
        ("radiosity_type", "radiosityType"), ("radiosity_intensity", "radiosityIntensity"),
        ("radiosity_multiplier", "radiosityMultiplier"), ("radiosity_flags", "radiosityFlags"),
        ("render_mode", "rendermode"), ("render_type", "renderType"),
    ):
        try:
            result[key] = getattr(scene, attr)
        except Exception as exc:  # noqa: BLE001
            result[key + "_error"] = str(exc)
    t = _current_time()
    backdrop = {}
    try:
        bi = lwsdk.LWBackdropInfo()
        try:
            backdrop["type"] = int(bi.type)
        except Exception as exc:  # noqa: BLE001
            backdrop["type_error"] = str(exc)
        try:
            cols = bi.color(t)
            try:
                flat = list(cols)
                if len(flat) == 6:
                    # this binding returns the zenith as three loose floats
                    # followed by the sky, ground and nadir as triples
                    vectors = [flat[0:3], flat[3], flat[4], flat[5]]
                elif len(flat) == 4:
                    vectors = flat
                else:
                    raise TypeError("unexpected shape")
                vectors = [[float(c) for c in v] for v in vectors]
                backdrop["zenith_color"], backdrop["sky_color"] = vectors[0], vectors[1]
                backdrop["ground_color"], backdrop["nadir_color"] = vectors[2], vectors[3]
            except (TypeError, ValueError):
                backdrop["colors_raw"] = repr(cols)
        except Exception as exc:  # noqa: BLE001
            backdrop["colors_error"] = str(exc)
        try:
            sq = bi.squeeze(t)
            try:
                backdrop["sky_squeeze"], backdrop["ground_squeeze"] = float(sq[0]), float(sq[1])
            except (TypeError, ValueError, IndexError):
                backdrop["squeeze_raw"] = repr(sq)
        except Exception as exc:  # noqa: BLE001
            backdrop["squeeze_error"] = str(exc)
    except Exception as exc:  # noqa: BLE001
        backdrop["error"] = str(exc)
    result["backdrop"] = backdrop
    return result


# Plug-ins and servers reads (ROADMAP4 category 9).
_ITEM_SERVER_CLASSES = ("DisplacementHandler", "ItemMotionHandler", "CustomObjHandler",
                        "ObjReplacementHandler")
_GLOBAL_SERVER_CLASSES = ("ImageFilterHandler", "PixelFilterHandler", "VolumetricHandler",
                          "EnvironmentHandler", "MasterHandler", "LayoutGeneric")


def _server_flags(ii, item, klass, index):
    try:
        flags = int(ii.serverFlags(item, klass, index))
    except Exception:  # noqa: BLE001
        return None
    return {"raw": flags, "disabled": bool(flags & lwsdk.LWSRVF_DISABLED),
            "hidden": bool(flags & lwsdk.LWSRVF_HIDDEN)}


def _get_item_servers(name):
    """Plug-ins applied to an item (LWItemInfo.server and serverFlags,
    1-based indexes), per class. Also the plug-in lists that aren't tied to
    an item (image/pixel filters, volumetrics, masters...) when `name` is
    empty, using the first object as the item (the id is ignored for those
    classes)."""
    ii = lwsdk.LWItemInfo()
    classes = _ITEM_SERVER_CLASSES
    if name:
        item = _find_item(name)
        if item is None:
            return {"error": "item not found: %s" % name}
        name = _item_name(item)
    else:
        item = lwsdk.LWITEM_NULL
        classes = _GLOBAL_SERVER_CLASSES
    result = {"item": name or None, "classes": {}}
    for klass in classes:
        entries = []
        try:
            for index in range(1, 200):
                server_name = ii.server(item, klass, index)
                if not server_name:
                    break
                entry = {"index": index, "name": server_name}
                entry["flags"] = _server_flags(ii, item, klass, index)
                entries.append(entry)
        except Exception as exc:  # noqa: BLE001
            result["classes"][klass] = {"error": str(exc)}
            continue
        result["classes"][klass] = entries
    return result


def _image_entry(il, img):
    """One image of the image list: its name, file, size and kind."""
    entry = {"name": il.name(img)}
    for key, call in (("filename", lambda: il.filename(img, 0)),
                      ("size", lambda: list(il.size(img))),
                      ("has_alpha", lambda: bool(il.hasAlpha(img))),
                      ("is_color", lambda: bool(il.isColor(img))),
                      ("first_frame", lambda: il.getFirstFrame(img)),
                      ("last_frame", lambda: il.getLastFrame(img))):
        try:
            entry[key] = call()
        except Exception as exc:  # noqa: BLE001
            entry[key + "_error"] = str(exc)
    return entry


def _get_images():
    """Every image in the Image Editor's list (LWImageList), in list order."""
    il = lwsdk.LWImageList()
    images = []
    img = il.first()
    while img is not None and len(images) < 1000:
        images.append(_image_entry(il, img))
        img = il.next(img)
    return {"images": images}


def _get_compositing():
    """The Compositing panel as LWCompInfo exposes it: the background,
    foreground and foreground alpha images (`color` and `mode` read 0 and
    never changed with any compositing command, so they are left out)."""
    ci = lwsdk.LWCompInfo()
    il = lwsdk.LWImageList()
    out = {}
    for label in ("bg", "fg", "fgAlpha"):
        try:
            img = getattr(ci, label)
            out[label] = None if img is None else _image_entry(il, img)
        except Exception as exc:  # noqa: BLE001
            out[label + "_error"] = str(exc)
    return out


def _remove_image(name):
    """Remove the image called `name` from the Image Editor's list
    (LWImageList.clear: every reference to it in the scene goes too).
    Returns what is left."""
    il = lwsdk.LWImageList()
    img = il.first()
    while img is not None:
        if il.name(img) == name:
            il.clear(img)
            return {"removed": name, "images": _get_images()["images"]}
        img = il.next(img)
    return {"error": "no image named %s" % name}


_BONE_FLAGS = (("active", "LWBONEF_ACTIVE"), ("limited_range", "LWBONEF_LIMITED_RANGE"),
               ("strength_multiply", "LWBONEF_SCALE_STRENGTH"),
               ("weight_map_only", "LWBONEF_WEIGHT_MAP_ONLY"),
               ("weight_normalization", "LWBONEF_WEIGHT_NORM"),
               ("joint_comp", "LWBONEF_JOINT_COMP"), ("joint_comp_parent", "LWBONEF_JOINT_COMP_PAR"),
               ("muscle_flex", "LWBONEF_MUSCLE_FLEX"),
               ("muscle_flex_parent", "LWBONEF_MUSCLE_FLEX_PAR"))


def _bone_entry(ii, bi, bone_id):
    """Everything LWBoneInfo reports about one bone. Each part is read on its
    own so one failure doesn't hide the rest."""
    entry = {"name": ii.name(bone_id), "id": lwsdk.itemid_to_str(bone_id),
             "parent": _resolve_name(ii, ii.parent(bone_id))}
    try:
        flags = int(bi.flags(bone_id))
        entry["flags_raw"] = flags
        entry["flags"] = {label: bool(flags & getattr(lwsdk, const))
                          for label, const in _BONE_FLAGS if hasattr(lwsdk, const)}
    except Exception as exc:  # noqa: BLE001
        entry["flags_error"] = str(exc)
    for key, call in (
            ("type", lambda: {getattr(lwsdk, "LWBONETYPE_ZAXIS", 0): "z_axis",
                              getattr(lwsdk, "LWBONETYPE_JOINT", 1): "joint"}.get(
                int(bi.type(bone_id)), int(bi.type(bone_id)))),
            ("strength", lambda: float(bi.strength(bone_id))),
            ("rest_length", lambda: float(bi.restLength(bone_id))),
            ("rest_position", lambda: _vec_to_list(bi.restParam(bone_id, lwsdk.LWIP_POSITION))),
            ("rest_rotation", lambda: _vec_to_list(bi.restParam(bone_id, lwsdk.LWIP_ROTATION))),
            ("falloff", lambda: int(bi.falloff(bone_id))),
            ("limits", lambda: [float(v) for v in bi.limits(bone_id)]),
            ("joint_comp_amounts", lambda: [float(v) for v in bi.jointComp(bone_id)]),
            ("muscle_flex_amounts", lambda: [float(v) for v in bi.muscleFlex(bone_id)]),
            ("muscle_bulge_amounts", lambda: [float(v) for v in bi.muscleBulge(bone_id)]),
            ("twist", lambda: float(bi.twist(bone_id))),
            ("weight_map", lambda: bi.weightMap(bone_id))):
        try:
            entry[key] = call()
        except Exception as exc:  # noqa: BLE001
            entry[key + "_error"] = str(exc)
    return entry


def _get_bones_info(name):
    """The bones of the object `name` with their LWBoneInfo settings, in
    chain order. Rotations are radians."""
    obj = _find_item(name, ("object",))
    if obj is None:
        return {"error": "object not found: %s" % name}
    name = _item_name(obj)
    ii = lwsdk.LWItemInfo()
    bi = lwsdk.LWBoneInfo()
    bones = []
    bone = ii.first(lwsdk.LWI_BONE, obj)
    while bone != lwsdk.LWITEM_NULL and len(bones) < _MAX_BONES_PER_OBJECT:
        bones.append(_bone_entry(ii, bi, bone))
        bone = ii.next(bone)
    return {"object": name, "bones": bones}


_MOTION_PARAMS = (("position", "LWIP_POSITION"), ("rotation", "LWIP_ROTATION"),
                  ("scale", "LWIP_SCALING"))
_MOTION_CONTROLLERS = ("LWMOTCTL_KEYFRAMES", "LWMOTCTL_TARGETING", "LWMOTCTL_ALIGN_TO_VELOCITY",
                       "LWMOTCTL_IK", "LWMOTCTL_ALIGN_TO_PATH", "LWMOTCTL_POLE")


def _get_motion_options(name):
    """Per-channel motion options of an item (LWItemInfo): the controller
    code of each channel, the controller multiplier/offset, the limits (with
    which channels have one), the axis locks, the pivot and the align-to-path
    look-ahead. Each part is read on its own so one failure doesn't hide the
    rest. Rotation values are radians; `degrees` copies are added."""
    item = _find_item_or_bone(name)
    if item is None:
        return {"error": "item not found: %s" % name}
    name = _item_name(item)
    ii = lwsdk.LWItemInfo()
    names = {}
    for label in _MOTION_CONTROLLERS:
        if hasattr(lwsdk, label):
            names[getattr(lwsdk, label)] = label[len("LWMOTCTL_"):].lower()
    t = _current_time()
    out = {"item": name}
    for label, attr in _MOTION_PARAMS:
        kind = getattr(lwsdk, attr)
        part = {}
        try:
            codes = list(ii.controller(item, kind))
            part["controller"] = [names.get(c, c) for c in codes]
            part["controller_codes"] = codes
        except Exception as exc:  # noqa: BLE001
            part["controller_error"] = str(exc)
        try:
            mul, add = ii.controllerTrans(item, kind)
            part["multiplier"] = _vec_to_list(mul)
            part["offset"] = _vec_to_list(add)
        except Exception as exc:  # noqa: BLE001
            part["transform_error"] = str(exc)
        try:
            flags, low, high = ii.limits(item, kind)
            part["limit_flags"] = flags
            part["limited"] = [bool(flags & (1 << i)) for i in range(3)]
            part["limit_min"] = _vec_to_list(low)
            part["limit_max"] = _vec_to_list(high)
        except Exception as exc:  # noqa: BLE001
            part["limits_error"] = str(exc)
        try:
            part["axis_locks"] = int(ii.axisLocks(item, kind))
        except Exception as exc:  # noqa: BLE001
            part["axis_locks_error"] = str(exc)
        out[label] = part
    for label, attr in (("pivot_position", "LWIP_PIVOT"), ("pivot_rotation", "LWIP_PIVOT_ROT")):
        try:
            out[label] = _vec_to_list(ii.param(item, getattr(lwsdk, attr), t))
        except Exception as exc:  # noqa: BLE001
            out[label + "_error"] = str(exc)
    for label, method in (("look_ahead", "lookAhead"), ("max_look_steps", "maxLookSteps")):
        try:
            value = getattr(ii, method)(item)
            out[label] = float(value) if label == "look_ahead" else int(value)
        except Exception as exc:  # noqa: BLE001
            out[label + "_error"] = str(exc)
    return out


def _list_plugins(klass):
    """Every plug-in registered under a class (LWServerInfo.list) with the
    module path (empty for built-ins)."""
    si = lwsdk.LWServerInfo()
    names = list(si.list(klass))
    out = []
    for n in names:
        try:
            out.append({"name": n, "path": si.path(klass, n)})
        except Exception as exc:  # noqa: BLE001
            out.append({"name": n, "path_error": str(exc)})
    return {"class": klass, "count": len(out), "plugins": out}


_FOG_TYPES = {0: "Off", 1: "Linear", 2: "Nonlinear 1", 3: "Nonlinear 2", 4: "Realistic"}


def _get_fog():
    """Scene fog via LWFogInfo (lwrender.h): `type` (LWFOG_NONE 0,
    LINEAR 1, NONLINEAR1 2, NONLINEAR2 3, REALISTIC 4) and `flags` are
    plain fields; minDist/maxDist/minAmt/maxAmt(time) and
    color(time, col[3]) are functions of time, evaluated at the live
    playhead. Each field is read separately so one failing doesn't hide
    the rest - the colour's out-parameter shape in Python is unverified,
    so an odd return is reported raw rather than guessed at."""
    fi = lwsdk.LWFogInfo()
    t = _current_time()
    result = {"evaluated_at_time": t}
    try:
        result["type"] = int(fi.type)
        result["type_name"] = _FOG_TYPES.get(result["type"], "unknown")
    except Exception as exc:  # noqa: BLE001
        result["type_error"] = str(exc)
    try:
        result["flags"] = int(fi.flags)
    except Exception as exc:  # noqa: BLE001
        result["flags_error"] = str(exc)
    for key, attr in (("min_distance", "minDist"), ("max_distance", "maxDist"),
                      ("min_amount", "minAmt"), ("max_amount", "maxAmt")):
        try:
            result[key] = getattr(fi, attr)(t)
        except Exception as exc:  # noqa: BLE001
            result[key + "_error"] = str(exc)
    try:
        col = fi.color(t)
        try:
            result["color"] = [float(c) for c in col]
        except TypeError:
            result["color_raw"] = repr(col)
    except Exception as exc:  # noqa: BLE001
        result["color_error"] = str(exc)
    return result


def _get_light_info(name):
    """Same live-time fix as _get_camera_info.

    falloff(light_id) is the Intensity Falloff setting, 0 = Off / 1 =
    Inv Distance^2 (lwrender.h's LWLFALL_OFF/LWLFALL_ON - LightWave 2019
    has no other options). It was long documented here as a stale read
    that ignored lw_set_light's writes; re-tested live, it follows both
    hand changes and command writes correctly. The stale readings were
    caused by Light Properties being open when the write arrived: the
    open panel gets out of step (stops responding), and the reading
    stays stale with it. Every earlier test had the panel open to watch
    the change. See PLAN.md "Light falloff read-back, resolved"."""
    light_id = _find_item(name, ("light",))
    if light_id is None:
        return {"error": "light not found: %s" % name}
    name = _item_name(light_id)
    li = lwsdk.LWLightInfo()
    t = _current_time()
    return {
        "name": name,
        "type": li.type(light_id),
        "falloff": li.falloff(light_id),
        "color_rgb": _vec_to_list(li.color(light_id, t)),
        "intensity": li.intensity(light_id, t),
        "range": li.range(light_id, t),
        "evaluated_at_time": t,
    }


def _get_transform(name):
    """Item position/rotation/scale. FOUND THE REAL API - does NOT use
    LWChannelInfo/nextGroup (confirmed crashing, see _probe_channels
    below). NewTek's C SDK docs (etwright.org/lwsdk/docs/globals/
    iteminfo.html) show LWItemInfo already has a direct `param(item,
    param_type, time, vector)` call for exactly this - position/rotation/
    scale are LWIP_POSITION/LWIP_ROTATION/LWIP_SCALING. Real-world Python
    plugin code (a bone-rigging tool, found via web search) confirmed the
    Python binding is the 3-arg form `item_info.param(item_id, type,
    time)` returning the vector directly (no separate out-parameter,
    matching the pattern already proven for LWCameraInfo/LWLightInfo in
    this file). Same live-time fix as camera/light info. `name` can also be a
    bone's name or id."""
    target = _find_item_or_bone(name)
    if target is None:
        return {"error": "item not found: %s" % name}
    ii = lwsdk.LWItemInfo()
    t = _current_time()
    try:
        world = _vec_to_list(ii.param(target, lwsdk.LWIP_W_POSITION, t))
    except Exception as exc:  # noqa: BLE001
        world = "error: %s" % exc
    return {
        "name": ii.name(target),
        "world_position": world,
        "position": _vec_to_list(ii.param(target, lwsdk.LWIP_POSITION, t)),
        "rotation": _vec_to_list(ii.param(target, lwsdk.LWIP_ROTATION, t)),
        "scale": _vec_to_list(ii.param(target, lwsdk.LWIP_SCALING, t)),
        "evaluated_at_time": t,
    }


def _get_placement(name):
    """Where an item (name or id; blank for the camera that renders) stands in the world,
    for placing things by view. LWIP_RIGHT/UP/FORWARD are the item's own axes as they are in
    the world, parents and scale included; the LWIP_W_ ones are the inverse. `parent_axes`
    turn a move in the world into one of the item's position. `family` is the item and
    everything parented to it, also through bones, each with its number of points."""
    ii = lwsdk.LWItemInfo()
    t = _current_time()
    item = _find_item_or_bone(name) if name else lwsdk.LWSceneInfo().renderCamera(t)
    if item is None:
        return {"error": "item not found: %s" % name}
    text = lwsdk.itemid_to_str

    def axes(of):
        return [_vec_to_list(ii.param(of, getattr(lwsdk, "LWIP_" + way), t))
                for way in ("RIGHT", "UP", "FORWARD")]

    def above(of):
        found = []
        of = ii.parent(of)
        while of != lwsdk.LWITEM_NULL and len(found) < 1000:
            found.append(of)
            of = ii.parent(of)
        return found

    parents = above(item)
    result = {"name": ii.name(item), "id": text(item),
              "world_position": _vec_to_list(ii.param(item, lwsdk.LWIP_W_POSITION, t)),
              "position": _vec_to_list(ii.param(item, lwsdk.LWIP_POSITION, t)),
              "axes": axes(item), "parents": [text(one) for one in parents],
              "parent_axes": axes(parents[0]) if parents else [[1, 0, 0], [0, 1, 0], [0, 0, 1]],
              "family": []}
    for kind, one in _each_item(_ITEM_KINDS):
        if text(one) == result["id"]:
            result["kind"] = kind
        if result["id"] in [text(other) for other in [one] + above(one)]:
            result["family"].append([text(one), lwsdk.LWObjectInfo().numPoints(one)
                                     if kind == "object" else 0])
    if result.get("kind") == "camera":
        result["fov"] = list(lwsdk.LWCameraInfo().fovAngles(item, t))
        result["camera_type"] = ii.server(item, "CameraHandler", 1)
    return result


def _get_path(name, frames):
    """Where an item is at each of `frames`, without moving the playhead: what
    _get_placement gives, and its rotation."""
    ii = lwsdk.LWItemInfo()
    item = _find_item_or_bone(name)
    if item is None:
        return {"error": "item not found: %s" % name}
    parent = ii.parent(item)
    fps = lwsdk.LWSceneInfo().framesPerSecond

    def read(of, what, t):
        return _vec_to_list(ii.param(of, getattr(lwsdk, "LWIP_" + what), t))
    ways = ("RIGHT", "UP", "FORWARD")
    return {"name": ii.name(item), "places": [{
        "world_position": read(item, "W_POSITION", t), "position": read(item, "POSITION", t),
        "rotation": read(item, "ROTATION", t), "axes": [read(item, way, t) for way in ways],
        "parent_axes": [read(parent, way, t) for way in ways] if parent != lwsdk.LWITEM_NULL
        else [[1, 0, 0], [0, 1, 0], [0, 0, 1]]} for t in [frame / fps for frame in frames]]}


def _get_surface_info(name):
    """Surface/material info via LWSurfaceFuncs(). Real-world Python
    plugin code (OD_CopyPasteExternal on GitHub, found via web search)
    confirmed live calling conventions: byName(surfname, objname) and
    byObject(objname) return plain Python-iterable lists of surface IDs
    (not the NULL-terminated C array the SDK doc describes - SWIG handles
    that), and getFlt(surf, channel) returns a plain float directly
    (compared with `> 0` in the reference code), not the C pointer the
    doc describes. objname=None should match every object per the C doc.
    Untested against a real textured object as of this writing (the live
    scene only had a Null and default Light/Camera) - test with a real
    object before trusting this fully; wrap in the same try/except
    _handle_query already has so a bad channel name degrades to an error
    response rather than an unhandled exception."""
    surf_ids = lwsdk.LWSurfaceFuncs().byName(name, None)
    if not surf_ids:
        return {"error": "surface not found: %s" % name}
    surf = surf_ids[0]
    sf = lwsdk.LWSurfaceFuncs()
    return {
        "name": sf.name(surf),
        "color_rgb": _vec_to_list(sf.getFlt(surf, lwsdk.SURF_COLR)),
        "diffuse": sf.getFlt(surf, lwsdk.SURF_DIFF),
        "luminosity": sf.getFlt(surf, lwsdk.SURF_LUMI),
        "specularity": sf.getFlt(surf, lwsdk.SURF_SPEC),
        "glossiness": sf.getFlt(surf, lwsdk.SURF_GLOS),
        "reflection": sf.getFlt(surf, lwsdk.SURF_REFL),
        "transparency": sf.getFlt(surf, lwsdk.SURF_TRAN),
        "smoothing": sf.getFlt(surf, lwsdk.SURF_SMAN),
    }


# There is no set_surface command any more: LWSurfaceFuncs.setFlt, called from
# here, crashes Layout (PLAN.md "lw_set_surface without the crash"). The server
# edits the shader node's inputs through import_node_graph instead. Smoothing is
# not in the graph; _set_smoothing below sets it from the generic plug-in.


def _probe_channels(name):
    """DISABLED as of this edit: lwsdk.LWChannelInfo().nextGroup(target,
    None) - called with an item ID (from LWItemInfo) as the first
    argument, satisfying the "takes exactly 3 arguments" signature error
    seen with nextGroup(None) alone - reproducibly took down the entire
    Layout process (no Python exception, no crash-report-worthy Python
    traceback, just silence in the debug log after "about to call" and
    then total unresponsiveness / an actual LightWave crash-reporter
    dialog on next Quit). Confirmed twice. There is no LWChannelInfo C
    header shipped with this install to check the real expected argument
    types, and guessing further risks more crashes/restarts. Leaving
    this stubbed out - ROADMAP item 1b (item transform query) is
    blocked on this until NewTek's actual SDK docs/header for
    LWChannelInfo can be consulted (see PLAN.md for the full writeup)."""
    target = _find_item(name)
    if target is None:
        return {"error": "item not found: %s" % name}
    return {
        "target_id": repr(target),
        "error": "probe disabled - nextGroup(item, prev) crashed Layout twice, "
                 "see PLAN.md 'LWChannelInfo crash' section",
    }


_MAX_CHANNELS_PER_ITEM = 100
_MAX_KEYS_PER_CHANNEL = 500


def _get_channels(name):
    """ROADMAP2.md item 9 - the real, shipped feature this whole
    investigation was building toward: an item's channel/keyframe
    structure (which frames have keys, what value, what interpolation
    shape), closing the gap lw_get_transform's single-point-in-time
    evaluation always had.

    Built entirely on mechanisms confirmed safe by explicit,
    user-approved live testing first (see PLAN.md 'Keyframe/envelope
    reading' for the full staged investigation, matching this project's
    standing rule for this exact SDK area - the one place with a
    confirmed real crash, LWChannelInfo/nextGroup, see 'LWChannelInfo
    crash'):
      - LWItemInfo().chanGroup(item) is the item's OWN channel group -
        confirmed live that LWChannelInfo().nextChannel(chanGroup(item),
        None) directly enumerates the item's own channels (Position.X,
        Position.Y, ...), no LWChannelInfo().nextGroup() hop needed at
        all for this purpose (nextGroup instead walks to OTHER, related
        groups - e.g. a child bone's own group - confirmed by name via
        groupName(), not needed here).
      - nextChannel(group, prev)/nextKey(envelope, prev): prev=None for
        the first result, the previous real result to continue: a
        second real call in both cases returned a real next
        result (channel: "Position.Y"; a fresh confirmation the pattern
        continues correctly, not just works once) and confirmed live
        that Python None (not a crash, not an exception, not
        LWITEM_NULL) is the reliable "no more" sentinel, obtained on a
        channel with a single implicit key.
      - keyGet(envelope, key, LWKEY_TIME/VALUE/SHAPE) returns a 2-element
        [status, value] list, not a bare value - confirmed live
        (originally miscalled as keyGet(key, param), a 3-arg call that
        raised a clean, catchable "takes exactly 4 arguments" error, not
        a crash - fixed to keyGet(envelope, key, param)).

    Bounded the same way _get_bones is (a fixed cap far above any
    realistic real count, as a safety margin against a hypothetical
    malformed/circular list hanging the loop, not because normal data
    should ever approach it) rather than trusting an unbounded while
    True. key "time" is converted from raw seconds to a frame number via
    LWSceneInfo().framesPerSecond, the same convention _get_current_time
    already established, alongside the raw seconds value for anyone who
    needs it. "shape" is the raw LWKEY_SHAPE integer (matching the Graph
    Editor's interpolation curve types) - not translated to a name here,
    since no confirmed mapping of those integers to LightWave's own
    labels (TCB/Linear/Stepped/etc.) was established this session; do
    not guess at that mapping without live verification against a key
    with a known, UI-set interpolation type."""
    item = _find_item_or_bone(name)
    if item is None:
        return {"error": "item not found: %s" % name}
    name = _item_name(item)
    ii = lwsdk.LWItemInfo()
    ci = lwsdk.LWChannelInfo()
    ef = lwsdk.LWEnvelopeFuncs()
    fps = lwsdk.LWSceneInfo().framesPerSecond

    group = ii.chanGroup(item)
    channels = []
    chan = None
    chan_count = 0
    while chan_count < _MAX_CHANNELS_PER_ITEM:
        chan = ci.nextChannel(group, chan)
        if chan is None:
            break
        chan_count += 1
        env = ci.channelEnvelope(chan)
        keys = []
        key = None
        key_count = 0
        while key_count < _MAX_KEYS_PER_CHANNEL:
            key = ef.nextKey(env, key)
            if key is None:
                break
            key_count += 1
            _, t = ef.keyGet(env, key, lwsdk.LWKEY_TIME)
            _, v = ef.keyGet(env, key, lwsdk.LWKEY_VALUE)
            _, shape = ef.keyGet(env, key, lwsdk.LWKEY_SHAPE)
            keys.append({
                "time_seconds": t,
                "frame": t * fps if fps else None,
                "value": v,
                "shape": shape,
            })
        channels.append({
            "name": ci.channelName(chan),
            "type": ci.channelType(chan),
            "keys": keys,
        })
    return {"name": name, "channels": channels}


_MAX_NODES_PER_EDITOR = 50
_MAX_INPUTS_PER_NODE = 60
_MAX_SURFACE_GROUPS = 30
_MAX_SURFACE_CHANNELS = 60


_LIGHT_PREFIX = "light:"
_LIGHT_ROOT = "Light Shader"
# byIndex leaves the last input of a root node out (see _input_names).
_LIGHT_ROOT_INPUTS = ("Luminaire Color", "Illumination Color", "Volumetric Color")


def _graph_owner(name):
    """What a node tool's `surface` argument names: ("surface", id, None), or
    ("light", id, None) for "light:<name or ID>"; (None, None, error) if neither.
    A surface that really has such a name wins."""
    surf_ids = lwsdk.LWSurfaceFuncs().byName(name, None)
    if surf_ids:
        return "surface", surf_ids[0], None
    if not name.startswith(_LIGHT_PREFIX):
        return None, None, {"error": "surface not found: %s" % name}
    wanted = name[len(_LIGHT_PREFIX):]
    ii = lwsdk.LWItemInfo()
    light = ii.first(lwsdk.LWI_LIGHT, lwsdk.LWITEM_NULL)
    while light != lwsdk.LWITEM_NULL:
        if ii.name(light) == wanted or lwsdk.itemid_to_str(light).upper() == wanted.upper():
            return "light", light, None
        light = ii.next(light)
    return None, None, {"error": "light not found: %s" % wanted}


def _node_editor(name):
    """(node editor, None) of a surface or a light, or (None, error)."""
    kind, owner, error = _graph_owner(name)
    if error:
        return None, error
    if kind == "light":
        return lwsdk.LWLightInfo().nodeEditor(owner), None
    return lwsdk.LWSurfaceFuncs().getNodeEditor(owner), None


def _find_channel_group(parent, name, depth):
    """The channel group called `name` up to `depth` levels below `parent`,
    which must be a group: an item ID here crashes Layout."""
    ci = lwsdk.LWChannelInfo()
    group, groups = None, []
    for _ in range(_MAX_SURFACE_GROUPS):
        group = ci.nextGroup(parent, group)
        if group is None:
            break
        if ci.groupName(group) == name:
            return group
        groups.append(group)
    if depth > 1:
        for group in groups:
            found = _find_channel_group(group, name, depth - 1)
            if found is not None:
                return found
    return None


def _get_surface_nodes(surf_name):
    """ROADMAP3.md item 2 - list every node in a surface's node graph
    (e.g. "Surface", "Input", "Standard (1)", "Principled BSDF (1)" for
    a surface with a Principled BSDF added). Uses LWSurfaceFuncs()
    .getNodeEditor(surf) + LWNodeEditorFuncs numberOfNodes/nodeByIndex
    (a bounded-count-then-index shape, not an open-ended
    first()/next() traversal) plus LWNodeFuncs nodeName/serverUserName
    to identify each one. Confirmed live: even a "Standard"-material
    surface that was never manually node-edited already has an implicit
    3-node graph ("Surface"/"Input"/"Standard (1)") - LightWave's nodal
    architecture underlies every surface, not just ones built by hand in
    the Node Editor. node_name includes a "(N)" instance suffix when
    more than one of the same node type exists; server_user_name is the
    plain type name (e.g. "Principled BSDF") without that suffix - use
    server_user_name to find a node type regardless of how many
    instances exist, node_name to address one specific instance."""
    editor, error = _node_editor(surf_name)
    if error:
        return error

    nef = lwsdk.LWNodeEditorFuncs()
    nf = lwsdk.LWNodeFuncs()
    count = nef.numberOfNodes(editor)
    nodes = []
    for i in range(min(count, _MAX_NODES_PER_EDITOR)):
        node = nef.nodeByIndex(editor, i)
        nodes.append({
            "node_name": nf.nodeName(node),
            "server_user_name": nf.serverUserName(node),
        })
    return {"surface": surf_name, "nodes": nodes}


def _get_node_inputs(surf_name, target_node_name):
    """ROADMAP3.md item 2 - list a specific node's input parameter names
    and raw type codes (e.g. Principled BSDF's "Color"/"Roughness"/
    "Metallic"/etc. - confirmed live to correctly enumerate all 27 real
    parameters, exactly matching the Surface Editor panel). Uses
    LWNodeInputFuncs numInputs/byIndex (bounded-count shape, not the
    untested first()/next() pair this class also exposes).

    Does NOT report each input's current value: LWNodeInputFuncs
    evaluate_scalar/evaluate_vector both failed live needing "4
    arguments (2 given)" - these appear to be render-time calls needing
    extra shading context (a per-shading-point structure) this
    connector has no way to supply outside an active render, not simple
    property getters. To read a specific input's actual value, add an
    envelope to it in the UI (Graph Editor, or the node's own envelope
    button) and use lw_get_node_channel instead - confirmed live to
    correctly read back an enveloped Roughness value (0.1, matching the
    UI's "10.0%") end to end via the same LWChannelInfo/LWEnvelopeFuncs
    machinery ROADMAP2.md item 9 already proved safe. This is a real,
    confirmed limitation, not a placeholder: a parameter with no
    envelope has no value reachable through this connector today."""
    editor, error = _node_editor(surf_name)
    if error:
        return error
    nef = lwsdk.LWNodeEditorFuncs()
    nf = lwsdk.LWNodeFuncs()

    count = nef.numberOfNodes(editor)
    target_node = None
    for i in range(min(count, _MAX_NODES_PER_EDITOR)):
        node = nef.nodeByIndex(editor, i)
        if nf.nodeName(node) == target_node_name:
            target_node = node
            break
    if target_node is None:
        return {"error": "node not found: %s" % target_node_name}

    nif = lwsdk.LWNodeInputFuncs()
    input_count = nif.numInputs(target_node)
    inputs = []
    for i in range(min(input_count, _MAX_INPUTS_PER_NODE)):
        inp = nif.byIndex(target_node, i)
        inputs.append({"name": nif.name(inp), "type": nif.type(inp)})
    if target_node_name == _LIGHT_ROOT:
        listed = [entry["name"] for entry in inputs]
        inputs += [{"name": name, "type": None} for name in _LIGHT_ROOT_INPUTS
                   if name not in listed]
    return {"surface": surf_name, "node": target_node_name, "inputs": inputs}


def _get_node_channel(surf_name, node_name, channel_name):
    """ROADMAP3.md item 2 - the real payoff of this whole investigation:
    read a node parameter's actual keyframe data (frame/time, value,
    interpolation shape), the same shape lw_get_channels already reports
    for item transform channels.

    Root-caused live, in stages, why a node parameter isn't reachable
    through LWNodeInputFuncs.evaluate_scalar/vector (see
    lw_get_node_inputs): the real path turned out to mirror ROADMAP2.md
    item 9's item-channel discovery almost exactly.
    LWSurfaceFuncs().chanGrp(surf) is a surface's own top-level channel
    group; ONE nextGroup() hop reaches a "Nodes" container group
    (confirmed live: chanGrp(surf) alone has zero direct channels - not
    a crash, just legitimately empty); a SECOND nextGroup() hop within
    "Nodes", matched by groupName(), reaches the specific node's own
    group (e.g. "Principled BSDF (1)"); nextChannel() within THAT group
    finds the parameter, but ONLY if a human (or a future write tool)
    has explicitly added an envelope to it first - confirmed live that
    an un-enveloped parameter's group has zero channels (not a crash,
    still just empty), and the exact same parameter appears the instant
    an envelope is added via the UI. Once found, channelEnvelope()/
    nextKey()/keyGet() are the identical, already-proven-safe calls
    lw_get_channels already uses for item transforms.

    Confirmed live end to end: after enveloping Principled BSDF's
    "Roughness" via the Graph Editor, this correctly read back
    {"value": 0.1, "frame": 0.0, ...}, matching the UI's "10.0%" exactly.
    Real, confirmed limitation: reports "channel not found" for any
    parameter that hasn't been enveloped - this is the boundary
    of what's readable today, not a bug to work around."""
    envelopes = _node_envelopes(surf_name, node_name)
    if "error" in envelopes:
        return envelopes
    if channel_name not in envelopes["channels"]:
        return {"error": "channel not found (not enveloped?): %s" % channel_name}
    return {"surface": surf_name, "node": node_name, "channel": channel_name,
            "keys": envelopes["channels"][channel_name]}


def _node_envelopes(surf_name, node_name):
    """Every enveloped (animated) input of one node, as
    {"channels": {channel_name: [key, ...]}} - the channel walk
    _get_node_channel documents (surface chanGrp -> "Nodes" group ->
    the node's own group -> its channels -> keys). An input only has a
    channel once it's enveloped, so a node with no animated inputs - or
    no channel group of its own yet - just yields an empty dict."""
    found = _node_channel_envelopes(surf_name, node_name)
    if "error" in found:
        return found
    return {"channels": dict((name, _envelope_keys(env))
                             for name, env in found["envelopes"].items())}


def _node_channel_envelopes(surf_name, node_name):
    """{"envelopes": {channel_name: LWEnvelopeID}} for one node's
    enveloped inputs - the channel walk shared by _node_envelopes (read)
    and _set_node_key/_delete_node_key (write)."""
    kind, owner, error = _graph_owner(surf_name)
    if error:
        return error
    ci = lwsdk.LWChannelInfo()
    if kind == "light":
        target_group = _find_channel_group(lwsdk.LWItemInfo().chanGroup(owner), node_name, 3)
    else:
        target_group = None
        nodes_group = ci.nextGroup(lwsdk.LWSurfaceFuncs().chanGrp(owner), None)
        if nodes_group is not None:
            target_group = _find_channel_group(nodes_group, node_name, 1)
    if target_group is None:
        return {"envelopes": {}}

    envelopes = {}
    chan = None
    for _ in range(_MAX_SURFACE_CHANNELS):
        chan = ci.nextChannel(target_group, chan)
        if chan is None:
            break
        envelopes[ci.channelName(chan)] = ci.channelEnvelope(chan)
    return {"envelopes": envelopes}


def _envelope_keys(env):
    ef = lwsdk.LWEnvelopeFuncs()
    fps = lwsdk.LWSceneInfo().framesPerSecond
    keys = []
    key = None
    for _ in range(_MAX_KEYS_PER_CHANNEL):
        key = ef.nextKey(env, key)
        if key is None:
            break
        _, t = ef.keyGet(env, key, lwsdk.LWKEY_TIME)
        _, v = ef.keyGet(env, key, lwsdk.LWKEY_VALUE)
        _, shape = ef.keyGet(env, key, lwsdk.LWKEY_SHAPE)
        keys.append({"time_seconds": t, "frame": t * fps if fps else None,
                     "value": v, "shape": shape})
    return keys


def _animated_input(surf_name, node_name, channel_name):
    """(LWEnvelopeID, None) for an animated input, or (None, error)."""
    found = _node_channel_envelopes(surf_name, node_name)
    if "error" in found:
        return None, found
    if channel_name not in found["envelopes"]:
        return None, {"error": "%s on %s isn't animated (no envelope) - add one with "
                               "lw_set_node_envelope first; plain values are set with "
                               "lw_set_node_input" % (channel_name, node_name),
                      "animated_inputs": sorted(found["envelopes"])}
    return found["envelopes"][channel_name], None


def _set_node_key(surf_name, node_name, channel_name, frame, value):
    """Set an animation key on an animated node input: change the value
    of the key at `frame` if there is one (LWEnvelopeFuncs.keySet with
    LWKEY_VALUE), otherwise add a key there (createKey). Uses the
    envelope-editing calls from lwenvel.h directly (argument counts
    confirmed by a zero-argument probe; see PLAN.md "Node animation
    keys"). Confirmed live: changing, adding and deleting keys all show
    in the Graph Editor, with Layout staying responsive even with the
    Graph Editor open. Reports the keys afterwards."""
    env, error = _animated_input(surf_name, node_name, channel_name)
    if error:
        return error
    ef = lwsdk.LWEnvelopeFuncs()
    fps = lwsdk.LWSceneInfo().framesPerSecond
    time = float(frame) / fps
    key = ef.findKey(env, time)
    if key is not None:
        ef.keySet(env, key, lwsdk.LWKEY_VALUE, float(value))
        action = "changed"
    else:
        ef.createKey(env, time, float(value))
        action = "added"
    return {"surface": surf_name, "node": node_name, "channel": channel_name,
            "frame": frame, "action": action, "keys": _envelope_keys(env)}


def _delete_node_key(surf_name, node_name, channel_name, frame):
    """Delete the animation key at `frame` on an animated node input
    (LWEnvelopeFuncs.findKey + destroyKey). Refuses to delete an
    envelope's last key. Reports the keys afterwards."""
    env, error = _animated_input(surf_name, node_name, channel_name)
    if error:
        return error
    ef = lwsdk.LWEnvelopeFuncs()
    fps = lwsdk.LWSceneInfo().framesPerSecond
    key = ef.findKey(env, float(frame) / fps)
    if key is None:
        return {"error": "no key at frame %s" % frame, "keys": _envelope_keys(env)}
    if len(_envelope_keys(env)) <= 1:
        return {"error": "won't delete the last key of an envelope", "keys": _envelope_keys(env)}
    ef.destroyKey(env, key)
    return {"surface": surf_name, "node": node_name, "channel": channel_name,
            "frame": frame, "action": "deleted", "keys": _envelope_keys(env)}


def _item_state(item, kind):
    """Lock, visibility, colour and so on of one item. Each value is read
    separately, so one that fails is reported without losing the others."""
    ii = lwsdk.LWItemInfo()
    state = {"kind": kind}

    def grab(key, read):
        try:
            state[key] = read()
        except Exception as exc:  # noqa: BLE001
            state[key] = "error: %s" % exc

    grab("name", lambda: ii.name(item))
    grab("active", lambda: bool(ii.flags(item) & lwsdk.LWITEMF_ACTIVE))
    try:
        ui = lwsdk.LWInterfaceInfo()
    except Exception as exc:  # noqa: BLE001
        state["error"] = "no interface info: %s" % exc
        return state
    grab("locked", lambda: bool(ui.itemFlags(item) & lwsdk.LWITEMF_LOCKED))
    grab("show_children", lambda: bool(ui.itemFlags(item) & lwsdk.LWITEMF_SHOWCHILDREN))
    grab("show_channels", lambda: bool(ui.itemFlags(item) & lwsdk.LWITEMF_SHOWCHANNELS))
    grab("visibility", lambda: ui.itemVis(item))
    grab("color_index", lambda: ui.itemColor(item))
    grab("color_rgb", lambda: [round(c, 4) for c in
                               list(ui.itemColorRgba(item, lwsdk.LWITEMCOL_NORMAL))[:3]])
    grab("icon_scale", lambda: ui.itemIconScale(item))
    return state


def _get_item_state(name):
    """The state of one object, light or camera, or of all of them. A name
    is matched like _find_item: objects first, then lights, then cameras."""
    if not name:
        return {"items": [_item_state(it, kind) for kind, it in _each_item(_ITEM_KINDS)]}
    for kind in _ITEM_KINDS:
        item = _find_item(name, (kind,))
        if item is not None:
            return {"items": [_item_state(item, kind)]}
    return {"error": "item not found: %s" % name}


_PARTICLE_ALIVE = 1             # LWPST_ALIVE; 0 is dead, 2 is limbo


def _particle_buffer(system, flag, kind, parts):
    """Every particle's value from one of a system's buffers, as a flat list, or
    None if it has no such buffer. LightWave copies the whole buffer, so it is
    asked for the number of bytes first."""
    pf = lwsdk.LWPSysFuncs()
    buf = pf.getBufID(system, flag)
    if buf is None:
        return None
    count = pf.getPCount(system)
    try:
        size = pf.getBufData(buf, 0)
    except Exception as exc:
        size = "no (%s)" % exc
    _log("particles: buffer %s has %s bytes for %s particles" % (flag, size, count))
    if isinstance(size, str) or size < count * parts * ctypes.sizeof(kind):
        one, values = (kind * parts)(), []          # one at a time, as LightWave's example does
        for index in range(count):
            pf.getParticle(buf, index, ctypes.addressof(one))
            values.extend(one)
        return values
    data = (kind * (size // ctypes.sizeof(kind) + 1))()
    pf.getBufData(buf, ctypes.addressof(data))
    return list(data[:count * parts])


def _get_particles(name, limit):
    """The living particles of an object (name or id) at the current frame, at most
    `limit` of them, evenly picked: `positions` and, if the emitter hands them out,
    `sizes`."""
    ii = lwsdk.LWItemInfo()
    item = ii.first(lwsdk.LWI_OBJECT, lwsdk.LWITEM_NULL)
    while item != lwsdk.LWITEM_NULL and name not in (ii.name(item), lwsdk.itemid_to_str(item)):
        item = ii.next(item)
    if item == lwsdk.LWITEM_NULL:
        return {"error": "object not found: %s" % name}
    _log("particles: before getPSys")
    systems = lwsdk.LWPSysFuncs().getPSys(item)
    positions, sizes, total = [], [], 0
    for system in systems or ():
        count = lwsdk.LWPSysFuncs().getPCount(system)
        total += count
        if count < 1:
            continue
        where = _particle_buffer(system, lwsdk.LWPSB_POS, ctypes.c_float, 3)
        if where is None:
            continue
        state = _particle_buffer(system, lwsdk.LWPSB_ENB, ctypes.c_ubyte, 1)
        size = _particle_buffer(system, lwsdk.LWPSB_SIZ, ctypes.c_float, 1)
        for n in range(count):
            if state is None or state[n] == _PARTICLE_ALIVE:
                positions.append([round(v, 5) for v in where[3 * n:3 * n + 3]])
                sizes.append(None if size is None else round(size[n], 5))
    alive = len(positions)
    if alive > limit:
        picked = [n * alive // limit for n in range(limit)]
        positions, sizes = [positions[n] for n in picked], [sizes[n] for n in picked]
    return {"item": name, "frame": lwsdk.LWTimeInfo().frame, "systems": len(systems or ()),
            "count": total, "alive": alive, "positions": positions, "sizes": sizes}


def _item_envelopes(name):
    """({channel name: LWEnvelopeID}, None) for an object, light, camera or
    bone, or (None, error). Includes envelopes added to settings, such as a light's
    Color.R or a camera's ZoomFactor, not just the transform channels."""
    item = _find_item_or_bone(name)
    if item is None:
        return None, {"error": "item not found: %s" % name}
    ci = lwsdk.LWChannelInfo()
    group = lwsdk.LWItemInfo().chanGroup(item)
    envelopes = {}
    chan = None
    for _ in range(_MAX_CHANNELS_PER_ITEM):
        chan = ci.nextChannel(group, chan)
        if chan is None:
            break
        envelopes[ci.channelName(chan)] = ci.channelEnvelope(chan)
    return envelopes, None


def _item_envelope(name, channel):
    envelopes, error = _item_envelopes(name)
    if error:
        return None, error
    if channel not in envelopes:
        return None, {"error": "%s has no %s channel" % (name, channel),
                      "channels": sorted(envelopes)}
    return envelopes[channel], None


# LWKEY_SHAPE codes that need no other settings.
_ENVELOPE_KEY_SHAPES = {"tcb": 0, "linear": 3, "stepped": 4}


def _set_envelope_key(name, channel, frame, value, shape=""):
    """Change the key at `frame` on an item's channel, or add one there, with
    the same LWEnvelopeFuncs calls the node keys use. `shape` is optional."""
    if shape and shape not in _ENVELOPE_KEY_SHAPES:
        return {"error": "shape must be tcb, linear or stepped"}
    env, error = _item_envelope(name, channel)
    if error:
        return error
    ef = lwsdk.LWEnvelopeFuncs()
    fps = lwsdk.LWSceneInfo().framesPerSecond
    time = float(frame) / fps
    key = ef.findKey(env, time)
    if key is None:
        ef.createKey(env, time, float(value))
        action = "added"
        key = ef.findKey(env, time)
    else:
        ef.keySet(env, key, lwsdk.LWKEY_VALUE, float(value))
        action = "changed"
    if shape and key is not None:
        ef.keySet(env, key, lwsdk.LWKEY_SHAPE, _ENVELOPE_KEY_SHAPES[shape])
    return {"item": name, "channel": channel, "frame": frame, "action": action,
            "keys": _envelope_keys(env)}


def _delete_envelope_key(name, channel, frame):
    """Delete the key at `frame` on an item's channel (findKey + destroyKey).
    Refuses to delete an envelope's last key."""
    env, error = _item_envelope(name, channel)
    if error:
        return error
    ef = lwsdk.LWEnvelopeFuncs()
    fps = lwsdk.LWSceneInfo().framesPerSecond
    key = ef.findKey(env, float(frame) / fps)
    if key is None:
        return {"error": "no key at frame %s" % frame, "keys": _envelope_keys(env)}
    if len(_envelope_keys(env)) <= 1:
        return {"error": "won't delete the last key of an envelope", "keys": _envelope_keys(env)}
    ef.destroyKey(env, key)
    return {"item": name, "channel": channel, "frame": frame, "action": "deleted",
            "keys": _envelope_keys(env)}


def _input_envelope(channels, input_name):
    """Envelope keys belonging to one input: its own channel, or - for a
    multi-value input such as a colour, whose per-component channel
    names haven't been seen live yet - any channel named
    "<input>.<something>"."""
    return dict((name, keys) for name, keys in channels.items()
                if name == input_name or name.startswith(input_name + "."))


def _add_node(surf_name, node_type, x=0, y=0):
    """Node Editor writing, step 1 - create a new node in a surface's
    node graph, via the same save/rewrite/load route as _rewire_nodes
    (PLAN.md "Node Editor writing").

    Deliberately does NOT use LWNodeEditorFuncs.addNode, which this tool
    originally wrapped. A node made by addNode looks normal (visible in
    the Node Editor, listed by lw_get_surface_nodes) but poisons the
    graph: a later LWNodeEditorFuncs.load of it never returns, wedging
    the ring listener until Layout restarts - confirmed live twice,
    while the identical load over a HAND-added node of the same type
    and name worked. addNode nodes plausibly also caused all three
    connect freezes.

    Instead: save the graph as ASCII, append a minimal node block to
    its "{ Nodes }" section - Server/RealName = node_type, Name =
    "<node_type> (N)" with N one past the highest existing instance,
    Coordinates x y (default 0 0, the graph's origin - see _move_node),
    and an empty "{ Data }" (as the Surface and Input nodes are saved),
    so the node starts from its own defaults - then load it back. It
    then saves again and confirms the node really exists.

    CRITICAL, inherited from the addNode version: an unknown node_type
    pops a modal "Plug-in Missing" dialog that freezes Layout. Only pass
    exact server_user_name values already seen via lw_get_surface_nodes
    (e.g. "Principled BSDF", "Standard"), never a Node Editor category
    name or a guess."""
    if '"' in node_type or "\n" in node_type or not node_type.strip():
        return {"error": "invalid node_type: %r" % node_type}
    editor, error = _node_editor(surf_name)
    if error:
        return error
    nef = lwsdk.LWNodeEditorFuncs()
    nf = lwsdk.LWNodeFuncs()

    existing = _node_names(nef, nf, editor)
    pattern = re.compile(r"^%s \((\d+)\)$" % re.escape(node_type))
    taken = [int(m.group(1)) for m in (pattern.match(n) for n in existing) if m]
    node_name = "%s (%d)" % (node_type, max(taken) + 1 if taken else 1)

    path = lw_mcp_config.exchange_path(_REWIRE_SCRATCH)
    try:
        lines = _graph_lines(_save_graph_text(editor, path))
        try:
            nodes_start = lines.index("{ Nodes")
            nodes_end = lines.index("}", nodes_start)
        except ValueError:
            return {"error": "saved graph has no { Nodes } block"}
        block = [
            '  Server "%s"' % node_type,
            "  { Tag",
            '    RealName "%s"' % node_type,
            '    Name "%s"' % node_name,
            "    Coordinates %d %d" % (x, y),
            "    Mode 1",
            "    Selected 0",
            "    { Data",
            "    }",
            "  }",
        ]
        _write_graph(path, "\n".join(lines[:nodes_end] + block + lines[nodes_end:]) + "\n")
        _load_graph_file(editor, path)
        _save_graph_text(editor, path)
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)}
    finally:
        try:
            os.remove(path)
        except OSError:
            pass

    after = _node_names(nef, nf, editor)
    if node_name not in after:
        return {"error": "node not present after load: %s" % node_name, "nodes": after}
    node = _find_node(nef, nf, editor, node_name)
    return {
        "surface": surf_name,
        "node_name": node_name,
        "server_user_name": nf.serverUserName(node),
    }


_CONNECTION_KEYS = ("NodeName", "InputName", "InputNodeName", "InputOutputName")
_REWIRE_SCRATCH = "_mcp_nodes__rewire.txt"


def _find_node(nef, nf, editor, node_name):
    """Resolve a node_name to its NodeID; "Surface" is the root node."""
    if node_name == "Surface":
        return nef.getRootNodeID(editor)
    for i in range(min(nef.numberOfNodes(editor), _MAX_NODES_PER_EDITOR)):
        node = nef.nodeByIndex(editor, i)
        if nf.nodeName(node) == node_name:
            return node
    return None


def _node_names(nef, nf, editor):
    return [nf.nodeName(nef.nodeByIndex(editor, i))
            for i in range(min(nef.numberOfNodes(editor), _MAX_NODES_PER_EDITOR))]


def _input_names(nif, node):
    """Input names via numInputs/byIndex, skipping the unnamed entry the
    root Surface node reports at index 0. Note that on the root node this
    misses its last input (OpenGL) - see PLAN.md "Node Editor writing"."""
    names = []
    for i in range(min(nif.numInputs(node), _MAX_INPUTS_PER_NODE)):
        name = nif.name(nif.byIndex(node, i))
        if name:
            names.append(name)
    if lwsdk.LWNodeFuncs().nodeName(node) == _LIGHT_ROOT:
        names += [name for name in _LIGHT_ROOT_INPUTS if name not in names]
    return names


def _output_names(nof, node):
    """Output names via first/next - byIndex(node, 0) returns nothing."""
    names = []
    out = nof.first(node)
    while out is not None and len(names) < _MAX_INPUTS_PER_NODE:
        names.append(nof.name(out))
        out = nof.next(out)
    return names


def _save_graph_text(editor, path):
    fio = lwsdk.LWFileIOFuncs()
    state = fio.openSave(path, lwsdk.LWIO_ASCII)
    if state is None:
        raise RuntimeError("openSave returned no state for %s" % path)
    try:
        lwsdk.LWNodeEditorFuncs().save(editor, state)
    finally:
        fio.closeSave(state)
    return _read_graph(path)


def _read_graph(path):
    """A saved ASCII graph as text. Old shaders keep raw bytes in it, which Windows'
    text mode would change, or end the file at."""
    with open(path, "rb") as f:
        data = f.read().replace(b"\r\n", b"\n")
    return data if isinstance(data, str) else data.decode("utf-8", "surrogateescape")


def _write_graph(path, text):
    data = text if isinstance(text, bytes) else text.encode("utf-8", "surrogateescape")
    with open(path, "wb") as f:
        f.write(data.replace(b"\n", b"\r\n"))


def _graph_lines(text):
    """Lines without splitting at a lone carriage return, as splitlines would."""
    return (text[:-1] if text.endswith("\n") else text).split("\n")


def _reference_object(text):
    """The first reference object a texture layer in the graph has, or None.
    LightWave sets every one to (none) when it loads a graph."""
    names = re.findall(r'^ *RefObject "([^"\n]*)"', text, re.M)
    return next((name for name in names if name not in ("", "(none)")), None)


def _load_graph_file(editor, path):
    owner = _reference_object(_read_graph(path))
    if owner:
        raise RuntimeError("a texture layer of this surface has the reference object %s, "
                           "which LightWave drops when a graph is loaded - not changed" % owner)
    fio = lwsdk.LWFileIOFuncs()
    state = fio.openLoad(path, lwsdk.LWIO_ASCII)
    if state is None:
        raise RuntimeError("openLoad returned no state for %s" % path)
    try:
        lwsdk.LWNodeEditorFuncs().load(editor, state)
    finally:
        fio.closeLoad(state)


def _transfer_node_graph(surf_name, name, mode, direction):
    """Save a surface's node graph to a file in the exchange folder
    ("export"), or load one back into it ("import"). Binary mode keeps the
    envelopes of animated inputs, which the ASCII text leaves out; the
    server does the editing. `name` is a bare file name, so this can't
    read or write anywhere else."""
    if not name or name in (".", "..") or any(c in name for c in "/\\:"):
        return {"error": "a bare file name is required"}
    if mode not in ("binary", "ascii"):
        return {"error": "mode must be binary or ascii"}
    editor, error = _node_editor(surf_name)
    if error:
        return error
    path = lw_mcp_config.exchange_path(name)
    iomode = lwsdk.LWIO_BINARY if mode == "binary" else lwsdk.LWIO_ASCII
    fio = lwsdk.LWFileIOFuncs()
    if direction == "export":
        state = fio.openSave(path, iomode)
        if state is None:
            return {"error": "could not open %s for writing" % name}
        try:
            lwsdk.LWNodeEditorFuncs().save(editor, state)
        finally:
            fio.closeSave(state)
    else:
        if not os.path.isfile(path):
            return {"error": "no such file: %s" % name}
        if mode == "ascii":
            try:
                _load_graph_file(editor, path)
            except RuntimeError as exc:
                return {"error": str(exc)}
            return {"surface": surf_name, "file": name, "mode": mode,
                    "bytes": os.path.getsize(path)}
        state = fio.openLoad(path, iomode)
        if state is None:
            return {"error": "could not open %s for reading" % name}
        try:
            lwsdk.LWNodeEditorFuncs().load(editor, state)
        finally:
            fio.closeLoad(state)
    return {"surface": surf_name, "file": name, "mode": mode,
            "bytes": os.path.getsize(path)}


def _split_connections(text):
    """Split a saved ASCII node graph into (text before the
    "{ Connections" block, list of connection dicts). Parses strictly -
    the block must be nothing but repeated NodeName/InputName/
    InputNodeName/InputOutputName lines in that order - and raises on
    anything else rather than risk loading a mangled graph. A graph
    with no block at all has no connections."""
    lines = _graph_lines(text)
    try:
        start = lines.index("{ Connections")
    except ValueError:
        return text.rstrip("\n") + "\n", []
    try:
        end = lines.index("}", start)
    except ValueError:
        raise RuntimeError("unterminated { Connections } block")
    if any(line.strip() for line in lines[end + 1:]):
        raise RuntimeError("unexpected content after { Connections } block")
    body = [line.strip() for line in lines[start + 1:end] if line.strip()]
    if len(body) % len(_CONNECTION_KEYS):
        raise RuntimeError("unexpected { Connections } layout: %r" % body)
    connections = []
    for i in range(0, len(body), len(_CONNECTION_KEYS)):
        conn = {}
        for key, line in zip(_CONNECTION_KEYS, body[i:i + len(_CONNECTION_KEYS)]):
            m = re.match(r'^%s "([^"]*)"$' % key, line)
            if not m:
                raise RuntimeError("unexpected { Connections } line: %r" % line)
            conn[key] = m.group(1)
        connections.append(conn)
    return "\n".join(lines[:start]) + "\n", connections


def _join_connections(head, connections):
    if not connections:
        return head
    out = [head.rstrip("\n"), "{ Connections"]
    for conn in connections:
        for key in _CONNECTION_KEYS:
            out.append('  %s "%s"' % (key, conn[key]))
    out.append("}")
    return "\n".join(out) + "\n"


def _describe(connections):
    return ["%s.%s -> %s.%s" % (c["InputNodeName"], c["InputOutputName"],
                                c["NodeName"], c["InputName"]) for c in connections]


def _rewire_nodes(surf_name, to_node_name, input_name, from_node_name, output_name):
    """Node Editor wiring via save/load (PLAN.md "Node Editor writing",
    step 3). Wires from_node's output into to_node's input, replacing
    whatever fed that input before; with from_node_name None, only
    disconnects that input.

    LWNodeEditorFuncs.connect is NOT used: it made the connection but
    froze Layout's UI in all three live runs. Instead this saves the
    surface's whole graph as ASCII (LWFileIOFuncs.openSave +
    LWNodeEditorFuncs.save), rewrites its "{ Connections }" block -
    which names every wire by node/socket name - and loads it back
    (openLoad + load), which was confirmed live to replace the graph
    exactly and leave Layout responsive. It then saves once more and
    returns the connections LightWave actually reports, so the result
    is verified rather than assumed.

    Every name is checked against the live graph first (nodes via
    numberOfNodes/nodeByIndex, inputs via LWNodeInputFuncs, outputs via
    LWNodeOutputFuncs first/next), and an unknown one returns an error
    listing the valid choices - nothing is loaded. An open Surface
    Editor does not refresh after the load; close and reopen it."""
    names = [surf_name, to_node_name, input_name, from_node_name or "", output_name or ""]
    if any('"' in n or "\n" in n for n in names):
        return {"error": "names may not contain quotes or newlines"}
    editor, error = _node_editor(surf_name)
    if error:
        return error
    nef = lwsdk.LWNodeEditorFuncs()
    nf = lwsdk.LWNodeFuncs()

    to_node = _find_node(nef, nf, editor, to_node_name)
    if to_node is None:
        return {"error": "node not found: %s (available: %s)"
                         % (to_node_name, _node_names(nef, nf, editor))}
    inputs = _input_names(lwsdk.LWNodeInputFuncs(), to_node)
    if input_name not in inputs:
        return {"error": "input not found on %s: %s (available: %s)"
                         % (to_node_name, input_name, inputs)}

    new_conn = None
    if from_node_name is not None:
        from_node = _find_node(nef, nf, editor, from_node_name)
        if from_node is None:
            return {"error": "node not found: %s (available: %s)"
                             % (from_node_name, _node_names(nef, nf, editor))}
        outputs = _output_names(lwsdk.LWNodeOutputFuncs(), from_node)
        if not outputs:
            return {"error": "node has no outputs: %s" % from_node_name}
        output_name = output_name or outputs[0]
        if output_name not in outputs:
            return {"error": "output not found on %s: %s (available: %s)"
                             % (from_node_name, output_name, outputs)}
        new_conn = {"NodeName": to_node_name, "InputName": input_name,
                    "InputNodeName": from_node_name, "InputOutputName": output_name}

    path = lw_mcp_config.exchange_path(_REWIRE_SCRATCH)
    try:
        head, connections = _split_connections(_save_graph_text(editor, path))
        kept = [c for c in connections
                if not (c["NodeName"] == to_node_name and c["InputName"] == input_name)]
        if new_conn is None and len(kept) == len(connections):
            return {"error": "nothing connected to %s.%s" % (to_node_name, input_name),
                    "connections": _describe(connections)}
        if new_conn is not None:
            kept.append(new_conn)
        _write_graph(path, _join_connections(head, kept))
        _load_graph_file(editor, path)
        _, after = _split_connections(_save_graph_text(editor, path))
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)}
    finally:
        try:
            os.remove(path)
        except OSError:
            pass

    result = {"surface": surf_name, "before": _describe(connections),
              "connections": _describe(after)}
    if new_conn is not None:
        result["connected"] = new_conn in after
    else:
        result["disconnected"] = not any(
            c["NodeName"] == to_node_name and c["InputName"] == input_name for c in after)
    return result


_UNREMOVABLE_NODES = ("Surface", "Input", _LIGHT_ROOT)


def _node_block_span(lines, node_name):
    """(first, last) line indexes of one node's block in a saved ASCII
    graph's "{ Nodes }" section. A block runs from its '  Server
    "<type>"' line to the first line that is exactly '  }' (the Tag
    close - everything inside it, attribute data included, is indented
    deeper); the node is identified by its '    Name "<node_name>"' line
    at Tag level. Raises if the node isn't found exactly once."""
    nodes_start = lines.index("{ Nodes")
    nodes_end = lines.index("}", nodes_start)
    blocks = []
    i = nodes_start + 1
    while i < nodes_end:
        if lines[i].startswith('  Server "'):
            close = lines.index("  }", i)
            blocks.append((i, close))
            i = close + 1
        else:
            i += 1
    target = '    Name "%s"' % node_name
    matches = [(a, b) for a, b in blocks if target in lines[a:b + 1]]
    if len(matches) != 1:
        raise RuntimeError("expected one block for %s, found %d" % (node_name, len(matches)))
    return matches[0]


def _drop_node_block(text, node_name):
    """Remove one node's block from a saved ASCII graph."""
    lines = _graph_lines(text)
    a, b = _node_block_span(lines, node_name)
    return "\n".join(lines[:a] + lines[b + 1:]) + "\n"


def _coordinates_index(lines, node_name):
    """Index of a node's Tag-level '    Coordinates x y' line."""
    a, b = _node_block_span(lines, node_name)
    hits = [i for i in range(a, b + 1) if lines[i].startswith("    Coordinates ")]
    if len(hits) != 1:
        raise RuntimeError("expected one Coordinates line for %s, found %d"
                           % (node_name, len(hits)))
    return hits[0]


def _node_coordinates(text, node_name):
    lines = _graph_lines(text)
    return [int(v) for v in lines[_coordinates_index(lines, node_name)].split()[1:3]]


def _move_node(surf_name, node_name, x, y):
    """Node Editor writing - reposition a node in the Node Editor's
    graph view by rewriting its block's Coordinates line in the saved
    graph and loading it back (the same save/rewrite/load route as the
    other node tools; LWNodeEditorFuncs.setXY is not used). Purely
    cosmetic: placement has no effect on shading. Works on any node,
    including Surface and Input. Saves again afterwards and reports the
    coordinates LightWave actually has."""
    if '"' in node_name or "\n" in node_name or not node_name:
        return {"error": "invalid node name: %r" % node_name}
    editor, error = _node_editor(surf_name)
    if error:
        return error
    nef = lwsdk.LWNodeEditorFuncs()
    nf = lwsdk.LWNodeFuncs()
    if _find_node(nef, nf, editor, node_name) is None:
        return {"error": "node not found: %s (available: %s)"
                         % (node_name, _node_names(nef, nf, editor))}

    path = lw_mcp_config.exchange_path(_REWIRE_SCRATCH)
    try:
        lines = _graph_lines(_save_graph_text(editor, path))
        i = _coordinates_index(lines, node_name)
        before = [int(v) for v in lines[i].split()[1:3]]
        lines[i] = "    Coordinates %d %d" % (x, y)
        _write_graph(path, "\n".join(lines) + "\n")
        _load_graph_file(editor, path)
        after = _node_coordinates(_save_graph_text(editor, path), node_name)
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)}
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    return {"surface": surf_name, "node": node_name, "before": before,
            "coordinates": after, "moved": after == [x, y]}


def _remove_node(surf_name, node_name):
    """Node Editor writing - delete a node from a surface's node graph,
    along with every wire to or from it, via the same save/rewrite/load
    route as _add_node/_rewire_nodes (PLAN.md "Node Editor writing").
    LWNodeEditorFuncs.destroyNode is not used, in keeping with avoiding
    the node SDK's direct mutators (addNode poisoned graphs; connect
    froze Layout).

    Refuses "Surface" (the root output node) and "Input", which every
    surface has built in. Saves the graph again afterwards and confirms
    the node is gone."""
    if '"' in node_name or "\n" in node_name or not node_name:
        return {"error": "invalid node name: %r" % node_name}
    if node_name in _UNREMOVABLE_NODES:
        return {"error": "%s is built in and can't be removed" % node_name}
    editor, error = _node_editor(surf_name)
    if error:
        return error
    nef = lwsdk.LWNodeEditorFuncs()
    nf = lwsdk.LWNodeFuncs()
    if _find_node(nef, nf, editor, node_name) is None:
        return {"error": "node not found: %s (available: %s)"
                         % (node_name, _node_names(nef, nf, editor))}

    path = lw_mcp_config.exchange_path(_REWIRE_SCRATCH)
    try:
        head, connections = _split_connections(_save_graph_text(editor, path))
        kept = [c for c in connections
                if node_name not in (c["NodeName"], c["InputNodeName"])]
        _write_graph(path, _join_connections(_drop_node_block(head, node_name), kept))
        _load_graph_file(editor, path)
        _, after = _split_connections(_save_graph_text(editor, path))
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)}
    finally:
        try:
            os.remove(path)
        except OSError:
            pass

    nodes_after = _node_names(nef, nf, editor)
    return {
        "surface": surf_name,
        "removed": node_name not in nodes_after,
        "wires_removed": _describe([c for c in connections if c not in kept]),
        "nodes": nodes_after,
        "connections": _describe(after),
    }


_VALUE_SHAPES = {"vparam": 1, "vparam3": 3, "int": 1}


def _node_attrs(lines, node_name):
    """Parse every stored input value in one node's block of a saved
    ASCII graph. Each input is an '{ Attr' block: 'Name "<input>"',
    some 'Tag' lines (FORMAT gives the units: Percent is stored as a
    fraction, Color as 0-1 per channel, Distance in metres), then
    '{ Value' + a type line and the value itself in one of three shapes:

        "vparam"  / { Value / 1 / <x> / }        - one number
        "vparam3" / { Value / 3 / <x y z> / }    - three numbers
        "int"     / <n>                          - one whole number

    Returns one dict per input with the line index of its value, so
    _set_node_input can rewrite exactly that line. An input whose value
    doesn't match those shapes (an enveloped one, say) is reported with
    type "unsupported" and no value rather than guessed at."""
    a, b = _node_block_span(lines, node_name)
    attrs = []
    i = a
    while i <= b:
        if lines[i].strip() != "{ Attr":
            i += 1
            continue
        indent = len(lines[i]) - len(lines[i].lstrip())
        end = i + 1
        while not (lines[end].strip() == "}"
                   and len(lines[end]) - len(lines[end].lstrip()) == indent):
            end += 1
        body = [line.strip() for line in lines[i + 1:end]]
        m = re.match(r'^Name "([^"]*)"$', body[0]) if body else None
        attr = {"name": m.group(1) if m else None, "format": None,
                "type": "unsupported", "value": None, "line": None}
        for line in body:
            fm = re.match(r'^Tag "FORMAT" "([^"]*)"$', line)
            if fm:
                attr["format"] = fm.group(1)
        if "{ Value" in body:
            v = body.index("{ Value")
            kind = body[v + 1:v + 2]
            try:
                if kind == ['"int"']:
                    attr.update(type="int", value=[int(body[v + 2])], line=i + 1 + v + 2)
                elif kind in (['"vparam"'], ['"vparam3"']):
                    shape = kind[0].strip('"')
                    count = _VALUE_SHAPES[shape]
                    if (body[v + 2] == "{ Value" and body[v + 3] == str(count)
                            and body[v + 5] == "}"):
                        values = [float(x) for x in body[v + 4].split()]
                        if len(values) == count:
                            attr.update(type=shape, value=values, line=i + 1 + v + 4)
            except (IndexError, ValueError):
                pass
        if attr["name"] is not None:
            attrs.append(attr)
        i = end + 1
    return attrs


def _public_attr(attr):
    return {k: attr[k] for k in ("name", "format", "type", "value")}


def _get_node_values(surf_name, node_name):
    """Read every stored input value of one node - the values
    LWNodeInputFuncs.evaluate_* can't give outside a render - by saving
    the graph as ASCII and parsing the node's block (see _node_attrs).
    Read-only: nothing is loaded back."""
    editor, error = _node_editor(surf_name)
    if error:
        return error
    nef = lwsdk.LWNodeEditorFuncs()
    nf = lwsdk.LWNodeFuncs()
    if _find_node(nef, nf, editor, node_name) is None:
        return {"error": "node not found: %s (available: %s)"
                         % (node_name, _node_names(nef, nf, editor))}
    path = lw_mcp_config.exchange_path(_REWIRE_SCRATCH)
    try:
        lines = _graph_lines(_save_graph_text(editor, path))
        attrs = _node_attrs(lines, node_name)
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)}
    finally:
        try:
            os.remove(path)
        except OSError:
            pass
    inputs = [_public_attr(a) for a in attrs]
    result = {"surface": surf_name, "node": node_name, "inputs": inputs}
    envelopes = _node_envelopes(surf_name, node_name)
    if "error" in envelopes:
        result["envelope_check_error"] = envelopes["error"]
        return result
    for entry in inputs:
        found = _input_envelope(envelopes["channels"], entry["name"])
        entry["enveloped"] = bool(found)
        if found:
            entry["envelope"] = found
    return result


def _format_value(shape, values):
    if shape == "int":
        return str(int(values[0]))
    return " ".join("%.17g" % float(v) for v in values)


def _set_node_input(surf_name, node_name, input_name, values):
    """Set one stored input value on a node by rewriting that input's
    value line in the saved ASCII graph and loading it back - the same
    save/rewrite/load route as the other node tools. values is a list
    whose length must match the input's shape (1 for "vparam"/"int",
    3 for "vparam3"), in LightWave's internal units (see _node_attrs).
    Re-saves afterwards and reports the value LightWave actually holds,
    plus a warning when a wire feeds the input (the wire then decides
    the input, not this value)."""
    editor, error = _node_editor(surf_name)
    if error:
        return error
    nef = lwsdk.LWNodeEditorFuncs()
    nf = lwsdk.LWNodeFuncs()
    if _find_node(nef, nf, editor, node_name) is None:
        return {"error": "node not found: %s (available: %s)"
                         % (node_name, _node_names(nef, nf, editor))}

    envelopes = _node_envelopes(surf_name, node_name)
    if "error" in envelopes:
        return envelopes
    found = _input_envelope(envelopes["channels"], input_name)
    if found:
        return {"error": "%s is animated (it has an envelope), so its stored value "
                         "is overridden - not changed. Its keys: %s"
                         % (input_name, found)}

    path = lw_mcp_config.exchange_path(_REWIRE_SCRATCH)
    try:
        text = _save_graph_text(editor, path)
        lines = _graph_lines(text)
        attrs = _node_attrs(lines, node_name)
        matches = [a for a in attrs if a["name"] == input_name]
        if len(matches) != 1:
            return {"error": "no stored value for input %s on %s (inputs with values: %s)"
                             % (input_name, node_name, [a["name"] for a in attrs])}
        attr = matches[0]
        if attr["line"] is None:
            return {"error": "input %s has a value shape this tool doesn't handle "
                             "(enveloped?) - not changed" % input_name}
        if len(values) != _VALUE_SHAPES[attr["type"]]:
            return {"error": "%s takes %d number(s) (%s, format %s), got %d"
                             % (input_name, _VALUE_SHAPES[attr["type"]], attr["type"],
                                attr["format"], len(values))}
        if attr["type"] == "int" and float(values[0]) != int(values[0]):
            return {"error": "%s takes a whole number" % input_name}
        before = attr["value"]
        old_line = lines[attr["line"]]
        indent = old_line[:len(old_line) - len(old_line.lstrip())]
        lines[attr["line"]] = indent + _format_value(attr["type"], values)
        _write_graph(path, "\n".join(lines) + "\n")
        _load_graph_file(editor, path)
        after_text = _save_graph_text(editor, path)
        after = [a for a in _node_attrs(_graph_lines(after_text), node_name)
                 if a["name"] == input_name][0]
        _, connections = _split_connections(after_text)
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)}
    finally:
        try:
            os.remove(path)
        except OSError:
            pass

    result = {"surface": surf_name, "node": node_name, "input": input_name,
              "format": attr["format"], "before": before, "value": after["value"],
              "set": after["value"] is not None and all(
                  abs(x - float(y)) < 1e-9 for x, y in zip(after["value"], values))}
    wired = [c for c in connections
             if c["NodeName"] == node_name and c["InputName"] == input_name]
    if wired:
        result["warning"] = ("a wire feeds this input (%s), so it overrides this value"
                             % _describe(wired)[0])
    return result


def _resolve_name(ii, item_id):
    """None for LWITEM_NULL (no relationship set), otherwise the item's
    name. Isolated so a bad/unexpected ID degrades to None instead of
    raising and killing the whole hierarchy query."""
    try:
        if item_id is None or item_id == lwsdk.LWITEM_NULL:
            return None
        return ii.name(item_id)
    except Exception:
        return None


_MAX_BONES_PER_OBJECT = 200


def _get_bones(ii, object_id):
    """Walk the bone chain within one object via LWItemInfo.first(
    LWI_BONE, object)/next() - confirmed live via a temporary probe
    tool (removed once this shipped) before this loop was written:
    LWI_BONE exists, and a single first()/next() call pair completed
    safely against a real 2-bone chain with no crash, unlike the
    LWChannelInfo/nextGroup path (see PLAN.md) this project has
    previously confirmed crashes Layout outright with no Python
    exception. Capped at
    _MAX_BONES_PER_OBJECT as a safety margin against a hypothetical
    malformed/circular chain hanging the loop - far more than any real
    scene should ever have, so it should never actually bind in
    practice. Each bone reports the same parent/target/goal/pole shape
    as every other item here, plus which bone (if any, within the same
    object) it's parented to - a bone's own parent() can point outside
    the chain (e.g. to the host object) so that's resolved by name
    like everything else, not assumed to be another bone.

    ROADMAP2.md item 7: also reports each bone's own numeric "id" (via
    lwsdk.itemid_to_str(), the same conversion _get_item_id uses) -
    added because bones have no other way to get a numeric ID from this
    connector. Confirmed live via Cmd History that manually clicking a
    bone in the Scene Editor logs "SelectItem 40000000" - bones live in
    their own ID range, distinct from Object/Light/Camera's
    10000000/20000000/30000000. server.py's _resolve_item_id passes a
    purely numeric `item` string straight through so this ID can be fed
    directly into lw_set_ik_options/lw_toggle_ik_flag/lw_set_goal/etc."""
    bones = []
    bone_id = ii.first(lwsdk.LWI_BONE, object_id)
    count = 0
    while bone_id != lwsdk.LWITEM_NULL and count < _MAX_BONES_PER_OBJECT:
        entry = {
            "name": ii.name(bone_id),
            "type": "BONE",
            "id": lwsdk.itemid_to_str(bone_id),
            "parent": _resolve_name(ii, ii.parent(bone_id)),
        }
        for key, getter in (("target", ii.target), ("goal", ii.goal), ("pole", ii.pole)):
            try:
                entry[key] = _resolve_name(ii, getter(bone_id))
            except Exception:
                pass
        bones.append(entry)
        bone_id = ii.next(bone_id)
        count += 1
    return bones


def _get_hierarchy():
    """Parent/child and IK (target/goal/pole) relationships for every
    object/light/camera, plus bone chains within each object. Uses
    LWItemInfo.parent()/target()/goal()/pole() - confirmed via NewTek's
    official Python SDK docs (fetched live from static.lightwave3d.com/
    sdk/2015/python/globaliteminfo.html, since none ship with this
    install; this is the same LWItemInfo class already proven safe here
    for _get_transform's param() calls, NOT the LWChannelInfo path that
    crashed Layout - see PLAN.md). parent() returns an item ID or
    LWITEM_NULL, so each relationship is resolved to a name via a
    second LWItemInfo call rather than returned as a raw ID, matching
    how every other query in this file reports items.

    Bone chain traversal (see _get_bones) confirmed live against a real
    2-bone chain on a Null (BoneTestObject/Bone1/Bone2) - bones can be
    added directly to a Null via AddBone/AddChildBone, no real mesh
    geometry required, which made this far cheaper to verify than
    expected."""
    ii = lwsdk.LWItemInfo()
    items = []
    for label, item_type in (
        ("OBJECT", lwsdk.LWI_OBJECT),
        ("LIGHT", lwsdk.LWI_LIGHT),
        ("CAMERA", lwsdk.LWI_CAMERA),
    ):
        it = ii.first(item_type, lwsdk.LWITEM_NULL)
        while it != lwsdk.LWITEM_NULL:
            entry = {
                "name": ii.name(it),
                "type": label,
                "id": lwsdk.itemid_to_str(it),
                "parent": _resolve_name(ii, ii.parent(it)),
            }
            for key, getter in (("target", ii.target), ("goal", ii.goal), ("pole", ii.pole)):
                try:
                    entry[key] = _resolve_name(ii, getter(it))
                except Exception:
                    pass
            if label == "OBJECT":
                bones = _get_bones(ii, it)
                if bones:
                    entry["bones"] = bones
            items.append(entry)
            it = ii.next(it)
    return {"items": items}


def _get_item_id(name):
    """Resolve an item's name to the plain numeric ID string LightWave's
    native item-reference commands (ParentItem, TargetItem, GoalItem,
    PoleItem) actually expect on the Command Port - confirmed via Cmd
    History showing real UI-driven actions log as e.g. "ParentItem
    10000000", never a name. SelectItem is the odd one out: its command
    handler resolves names internally (confirmed working via lw_name
    string args throughout this project), but ParentItem/TargetItem do
    not - passing a name silently coerces to argument 0 (a no-op), with
    no error and no dialog. lwsdk.itemid_to_str() (a module-level
    helper, found by grepping an old _introspect() diagnostic dump for
    "itemid" - sitting unused in lwsdk.dir() since long before this was
    identified as the actual root cause) converts the opaque NodeID
    handle _find_item() already returns into exactly that numeric string
    form. See PLAN.md 'ParentItem argument format' for the Cmd History
    evidence. A bone's answer also has `bone_of`, its object."""
    item = _find_item(name)
    if item is None:
        bone, owner = _find_bone(name)
        if bone is None:
            return {"error": "item not found: %s" % name}
        return {"name": lwsdk.LWItemInfo().name(bone), "id": lwsdk.itemid_to_str(bone),
                "bone_of": owner}
    return {"name": _item_name(item), "id": lwsdk.itemid_to_str(item)}


def _get_render_status():
    """Reads the status file written by lw_mcp_render_monitor.py's
    IFrameBuffer.open()/close() callbacks (ROADMAP.md item 6). Separate
    plug-in/file from this one because Frame Buffer is a different
    LightWave plug-in architecture (Render Display server) than Master
    (LWComRing) - this query just surfaces its output over the read
    path already proven here, rather than requiring a second polling
    mechanism on the client side."""
    if not os.path.exists(RENDER_STATUS_PATH):
        return {
            "rendering": None,
            "note": "no render has been triggered yet this session, or "
                    "lw_mcp_render_monitor.py isn't set as the active Render "
                    "Display (Render Globals > Render Display tab) - see "
                    "lw_mcp_render_monitor.py's docstring",
        }
    try:
        with open(RENDER_STATUS_PATH) as f:
            return json.load(f)
    except (ValueError, OSError) as exc:
        return {"error": str(exc)}


def _probe_surf_constants():
    names = [n for n in dir(lwsdk) if n.startswith("SURF_")]
    return sorted(names)


def _probe_node_write_sigs():
    """DIAGNOSTIC, temporary: step 2 of the Node Editor writing
    investigation. Calls each write-candidate method found by
    _probe_node_write with zero arguments and captures the resulting
    Python TypeError message - the same safe signature-discovery
    technique already used for LWNodeInputFuncs.evaluate_scalar/
    evaluate_vector in the read-side investigation (a bad argument
    count fails in Python before any native LightWave call happens, so
    this cannot touch scene state)."""
    candidates = {
        "LWNodeEditorFuncs": ["addNode", "connect", "destroyNode", "setXY", "reset"],
        "LWNodeFuncs": ["setNodeColor", "setNodeColor3", "setNodePreviewType"],
        "LWNodeInputFuncs": ["create", "createCustom", "destroy", "disconnect", "connectedOutput"],
        "LWNodeOutputFuncs": ["create", "createCustom", "destroy", "setValue"],
    }
    result = {}
    for cls_name, method_names in candidates.items():
        cls = getattr(lwsdk, cls_name)
        instance = cls()
        cls_result = {}
        for method_name in method_names:
            method = getattr(instance, method_name)
            try:
                method()
                cls_result[method_name] = {"called_with_zero_args": "no error raised"}
            except TypeError as exc:
                cls_result[method_name] = {"type_error": str(exc)}
            except Exception as exc:  # noqa: BLE001
                cls_result[method_name] = {"other_error": str(exc)}
        result[cls_name] = cls_result
    return result













def _probe_node_write():
    """DIAGNOSTIC, temporary: safe dir() scan (zero risk - Python
    introspection on freshly-constructed objects, nothing live touched)
    of the node-related SDK classes already found during ROADMAP3.md
    item 2's read-side investigation, filtered for write-suggestive
    method names. Step 1 of a future Node Editor writing investigation -
    following the exact same staged, dir()-first discipline that
    investigation already used."""
    write_keywords = (
        "add", "create", "new", "insert", "remove", "delete", "destroy",
        "connect", "disconnect", "link", "unlink", "wire", "clone",
        "set", "assign", "attach", "detach",
    )
    classes = [
        "LWNodeFuncs", "LWNodeEditorFuncs", "LWNodeInputFuncs",
        "LWNodeOutputFuncs", "LWNodeUtilityFuncs", "LWNodeDrawFuncs",
        "LWNodeMenuFuncs",
    ]
    result = {}
    for cls_name in classes:
        cls = getattr(lwsdk, cls_name, None)
        if cls is None:
            result[cls_name] = {"error": "class not found"}
            continue
        try:
            instance = cls()
            names = dir(instance)
        except Exception as exc:  # noqa: BLE001
            result[cls_name] = {"error": str(exc)}
            continue
        matches = sorted(
            n for n in names
            if not n.startswith("_")
            and any(kw in n.lower() for kw in write_keywords)
        )
        result[cls_name] = matches
    return result


def _get_scene_info():
    scene = lwsdk.LWSceneInfo()
    iteminfo = lwsdk.LWItemInfo()

    items = []
    for item_type in (lwsdk.LWI_OBJECT, lwsdk.LWI_LIGHT, lwsdk.LWI_CAMERA):
        item = iteminfo.first(item_type, lwsdk.LWITEM_NULL)
        while item != lwsdk.LWITEM_NULL:
            items.append(iteminfo.name(item))
            item = iteminfo.next(item)

    return {
        "scene_name": scene.name,
        "filename": scene.filename,
        "items": items,
    }


def _introspect():
    """Diagnostic: find real lwsdk class/method names for extending the
    read path (item transform, selection, surface, camera/light info).
    Temporary - not part of the permanent tool surface."""
    interesting_substrings = [
        "Channel", "Surface", "Camera", "Light", "Item", "Select",
        "State", "Transform", "Scene", "Bound",
    ]
    names = dir(lwsdk)
    matches = sorted(set(
        n for n in names
        if any(s.lower() in n.lower() for s in interesting_substrings)
    ))

    probes = {}
    for expr in [
        "lwsdk.LWItemInfo()",
        "lwsdk.LWSceneInfo()",
        "lwsdk.LWChannelInfo()",
        "lwsdk.LWStateQueryFuncs()",
        "lwsdk.LWSurfaceFuncs()",
        "lwsdk.LWCameraInfo()",
        "lwsdk.LWLightInfo()",
        "lwsdk.LWObjectInfo()",
        "lwsdk.LWObjectFuncs()",
    ]:
        try:
            obj = eval(expr)
            probes[expr] = [m for m in dir(obj) if not m.startswith("_")]
        except Exception as exc:  # noqa: BLE001
            probes[expr] = "FAILED: %s" % exc

    return {"matches": matches, "probes": probes}


def _get_current_time():
    """Exposes _current_time()'s fix directly - useful on its own to
    confirm what time an lw_get_camera_info/lw_get_light_info/
    lw_get_transform call will evaluate at, without needing an
    animated item to notice a difference. frame is derived from
    time/framesPerSecond via LWSceneInfo (already proven safe
    elsewhere in this file) since LWTimeInfo only exposes seconds."""
    t = _current_time()
    fps = lwsdk.LWSceneInfo().framesPerSecond
    return {"time": t, "frame": t * fps if fps else None}


def _handle_query(text):
    _write_response(_answer(text))


def _answer(text):
    parts = text.split(None, 1)
    command = parts[0] if parts else "ping"
    arg = parts[1].strip() if len(parts) > 1 else ""

    try:
        if command == "ping":
            payload = {"result": "pong"}
        elif command == "graph_ready":
            payload = {"result": True}      # LW_MCP_Graph is loaded with this file
        elif command == "get_scene_info":
            payload = {"result": _get_scene_info()}
        elif command == "introspect":
            payload = {"result": _introspect()}
        elif command == "get_selection":
            payload = {"result": _get_selection()}
        elif command == "get_color_space":
            payload = {"result": _get_color_space()}
        elif command == "get_scene_timing":
            payload = {"result": _get_scene_timing()}
        elif command == "set_render_output":
            payload = {"result": _set_render_output(arg)}
        elif command == "get_render_outputs":
            payload = {"result": _get_render_outputs()}
        elif command == "set_node_key":
            parts_sk = arg.split("|")
            payload = {"result": _set_node_key(parts_sk[0] or "CONNECTOR", parts_sk[1],
                                               parts_sk[2], float(parts_sk[3]),
                                               float(parts_sk[4]))}
        elif command == "delete_node_key":
            parts_dk = arg.split("|")
            payload = {"result": _delete_node_key(parts_dk[0] or "CONNECTOR", parts_dk[1],
                                                  parts_dk[2], float(parts_dk[3]))}
        elif command == "get_particles":
            parts_gp = arg.split("|")
            payload = {"result": _get_particles(parts_gp[0], int(parts_gp[1]))}
        elif command == "get_item_state":
            payload = {"result": _get_item_state(arg)}
        elif command == "set_envelope_key":
            parts_ek = arg.split("|")
            payload = {"result": _set_envelope_key(parts_ek[0], parts_ek[1],
                                                   float(parts_ek[2]), float(parts_ek[3]),
                                                   parts_ek[4])}
        elif command == "delete_envelope_key":
            parts_de = arg.split("|")
            payload = {"result": _delete_envelope_key(parts_de[0], parts_de[1],
                                                      float(parts_de[2]))}
        elif command == "get_content_directories":
            payload = {"result": _get_content_directories()}
        elif command == "get_bone_mode":
            payload = {"result": _get_bone_mode(arg)}
        elif command == "get_item_servers":
            payload = {"result": _get_item_servers(arg or "")}
        elif command == "list_plugins":
            payload = {"result": _list_plugins(arg or "")}
        elif command == "get_motion_options":
            payload = {"result": _get_motion_options(arg)}
        elif command == "get_bones_info":
            payload = {"result": _get_bones_info(arg)}
        elif command == "get_images":
            payload = {"result": _get_images()}
        elif command == "get_compositing":
            payload = {"result": _get_compositing()}
        elif command == "remove_image":
            payload = {"result": _remove_image(arg)}
        elif command == "get_camera_properties":
            payload = {"result": _get_camera_properties(arg or "Camera")}
        elif command == "get_light_properties":
            payload = {"result": _get_light_properties(arg)}
        elif command == "get_object_properties":
            payload = {"result": _get_object_properties(arg)}
        elif command == "get_object_gi":
            payload = {"result": _get_object_gi(arg)}
        elif command == "get_fog":
            payload = {"result": _get_fog()}
        elif command == "get_render_globals":
            payload = {"result": _get_render_globals()}
        elif command == "get_render_options":
            payload = {"result": _get_render_options()}
        elif command == "get_antialiasing":
            payload = {"result": _get_antialiasing(arg or "Camera")}
        elif command == "get_camera_info":
            payload = {"result": _get_camera_info(arg or "Camera")}
        elif command == "get_light_info":
            payload = {"result": _get_light_info(arg or "Light")}
        elif command == "get_transform":
            payload = {"result": _get_transform(arg or "TransformTest")}
        elif command == "get_placement":
            payload = {"result": _get_placement(arg)}
        elif command == "get_path":
            path_item, _, path_frames = arg.partition("|")
            payload = {"result": _get_path(path_item, [float(f) for f in path_frames.split(",")])}
        elif command == "get_surface_info":
            payload = {"result": _get_surface_info(arg)}
        elif command == "probe_channels":
            payload = {"result": _probe_channels(arg or "TransformTest")}
        elif command == "get_channels":
            payload = {"result": _get_channels(arg or "TransformTest")}
        elif command == "get_surface_nodes":
            payload = {"result": _get_surface_nodes(arg or "CONNECTOR")}
        elif command == "get_node_inputs":
            surf_arg, _, node_arg = arg.partition("|")
            payload = {"result": _get_node_inputs(surf_arg or "CONNECTOR", node_arg or "Principled BSDF (1)")}
        elif command == "get_node_channel":
            parts_gnc = arg.split("|")
            surf_a = parts_gnc[0] if len(parts_gnc) > 0 and parts_gnc[0] else "CONNECTOR"
            node_a = parts_gnc[1] if len(parts_gnc) > 1 and parts_gnc[1] else "Principled BSDF (1)"
            chan_a = parts_gnc[2] if len(parts_gnc) > 2 and parts_gnc[2] else "Roughness"
            payload = {"result": _get_node_channel(surf_a, node_a, chan_a)}
        elif command == "add_node":
            parts_an = (arg.split("|") + [""] * 4)[:4]
            payload = {"result": _add_node(parts_an[0] or "CONNECTOR",
                                           parts_an[1] or "Principled BSDF",
                                           int(parts_an[2] or 0), int(parts_an[3] or 0))}
        elif command == "get_node_values":
            surf_gv, _, node_gv = arg.partition("|")
            payload = {"result": _get_node_values(surf_gv or "CONNECTOR", node_gv)}
        elif command in ("export_node_graph", "import_node_graph"):
            parts_ng = (arg.split("|") + [""] * 3)[:3]
            payload = {"result": _transfer_node_graph(parts_ng[0] or "CONNECTOR", parts_ng[1],
                                                      parts_ng[2] or "binary",
                                                      command.split("_")[0])}
        elif command == "set_node_input":
            parts_si = arg.split("|", 3)
            if len(parts_si) != 4:
                payload = {"error": "set_node_input needs surface|node|input|values"}
            else:
                values_si = json.loads(parts_si[3])
                if not isinstance(values_si, list):
                    values_si = [values_si]
                payload = {"result": _set_node_input(parts_si[0] or "CONNECTOR", parts_si[1],
                                                     parts_si[2], values_si)}
        elif command == "move_node":
            parts_mn = (arg.split("|") + [""] * 4)[:4]
            payload = {"result": _move_node(parts_mn[0] or "CONNECTOR", parts_mn[1],
                                            int(parts_mn[2] or 0), int(parts_mn[3] or 0))}
        elif command == "connect_nodes":
            parts_cn = (arg.split("|") + [""] * 5)[:5]
            payload = {"result": _rewire_nodes(parts_cn[0] or "CONNECTOR",
                                               parts_cn[2] or "Surface",
                                               parts_cn[3] or "Material",
                                               parts_cn[1] or "Principled BSDF (1)",
                                               parts_cn[4])}
        elif command == "disconnect_nodes":
            parts_dn = (arg.split("|") + [""] * 3)[:3]
            payload = {"result": _rewire_nodes(parts_dn[0] or "CONNECTOR",
                                               parts_dn[1] or "Surface",
                                               parts_dn[2] or "Material",
                                               None, None)}
        elif command == "remove_node":
            surf_rn, _, node_rn = arg.partition("|")
            payload = {"result": _remove_node(surf_rn or "CONNECTOR", node_rn)}
        elif command == "probe_surf":
            payload = {"result": _probe_surf_constants()}
        elif command == "probe_node_write":
            payload = {"result": _probe_node_write()}
        elif command == "probe_node_write_sigs":
            payload = {"result": _probe_node_write_sigs()}
        elif command == "get_render_status":
            payload = {"result": _get_render_status()}
        elif command == "get_hierarchy":
            payload = {"result": _get_hierarchy()}
        elif command == "get_item_id":
            payload = {"result": _get_item_id(arg)}
        elif command == "get_current_time":
            payload = {"result": _get_current_time()}
        else:
            payload = {"error": "unknown command: %s" % command}
    except Exception as exc:  # noqa: BLE001
        payload = {"error": str(exc)}
    return payload


# Commands that change a surface. They run in the generic plug-in below, not in the ring.
# All but set_smoothing load a node graph.
_GRAPH_COMMANDS = ("set_smoothing", "add_node", "connect_nodes", "disconnect_nodes", "remove_node",
                   "move_node", "set_node_input", "import_node_graph")


def _announce_change(surf_name):
    """Tell LightWave a surface changed, by setting its Sidedness to what it is.
    Loading a graph frees the surface's pictures without saying so, and a textured
    viewport goes on drawing them: a wrong picture at first, a crash soon after
    (PLAN.md "Crashes after loading a node graph"). Never call this from the ring:
    setFlt, which announces the same way, crashed Layout from there."""
    kind, surf, error = _graph_owner(surf_name)
    if error is None and kind == "surface":
        sf = lwsdk.LWSurfaceFuncs()
        sf.setInt(surf, lwsdk.SURF_SIDE, sf.getInt(surf, lwsdk.SURF_SIDE))


def _set_smoothing(arg):
    """arg is "<surface>|<radians>". Never call this from the ring: setFlt crashes
    Layout from there, so _answer doesn't know the command."""
    name, angle = arg.rsplit("|", 1)
    sf = lwsdk.LWSurfaceFuncs()
    found = sf.byName(name, None)
    if not found:
        return {"error": "surface not found: %s" % name}
    sf.setFlt(found[0], lwsdk.SURF_SMAN, float(angle))
    return {"result": {"surface": name, "smoothing": sf.getFlt(found[0], lwsdk.SURF_SMAN)}}


def _change_graph():
    """Run the command server.py left in GRAPH_REQUEST_PATH and announce the change
    before anything can redraw."""
    try:
        with open(GRAPH_REQUEST_PATH) as f:
            request = json.load(f)
        os.remove(GRAPH_REQUEST_PATH)
        command, arg = str(request["command"]), request["arg"]
        if not isinstance(arg, str):        # LightWave's Python 2 reads it as unicode
            arg = arg.encode("utf-8")
        if command not in _GRAPH_COMMANDS:
            return {"error": "not a graph command: %s" % command}
        if command == "set_smoothing":
            return _set_smoothing(arg)
        try:
            return _answer(command + " " + arg)
        finally:
            _announce_change(arg.split("|")[0] or "CONNECTOR")
    except Exception as exc:  # noqa: BLE001
        return {"error": str(exc)}


class mcp_graph_generic(lwsdk.IGeneric):
    def __init__(self, context):
        super(mcp_graph_generic, self).__init__()

    def process(self, ga):
        _write_response(_change_graph())
        return lwsdk.AFUNC_OK


class mcp_ring_master_v4(lwsdk.IMaster):
    def __init__(self, context):
        super(mcp_ring_master_v4, self).__init__()
        self._comring = lwsdk.LWComRing()
        _log("mcp_ring_master_v4 instantiated")

    # LWInstanceFuncs ---------------------------------------------------
    def inst_copy(self, source):
        return None

    def inst_descln(self):
        return "Claude MCP Command Port Ring listener"

    def inst_acquire(self):
        self._comring.ringAttach(lwsdk.LW_PORT_COMMAND_PORT, self, self.ring_event)
        _log("ringAttach called")

    def inst_release(self):
        self._comring.ringDetach(lwsdk.LW_PORT_COMMAND_PORT, self)
        _log("ringDetach called")

    # ComRing -------------------------------------------------------------
    def ring_event(self, client_data, port_data, event_code, event_data):
        if event_code != 0:
            return
        data = self._comring.decodeData(('s:256',), event_data)
        if not data:
            _log("ring_event: decodeData failed")
            return
        raw = data[0]
        _log("ring_event: raw=%r" % (raw,))
        m = _TOPIC_RE.match(raw)
        if not m:
            return
        topic, rest = m.group(1), m.group(2)
        if topic != TOPIC:
            return
        _handle_query(rest.strip())

    # LWMaster ------------------------------------------------------------
    def flags(self):
        return lwsdk.LWMAST_LAYOUT

    def event(self, ma):
        return 0.0


ServerTagInfo = [
    ("LW MCP Ring4", lwsdk.SRVTAG_USERNAME | lwsdk.LANGID_USENGLISH),
]

ServerRecord = {
    lwsdk.MasterFactory("LW_MCP_Ring4", mcp_ring_master_v4): ServerTagInfo,
    lwsdk.GenericFactory("LW_MCP_Graph", mcp_graph_generic): [
        ("LW MCP Graph (used by server.py)", lwsdk.SRVTAG_USERNAME | lwsdk.LANGID_USENGLISH),
    ],
}
