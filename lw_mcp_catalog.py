"""What is in a folder of LightWave objects, for lw_catalog_objects (PLAN.md
"Model catalog"). Reads files only: nothing here talks to LightWave, and nothing
is written beside the objects."""
import array
import concurrent.futures
import hashlib
import json
import math
import os
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import time

import lw_mcp_compare
import lw_mcp_lwo
import lw_mcp_scenefile
import lw_mcp_snapshot

_VERSION = re.compile(r"^(.+?)[ _.-]*v(?:er|ersion)?[ _.-]?(\d+)$", re.I)
_SHARED = "every other object here whose layer names tell"
_SHORT = 0xFF00     # point and polygon numbers from here on take four bytes


def _text(data):
    return data.split(b"\0")[0].decode("utf-8", "replace")


def _corners(body):
    """(lowest corner, highest corner) of a PNTS chunk."""
    values = array.array("f")
    values.frombytes(body[:len(body) // 12 * 12])
    if sys.byteorder == "little":
        values.byteswap()
    axes = [values[axis::3] for axis in range(3)]
    return [min(axis) for axis in axes], [max(axis) for axis in axes]


def _tagged(size):
    """How many polygons a PTAG chunk of `size` bytes names (one tag each)."""
    short = min(size // 4, _SHORT)
    return short + (size - short * 4) // 6


def _join(boxes):
    return ([min(low[axis] for low, _ in boxes) for axis in range(3)],
            [max(high[axis] for _, high in boxes) for axis in range(3)])


def _span(box):
    return {"size": [round(high - low, 4) for low, high in zip(*box)],
            "center": [round((high + low) / 2, 4) for low, high in zip(*box)]}


def read(path):
    """Everything the catalog says of one object file, from the file alone."""
    with open(path, "rb") as handle:
        data = handle.read()
    layers, maps, kinds, shape = [], {}, set(), hashlib.sha1()
    for tag, body in lw_mcp_lwo.chunks(data):
        if tag == b"LAYR":
            number, flags = struct.unpack_from(">HH", body)
            name = body[16:].split(b"\0")[0]
            after = 16 + len(name) + 1 + (len(name) + 1 & 1)
            parent = struct.unpack_from(">H", body, after)[0] if len(body) >= after + 2 else 0xFFFF
            layers.append({"number": number + 1, "name": name.decode("utf-8", "replace"),
                           "hidden": bool(flags & 1), "parent": None if parent == 0xFFFF else parent + 1,
                           "pivot": [round(v, 4) for v in struct.unpack_from(">fff", body, 4)],
                           "points": 0, "polygons": 0, "box": None})
        elif tag in (b"PNTS", b"POLS", b"PTAG", b"VMAP", b"VMAD"):
            if not layers:
                layers.append({"number": 1, "name": "", "hidden": False, "parent": None,
                               "pivot": [0, 0, 0], "points": 0, "polygons": 0, "box": None})
            layer, kind = layers[-1], body[:4]
            if tag == b"PNTS":
                shape.update(body)
                if len(body) >= 12:
                    layer["points"] += len(body) // 12
                    layer["box"] = _join([_corners(body)] + ([layer["box"]] if layer["box"] else []))
            elif tag == b"POLS":
                shape.update(body)
                kinds.add(kind)
            elif tag == b"PTAG" and kind == b"SURF":
                layer["polygons"] += _tagged(len(body) - 4)
            elif tag != b"PTAG":
                names = maps.setdefault(kind, [])
                name = _text(body[6:])
                if name not in names:
                    names.append(name)
    boxes = [layer["box"] for layer in layers if layer["box"]]
    entry = {"bytes": len(data), "points": sum(layer["points"] for layer in layers),
             "polygons": sum(layer["polygons"] for layer in layers)}
    if boxes:
        entry.update(_span(_join(boxes)))
    entry["layers"] = [dict({key: value for key, value in layer.items()
                             if key != "box" and value not in (None, False)},
                            **(_span(layer["box"]) if layer["box"] else {})) for layer in layers]
    entry["surfaces"] = lw_mcp_lwo.surface_names(data)
    for label, kind in (("uv_maps", b"TXUV"), ("weight_maps", b"WGHT"), ("morphs", b"MORF"),
                        ("absolute_morphs", b"SPOT")):
        if maps.get(kind):
            entry[label] = maps[kind]
    if kinds & {b"PTCH", b"SUBD"}:
        entry["subdivided"] = True
    if b"BONE" in kinds:
        entry["skelegons"] = True
    entry["images"] = sorted(set(lw_mcp_scenefile.pictures(data)))
    entry["shape"] = shape.hexdigest()
    facing = faces(entry["layers"])
    if facing:
        entry["faces"], entry["faces_because"] = facing
    return entry


def faces(layers):
    """("+Z" or "-Z", why) by what the layers are called, or None. Seen from the
    model itself: what faces +Z has its left at -X."""
    def side(*words):
        found = [layer["center"] for layer in layers if layer.get("center") and
                 set(re.findall(r"[a-z]+", layer["name"].lower())) & set(words)]
        return found

    votes = []
    front, back = side("front"), side("back", "rear")
    if front and back:
        gap = sum(c[2] for c in front) / len(front) - sum(c[2] for c in back) / len(back)
        if gap:
            votes.append(("+Z" if gap > 0 else "-Z", "the layers named front and back or rear"))
    left, right = side("left"), side("right")
    if left and right:
        gap = sum(c[0] for c in right) / len(right) - sum(c[0] for c in left) / len(left)
        if gap:
            votes.append(("+Z" if gap > 0 else "-Z", "the layers named left and right"))
    if not votes or len({way for way, _ in votes}) > 1:
        return None
    return votes[0][0], " and ".join(why for _, why in votes)


def find_objects(folder):
    """Paths of the object files in `folder` and below, relative to it, in order."""
    found = []
    for where, folders, files in os.walk(folder):
        folders.sort(key=str.lower)
        found += [os.path.relpath(os.path.join(where, name), folder).replace("\\", "/")
                  for name in sorted(files, key=str.lower) if name.lower().endswith(".lwo")]
    return found


def _places(path, content):
    """Folders a relative picture name may start from, likeliest first. LightWave looks
    in the Content Directory only; the folders above the object count here too, as one
    of them usually was the Content Directory when it was made."""
    found, folder = [content] if content else [], os.path.dirname(os.path.abspath(path))
    while True:
        found.append(folder)
        if os.path.dirname(folder) == folder:
            return found
        folder = os.path.dirname(folder)


def find_images(images, path, content=None):
    """(the Content Directory most of the relative names fit, or None, [names found
    nowhere]) for the pictures of the object at `path`."""
    score, missing = {}, []
    for image in images:
        if not lw_mcp_scenefile.is_relative(image):
            if lw_mcp_scenefile.find(image, path, None) is None:
                missing.append(image)
            continue
        fits = [place for place in _places(path, content)
                if os.path.isfile(os.path.join(place, image))]
        for place in fits:
            score[place] = score.get(place, 0) + 1
        if not fits:
            missing.append(image)
    return (max(score, key=score.get).replace("\\", "/") if score else None), missing


def versions(entries):
    """Mark saved versions and doubles. `entries` is {relative path: entry with
    "modified"}. Files of one folder that differ only in a version number are one
    family; the one saved last counts as current."""
    families, shapes = {}, {}
    for path, entry in entries.items():
        for key in ("older_version_of", "older_versions", "same_shape_as"):
            entry.pop(key, None)
        folder, name = os.path.split(path)
        stem = os.path.splitext(name)[0]
        match = _VERSION.match(stem)
        families.setdefault((folder.lower(), (match.group(1) if match else stem).lower()), []).append(path)
    for paths in families.values():
        if len(paths) > 1:
            current = max(paths, key=lambda path: (entries[path]["modified"], path))
            others = [path for path in paths if path != current]
            entries[current]["older_versions"] = len(others)
            for path in others:
                entries[path]["older_version_of"] = current
    for path, entry in entries.items():
        if "older_version_of" not in entry and entry.get("points"):
            shapes.setdefault(entry["shape"], []).append(path)
    for paths in shapes.values():
        for path in paths:
            if len(paths) > 1:
                entries[path]["same_shape_as"] = [other for other in paths if other != path]


def share_facing(entries):
    """What a file's own layer names don't tell, the others may: when at least three
    say which way they face and all agree, the rest get the same."""
    for entry in entries.values():
        if entry.get("faces_because") == _SHARED:
            del entry["faces"], entry["faces_because"]
    known = [entry["faces"] for entry in entries.values() if "faces" in entry]
    if len(known) >= 3 and len(set(known)) == 1:
        for entry in entries.values():
            if "faces" not in entry and entry.get("size"):
                entry.update(faces=known[0], faces_because=_SHARED)


# ---- pictures: LightWave's command line renderer on a scene made here ----

VIEWS = (("three-quarter", 35, 15), ("front", 0, 0), ("side", 90, 0), ("above", 0, 89.9))
_ZOOM = 6.0
_LIGHTS = ((-.6, .5, 1.2), (.9, .1, .4))    # turned from the view, tilted down, strength


def camera_place(box, around, down, faces):
    """(x, y, z, heading, pitch) in metres and radians, from where `box` just fills a
    square picture. `around` and `down` are degrees from the model's front."""
    low, high = box
    middle = [(a + b) / 2 for a, b in zip(low, high)]
    heading = math.radians(around + (180 if faces == "+Z" else 0))
    pitch = math.radians(down)
    ahead = (math.sin(heading) * math.cos(pitch), -math.sin(pitch),
             math.cos(heading) * math.cos(pitch))
    right = (math.cos(heading), 0, -math.sin(heading))
    up = (math.sin(heading) * math.sin(pitch), math.cos(pitch), math.cos(heading) * math.sin(pitch))
    away = .01
    for x in (low[0], high[0]):
        for y in (low[1], high[1]):
            for z in (low[2], high[2]):
                corner = (x - middle[0], y - middle[1], z - middle[2])
                across, upward, depth = (sum(a * b for a, b in zip(corner, axis))
                                         for axis in (right, up, ahead))
                away = max(away, max(abs(across), abs(upward)) * _ZOOM / .92 - depth)
    return [m - a * away for m, a in zip(middle, ahead)] + [heading, pitch]


def _motion(word, places, channels=9):
    """A motion block with one key a frame; each place is x, y, z, heading, pitch."""
    lines = [word, "NumChannels %d" % channels]
    for channel in range(channels):
        lines += ["Channel %d" % channel, "{ Envelope", "  %d" % len(places)]
        for frame, place in enumerate(places):
            value = place[channel] if channel < 5 else float(channel > 5)
            lines.append("  Key %.6f %.8f 3 0 0 0 0 0 0" % (value, frame / 30))
        lines += ["  Behaviors 1 1", "}"]
    return lines


def picture_scene(path, entry, out_dir, size):
    """A scene with only this object, seen from a side on each frame."""
    shown = [layer for layer in entry["layers"] if layer.get("points")]
    shown = [layer for layer in shown if not layer.get("hidden")] or shown
    boxes = [([c - s / 2 for c, s in zip(layer["center"], layer["size"])],
              [c + s / 2 for c, s in zip(layer["center"], layer["size"])]) for layer in shown]
    places = [camera_place(_join(boxes), around, down, entry.get("faces"))
              for _, around, down in VIEWS]
    lines = ["LWSC", "5", "", "RenderRangeType 0", "FirstFrame 0", "LastFrame %d" % (len(VIEWS) - 1),
             "FrameStep 1", "CurrentFrame 0", "FramesPerSecond 30",
             "BufferList", "{ BufferList", "  { Group", '    "root"', "    { List",
             '      "Final_Render"', '      ""', '      "LW_PNG24(.png)"', '      ""',
             '      "%s"' % out_dir, '      "snap_%###%"', "      3", "      3", "    }", "  }", "}",
             "EndAttribute"]
    for count, layer in enumerate(shown):
        # A layer turns about its pivot; standing there it is where it was modelled.
        lines += ["LoadObjectLayer %d 1%07x %s" % (layer["number"], count, path)]
        lines += _motion("ObjectMotion", [list(layer["pivot"]) + [0, 0]])
        lines += ["PivotPosition %g %g %g" % tuple(layer["pivot"]), "SubPatchLevel 1 1",
                  "ShadowOptions 7"]
    for count, (turn, tilt, strength) in enumerate(_LIGHTS):
        lines += ["AddLight 2%07x" % count, "LightName Light"]
        lines += _motion("LightMotion", [[0, 0, 0, place[3] + turn, min(place[4] + tilt, 1.5)]
                                         for place in places])
        lines += ["LightColor 1 1 1", "LightIntensity %g" % strength, "LightType 0", "ShadowType 1"]
    lines += ["AddCamera 30000000", "CameraName Camera"] + _motion("CameraMotion", places, 6)
    lines += ["ZoomFactor %g" % _ZOOM, "ZoomType 1", "ResolutionMultiplier 1.0",
              "FrameSize %d %d" % (size, size), "PixelAspect 1", "MinimumSamples 1",
              "MaximumSamples 4", "Plugin CameraHandler 1 Perspective", "EndPlugin",
              "SolidBackdrop 1", "BackdropColor 0.55 0.58 0.62", "CurrentCamera 0",
              "RadiosityCacheFilePath %s/radiosity.cache" % out_dir, "VertCacheDir " + out_dir,
              "GridCacheDir " + out_dir, "ImageCacheDir " + out_dir, "SaveRGB 0", "SaveAlpha 0", ""]
    return "\n".join(lines)


def render(path, entry, target, renderer, content, size=256, timeout=120):
    """Write the views of the object side by side to `target`; None, or why not."""
    program, config, plugin_configs = renderer
    folder = tempfile.mkdtemp(prefix="lwmcp_")
    try:
        out_dir, config_dir = (os.path.join(folder, name) for name in ("out", "config"))
        os.makedirs(out_dir)
        os.makedirs(config_dir)
        for each in [config] + plugin_configs:
            shutil.copy(each, config_dir)
        scene = os.path.join(folder, "scene.lws")
        with open(scene, "w", encoding="utf-8", newline="\n") as handle:
            handle.write(picture_scene(os.path.abspath(path).replace("\\", "/"), entry,
                                       out_dir.replace("\\", "/"), size))
        try:
            done = subprocess.run(
                [program, "-3", "-c" + os.path.join(config_dir, os.path.basename(config)),
                 "-d" + (content or folder), scene, "0", str(len(VIEWS) - 1), "1"],
                stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                cwd=folder, timeout=timeout,
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
        except subprocess.TimeoutExpired:
            return "the render took longer than %d seconds" % timeout
        pictures = lw_mcp_snapshot.pictures(out_dir)
        if len(pictures) != len(VIEWS):
            return "the renderer wrote no picture: %s" % (
                done.stdout.decode("utf-8", "replace").strip().splitlines()[-1:])
        views = []
        for _, picture in sorted(pictures.items()):
            rows, _, why = lw_mcp_compare.read_picture(picture, folder, width=size, height=size)
            if why:
                return why
            views.append(rows)
        data = lw_mcp_compare.png([b"".join(rows) for rows in zip(*views)])
        with open(target, "wb") as handle:
            handle.write(data)
        return None
    finally:
        shutil.rmtree(folder, ignore_errors=True)


# ---- the catalog folder: catalog.json, pictures, index.html ----

def load(folder):
    """The catalog in `folder`, or None without one."""
    path = os.path.join(folder, "catalog.json")
    if not os.path.isfile(path):
        return None
    with open(path, encoding="utf-8") as handle:
        return json.load(handle)


def save(folder, catalog):
    """Write the catalog and its page; a stop half way leaves the old ones whole."""
    page = _PAGE.replace("@DATA@", json.dumps(catalog).replace("<", "\\u003c"))
    for name, text in (("catalog.json", json.dumps(catalog, indent=1)), ("index.html", page)):
        path = os.path.join(folder, name)
        with open(path + ".new", "w", encoding="utf-8") as handle:
            handle.write(text)
        os.replace(path + ".new", path)


def update(catalog, source, content=None):
    """Read what is new or changed in `source` into `catalog` (see load). Returns counts.
    Notes are kept, also those of files that are gone."""
    entries, old = {}, catalog.get("objects", {})
    counts = {"read": 0, "unchanged": 0, "gone": 0, "unreadable": {}}
    for name in find_objects(source):
        path = os.path.join(source, name)
        stat = os.stat(path)
        entry = old.get(name)
        if entry and entry["modified"] == stat.st_mtime and entry["bytes"] == stat.st_size:
            counts["unchanged"] += 1
        else:
            try:
                entry = read(path)
            except (OSError, ValueError, struct.error, IndexError) as exc:
                counts["unreadable"][name] = str(exc)
                continue
            entry["modified"] = stat.st_mtime
            counts["read"] += 1
        root, missing = find_images(entry["images"], path, content)
        entry.update(content_directory=root, missing_images=missing)
        entries[name] = entry
    counts["gone"] = len(set(old) - set(entries))
    versions(entries)
    share_facing(entries)
    for name, note in catalog.get("notes", {}).items():
        if name in entries and note.get("faces"):
            entries[name].update(faces=note["faces"], faces_because="your note")
    catalog.update(source=os.path.abspath(source).replace("\\", "/"), objects=entries)
    catalog.setdefault("notes", {})
    return counts


def _picture_key(entry):
    """What a picture was made of; another key means it is out of date."""
    return "%s %s %s" % (entry["modified"], entry["bytes"], entry.get("faces"))


def wanting_pictures(catalog, folder, older=False):
    return [name for name, entry in catalog["objects"].items()
            if entry.get("size") and (older or "older_version_of" not in entry)
            and not (entry.get("picture_key") == _picture_key(entry)
                     and os.path.isfile(os.path.join(folder, entry["picture"])))]


def make_pictures(catalog, folder, names, renderer, content, seconds, at_once=3):
    """Render `names` until `seconds` are over. Returns (how many, {name: why not})."""
    os.makedirs(os.path.join(folder, "pictures"), exist_ok=True)
    end, made, failed = time.monotonic() + seconds, 0, {}

    def one(name):
        if time.monotonic() > end:
            return name, None, "late"
        entry = catalog["objects"][name]
        target = "pictures/%s.png" % re.sub(r"[^\w.-]+", "_", os.path.splitext(name)[0])
        if target.lower() in taken and taken[target.lower()] != name:
            target = "pictures/%s.png" % hashlib.sha1(name.encode()).hexdigest()[:16]
        taken[target.lower()] = name
        return name, target, render(os.path.join(catalog["source"], name), entry,
                                    os.path.join(folder, target), renderer,
                                    entry.get("content_directory") or content)

    taken = {entry["picture"].lower(): name for name, entry in catalog["objects"].items()
             if entry.get("picture")}
    with concurrent.futures.ThreadPoolExecutor(at_once) as pool:
        for name, target, why in pool.map(one, names):
            if why is None:
                entry = catalog["objects"][name]
                entry.update(picture=target, picture_key=_picture_key(entry))
                made += 1
            elif why != "late":
                failed[name] = why
    return made, failed


def search(catalog, words=None, older=False):
    """Names of the objects in which every word occurs: in the path, layers, surfaces,
    images or notes. Best first: words in the notes or the name count most."""
    wanted = str(words or "").lower().split()
    found = []
    for name, entry in catalog["objects"].items():
        if "older_version_of" in entry and not older:
            continue
        note = json.dumps(catalog["notes"].get(name, {}), ensure_ascii=False).lower()
        near = (name + " " + note).lower()
        far = " ".join([layer["name"] for layer in entry["layers"]] + entry["surfaces"]
                       + entry["images"]).lower()
        if all(word in near or word in far for word in wanted):
            found.append((-sum(word in near for word in wanted), name))
    return [name for _, name in sorted(found, key=lambda pair: (pair[0], pair[1].lower()))]


_PAGE = """<!doctype html><html lang="en"><meta charset="utf-8"><title>Model catalog</title>
<meta name="viewport" content="width=device-width">
<style>body{font:15px system-ui,sans-serif;margin:0;background:#191b1f;color:#e6e6e6}
header{position:sticky;top:0;background:#22252b;padding:12px 20px;display:flex;gap:16px;flex-wrap:wrap;align-items:center}
h1{font-size:18px;margin:0}input[type=search]{flex:1;min-width:200px;padding:8px;font:inherit;background:#111317;color:inherit;border:1px solid #444;border-radius:6px}
main{display:grid;grid-template-columns:repeat(auto-fill,minmax(min(100%,520px),1fr));gap:16px;padding:20px}
article{background:#22252b;border-radius:8px;overflow:hidden}img{display:block;width:100%;aspect-ratio:4;background:#8c939e}
div.t{padding:10px 14px}h2{font-size:15px;margin:0 0 4px;overflow-wrap:anywhere}p{margin:3px 0;color:#b4b8bf;overflow-wrap:anywhere}p.n{color:#ffd27f}p.w{color:#ff9d8a}</style>
<header><h1>Model catalog</h1><input type="search" id="q" placeholder="Search names, parts, surfaces, notes" aria-label="Search">
<label><input type="checkbox" id="old"> older versions</label><span id="c"></span></header><main id="m"></main>
<script>const D=@DATA@;const m=document.getElementById('m'),q=document.getElementById('q'),old=document.getElementById('old');
const add=(to,tag,text,cls)=>{const e=document.createElement(tag);if(text)e.textContent=text;if(cls)e.className=cls;to.append(e);return e};
function draw(){m.replaceChildren();const w=q.value.toLowerCase().split(/\\s+/).filter(Boolean);let n=0;
for(const [name,o] of Object.entries(D.objects)){if(o.older_version_of&&!old.checked)continue;const note=D.notes[name]||{};
const all=[name,JSON.stringify(note),...o.layers.map(l=>l.name),...o.surfaces,...o.images].join(' ').toLowerCase();if(!w.every(x=>all.includes(x)))continue;n++;
const a=add(m,'article');if(o.picture){const i=add(a,'img');i.loading='lazy';i.alt='Three-quarter, front, side and top view of '+name;i.src=o.picture.split('/').map(encodeURIComponent).join('/')}
const t=add(a,'div','','t');add(t,'h2',note.title||name);if(note.title)add(t,'p',name);if(note.note)add(t,'p',note.note,'n');if(note.tags)add(t,'p',note.tags.join(', '),'n');
add(t,'p',(o.size?o.size.map(v=>+v.toFixed(3)).join(' \u00d7 ')+' m, ':'')+o.polygons.toLocaleString()+' polygons, '+o.layers.length+(o.layers.length==1?' layer':' layers')+(o.faces?', faces '+o.faces:''));
const parts=o.layers.map(l=>l.name).filter(Boolean);if(parts.length)add(t,'p','Parts: '+parts.join(', '));
if(o.same_shape_as)add(t,'p','Same shape as '+o.same_shape_as.join(', '));if(o.older_versions)add(t,'p',o.older_versions+' older versions');if(o.older_version_of)add(t,'p','Older version of '+o.older_version_of);
if(o.missing_images.length)add(t,'p','Missing images: '+o.missing_images.join(', '),'w')}
document.getElementById('c').textContent=n+' objects'}q.oninput=old.onchange=draw;draw()</script></html>
"""
