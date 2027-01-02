"""Materials from texture maps: which file is which map, and the node graph that uses
them. Used by server.py; not a plug-in, and nothing here talks to LightWave. The graph
is the one LightWave writes itself (PLAN.md "Material from texture maps")."""
import os
import re
import subprocess

KINDS = ("color", "ao", "roughness", "gloss", "metallic", "specular", "orm", "normal", "height",
         "opacity", "emissive")
# How the end of a file name reads, without spaces, dashes and capitals.
NAMES = {
    "color": ("basecolor", "basecolour", "albedo", "diffuse", "diff", "color", "colour", "col"),
    "ao": ("ambientocclusion", "occlusion", "mixedao", "ao"),
    "roughness": ("roughness", "rough", "rgh"),
    "gloss": ("glossiness", "gloss", "smoothness"),
    "metallic": ("metallic", "metalness", "metal", "mtl"),
    "specular": ("specularlevel", "specular", "spec"),
    "orm": ("occlusionroughnessmetallic", "aoroughnessmetallic", "orm", "arm"),
    "normal": ("normal", "normals", "normalmap", "nor", "nrm"),
    "height": ("height", "heightmap", "displacement", "disp", "bump"),
    "opacity": ("opacity", "alpha", "transparency", "mask"),
    "emissive": ("emissive", "emission", "emit"),
}
PICTURES = (".png", ".jpg", ".jpeg", ".tif", ".tiff", ".tga", ".exr", ".hdr", ".bmp", ".psd")
SHADERS = ("Principled BSDF", "Standard")
_GREEN = {"opengl": "up", "gl": "up", "ogl": "up", "directx": "down", "dx": "down"}
_NOISE = re.compile(r"^(\d{1,2}k|\d{3,5}|jpg|jpeg|png|tif|tiff|exr|srgb|linear|raw|acescg)$")
_TILE = re.compile(r"^(.*[._\- ])(1\d{3})$")


def _flat(text):
    return re.sub(r"[^a-z0-9]", "", str(text).lower())


def table(naming=None):
    """{end of a name: kind}; what the caller names comes before the usual ones."""
    found = {end: kind for kind, ends in NAMES.items() for end in ends}
    for kind, ends in (naming or {}).items():
        if kind not in KINDS:
            raise ValueError("there is no map called %s; known: %s" % (kind, ", ".join(KINDS)))
        ends = [ends] if isinstance(ends, str) else ends
        if not isinstance(ends, (list, tuple)) or not all(_flat(end) for end in ends):
            raise ValueError("naming is {map: [how its file names end]}")
        found.update({_flat(end): kind for end in ends})
    return found


def tile_of(path):
    """(the name without extension and tile number, tile number or None)"""
    stem = os.path.splitext(os.path.basename(path))[0]
    found = _TILE.match(stem)
    if found and 1001 <= int(found.group(2)) <= 1999:
        return found.group(1).rstrip("._- "), int(found.group(2))
    return stem, None


def read_name(path, names):
    """{"set", "kind", "tile", "green"} of a file name; kind is None if it doesn't tell."""
    stem, tile = tile_of(path)
    words = [(m.group(0), m.start()) for m in re.finditer(r"[A-Za-z0-9]+", stem)]
    while len(words) > 1 and _NOISE.match(words[-1][0].lower()) \
            and _flat(words[-1][0]) not in names:
        words.pop()
    green = None
    for size in (1, 2):         # "Normal_OpenGL", "nor_gl", "NormalDX", "Normal Direct X"
        end = _flat("".join(word for word, _ in words[-size:]))
        mark = next((m for m in sorted(_GREEN, key=len, reverse=True) if end.endswith(m)), None)
        before = end[:-len(mark)] if mark else ""
        if mark and before and names.get(before) == "normal" or (
                mark and not before and len(words) > size
                and names.get(_flat(words[-size - 1][0])) == "normal"):
            green = _GREEN[mark]
            words = words[:len(words) - size + (1 if before else 0)]
            if before:
                words[-1] = (words[-1][0][:-len(mark)] or words[-1][0], words[-1][1])
            break
    last = words[-1][0] if words else ""
    for size in (4, 3, 2, 1):
        if len(words) >= size and _flat("".join(w for w, _ in words[-size:])) in names:
            return {"set": stem[:words[-size][1]].rstrip("._- "), "tile": tile, "green": green,
                    "kind": names[_flat("".join(w for w, _ in words[-size:]))]}
    humps = [m.start() for m in re.finditer(r"(?<=[a-z0-9])[A-Z]", last)]      # RockBaseColor
    for at in humps:
        if _flat(last[at:]) in names:
            return {"set": stem[:words[-1][1] + at].rstrip("._- "), "tile": tile, "green": green,
                    "kind": names[_flat(last[at:])]}
    return {"set": stem, "kind": None, "tile": tile, "green": None}


def sets(paths, naming=None):
    """(sets, other files). A set is {"name", "maps": {kind: {"file", "tiles", "green"}}};
    `file` is the lowest tile, and `also` the files that read as a map another one already is."""
    names, found, other = table(naming), {}, []
    for path in sorted(paths, key=lambda p: os.path.basename(p).lower()):
        if os.path.splitext(path)[1].lower() not in PICTURES:
            continue
        name = read_name(path, names)
        if name["kind"] is None:
            other.append(path)
            continue
        group = found.setdefault(name["set"].lower(),
                                 {"name": name["set"], "maps": {}, "also": []})
        entry = group["maps"].get(name["kind"])
        if entry is None:
            group["maps"][name["kind"]] = {"file": path, "tiles": [name["tile"]] if name["tile"]
                                           else [], "green": name["green"]}
        elif name["tile"] and entry["tiles"] and name["tile"] not in entry["tiles"] and \
                tile_of(path)[0].lower() == tile_of(entry["file"])[0].lower() and \
                os.path.splitext(path)[1].lower() == os.path.splitext(entry["file"])[1].lower():
            entry["tiles"].append(name["tile"])
        else:
            group["also"].append(path)
    return [found[key] for key in sorted(found)], other


def tiles_beside(path):
    """Every tile of a picture, from the files next to it."""
    stem, tile = tile_of(path)
    if tile is None:
        return []
    folder, end = os.path.dirname(path), os.path.splitext(path)[1].lower()
    return sorted({tile_of(name)[1] for name in os.listdir(folder)
                   if os.path.splitext(name)[1].lower() == end
                   and tile_of(name)[1] and tile_of(name)[0].lower() == stem.lower()})


# The smallest and largest red, green and blue of each picture, in full size: a small bright
# spot on a black map must not be missed. The paths come in through the environment.
_RANGES = r"""
$ErrorActionPreference = 'Stop'
Add-Type -AssemblyName PresentationCore, WindowsBase
Add-Type -TypeDefinition 'public static class R { public static string Of(byte[] b) {
  var lo = new int[] {255,255,255}; var hi = new int[3];
  for (int i = 0; i + 3 < b.Length; i += 4) for (int c = 0; c < 3; c++) {
    int v = b[i + 2 - c]; if (v < lo[c]) lo[c] = v; if (v > hi[c]) hi[c] = v; }
  return string.Join(" ", lo) + " " + string.Join(" ", hi); } }'
foreach ($path in $env:LWMCP_PICTURES -split '\|') {
  try {
    $stream = [IO.File]::OpenRead($path)
    try {
      $frame = [Windows.Media.Imaging.BitmapDecoder]::Create($stream, 'PreservePixelFormat', 'OnLoad').Frames[0]
      $plain = New-Object Windows.Media.Imaging.FormatConvertedBitmap $frame, ([Windows.Media.PixelFormats]::Bgra32), $null, 0
      $bytes = New-Object byte[] ($plain.PixelWidth * $plain.PixelHeight * 4)
      $plain.CopyPixels($bytes, $plain.PixelWidth * 4, 0)
      [R]::Of($bytes)
    } finally { $stream.Dispose() }
  } catch { 'unread' }
}
"""


def ranges(paths):
    """{path: (lowest [r, g, b], highest)}, 0 to 255; a picture Windows can't read is missing."""
    paths, found = list(dict.fromkeys(paths)), {}
    if not paths:
        return found
    try:
        done = subprocess.run(
            ["powershell.exe", "-NoProfile", "-NonInteractive", "-Command", _RANGES],
            stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
            env=dict(os.environ, LWMCP_PICTURES="|".join(paths)), timeout=90,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
    except (OSError, subprocess.TimeoutExpired):
        return found
    for path, row in zip(paths, done.stdout.decode("utf-8", "replace").splitlines()):
        numbers = row.split()
        if len(numbers) == 6:
            numbers = [int(n) for n in numbers]
            found[path] = (numbers[:3], numbers[3:])
    return found


# Maps that do nothing when they are one value all over, and that value (None: any).
CAN_BE_BLANK = {"metallic": 0, "emissive": 0, "ao": 255, "opacity": 255, "height": None,
                "normal": None}


def blank(kind, found):
    """Why a map with these ranges (one for each tile) does nothing, or None."""
    if kind not in CAN_BE_BLANK or not found:
        return None
    lows = [n for low, _ in found for n in low]
    highs = [n for _, high in found for n in high]
    value = CAN_BE_BLANK[kind]
    if value is None:
        by_channel = [max(h[c] for _, h in found) - min(l[c] for l, _ in found) for c in range(3)]
        return "it is the same all over" if max(by_channel) <= 1 else None
    if min(lows) >= value - 1 and max(highs) <= value + 1:
        return "it is %s all over" % ("white" if value else "black")
    return None


# --- The graph --------------------------------------------------------------------

def _value(name, numbers):
    return ["{ " + name, "  { VariantParameter", "    3", "    0", "    { ParameterValue",
            "      " + numbers, "      0", "    }", "  }", "}"]


def _clip(path, tiled, linear):
    rows = ['{ Image', '  { Clip', '    { %s' % ("UDIM" if tiled else "Still"), '      "%s"' % path]
    rows += ["      10"] if tiled else []
    rows += ["    }", "    Times 0 0.033333335 30 0 0", "    Flags 80"]
    return rows + (["    Color_Space_RGB 0 0"] if linear else []) + ["  }", "}"]


def _mapped(uv, repeat):
    wrap = 1 if repeat else 0
    return (["Mapping 5", "Axis 2"] + _value("UTilesD", "1") + _value("VTilesD", "1")
            + _value("Scale", "1 1 1") + _value("Position", "0 0 0") + _value("Rotation", "0 0 0")
            + _value("Falloff", "0 0 0")
            + ["FalloffType 0", "WorldCoordinates 0", 'ReferenceObject ""', 'UV "%s"' % uv,
               "UseTime 0", "Time 0", "UTiling %d" % wrap, "VTiling %d" % wrap])


def image_data(path, uv, tiled=False, linear=False, invert=False, repeat=True, amount=1):
    return (_value("BgColor", "0 0 0") + _value("Opacity", "1")
            + ["PixelBlending 1", "UseMipmaps 1", "{ MipMapStrength", "  1", "}", "Blending 0",
               "InvertAlpha 0", "InvertColor %d" % bool(invert)]
            + _clip(path, tiled, linear) + _value("BumpAmp", "%.9g" % amount)
            + _mapped(uv, repeat))


def normal_data(path, uv, tiled=False, linear=False, flip_green=False, repeat=True, amount=1):
    return (["PixelBlending 1", "UseMipmaps 1", "{ MipMapStrength", "  1", "}", "InvertX 0",
             "InvertY %d" % bool(flip_green), "InvertZ 0"]
            + _clip(path, tiled, linear) + _value("BumpAmp", "%.9g" % amount)
            + _mapped(uv, repeat))


# What LightWave stores as a node's type, for every node made here. The Node Editor shows
# Vec Mul as Multiply; a type it doesn't know hangs Layout, so nothing else gets through.
_TYPES = {"Image": "Image", "NormalMap": "NormalMap", "Multiply": "Vec Mul", "Add": "Vec Add",
          "Principled BSDF": "Principled BSDF", "Standard": "Standard"}


def _server(kind, name, at, data, preview):
    return (['  Server "%s"' % _TYPES[kind], "  { Tag", '    RealName "%s"' % kind, '    Name "%s"' % name,
             "    Coordinates %d %d" % at, "    Mode 1", "    Selected 0", "    { Data"]
            + ["      " + row for row in data] + ["    }", '    Preview "%s"' % preview, "  }"])


def _blocks(lines):
    """[(name, lines)] of the nodes in a graph."""
    first = lines.index("{ Nodes")
    last = next(i for i in range(first, len(lines)) if lines[i] == "}")
    starts = [i for i in range(first, last) if re.match(r'^  Server "', lines[i])] + [last]
    found = []
    for a, b in zip(starts, starts[1:]):
        name = next(re.match(r'^    Name "(.*)"$', row) for row in lines[a:b]
                    if row.startswith('    Name "'))
        found.append((name.group(1), lines[a:b]))
    return found


def graph(lines, shader, name, nodes, wires):
    """The graph `lines` with its nodes replaced: its own Surface and Input, its shader node
    `name` when it has one (else a fresh `shader` called that), then `nodes` [(kind, name, (x, y), data, preview)] and `wires`
    [(node, input, from node, output)]."""
    kept = dict(_blocks(lines))
    first = lines.index("{ Nodes")
    out = lines[:first + 1] + kept["Surface"] + kept.get("Input", [])
    out += kept.get(name) or _server(shader, name, (60, 0), [], "Material")
    for node in nodes:
        out += _server(*node)
    out += ["}", "{ Connections"]
    for node, socket, source, output in [("Surface", "Material", name, "Material")] + list(wires):
        out += ['  NodeName "%s"' % node, '  InputName "%s"' % socket,
                '  InputNodeName "%s"' % source, '  InputOutputName "%s"' % output]
    return out + ["}", ""]


def _slot(kind, shader):
    """(shader input, output of the picture, inverted) for a plain map, or None."""
    principled = shader == SHADERS[0]
    return {
        "roughness": ("Roughness", "Luma", False) if principled else ("Glossiness", "Luma", True),
        "gloss": ("Roughness", "Luma", True) if principled else ("Glossiness", "Luma", False),
        "metallic": ("Metallic", "Luma", False) if principled else None,
        "specular": ("Specular", "Luma", False),
        "emissive": ("Luminous Color", "Color", False) if principled
        else ("Luminosity", "Luma", False),
        "height": ("Bump", "Bump", False),
    }.get(kind)


_INPUTS = {SHADERS[0]: ("Color", "Roughness", "Specular", "Luminous Color", "Metallic",
                        "Transparency", "Normal", "Bump"),
           SHADERS[1]: ("Color", "Luminosity", "Specular", "Glossiness", "Transparency",
                        "Normal", "Bump")}


def plan(maps, uv, shader, name, opacity="clip", bump=1, repeat=True, displace=None):
    """(nodes, wires, values to set on the shader, {map: what it feeds}, {map: why not used})
    for graph(). `maps` is {kind: {"file", "tiles", "green"}}; `name` is the shader node's.
    `displace` (factor, added) turns the height map into the surface's Displacement; it
    feeds Bump as well when `bump` is not 0."""
    principled = shader == SHADERS[0]
    nodes, wires, values, used, unused, count = [], {}, {}, {}, {}, [0]

    def picture(kind, invert=False, amount=1):
        count[0] += 1
        label = "Image (%d)" % count[0]
        entry = maps[kind]
        nodes.append(("Image", label, (420 if kind in ("color", "ao") else 240, 130 * len(nodes)),
                      image_data(entry["file"], uv, bool(entry["tiles"]),
                                 kind not in ("color", "emissive"), invert, repeat, amount),
                      "Color"))
        return label

    packed = picture("orm") if "orm" in maps else None
    if packed:
        used["orm"] = []
    shade = None
    if "ao" in maps and "color" in maps:
        shade = (picture("ao"), "Color")
    elif packed and "color" in maps and "ao" not in maps:
        shade = (packed, "Red")
    if "color" in maps:
        label = color = picture("color")
        wires["Color"] = (label, "Color")
        if shade:
            nodes.append(("Multiply", "Multiply (1)", (220, 0), [], "Result"))
            wires["Color"] = ("Multiply (1)", "Result")
            (used["orm"] if shade[0] == packed else used.setdefault("ao", [])).append(
                "Color, multiplied")
        used["color"] = ["Color"]
    if "ao" in maps and not shade:
        unused["ao"] = "it darkens a color map, and there is none"
    for kind, channel in (("roughness", "Green"), ("metallic", "Blue")):
        if packed and kind not in maps and not (kind == "roughness" and "gloss" in maps):
            if principled:
                wires[kind.capitalize()] = (packed, channel)
                used["orm"].append(kind.capitalize())
            else:
                unused["orm " + kind] = "a Standard shader has no such input for a packed map"
    for kind in ("roughness", "gloss", "metallic", "specular", "emissive", "height"):
        if kind not in maps:
            continue
        slot = _slot(kind, shader)
        if slot is None:
            unused[kind] = "a Standard shader has no Metallic"
        elif slot[0] in wires:
            unused[kind] = "%s is fed by another map" % slot[0]
        else:
            wires[slot[0]] = (picture(kind, slot[2], bump if kind == "height" else 1), slot[1])
            used[kind] = [slot[0]]
    if "emissive" in used and principled:
        values["Luminous"] = 1.0
    surface = []
    if displace and "height" in maps:
        source, moved = (wires["Bump"][0], "Luma"), []
        if not bump:
            del wires["Bump"]
            used["height"] = []
        for label, number in zip(("Multiply", "Add"), displace):
            if abs(number - (label == "Multiply")) > 1e-6:      # times 1 and plus 0 do nothing
                node = label + (" (2)" if shade and label == "Multiply" else " (1)")
                nodes.append((label, node, (120, 130 * len(nodes)),
                              _value("B", " ".join(["%.9g" % number] * 3)), "Result"))
                moved.append((node, "A") + source)
                source = (node, "Result")
        surface = [("Surface", "Displacement") + source] + moved
        used["height"].append("Displacement of the surface")
    if "opacity" in maps:
        label = picture("opacity", invert=True)
        if opacity == "clip":
            surface.append(("Surface", "Clip", label, "Luma"))
            used["opacity"] = ["Clip of the surface"]
        else:
            wires["Transparency"] = (label, "Luma")
            used["opacity"] = ["Transparency"]
    if "normal" in maps:
        entry = maps["normal"]
        nodes.append(("NormalMap", "NormalMap (1)", (240, 130 * len(nodes)),
                      normal_data(entry["file"], uv, bool(entry["tiles"]), True,
                                  entry.get("green") == "down", repeat), "Normal"))
        wires["Normal"] = ("NormalMap (1)", "Normal")
        used["normal"] = ["Normal"]
    out = surface + [(name, socket) + wires[socket] for socket in _INPUTS[shader]
                     if socket in wires]
    if shade:
        out += [("Multiply (1)", "A", color, "Color"),
                ("Multiply (1)", "B") + shade]
    return nodes, out, values, used, unused


def held(lines):
    """{node: {"file", "tiled", "linear"}} of the pictures in a graph as LightWave gives it."""
    found = {}
    for name, block in _blocks(lines):
        rows = [row.strip() for row in block]
        for at, row in enumerate(rows):
            if row in ("{ UDIM", "{ Still"):
                end = next((r for r in rows[at:] if r.startswith("Color_Space_RGB ")), None)
                found[name] = {"file": rows[at + 1].strip('"'), "tiled": row == "{ UDIM",
                               "linear": end == "Color_Space_RGB 0 0"}
    return found


def wires_of(lines):
    """{(node, input, from node, output)} of a graph."""
    if "{ Connections" not in lines:
        return set()
    rows = re.findall(r'^ *(NodeName|InputName|InputNodeName|InputOutputName) "(.*)"$',
                      "\n".join(lines[lines.index("{ Connections"):]), re.M)
    words = [word for _, word in rows]
    return {tuple(words[i:i + 4]) for i in range(0, len(words), 4)}


def other_nodes(lines):
    """The nodes that replacing the material would lose: all but plain shaders."""
    return [name for name, _ in _blocks(lines)
            if name not in ("Surface", "Input") and not re.match(
                r"(%s) \(\d+\)$" % "|".join(SHADERS), name)]
