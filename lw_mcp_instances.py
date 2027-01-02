"""LightWave's built-in instancer (InstanceGenerator) as its block in a scene file.

An object holds instancers; each puts copies of source objects somewhere. Reading, building and
changing the block is plain text work, so nothing here talks to LightWave. What the numbers mean
was measured in renders: PLAN.md "Instances".
"""
import math
import re

PLUGIN = "InstanceGenerator"
FILE_CLASS = "InstancerHandler"
# Type numbers. 3 is known by elimination, and only these can be made: the others need
# something more on the object (particles, a chain of control nulls).
KINDS = {0: "item", 1: "points", 2: "polygons", 3: "particles", 4: "surface", 5: "grid",
         6: "ring", 7: "path", 8: "spline"}
MAKEABLE = ("grid", "ring", "surface", "points", "polygons", "path")
NEEDS_MESH = ("surface", "points", "polygons")
AXES = ("x", "y", "z")
ALONG = {"trail": (1, 1), "ahead": (1, 0), "fixed": (0, 0)}     # UseTime, Follow
DISPLAYS = ("none", "point", "box", "wireframe", "front_face_wireframe", "solid", "textured")
_SEED = 0x10000000      # LightWave's own seeds start here
MANY = 10000            # more copies than this are not drawn in the viewport unless asked

GENERATOR_KEYS = {
    "grid": ("counts", "spacing"), "ring": ("count", "radius", "axis", "start", "end", "rise"),
    "surface": ("count", "even", "relax", "surfaces"), "points": ("count",),
    "polygons": ("count",), "path": ("count", "seconds", "along", "start_frame", "end_frame")}
SOURCE_KEYS = ("item", "weight", "scale", "stretch", "rotation", "offset", "align",
               "own_transform", "display", "active")


# --- The text ---------------------------------------------------------------------

def _num(value):
    return "%.9g" % value


def _param(pad, name, numbers):
    return [pad + "{ " + name, pad + "  { VariantParameter", pad + "    3", pad + "    0",
            pad + "    { ParameterValue", pad + "      " + " ".join(map(_num, numbers)),
            pad + "      0", pad + "    }", pad + "  }", pad + "}"]


def _end(lines, start):
    depth = 0
    for i in range(start, len(lines)):
        text = lines[i].strip()
        if text.startswith("{"):
            depth += 1
        elif text == "}":
            depth -= 1
            if depth == 0:
                return i
    raise ValueError("the instancer's block is not complete")


class _Fields(object):
    """The settings directly inside a block, found by name. `lines` is changed in place,
    and never in length, except by `surfaces`."""

    def __init__(self, lines, first, last):
        self.lines, self.rows = lines, {}
        i = first
        while i < last:
            text = lines[i].strip()
            if text.startswith("{"):
                self.rows.setdefault(text[1:].strip().split()[0], i)
                i = _end(lines, i)
            elif text:
                self.rows.setdefault(text.split()[0], i)
            i += 1

    def _row(self, name):
        if name not in self.rows:
            raise ValueError("this instancer has no %s" % name)
        return self.rows[name]

    def plain(self, name):
        return self.lines[self._row(name)].strip().split(None, 1)[1]

    def whole(self, name):
        return int(self.plain(name))

    def set_plain(self, name, value):
        row = self._row(name)
        pad = self.lines[row][:len(self.lines[row]) - len(self.lines[row].lstrip())]
        self.lines[row] = "%s%s %s" % (pad, name, value)

    def _value_row(self, name):
        row = self._row(name)
        block = self.lines[row].strip().startswith("{")
        for i in range(row, _end(self.lines, row) if block else row):
            if self.lines[i].strip() == "{ ParameterValue":
                return i + 1
        raise ValueError("%s has a form this tool does not know" % name)

    def animated(self, name):
        return self.lines[self._value_row(name) + 1].strip() != "0"

    def numbers(self, name):
        return [float(part) for part in self.lines[self._value_row(name)].split()]

    def set_numbers(self, name, values):
        if self.animated(name):
            raise ValueError("%s is animated, which overrides a plain value - not changed" % name)
        row = self._value_row(name)
        pad = self.lines[row][:len(self.lines[row]) - len(self.lines[row].lstrip())]
        self.lines[row] = pad + " ".join(map(_num, values))


def _layout(lines):
    """(rows of the `{ Meshes` block, [(id, name, first row, closing row)])."""
    top = next((i for i, line in enumerate(lines) if line.strip() == "{ Meshes"), None)
    if top is None:
        raise ValueError("this is not an instancer's block")
    bottom, sources, i = _end(lines, top), [], top + 1
    while i < bottom:
        found = re.match(r'\s*ItemID ([0-9A-Fa-f]{8}) "(.*)"\s*$', lines[i])
        if found:
            close = _end(lines, i + 1)
            sources.append((found.group(1), found.group(2), i, close))
            i = close
        i += 1
    return (top, bottom), sources


def _whole_block(lines):
    top = next(i for i, line in enumerate(lines) if line.strip() == "{ " + PLUGIN)
    return top, _end(lines, top)


# --- Reading ----------------------------------------------------------------------

def _tidy(values):
    out = [round(value, 6) + 0.0 for value in values]
    return [int(v) if v == int(v) else v for v in out]


def _range(fields, name, turn=lambda v: v):
    """One value, or [lowest, highest] when each copy gets a random one."""
    if fields.whole(name + "Mode"):
        parts = [_tidy(map(turn, fields.numbers(name + end))) for end in ("Min", "Max")]
        return [p[0] if len(p) == 1 else p for p in parts]
    value = _tidy(map(turn, fields.numbers(name)))
    return value[0] if len(value) == 1 else value


def read(body):
    """The settings of an instancer, under the names the tools use."""
    _, sources = _layout(body)
    top, bottom = _whole_block(body)
    fields = _Fields(body, top + 1, bottom)
    kind = KINDS.get(fields.whole("Type"), "type %d" % fields.whole("Type"))
    out = {"kind": kind}
    if kind == "grid":
        out["counts"] = [fields.whole("Rectangle%sInstances" % axis) for axis in "XYZ"]
        out["spacing"] = _tidy(fields.numbers("Rectangle%sSpacing" % axis)[0] for axis in "XYZ")
    elif kind in ("points", "polygons"):
        every = fields.whole("MaxPoints" if kind == "points" else "MaxPolygons")
        out["count"] = "all" if every else fields.whole("Instances")
    else:
        out["count"] = fields.whole("Instances")
    if kind == "ring":
        out["radius"] = _tidy(fields.numbers("RadialRadius"))[0]
        out["axis"] = AXES[fields.whole("RadialAxis")]
        for key, name in (("start", "RadialStartAngle"), ("end", "RadialEndAngle")):
            out[key] = round(math.degrees(fields.numbers(name)[0]), 3)
        out["rise"] = _tidy(fields.numbers("RadialOffset"))[0]
    elif kind == "surface":
        out["even"] = fields.whole("SurfaceType") == 1
        out["relax"] = fields.whole("Relax")
        out["surfaces"] = _surface_rows(body)[1]
    elif kind == "path":
        out["seconds"] = _tidy(fields.numbers("PathDistances"))[0]
        switches = (fields.whole("UseTime"), fields.whole("Follow"))
        out["along"] = next((name for name, pair in ALONG.items() if pair == switches), "other")
        out["start_frame"] = float(fields.plain("PathStartFrame"))
        out["end_frame"] = float(fields.plain("PathEndFrame"))
    out["seed"] = fields.whole("InstanceSeed") - _SEED
    moving = [name for name in fields.rows if _is_animated(fields, name)]
    out["sources"] = [_read_source(body, source) for source in sources]
    if moving:
        out["animated"] = moving
    return out


def _is_animated(fields, name):
    try:
        return fields.animated(name)
    except ValueError:
        return False


def _read_source(body, source):
    item_id, name, first, close = source
    fields = _Fields(body, first + 2, close)
    out = {"item": name, "id": item_id, "active": fields.whole("Active") != 0,
           "weight": _tidy(fields.numbers("Weight"))[0],
           "scale": _range(fields, "Scale"),
           "stretch": _range(fields, "Stretch", lambda v: v + 1),
           "rotation": _range(fields, "Rotation", lambda v: round(math.degrees(v), 3)),
           "offset": _range(fields, "Offset"),
           "align": {0: "none", 1: "normal"}.get(fields.whole("Alignment"), "other"),
           "own_transform": fields.whole("TransformMode") == 0}
    number = fields.whole("DrawMode")
    out["display"] = DISPLAYS[number] if 0 <= number < len(DISPLAYS) else number
    if fields.whole("UseNodes"):
        out["uses_nodes"] = True
    moving = [name for name in fields.rows if _is_animated(fields, name)]
    if moving:
        out["animated"] = moving
    return out


def copies(settings):
    """How many copies the settings ask for, or None where the mesh decides."""
    if settings["kind"] == "grid":
        x, y, z = settings["counts"]
        return x * y * z
    return settings["count"] if isinstance(settings.get("count"), int) else None


# --- Checking what was asked for --------------------------------------------------

def _is_number(value):
    return isinstance(value, (int, float)) and not isinstance(value, bool) and math.isfinite(value)


def _number(key, value, least=None):
    if not _is_number(value) or (least is not None and value < least):
        raise ValueError("%s must be a number%s" % (key, "" if least is None else
                                                    " of at least %g" % least))
    return float(value)


def _integer(key, value, least, most=2 ** 31 - 1):
    if isinstance(value, bool) or not isinstance(value, int) or not least <= value <= most:
        raise ValueError("%s must be a whole number from %d" % (key, least))
    return value


def _three(key, value):
    if not isinstance(value, (list, tuple)) or len(value) != 3 or not all(map(_is_number, value)):
        raise ValueError("%s must be three numbers" % key)
    return [float(part) for part in value]


def _one_or_two(key, value, check):
    """([value], None) or (None, [lowest, highest]) from one value or a pair."""
    try:
        return [check(key, value)], None
    except ValueError:
        if isinstance(value, (list, tuple)) and len(value) == 2:
            try:
                return None, [check(key, part) for part in value]
            except ValueError:
                pass
    shape = "a number" if check is _number else "three numbers"
    raise ValueError("%s must be %s, or two of them [lowest, highest] for a random one each"
                     % (key, shape))


def _set_range(fields, name, key, value, check, turn=lambda v: v):
    fixed, pair = _one_or_two(key, value, check)
    def stored(part):
        return [turn(v) for v in (part if isinstance(part, list) else [part])]
    fields.set_plain(name + "Mode", 0 if fixed else 1)
    for end, part in (("", fixed[0]),) if fixed else (("Min", pair[0]), ("Max", pair[1])):
        fields.set_numbers(name + end, stored(part))


def _set_source(lines, source, wanted):
    fields = _Fields(lines, source[2] + 2, source[3])
    for key, value in wanted.items():
        if key == "item":
            continue
        if key not in SOURCE_KEYS:
            raise ValueError("a source has no %s; it takes %s" % (key, ", ".join(SOURCE_KEYS)))
        if key == "weight":
            fields.set_numbers("Weight", [_number(key, value, 0)])
        elif key == "scale":
            _set_range(fields, "Scale", key, value, _number)
        elif key == "stretch":
            _set_range(fields, "Stretch", key, value, _three, lambda v: v - 1)
        elif key == "rotation":
            _set_range(fields, "Rotation", key, value, _three, math.radians)
        elif key == "offset":
            _set_range(fields, "Offset", key, value, _three)
        elif key == "align":
            if value not in ("none", "normal"):
                raise ValueError("align must be none or normal")
            fields.set_plain("Alignment", int(value == "normal"))
        elif key == "display":
            if value not in DISPLAYS:
                raise ValueError("display must be one of: " + ", ".join(DISPLAYS))
            fields.set_plain("DrawMode", DISPLAYS.index(value))
        else:
            if not isinstance(value, bool):
                raise ValueError("%s must be true or false" % key)
            if key == "active":
                fields.set_plain("Active", int(value))
            else:
                fields.set_plain("TransformMode", int(not value))


def _surface_rows(lines):
    """(rows that hold the surface names, the names). One name is on the line after its
    count; several are on one line or in a block."""
    rows, names, i = [], [], 0
    while i < len(lines):
        text = lines[i].strip()
        last = _end(lines, i) if text == "{ SurfaceName" else i
        if re.match(r"(\{ )?Surface(Count|Name)\b", text):
            rows += range(i, last + 1)
            for line in lines[i:last + 1]:
                names += re.findall(r'"([^"]*)"', line)
        i = last + 1
    return rows, names


def _set_surfaces(lines, names):
    """Only these surfaces get copies; an empty list means all. Several names must share a
    line: a SurfaceName line for each hangs LightWave."""
    if not isinstance(names, (list, tuple)) or not all(
            isinstance(name, str) and name and not re.search(r'["\r\n]', name) for name in names):
        raise ValueError("surfaces must be a list of surface names")
    old = set(_surface_rows(lines)[0])
    lines[:] = [line for i, line in enumerate(lines) if i not in old]
    row = next(i for i, line in enumerate(lines) if re.match(r"\s*Relax ", line)) + 1
    if names:
        lines[row:row] = ["  SurfaceCount %d" % len(names),
                          "  SurfaceName " + " ".join('"%s"' % name for name in names)]


def _set_generator(lines, settings):
    """Change the settings that say where the copies go. Checks them against the kind."""
    def fields():
        top, bottom = _whole_block(lines)
        return _Fields(lines, top + 1, bottom)
    kind = KINDS.get(fields().whole("Type"))
    allowed = GENERATOR_KEYS.get(kind, ()) + ("seed",)
    strange = [key for key in settings if key not in allowed]
    if strange:
        raise ValueError("a %s instancer has no %s; it takes %s"
                         % (kind, ", ".join(strange), ", ".join(allowed)))
    for key, value in settings.items():
        now = fields()
        if key == "count":
            switch = {"points": "MaxPoints", "polygons": "MaxPolygons"}.get(kind)
            if switch:
                now.set_plain(switch, int(value == "all"))
            if not (switch and value == "all"):
                now.set_plain("Instances", _integer(key, value, 1))
        elif key == "counts":
            if not isinstance(value, (list, tuple)) or len(value) != 3:
                raise ValueError("counts must be three whole numbers")
            for axis, number in zip("XYZ", value):
                now.set_plain("Rectangle%sInstances" % axis, _integer(key, number, 1))
        elif key == "spacing":
            for axis, number in zip("XYZ", _three(key, value)):
                now.set_numbers("Rectangle%sSpacing" % axis, [number])
        elif key == "radius":
            now.set_numbers("RadialRadius", [_number(key, value)])
        elif key == "axis":
            if value not in AXES:
                raise ValueError("axis must be x, y or z")
            now.set_plain("RadialAxis", AXES.index(value))
        elif key in ("start", "end"):
            now.set_numbers("Radial%sAngle" % key.capitalize(), [math.radians(_number(key, value))])
        elif key == "rise":
            now.set_numbers("RadialOffset", [_number(key, value)])
        elif key == "even":
            if not isinstance(value, bool):
                raise ValueError("even must be true or false")
            now.set_plain("SurfaceType", int(value))
        elif key == "relax":
            now.set_plain("Relax", _integer(key, value, 1))
        elif key == "surfaces":
            _set_surfaces(lines, value)
        elif key == "seconds":
            if not _number(key, value, 0):
                raise ValueError("seconds must be above 0")
            now.set_numbers("PathDistances", [float(value)])
        elif key == "along":
            if value not in ALONG:
                raise ValueError("along must be one of: " + ", ".join(ALONG))
            now.set_plain("UseTime", ALONG[value][0])
            now.set_plain("Follow", ALONG[value][1])
        elif key == "start_frame":
            now.set_plain("PathStartFrame", _num(_number(key, value)))
        elif key == "end_frame":
            now.set_plain("PathEndFrame", _num(_number(key, value)))
        elif key == "seed":
            now.set_plain("InstanceSeed", _SEED + _integer(key, value, 0, 2 ** 30))


# --- Building ---------------------------------------------------------------------

def _source_lines(item_id, name):
    """A source as LightWave writes it, with its defaults, except that the copies go exactly
    where the instancer puts them instead of carrying the original's place along."""
    pad = "      "
    lines = ['    ItemID %s "%s"' % (item_id, name), "    { ItemData",
             pad + "Mesh %d" % int(item_id, 16), pad + "Active 1", pad + "Color 8",
             pad + "DrawMode 2"]
    for key, value in (("Weight", 1), ("TimeScale", 1), ("TimeOffset", 0)):
        lines += _param(pad, key, [value])
    lines += [pad + text for text in ("Hierarchy 0", "TransformMode 1", "TimeVariations a",
                                      "Alignment 0", "SplineCoordinates 0")]
    lines += _param(pad, "AreaScale", [0]) + _param(pad, "NeutralScaleFactor", [1])
    lines += [pad + "UseWorldScale 0"]
    for key, mode, usual, low, high in (
            ("Scale", 0, [1], [0.5], [1]), ("Stretch", 0, [0] * 3, [0] * 3, [0] * 3),
            ("Rotation", 0, [0] * 3, [0] * 3, [0] * 3), ("Offset", 0, [0] * 3, [0] * 3, [0] * 3)):
        lines.append(pad + "%sMode %d" % (key, mode))
        if key == "Rotation":
            lines.append(pad + "RotationCoord 0")
        lines += (_param(pad, key, usual) + _param(pad, key + "Min", low)
                  + _param(pad, key + "Max", high))
    lines += [pad + "UseNodes 0"] + [pad + text for text in _NODES.split("\n")]
    lines += [pad + 'TargetItem ""', pad + "TargetMode 0", pad + "TargetAxis 0", "    }"]
    return lines


_NODES = """{ Nodes
  { Root
    Location 0 0
    Zoom 1
    Disabled 1
  }
  Version 1
  { Nodes
    Server "InstanceGenerator"
    { Tag
      RealName "InstanceGenerator"
      Name "InstanceGenerator"
      Coordinates -10 -10
      Mode 1
      { Data
      }
      Preview ""
      Placement 2
    }
    Server "Input"
    { Tag
      RealName "Input"
      Name "Input"
      Coordinates -30 -10
      Mode 1
      { Data
      }
      Preview "ID Index"
      Placement 1
    }
  }
  { Connections
  }
}"""


def _generator_lines(kind, number):
    lines = ["Version 3", "{ " + PLUGIN, "  { Meshes", "  }", '  GroupName ""',
             '  EnvelopeGroupName "%s (%d)"' % (PLUGIN, number),
             "  Type %d" % next(k for k, name in KINDS.items() if name == kind),
             "  Instances 1", "  MaxPoints 0", "  MaxPolygons 0", "  SurfaceType 0", "  Relax 1",
             "  RectangleXInstances 5", "  RectangleYInstances 5", "  RectangleZInstances 5"]
    def add(*params):
        for key, value in params:
            lines.extend(_param("  ", key, value))
    add(*[("Rectangle%sSpacing" % axis, [1]) for axis in "XYZ"])
    lines.append("  RadialAxis 1")
    add(("RadialRadius", [1]), ("RadialStartAngle", [0]), ("RadialEndAngle", [2 * math.pi]),
        ("RadialOffset", [0]), ("PathDistances", [0.1]), ("DistanceJitter", [0]),
        ("TimeOffset", [0]))
    lines.append("  UseTime 1")
    add(("TimeScale", [1]))
    lines.append("  Follow 1")
    add(("PathOffset", [0, 0, 0]), ("OffsetFrequency", [0]))
    lines.extend(["  UseLocalOffset 1", "  ScaleMotionOnly 1", "  PathStartFrame 0",
                  "  PathEndFrame 30"])
    add(("SplineSeparation", [0]), ("SplineOffset", [0]))
    lines.extend(["  { SplineDistribute", "    0", "  }", "  DisplayScale 1",
                  "  InstanceSeed %d" % _SEED, "  MotionBlurTimeSlices 10", "}"])
    return lines


def _put_sources(lines, wanted):
    """Make `wanted` ([{id, name, ...settings}]) the list of sources. One that is there
    already keeps its settings, nodes and animation."""
    (top, bottom), now = _layout(lines)
    have = {}       # the same object can be a source twice, such as at two sizes
    for source in now:
        have.setdefault(source[0].upper(), []).append(lines[source[2]:source[3] + 1])
    kept = [have[entry["id"].upper()].pop(0) if have.get(entry["id"].upper())
            else _source_lines(entry["id"], entry["name"]) for entry in wanted]
    lines[top + 1:bottom] = [line for block in kept for line in block]
    for entry, source in zip(wanted, _layout(lines)[1]):
        _set_source(lines, source, {key: value for key, value in entry.items()
                                    if key not in ("id", "name")})


def build(kind, sources, settings, number=1):
    """The body lines of a new instancer. Raises ValueError."""
    if kind not in MAKEABLE:
        raise ValueError("kind must be one of: " + ", ".join(MAKEABLE))
    if kind in ("ring", "surface", "path") and "count" not in settings:
        raise ValueError("a %s instancer needs a count" % kind)
    lines = _generator_lines(kind, number)
    _set_generator(lines, {**({"count": "all"} if kind in ("points", "polygons") else {}),
                           **settings})
    _put_sources(lines, sources)
    total = copies(read(lines))
    if total is not None and total > MANY:
        for entry, source in zip(sources, _layout(lines)[1]):
            if "display" not in entry:
                _set_source(lines, source, {"display": "none"})
    return lines


def change(body, settings=None, sources=None):
    """The body with some settings changed; `sources`, if given, replaces the list."""
    lines = list(body)
    if settings:
        _set_generator(lines, settings)
    if sources is not None:
        _put_sources(lines, sources)
    return lines


def differences(wanted, got):
    """The settings LightWave did not keep, as dotted names."""
    def near(a, b):
        if _is_number(a) and _is_number(b):
            return abs(a - b) <= 1e-4 * max(1.0, abs(a))
        if isinstance(a, list) and isinstance(b, list):
            return len(a) == len(b) and all(map(near, a, b))
        return a == b
    a, b = read(wanted), read(got)
    lost = [key for key in a if key != "sources" and not near(a[key], b.get(key))]
    if len(a["sources"]) != len(b["sources"]):
        return lost + ["sources"]
    for one, other in zip(a["sources"], b["sources"]):
        lost += ["%s.%s" % (one["item"], key) for key in one
                 if key not in ("item", "id") and not near(one[key], other.get(key))]
    return lost
