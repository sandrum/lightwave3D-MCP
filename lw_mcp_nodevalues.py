"""The values of LightWave's simple nodes (Color, Scalar, Image, Gradient, the
textures...) in the text of a saved node graph. Principled BSDF and the other
materials store theirs in another form, which lw_mcp_ring.py reads. Used by
server.py; not a plug-in, and nothing here talks to LightWave. The forms are in
PLAN.md "Values of simple nodes"."""
import math
import re

SIZES = {"vparam": 1, "vparam3": 3}
TILES = "<UDIM>"        # stands for the tile number in the file name of a tile set
_KEY_PARTS = (("position", "Position", 1), ("color", "Color", 3), ("alpha", "Alpha", 1))


def _end(lines, start):
    """The line that closes the block opened on line `start`."""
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


def _parts(lines, first, last):
    """(first line, last line, text) of each line or block directly inside a block."""
    i = first + 1
    while i < last:
        text = lines[i].strip()
        stop = _end(lines, i) if text.startswith("{") else i
        yield i, stop, text
        i = stop + 1


def _child(lines, first, last, header):
    return next(((a, b) for a, b, text in _parts(lines, first, last) if text == header), None)


def _data(lines, node):
    """(first, last) line of a node's Data block, or None."""
    try:
        start = lines.index("{ Nodes")
    except ValueError:
        return None
    for a, b, text in _parts(lines, start, _end(lines, start)):
        if text == "{ Tag" and any(t == 'Name "%s"' % node for _, _, t in _parts(lines, a, b)):
            return _child(lines, a, b, "{ Data")
    return None


def _curve(lines, first, last):
    rows = [lines[i].split() for i in range(first + 1, last)]
    behaviors = next((r for r in rows if r and r[0] == "Behaviors"), ("", 1, 1))
    return {"keys": [{"value": float(r[1]), "time": float(r[2]), "shape": int(r[3])}
                     for r in rows if r and r[0] == "Key"],
            "behaviors": (int(behaviors[1]), int(behaviors[2]))}


def _variant(lines, first, last):
    """The number(s) in a block holding a VariantParameter, or None."""
    outer = _child(lines, first, last, "{ VariantParameter")
    block = outer and _child(lines, outer[0], outer[1], "{ ParameterValue")
    if not block:
        return None
    try:
        stored = [float(word) for word in lines[block[0] + 1].split()]
        curves = [_curve(lines, a, b) for a, b, text in _parts(lines, *block)
                  if text == "{ Envelope"]
    except (ValueError, IndexError):
        return None
    kind = {1: "vparam", 3: "vparam3"}.get(len(stored))
    if not kind or len(curves) not in (0, len(stored)):
        return None
    return {"type": kind, "value": stored, "curves": curves, "block": block}


def _picture(lines, first, last):
    """The file of an Image block, with TILES for the number of a tile set; "" without
    one, None if it is neither a still nor a tile set."""
    clip = _child(lines, first, last, "{ Clip")
    if not clip:
        return ""
    still = _child(lines, clip[0], clip[1], "{ Still")
    if still:
        return lines[still[0] + 1].strip().strip('"')
    tiled = _child(lines, clip[0], clip[1], "{ UDIM")
    path = lines[tiled[0] + 1].strip().strip('"') if tiled else ""
    named = re.sub(r"\d{4}(?=\.[^./\\]+$)", TILES, path)
    return named if named != path else None


def marked_linear(lines, found):
    """Whether the picture of an image value is marked as linear color."""
    first, last = found["block"]
    return any(row.strip() == "Color_Space_RGB 0 0" for row in lines[first:last])


def _gradient_keys(lines, first, last):
    keys = []
    for a, b, text in _parts(lines, first, last):
        if text.startswith("ShowInput "):
            keys.append({"position": None, "color": None, "alpha": None, "mode": 0})
        elif text.startswith("Mode "):
            keys[-1]["mode"] = int(text.split()[1])
        for name, header, size in _KEY_PARTS:
            if text == "{ " + header:
                found = _variant(lines, a, b)
                if not found or found["curves"] or len(found["value"]) != size:
                    return None
                keys[-1][name] = found["value"] if size == 3 else found["value"][0]
    return None if any(None in key.values() for key in keys) else keys


def values(lines, node):
    """Every value of a simple node: {"name", "type", "value", "curves", "block"
    (its lines)}. `type` is vparam, vparam3, number, text, image or keys;
    "unsupported" has the value None. Empty for other nodes."""
    data = _data(lines, node)
    if not data:
        return []
    found = []
    for a, b, text in _parts(lines, *data):
        entry = {"type": "unsupported", "value": None, "curves": [], "block": (a, b)}
        if text.startswith("{ "):
            entry["name"] = text[2:]
            if entry["name"] == "Texture" or entry["name"].endswith("Attributes"):
                continue
            variant = _variant(lines, a, b)
            inside = [t for _, _, t in _parts(lines, a, b)]
            if variant:
                entry.update(variant)
            elif entry["name"] == "Image":
                path = _picture(lines, a, b)
                if path is not None:
                    entry.update(type="image", value=path)
            elif entry["name"] == "Keys":
                keys = _gradient_keys(lines, a, b)
                if keys is not None:
                    entry.update(type="keys", value=keys)
            elif len(inside) == 1 and re.match(r"-?[\d.]+(e[-+]?\d+)?$", inside[0]):
                entry.update(type="number", value=float(inside[0]), block=(a + 1, a + 1))
        else:
            name, _, rest = text.partition(" ")
            entry["name"] = name
            if re.match(r'".*"$', rest):
                entry.update(type="text", value=rest[1:-1])
            else:
                try:
                    entry.update(type="number", value=float(rest))
                except ValueError:
                    pass
        found.append(entry)
    return found


def plain(name):
    """LightWave shows "Small Scale" for what it stores as SmallScale."""
    return re.sub(r"\s", "", str(name)).lower()


def find(lines, node, name):
    """The one value called `name`, or None."""
    every = values(lines, node)
    return (next((v for v in every if v["name"] == name), None)
            or next((v for v in every if plain(v["name"]) == plain(name)), None))


def _numbers(parts):
    return " ".join("%.9g" % float(part) for part in parts)


def with_numbers(lines, found, stored, curves=()):
    """The lines with the stored number(s) and envelopes of a vparam replaced."""
    first, last = found["block"]
    pad = lines[last][:len(lines[last]) - len(lines[last].lstrip())] + "  "
    out = [pad + _numbers(stored), pad + str(len(curves))]
    for curve in curves:
        out += [pad + "{ Envelope", pad + "  %d" % len(curve["keys"])]
        out += [pad + "  Key %r %r %d 0 0 0 0 0 0" % (k["value"], k["time"], k["shape"])
                for k in curve["keys"]]
        out += [pad + "  Behaviors %d %d" % tuple(curve["behaviors"]), pad + "}"]
    return lines[:first + 1] + out + lines[last:]


def _wrapped(pad, header, parts):
    return [pad + "{ " + header, pad + "  { VariantParameter", pad + "    3", pad + "    0",
            pad + "    { ParameterValue", pad + "      " + _numbers(parts), pad + "      0",
            pad + "    }", pad + "  }", pad + "}"]


def with_value(lines, found, value, linear=False, tile=1001):
    """The lines with one value replaced. `value` fits the type: a list of
    numbers for a vparam, a number, a text, a path, or a list of gradient keys. For a
    picture, `linear` marks its color space and `tile` is the first of a tile set."""
    kind = found["type"]
    if kind in SIZES:
        return with_numbers(lines, found, value)
    first, last = found["block"]
    pad = lines[first][:len(lines[first]) - len(lines[first].lstrip())]
    if kind == "number":
        name = lines[first].strip().split(" ")
        out = [pad + " ".join(name[:-1] + ["%.9g" % value])]
    elif kind == "text":
        out = [pad + '%s "%s"' % (found["name"], value)]
    elif kind == "image":
        out = [pad + "{ Image"]
        if value:
            tiled = TILES in value
            path = value.replace("\\", "/").replace(TILES, str(tile))
            out += [pad + "  { Clip", pad + "    { %s" % ("UDIM" if tiled else "Still"),
                    pad + '      "%s"' % path]
            out += [pad + "      10"] if tiled else []
            out.append(pad + "    }")
            if tiled or linear:
                out += [pad + "    Times 0 0.033333335 30 0 0", pad + "    Flags 80"]
            out += [pad + "    Color_Space_RGB 0 0"] if linear else []
            out.append(pad + "  }")
        out.append(pad + "}")
    else:
        out = [pad + "{ Keys"]
        for n, key in enumerate(value):
            out += [pad + "  ShowInput 0", pad + '  Name "Key (%d)"' % (n + 1)]
            for name, header, size in _KEY_PARTS:
                out += _wrapped(pad + "  ", header, key[name] if size == 3 else [key[name]])
            out += [pad + "  Lock 0", pad + "  Mode %d" % key["mode"]]
        out.append(pad + "}")
    return lines[:first] + out + lines[last + 1:]


# --- Texture layers: Color Layer, Scalar Layer, Bump Layer --------------------------
# The older layered textures (PLAN.md "Texture layers").

LAYER_KINDS = {"{ ImageMap": "image", "{ Procedural": "procedural", "{ Gradient": "gradient"}
BLENDS = ("normal", "subtractive", "difference", "multiply", "divide", "alpha",
          "texture displacement", "additive")
_PROJECTIONS = ("planar", "cylindrical", "spherical", "cubic", "front", "uv")
_WRAPS = ("reset", "repeat", "mirror", "edge")
_FALLOFFS = ("cubic", "spherical", "linear x", "linear y", "linear z")
_AXES = ("x", "y", "z")
_FRACTAL = ("frequencies", "contrast", "small_power")
# What the numbers of LightWave's own patterns are, in order (from its library).
_PATTERNS = {
    "Turbulence": _FRACTAL, "Fractal Noise": _FRACTAL, "fBm": _FRACTAL,
    "Smoky1": _FRACTAL + ("turbulence",), "Smoky2": _FRACTAL + ("turbulence",),
    "Smoky3": _FRACTAL + ("turbulence",),
    "Crumple": ("frequencies", "small_power"),
    "Crust": ("coverage", "ledge_level", "ledge_width"),
    "Dots": ("dot_diameter", "fuzzy_edge_width"),
    "Grid": ("line_thickness", "fuzzy_edge_width"),
    "Brick": ("mortar_thickness", "fuzzy_edge_width"),
    "Bump Array": ("radius", "spacing"),
    "Wood": ("frequencies", "turbulence", "ring_spacing", "ring_sharpness"),
    "Marble": ("frequencies", "turbulence", "vein_spacing", "vein_sharpness")}


def _named(names, number):
    number = int(number)
    return names[number] if 0 <= number < len(names) else number


def _unquoted(text):
    return text.strip().strip('"')


def _layer(lines, first, last, curves):
    """One `{ Texture` block as a dict; its animated values go in `curves`."""
    blocks, words = {}, {}
    for a, b, text in _parts(lines, first, last):
        if text.startswith("{ "):
            blocks[text] = (a, b)
        else:
            name, _, words[name] = text.partition(" ")

    def held(name, span, skip=0):
        """The numbers of `{ Name`, `<numbers>`, `<curve count>`, `{ Envelope`s."""
        inside = list(_parts(lines, *span))
        found = [_curve(lines, a, b) for a, b, text in inside if text == "{ Envelope"]
        if found:
            curves[name] = found
        numbers = [float(word) for word in inside[skip][2].split()]
        return numbers if len(numbers) > 1 else numbers[0]

    header = next(text for text in LAYER_KINDS if text in blocks)
    top = {text.split(" ")[0]: text.partition(" ")[2]
           for _, _, text in _parts(lines, *blocks[header]) if not text.startswith("{")}
    opacity = _child(lines, *blocks[header], "{ Opacity")
    out = {"type": LAYER_KINDS[header], "on": top["Enable"] != "0",
           "blend": _named(BLENDS, next(_parts(lines, *opacity))[2]),
           "opacity": held("opacity", opacity, 1), "inverted": top["Negative"] != "0"}
    if header == "{ Gradient":
        numbers = [float(word) for word in words["KeyFloats"].split()]
        out.update(input=_unquoted(words["ParamName"]), start=float(words["GradStart"]),
                   end=float(words["GradEnd"]),
                   keys=[{"position": numbers[5 * n], "color": numbers[5 * n + 1:5 * n + 4],
                          "alpha": numbers[5 * n + 4], "mode": int(mode)}
                         for n, mode in enumerate(words["KeyInts"].split())])
        if _unquoted(words["ItemName"]) != "(none)":
            out["input_item"] = _unquoted(words["ItemName"])
        return out
    if header == "{ Procedural":
        value = [float(word) for word in words["TextureValue"].split()]
        out["value"] = value if len(value) > 1 else value[0]
        inside = [text for _, _, text in _parts(lines, *blocks["{ Func"])]
        out["pattern"] = _unquoted(inside[0])
        names = _PATTERNS.get(out["pattern"], ())
        if len(names) == len(inside) - 1:
            out["settings"] = dict(zip(names, map(float, inside[1:])))
        else:
            out["settings"] = [line.strip() for line in
                               lines[blocks["{ Func"][0] + 2:blocks["{ Func"][1]]]
    else:
        out["image"] = _picture(lines, *blocks["{ Image"])
        out["projection"] = _named(_PROJECTIONS, words["Projection"])
        if words.get("VertexMap"):
            out["uv_map"] = _unquoted(words["VertexMap"])
        out["wrap"] = [_named(_WRAPS, word) for word in words["WrapOptions"].split()]
        out["wrap_amount"] = [held("wrap_amount_width", blocks["{ WidthWrap"]),
                              held("wrap_amount_height", blocks["{ HeightWrap"])]
        smooth, strength = words["AntiAliasing"].split()
        out["antialiasing"] = float(strength) if smooth != "0" else 0.0
        out["pixel_blending"] = words["PixelBlending"] != "0"
    if "{ TextureAmplitude" in blocks:
        out["bump_amplitude"] = held("bump_amplitude", blocks["{ TextureAmplitude"])
    if out.get("projection") == "uv":
        return out                          # its place and size are not used
    out["axis"] = _named(_AXES, words["Axis"])
    place = blocks["{ TextureMap"]
    for name, title in (("position", "{ Center"), ("size", "{ Size"), ("rotation", "{ Rotation")):
        out[name] = held(name, _child(lines, *place, title))
    fall = _child(lines, *place, "{ Falloff")
    amount = held("falloff", fall, 1)
    if any(amount) or "falloff" in curves:
        out["falloff"] = {"shape": _named(_FALLOFFS, next(_parts(lines, *fall))[2]),
                          "amount": amount}
    rest = dict(text.partition(" ")[::2] for _, _, text in _parts(lines, *place)
                if not text.startswith("{"))
    if _unquoted(rest["RefObject"]) != "(none)":
        out["reference_object"] = _unquoted(rest["RefObject"])
    out["world_coordinates"] = rest["Coordinates"] != "0"
    return out


def _texture_block(lines, node):
    """(first, last) line of a layer node's TextureBlock, or None for another node."""
    span = _data(lines, node)
    for header in ("{ Texture", "{ Texture", "{ TextureBlock"):
        span = span and _child(lines, *span, header)
    return span


def layers(lines, node):
    """The texture layers of a Color, Scalar or Bump Layer node, the lowest first,
    or None for another node. Each is a dict; its "curves" are its animated values,
    {name: [a curve per number]}. A layer in an unknown form is {"type":
    "unsupported"}."""
    span = _texture_block(lines, node)
    if not span:
        return None
    found = []
    for a, b, text in _parts(lines, *span):
        if text == "{ Texture":
            curves = {}
            try:
                entry = _layer(lines, a, b, curves)
            except (KeyError, ValueError, IndexError, StopIteration, TypeError):
                entry, curves = {"type": "unsupported"}, {}
            found.append(dict(entry, curves=curves))
    return found


# --- Writing layers ---------------------------------------------------------------

# Patterns seen in files LightWave saved, with usual settings. An unknown name could
# hang Layout, as an unknown node type does.
PATTERNS = {
    "Turbulence": (3, 0, 0.5), "Fractal Noise": (3, 0.5, 0.5), "fBm": (3, 0, 0.5),
    "Smoky1": (3, 0, 0.5, 0), "Smoky3": (3, 0, 0.5, 0), "Crumple": (4, 0.75),
    "Crust": (0.4, 0.5, 0.3), "Dots": (0.5, 0.1), "Grid": (0.1, 0), "Brick": (0.1, 0),
    "Honeycomb": (0.1, 0), "Bump Array": (0.1, 0.2), "Wood": (3, 2, 0.01, 3)}
_SHAPES = ("spline", "linear", "stepped")
_COMMON = ("on", "blend", "opacity", "inverted")
_PLACE = ("axis", "position", "size", "rotation", "falloff", "world_coordinates")
LAYER_SETTINGS = {
    "image": _COMMON + ("image", "projection", "uv_map", "wrap", "wrap_amount", "antialiasing",
                        "pixel_blending", "bump_amplitude") + _PLACE,
    "procedural": _COMMON + ("value", "pattern", "settings") + _PLACE,
    "gradient": _COMMON + ("input", "input_item", "start", "end", "keys")}
_TITLES = {kind: title for title, kind in LAYER_KINDS.items()}


def _is_number(value):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value))


def _want_numbers(name, value, count):
    parts = value if isinstance(value, list) else [value]
    if len(parts) != count or not all(map(_is_number, parts)):
        raise ValueError("%s takes %s" % (name, {1: "one number"}.get(
            count, "a list of %d numbers" % count)))
    return parts


def _want_flag(name, value):
    if not isinstance(value, bool):
        raise ValueError("%s takes true or false" % name)
    return int(value)


def _want_name(name, value, names):
    if value not in names:
        raise ValueError("%s is one of: %s" % (name, ", ".join(names)))
    return list(names).index(value)


def _want_text(name, value):
    if not isinstance(value, str) or re.search(r'["\r\n]', value):
        raise ValueError("%s takes a text without quotes" % name)
    return value


class _Block(object):
    """One layer's lines, `{ Texture` to `}`, for editing line by line, so whatever
    isn't named stays as it is."""

    def __init__(self, lines):
        self.lines = list(lines)

    def span(self, *path):
        span = (0, len(self.lines) - 1)
        for title in path:
            span = _child(self.lines, *span, title)
            if span is None:
                raise ValueError("this layer has no %s" % title[2:])
        return span

    def row(self, path, index, text):
        """Replace the `index`th entry directly inside the block at `path`."""
        at = list(_parts(self.lines, *self.span(*path)))[index][0]
        self.lines[at] = self._pad(at) + text

    def word(self, path, name, text, after=None):
        """Replace the line `name ...`, adding it after block `after` if it isn't
        there. An empty `text` removes it."""
        span = self.span(*path)
        at = next((a for a, _, line in _parts(self.lines, *span)
                   if line.startswith(name + " ")), None)
        if at is None:
            if text and after:
                end = self.span(*path + (after,))[1]
                self.lines.insert(end + 1, self._pad(end) + "%s %s" % (name, text))
            elif text:
                raise ValueError("this layer has no %s" % name)
        elif text:
            self.lines[at] = self._pad(at) + "%s %s" % (name, text)
        else:
            del self.lines[at]

    def body(self, path, texts):
        """Replace everything inside the block at `path`."""
        first, last = self.span(*path)
        pad = self._pad(last) + "  "
        self.lines[first + 1:last] = [pad + text for text in texts]

    def _pad(self, at):
        line = self.lines[at]
        return line[:len(line) - len(line.lstrip())]


def _write_pattern(block, layer, pattern, settings):
    """The pattern's block, from a name and/or settings (a dict, or all as a list)."""
    pattern = layer["pattern"] if pattern is None else _want_text("pattern", pattern)
    same = pattern == layer["pattern"]
    if not same and pattern not in PATTERNS:
        raise ValueError("pattern is one of: %s" % ", ".join(PATTERNS))
    names = _PATTERNS.get(pattern, ())
    now = layer["settings"] if same else list(PATTERNS[pattern])
    if isinstance(now, dict):
        now = [now[name] for name in names]
    if settings is not None:
        if same and not all(re.match(r"-?[\d.]", str(v)) for v in now):
            raise ValueError("the settings of the pattern %s can't be changed here" % pattern)
        if isinstance(settings, dict):
            if set(settings) - set(names) or not names:
                raise ValueError("the settings of %s are %s" % (
                    pattern, ", ".join(names) or "a list of %d numbers" % len(now)))
            now = [settings.get(name, held) for name, held in zip(names, now)]
        else:
            now = _want_numbers("settings of " + pattern, settings, len(now))
    elif same:
        return
    if not all(map(_is_number, map(_as_number, now))):
        raise ValueError("the settings of %s take numbers" % pattern)
    now = [_as_number(v) for v in now]
    if names[:1] == ("frequencies",) and now[0] != int(now[0]):
        raise ValueError("frequencies takes a whole number")
    block.body(("{ Func",), ['"%s"' % pattern] + ["%.9g" % v for v in now])


def _as_number(value):
    try:
        return float(value) if isinstance(value, str) else value
    except ValueError:
        return None


def _write_keys(block, value):
    if not isinstance(value, list) or not value:
        raise ValueError("keys takes a list of {position, color, alpha, shape}")
    rows = []
    for key in value:
        if (not isinstance(key, dict) or set(key) - {"position", "color", "alpha", "shape"}
                or "position" not in key or "color" not in key):
            raise ValueError("each gradient key is {position, color, alpha, shape}: %r" % (key,))
        rows.append(_want_numbers("position", key["position"], 1)
                    + _want_numbers("color", key["color"], 3)
                    + _want_numbers("alpha", key.get("alpha", 1), 1)
                    + [_want_name("shape", key.get("shape", "linear"), _SHAPES)])
    rows.sort(key=lambda row: row[0])
    block.word((), "KeyFloats", _numbers(v for row in rows for v in row[:5]))
    block.word((), "KeyInts", " ".join(str(row[5]) for row in rows))


def _write(block, layer, name, value):
    """Change one setting (not the pattern) of a layer's lines."""
    top = (_TITLES[layer["type"]],)
    place = ("{ TextureMap",)
    if name in ("on", "inverted"):
        block.word(top, {"on": "Enable", "inverted": "Negative"}[name],
                   str(_want_flag(name, value)))
    elif name == "blend":
        block.row(top + ("{ Opacity",), 0, str(_want_name(name, value, BLENDS)))
    elif name == "opacity":
        block.row(top + ("{ Opacity",), 1, _numbers(_want_numbers(name, value, 1)))
    elif name == "value":
        count = len(layer["value"]) if isinstance(layer["value"], list) else 1
        block.word((), "TextureValue", _numbers(_want_numbers(name, value, count)))
    elif name == "image":
        path = _want_text(name, value).replace("\\", "/")
        block.body(("{ Image",), ["{ Clip", "  { Still", '    "%s"' % path, "  }", "}"]
                   if path else [])
    elif name == "projection":
        block.word((), "Projection", str(_want_name(name, value, _PROJECTIONS)))
    elif name == "uv_map":
        text = _want_text(name, value)
        block.word((), "VertexMap", text and '"%s"' % text, after="{ HeightWrap")
    elif name == "wrap":
        if not isinstance(value, list) or len(value) != 2:
            raise ValueError("wrap takes [width, height], each one of: " + ", ".join(_WRAPS))
        block.word((), "WrapOptions", " ".join(str(_want_name(name, v, _WRAPS)) for v in value))
    elif name == "wrap_amount":
        for title, number in zip(("{ WidthWrap", "{ HeightWrap"), _want_numbers(name, value, 2)):
            block.row((title,), 0, _numbers([number]))
    elif name == "antialiasing":
        number = _want_numbers(name, value, 1)[0]
        block.word((), "AntiAliasing", "%d %s" % (number > 0, _numbers([number or 1])))
    elif name == "pixel_blending":
        block.word((), "PixelBlending", str(_want_flag(name, value)))
    elif name == "bump_amplitude":
        block.row(("{ TextureAmplitude",), 0, _numbers(_want_numbers(name, value, 1)))
    elif name == "axis":
        block.word((), "Axis", str(_want_name(name, value, _AXES)))
    elif name in ("position", "size", "rotation"):
        numbers = _want_numbers(name, value, 3)
        if name == "rotation":
            numbers = [math.radians(v) for v in numbers]
        title = {"position": "{ Center", "size": "{ Size", "rotation": "{ Rotation"}[name]
        block.row(place + (title,), 0, _numbers(numbers))
    elif name == "falloff":
        if not isinstance(value, dict) or set(value) != {"shape", "amount"}:
            raise ValueError('falloff takes {"shape": ..., "amount": [x, y, z]}')
        shape = _want_name("falloff shape", value["shape"], _FALLOFFS)
        block.row(place + ("{ Falloff",), 0, str(shape))
        block.row(place + ("{ Falloff",), 1, _numbers(_want_numbers(name, value["amount"], 3)))
    elif name in ("input", "input_item"):
        block.word((), {"input": "ParamName", "input_item": "ItemName"}[name],
                   '"%s"' % (_want_text(name, value) or "(none)"))
    elif name == "world_coordinates":
        block.word(place, "Coordinates", str(_want_flag(name, value)))
    elif name in ("start", "end"):
        block.word((), {"start": "GradStart", "end": "GradEnd"}[name],
                   _numbers(_want_numbers(name, value, 1)))
    else:
        _write_keys(block, value)


def _changed(block_lines, settings):
    """One layer's lines with `settings` (named as `layers` names them, rotation in
    degrees) changed. Raises ValueError."""
    curves = {}
    try:
        layer = _layer(block_lines, 0, len(block_lines) - 1, curves)
    except (KeyError, IndexError, StopIteration, TypeError, ValueError):
        raise ValueError("this layer has a form this tool doesn't handle - not changed")
    allowed = LAYER_SETTINGS[layer["type"]]
    for name in settings:
        if name not in allowed:
            raise ValueError("%s layers have no %s; they have: %s" % (
                layer["type"], name, ", ".join(allowed)))
        if any(moving == name or name == "wrap_amount" and moving.startswith(name)
               for moving in curves):
            raise ValueError("%s is animated, so its plain value is overridden - not changed"
                             % name)
    block = _Block(block_lines)
    for name, value in settings.items():
        if name not in ("pattern", "settings"):
            _write(block, layer, name, value)
    if "pattern" in settings or "settings" in settings:
        _write_pattern(block, layer, settings.get("pattern"), settings.get("settings"))
    return block.lines


def _new_layer(kind, color, bump):
    """The lines of a plain new layer. `color`: the node wants colors, not numbers;
    `bump`: its pictures have a bump amplitude."""
    def curve(title, *rows):
        return ["{ " + title] + ["  " + row for row in rows] + ["}"]

    def inside(rows):
        return ["  " + row for row in rows]
    out = ([_TITLES[kind], '  "(0)"', "  Channel 1954051186"]
           + inside(curve("Opacity", "0", "1", "0")) + ["  Enable 1", "  Negative 0", "}"])
    if kind == "gradient":
        out += ['ParamName "Previous Layer"', 'ItemName "(none)"', "GradStart 0", "GradEnd 1",
                "GradRepeat 0", "KeyFloats 0 0 0 0 1 1 1 1 1 1", "KeyInts 1 1"]
    else:
        out += (["{ TextureMap"] + inside(curve("Center", "0 0 0", "0") + curve("Size", "1 1 1", "0")
                                          + curve("Rotation", "0 0 0", "0")
                                          + curve("Falloff", "0", "0 0 0", "0"))
                + ['  RefObject "(none)"', "  Coordinates 0", "}"])
    if kind == "procedural":
        out += ["Axis 2", "TextureValue " + ("0.8 0.8 0.8" if color else "0.8")]
        out += curve("Func", '"Turbulence"', *["%.9g" % v for v in PATTERNS["Turbulence"]])
    elif kind == "image":
        out += ["Projection 0", "Axis 2", "{ Image", "}", "WrapOptions 1 1"]
        out += curve("WidthWrap", "1", "0") + curve("HeightWrap", "1", "0")
        out += ["AntiAliasing 1 1", "PixelBlending 1"]
        out += curve("TextureAmplitude", "1", "0") if bump else []
    return ["{ Texture"] + inside(out) + ["}"]


def _kind_of_node(lines, node):
    first = _data(lines, node)[0]
    start = max(n for n in range(first) if lines[n].strip().startswith("RealName "))
    return _unquoted(lines[start].strip()[len("RealName "):])


def _put_layers(lines, node, blocks):
    """The graph with a node's layers replaced by `blocks`, lowest first. LightWave
    sorts layers by the number in their header, so those are written anew."""
    first, last = _texture_block(lines, node)
    pad = lines[last][:len(lines[last]) - len(lines[last].lstrip())] + "  "
    step = max(1, min(16, 255 // max(1, len(blocks))))
    out = []
    for n, block in enumerate(blocks):
        text = [line.strip() for line in block]
        at = next(i for i, line in enumerate(text) if re.match(r'"\(-?\d+\)"$', line))
        text[at] = '"(%d)"' % (-128 + step * n)
        depth = 0                   # LightWave skips lines that are not indented by depth
        for line in text:
            depth -= line == "}"
            out.append(pad + "  " * depth + line)
            depth += line.startswith("{")
    return lines[:first + 1] + out + lines[last:]


def _blocks(lines, node):
    span = _texture_block(lines, node)
    if span is None:
        raise ValueError("%s is not a Color Layer, Scalar Layer or Bump Layer node" % node)
    return [lines[a:b + 1] for a, b, text in _parts(lines, *span) if text == "{ Texture"]


def _pick(blocks, layer):
    if isinstance(layer, bool) or not isinstance(layer, int) or not 0 <= layer < len(blocks):
        raise ValueError("no layer %r: the node has %s" % (layer, (
            "layers 0 to %d, the lowest first" % (len(blocks) - 1)) if blocks else "no layers"))
    return layer


def with_layer_changed(lines, node, layer, settings):
    """The graph with settings of layer number `layer` (0 is the lowest) changed."""
    blocks = _blocks(lines, node)
    layer = _pick(blocks, layer)
    blocks[layer] = _changed(blocks[layer], settings)
    return _put_layers(lines, node, blocks)


def with_layer_added(lines, node, kind, settings, at=None):
    """(the graph with a new layer, its number). `at` is that number; None is on top."""
    blocks = _blocks(lines, node)
    if kind not in _TITLES:
        raise ValueError("a layer is one of: %s" % ", ".join(_TITLES))
    at = len(blocks) if at is None else at
    if isinstance(at, bool) or not isinstance(at, int) or not 0 <= at <= len(blocks):
        raise ValueError("at takes a number from 0 (the lowest) to %d (on top)" % len(blocks))
    if len(blocks) >= 255:
        raise ValueError("the node is full")
    real = _kind_of_node(lines, node)
    new = _new_layer(kind, real == "Color Layer", real == "Bump Layer")
    blocks.insert(at, _changed(new, settings))
    return _put_layers(lines, node, blocks), at


def with_layer_removed(lines, node, layer):
    blocks = _blocks(lines, node)
    del blocks[_pick(blocks, layer)]
    return _put_layers(lines, node, blocks)
