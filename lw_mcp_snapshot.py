"""Helpers for lw_snapshot and lw_preview_animation (PLAN.md "Snapshot",
"Animated preview"): find LightWave's command line renderer, rewrite a saved
copy of the scene so that rendering it writes small pictures and nothing else,
and build the page that plays them. No LightWave command is sent from here."""
import base64
import glob
import html
import json
import ntpath
import os
import re
import shutil
import struct

import lw_mcp_config

# LoadObjectLayer <layer> <item id> <path>
OBJECT_LINE = re.compile(r"^(LoadObjectLayer\s+\d+\s+([0-9A-Fa-f]{8})\s+)(.+?)\s*$")
# Any object, a null as well: <word> ... <item id> ...
_ITEM_LINE = re.compile(r"^(?:LoadObjectLayer\s+\d+|AddNullObject)\s+([0-9A-Fa-f]{8})\b")
# Buffer flags (lwbufferset.h)
_RENDER = 0x01
_SAVE = 0x02
_CUSTOM_NAME = 0x04
_PREF_OUTPUT = 0x08


def layout_exe():
    """The full path of the running Layout.exe, or None."""
    if os.name != "nt":
        return None
    import ctypes
    from ctypes import wintypes
    psapi, kernel32 = ctypes.WinDLL("psapi"), ctypes.WinDLL("kernel32")
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.OpenProcess.argtypes = (wintypes.DWORD, wintypes.BOOL, wintypes.DWORD)
    kernel32.CloseHandle.argtypes = (wintypes.HANDLE,)
    kernel32.QueryFullProcessImageNameW.argtypes = (
        wintypes.HANDLE, wintypes.DWORD, wintypes.LPWSTR, ctypes.POINTER(wintypes.DWORD))
    pids = (wintypes.DWORD * 8192)()
    needed = wintypes.DWORD()
    if not psapi.EnumProcesses(pids, ctypes.sizeof(pids), ctypes.byref(needed)):
        return None
    for pid in pids[:needed.value // ctypes.sizeof(wintypes.DWORD)]:
        handle = kernel32.OpenProcess(0x1000, False, pid)   # query limited information
        if not handle:
            continue
        try:
            name = ctypes.create_unicode_buffer(32768)
            size = wintypes.DWORD(len(name))
            if (kernel32.QueryFullProcessImageNameW(handle, 0, name, ctypes.byref(size))
                    and ntpath.basename(name.value).lower() == "layout.exe"):
                return name.value
        finally:
            kernel32.CloseHandle(handle)
    return None


def find_renderer():
    """((lwsn.exe, main config, plug-in configs), None) or (None, reason).

    lwsn.exe is taken from beside the running Layout and the configuration from
    the matching version's folder under the user's .NewTek. LW_MCP_LWSN and
    LW_MCP_LWSN_CONFIG (the main .CFG file) override them."""
    settings = lw_mcp_config.load()
    renderer = os.path.expanduser(os.path.expandvars(settings["LW_MCP_LWSN"]))
    if not renderer:
        layout = layout_exe()
        if not layout:
            return None, "Layout.exe isn't running on this machine (or set LW_MCP_LWSN)"
        renderer = os.path.join(os.path.dirname(layout), "lwsn.exe")
    if not os.path.isfile(renderer):
        return None, "no command line renderer at %s (set LW_MCP_LWSN)" % renderer
    config = os.path.expanduser(os.path.expandvars(settings["LW_MCP_LWSN_CONFIG"]))
    if not config:
        install = os.path.basename(os.path.dirname(os.path.dirname(renderer)))
        version = install.rpartition("_")[2]     # LightWave_2019.1.5
        config = os.path.join(os.path.expanduser("~"), ".NewTek", "LightWave", version,
                              "LW%s-64.CFG" % version)
    if not os.path.isfile(config):
        return None, "no LightWave configuration at %s (set LW_MCP_LWSN_CONFIG)" % config
    plugins = glob.glob(os.path.join(glob.escape(os.path.dirname(config)), "LWEXT*.CFG"))
    return (renderer, config, plugins), None


def copy_config(config, plugin_configs, folder, out_dir):
    """Copy the configuration to `folder` and return the main file's copy, which has
    `out_dir` as its output folder. A scene without an output of its own is saved to
    that folder, and the user's has their renders, under the same names."""
    for path in plugin_configs:
        shutil.copy(path, folder)
    target = os.path.join(folder, os.path.basename(config))
    with open(config, "rb") as handle:
        kept = [line for line in handle.read().splitlines(keepends=True)
                if not line.startswith(b"OutputDirectory")]
    line = b"OutputDirectory " + os.path.abspath(out_dir).encode("utf-8") + b"\r\n"
    with open(target, "wb") as handle:
        handle.write(b"".join(kept[:1] + [line] + kept[1:]))
    return target


def object_files(text):
    """[(item id, path)] for the first item loaded from each object file."""
    found = {}
    for line in text.splitlines():
        match = OBJECT_LINE.match(line)
        if match:
            found.setdefault(match.group(3), match.group(2))
    return [(item_id, path) for path, item_id in found.items()]


def numbered(names):
    """The names Layout shows for items of one kind, given the plain names in scene
    order: items that share one are "Light (1)", "Light (2)"... while the scene file
    says "Light" for each."""
    seen, shown = {}, []
    for name in names:
        seen[name] = seen.get(name, 0) + 1
        shown.append("%s (%d)" % (name, seen[name]) if names.count(name) > 1 else name)
    return shown


def _cameras(lines):
    """One {name, size line, width, height, multiplier line} per camera, in the
    order CurrentCamera counts them. The names are the ones Layout shows."""
    cameras = []
    for number, line in enumerate(lines):
        word, _, rest = line.partition(" ")
        if word == "AddCamera":
            cameras.append({"name": "Camera"})
        elif not cameras:
            continue
        elif word == "CameraName":
            cameras[-1]["name"] = rest
        elif word == "FrameSize":
            width, height = rest.split()[:2]
            cameras[-1].update(size_line=number, width=int(width), height=int(height))
        elif word == "ResolutionMultiplier":
            cameras[-1]["multiplier_line"] = number
    for entry, name in zip(cameras, numbered([entry["name"] for entry in cameras])):
        entry["name"] = name
    return cameras


def _redirect_buffers(lines, out_dir):
    """In the BufferList, save Final_Render as out_dir/snap_###.png and turn
    saving off for every other buffer. Returns False without a Final_Render."""
    found = False
    for number, line in enumerate(lines):
        if line.strip() != "{ List" or number + 7 >= len(lines):
            continue
        values = [value.strip() for value in lines[number + 1:number + 8]]
        if not values[6].isdigit():
            continue
        indent = lines[number + 7][:len(lines[number + 7]) - len(lines[number + 7].lstrip())]
        flags = int(values[6])
        lines[number + 5] = indent + '"%s"' % out_dir     # no buffer keeps a path of yours
        if values[0] == '"Final_Render"':
            found = True
            lines[number + 3] = indent + '"LW_PNG24(.png)"'
            lines[number + 6] = indent + '"snap_%###%"'
            flags = (flags | _RENDER | _SAVE) & ~(_CUSTOM_NAME | _PREF_OUTPUT)
        else:
            flags &= ~_SAVE
        lines[number + 7] = indent + str(flags)
    return found


_DRAFT_SAMPLES = {"MinimumSamples": 1, "MaximumSamples": 4}


def draft(text):
    """The scene without radiosity and with few samples, for a quick look."""
    def fewer(match):
        return "%s %d" % (match.group(1), min(int(match.group(2)), _DRAFT_SAMPLES[match.group(1)]))
    text = re.sub(r"(?m)^(MinimumSamples|MaximumSamples) (\d+)", fewer, text)
    return re.sub(r"(?m)^(RadiosityEnable\d*|EnableRadiosity) 1\b", r"\1 0", text)


def edit_scene(text, out_dir, width, camera=None, objects=None, only=None, height=None):
    """(new text, info, None) or (None, None, reason).

    `out_dir` receives the picture and every other file the render writes.
    `width` sets the picture's width, keeping each camera's shape unless `height`
    is given too. `camera`
    renders through that camera instead of the current one. `objects` maps an
    object path in the scene to the file to load in its place. `only` is the ids
    of the objects to draw; the others are made inactive, so they still carry
    what is parented to them."""
    out_dir = out_dir.replace("\\", "/")
    lines = text.replace("\r\n", "\n").split("\n")
    if not _redirect_buffers(lines, out_dir):
        return None, None, "the scene has no Final_Render buffer to save from"

    cameras = _cameras(lines)
    names = [entry["name"] for entry in cameras]
    current = next((int(line.split()[1]) for line in lines
                    if line.startswith("CurrentCamera ")), 0)
    if camera is not None:
        if camera not in names:
            return None, None, "no camera named %s (cameras: %s)" % (camera, ", ".join(names))
        current = names.index(camera)
    if not 0 <= current < len(cameras) or "size_line" not in cameras[current]:
        return None, None, "could not read the camera's frame size from the scene"
    for entry in cameras:
        if "size_line" not in entry:
            continue
        tall = height or max(1, round(width * entry["height"] / entry["width"]))
        lines[entry["size_line"]] = "FrameSize %d %d" % (width, tall)
        entry["new_height"] = tall
        if "multiplier_line" in entry:
            lines[entry["multiplier_line"]] = "ResolutionMultiplier 1.0"

    # Everything else that would write a file goes to out_dir or is turned off.
    replaced = {
        "CurrentCamera": str(current), "SaveRGB": "0", "SaveAlpha": "0",
        "SaveAnimation": "0", "MultiLayerEnabled": "0",
        "SaveRGBImagesPrefix": out_dir + "/legacy_",
        "SaveAlphaImagesPrefix": out_dir + "/alpha_",
        "RadiosityCacheFilePath": out_dir + "/radiosity.cache",
        "VertCacheDir": out_dir, "GridCacheDir": out_dir, "ImageCacheDir": out_dir,
    }
    objects = objects or {}
    result, skipping = [], False
    for line in lines:
        if skipping:
            skipping = line.rstrip() != "EndPlugin"
            continue
        word = line.partition(" ")[0]
        match = OBJECT_LINE.match(line)
        if line.startswith("Plugin MasterHandler ") and "mcp" in line.lower():
            skipping = True     # the connector's own plug-ins stay out of the renderer
        elif match and match.group(3) in objects:
            result.append(match.group(1) + objects[match.group(3)].replace("\\", "/"))
        elif word == "SaveAnimationName":
            continue
        elif word in replaced:
            result.append("%s %s" % (word, replaced[word]))
        else:
            result.append(line)
        item = _ITEM_LINE.match(line)
        if item and only is not None and item.group(1) not in only:
            result.append("ItemActive 0")

    frame = next((int(float(line.split()[1])) for line in lines
                  if line.startswith("CurrentFrame ")), 0)
    info = {"camera": names[current], "width": width,
            "height": cameras[current]["new_height"], "current_frame": frame}
    if height:
        info["camera_size"] = [cameras[current]["width"], cameras[current]["height"]]
    return "\n".join(result), info, None


def point_cache(times, shapes):
    """An MDD file: where every point is at each of `times` (seconds, rising).
    `shapes` has one [(x, y, z), ...] per time."""
    parts = [struct.pack(">ii", len(times), len(shapes[0])),
             struct.pack(">%df" % len(times), *times)]
    for shape in shapes:
        parts.append(struct.pack(">%df" % (3 * len(shape)),
                                 *[value for point in shape for value in point]))
    return b"".join(parts)


# LightWave's own MDD reader with its default flags, which put the points at
# the file's positions in the world, whatever the item's motion or parent.
_CACHE_BLOCK = """version 1
{ MDReader
  { Filename
    "%s"
  }
  { Flags
    1
    1
    0
    0
    0
    0
    1
    { VariantParameter
      3
      0
      { ParameterValue
        0
        0
      }
    }
    { VariantParameter
      3
      0
      { ParameterValue
        1
        0
      }
    }
  }
  { AlembicPath
    ""
  }
  { ZUpAxis
    0
  }
}"""


def use_point_caches(text, blocks, caches, meshes):
    """The scene with items drawn from point caches. `caches` maps (item id,
    line of the plug-in block to replace) to an MDD file; `blocks` is the
    scene's plug-in blocks. `meshes` maps an item id to the (layer, object
    file) to load for it instead, where the cache is of another mesh. The cache holds the finished shape, so everything
    else that deforms those items is switched off."""
    lines = text.splitlines()
    for number, line in enumerate(lines):
        match = OBJECT_LINE.match(line)
        if match and match.group(2) in meshes:
            layer, path = meshes[match.group(2)]
            lines[number] = "LoadObjectLayer %d %s %s" % (layer, match.group(2),
                                                          path.replace("\\", "/"))
    items = {item_id for item_id, _ in caches}
    for block in reversed(blocks):          # from the end, so line numbers stay right
        if (block["item_id"] not in items
                or block["file_class"] not in ("DisplacementHandler", "MeshDeformerHandler")):
            continue
        first = block["first_line"]
        end = first + len(block["body"])
        path = caches.get((block["item_id"], first))
        after = end + 1
        while after < len(lines) and lines[after].startswith(("PluginEnabled ",
                                                              "PluginUserDescLn")):
            after += 1
        extras = [line for line in lines[end + 1:after] if not line.startswith("PluginEnabled ")]
        if path is None:
            lines[end + 1:after] = ["PluginEnabled 0"] + extras
        else:
            lines[first - 1:after] = (
                ["Plugin DisplacementHandler %d MD_Plug" % block["index"]]
                + (_CACHE_BLOCK % path.replace("\\", "/")).split("\n") + ["EndPlugin"])
    return "\n".join(lines) + "\n"


def _envelope_end(lines, start):
    """The number of the line after the `{ Envelope` block that starts at or after
    line `start`."""
    depth = 0
    for number in range(start, len(lines)):
        word = lines[number].strip()
        depth += word.startswith("{") - (word == "}")
        if word == "}" and depth == 0:
            return number + 1
    return len(lines)


def use_motions(text, blocks, motions):
    """The scene with items moved by keys instead of by motion plug-ins. `motions`
    maps an item id to [(time, its nine channel values)]: position, rotation in
    radians and scale, relative to its parent. `blocks` is the scene's plug-in
    blocks; the motion plug-ins of those items are switched off."""
    lines = text.splitlines()
    for block in reversed(blocks):          # from the end, so line numbers stay right
        if block["item_id"] in motions and block["file_class"] == "ItemMotionHandler":
            after = block["first_line"] + len(block["body"]) + 1
            if after < len(lines) and lines[after].startswith("PluginEnabled "):
                lines[after] = "PluginEnabled 0"
            else:
                lines.insert(after, "PluginEnabled 0")
    for item, keys in motions.items():
        start = next(n for n, line in enumerate(lines)
                     if re.match(r"(Add\w+ |LoadObjectLayer \d+ )%s\b" % item, line))
        first = lines.index("NumChannels 9", start) + 1
        end, block = first, []
        for channel in range(9):
            end = _envelope_end(lines, end)
            block += ["Channel %d" % channel, "{ Envelope", "  %d" % len(keys)]
            block += ["  Key %.9g %.9g 3 0 0 0 0 0 0" % (values[channel], when)
                      for when, values in keys]
            block += ["  Behaviors 1 1", "}"]
        lines[first:end] = block
    return "\n".join(lines) + "\n"


def ball_cloud(balls, room, ball):
    """The points of `room` balls: one per (position, radius) in `balls`, and the
    rest shrunk to nothing. `ball` is the points of one with radius 1."""
    points = []
    for n in range(room):
        (x, y, z), radius = balls[n] if n < len(balls) else ((0.0, 0.0, 0.0), 0.0)
        points += [(x + a * radius, y + b * radius, z + c * radius) for a, b, c in ball]
    return points


def add_cached_object(text, mesh, cache):
    """(the scene with one more object, `mesh`, whose points come from the point
    cache file `cache`; the object's id)."""
    lines = text.split("\n")
    number = 0xFFFF
    while "%08X" % (0x10000000 + number) in text.upper():
        number -= 1
    item = "%08X" % (0x10000000 + number)
    at = next(i for i, line in enumerate(lines) if line.startswith(("AddLight", "AddCamera")))
    block = (["LoadObjectLayer 1 %s %s" % (item, mesh.replace("\\", "/")),
              "Plugin DisplacementHandler 1 MD_Plug"]
             + (_CACHE_BLOCK % cache.replace("\\", "/")).split("\n") + ["EndPlugin"])
    return "\n".join(lines[:at] + block + lines[at:]), item


def pictures(out_dir):
    """{frame: path} of the pictures a render wrote, in frame order."""
    found = {}
    for name in os.listdir(out_dir):
        match = re.fullmatch(r"snap_(-?\d+)\.png", name)
        if match:
            found[int(match.group(1))] = os.path.join(out_dir, name)
    return dict(sorted(found.items()))


def spread(items, count):
    """Up to `count` of `items`, evenly spaced, with the first and last."""
    if len(items) <= count:
        return list(items)
    return [items[round(i * (len(items) - 1) / (count - 1))] for i in range(count)]


_PLAYER = """<!DOCTYPE html>
<html><head><meta charset="utf-8"><title>@TITLE@</title>
<style>
body{margin:0;padding:12px;background:#161616;color:#ddd;font:14px system-ui,sans-serif;text-align:center}
img{max-width:100%;height:auto}
.bar{display:flex;gap:10px;align-items:center;max-width:@WIDTH@px;margin:8px auto}
input{flex:1}
</style></head><body>
<img id="view" width="@WIDTH@" height="@HEIGHT@" alt="rendered frame">
<div class="bar"><button id="play">Pause</button>
<input id="at" type="range" min="0" value="0" aria-label="frame"><span id="label"></span>
<button id="sound" hidden>Sound on</button></div>
<script>
const frames=@FRAMES@,rate=@RATE@,pictures=@PICTURES@.map(data=>{
  const image=new Image();image.src="data:image/png;base64,"+data;return image});
const view=document.getElementById("view"),at=document.getElementById("at"),
  play=document.getElementById("play"),label=document.getElementById("label");
const sound=document.getElementById("sound"),wave=@SOUND@,audio=wave?new Audio(wave):null;
let loud=false;   // browsers allow sound only after a click
sound.hidden=!audio;
const rest=700,length=frames.length*1000/rate+rest;   // rest on the last frame, then loop
let index=0,playing=false,start=0;
at.max=frames.length-1;
function show(){view.src=pictures[index].src;at.value=index;label.textContent="frame "+frames[index]}
function run(on){
  playing=on;play.textContent=on?"Pause":"Play";
  if(on&&index===frames.length-1){index=0;show()}
  start=performance.now()-index*1000/rate;
  if(audio){audio.pause();last=Infinity}}
let last=Infinity;   // where the last tick was; a jump back means a new round
function follow(now){   // the pictures keep to the sound's clock while it plays
  if(now<last-200){
    if(!(now/1000>=audio.duration)){audio.currentTime=now/1000;audio.play().catch(()=>{})}
  }else if(!audio.paused&&!audio.ended&&!audio.seeking)start=performance.now()-audio.currentTime*1000;
  last=now}
sound.onclick=()=>{
  loud=!loud;sound.textContent=loud?"Sound off":"Sound on";
  if(loud){index=0;show();run(true)}else audio.pause()};
play.onclick=()=>run(!playing);
at.oninput=()=>{run(false);index=Number(at.value);show()};
function tick(){
  // By the clock, so a slow display skips pictures instead of slowing down.
  if(playing){
    const now=(performance.now()-start)%length;
    const next=Math.min(frames.length-1,Math.floor(now*rate/1000));
    if(next!==index){index=next;show()}
    if(loud)follow(now);
  }
  requestAnimationFrame(tick)}
show();run(true);requestAnimationFrame(tick);
</script></body></html>
"""


def player(frames, rate, title, width, height, sound=None):
    """A web page, complete in itself, that plays `frames` ({number: png
    bytes}) at `rate` pictures a second, with a pause button and a slider.
    `sound` is a WAV that starts with the first picture; it gets a button too."""
    values = {
        "TITLE": html.escape(title), "WIDTH": str(width), "HEIGHT": str(height),
        "FRAMES": json.dumps(list(frames)), "RATE": json.dumps(rate),
        "SOUND": json.dumps("data:audio/wav;base64," + base64.b64encode(sound).decode("ascii")
                            if sound else None),
        "PICTURES": json.dumps([base64.b64encode(data).decode("ascii")
                                for data in frames.values()])}
    return re.sub("@(%s)@" % "|".join(values), lambda match: values[match.group(1)], _PLAYER)


def problems(output, limit=5):
    """The renderer's lines that look like something went wrong."""
    wrong = re.compile(r"error|can't|cannot|couldn't|not found|failed|missing|unable", re.I)
    found = []
    for line in output.splitlines():
        if wrong.search(line) and line.strip() not in found:
            found.append(line.strip())
    return found[:limit]
