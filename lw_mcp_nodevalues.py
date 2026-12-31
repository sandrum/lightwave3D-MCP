"""The values of LightWave's simple nodes (Color, Scalar, Image, Gradient, the
textures...) in the text of a saved node graph. Principled BSDF and the other
materials store theirs in another form, which lw_mcp_ring.py reads. Used by
server.py; not a plug-in, and nothing here talks to LightWave. The forms are in
PLAN.md "Values of simple nodes"."""
import re

SIZES = {"vparam": 1, "vparam3": 3}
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
    """The file of an Image block; "" without one, None if it isn't a still."""
    clip = _child(lines, first, last, "{ Clip")
    if not clip:
        return ""
    still = _child(lines, clip[0], clip[1], "{ Still")
    if not still:
        return None
    return lines[still[0] + 1].strip().strip('"')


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
            if entry["name"] in ("Attributes", "Texture"):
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


def with_value(lines, found, value):
    """The lines with one value replaced. `value` fits the type: a list of
    numbers for a vparam, a number, a text, a path, or a list of gradient keys."""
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
            out += [pad + "  { Clip", pad + "    { Still",
                    pad + '      "%s"' % value.replace("\\", "/"), pad + "    }", pad + "  }"]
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


def layers(lines, node):
    """The texture layers of a Color, Scalar or Bump Layer node, the lowest first,
    or None for another node. Each is a dict; its "curves" are its animated values,
    {name: [a curve per number]}. A layer in an unknown form is {"type":
    "unsupported"}."""
    span = _data(lines, node)
    for header in ("{ Texture", "{ Texture", "{ TextureBlock"):
        span = span and _child(lines, *span, header)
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
