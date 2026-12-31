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
