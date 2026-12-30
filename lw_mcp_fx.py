"""LightWave's FX plug-ins (ClothFX, collision, gravity): which number in a
saved plug-in block is which panel setting, and LightWave's FX windows
(PLAN.md "FX plug-ins").

The blocks carry no field names. Each position below was found by changing the
setting in Layout's panel and comparing the saved scene before and after."""
import math
import re

# The progress window Generic_FX_Start opens, and LightWave's crash dialog.
BUSY_WINDOW = "Dynamics Calculating"
CRASH_WINDOW = "LightWave crash reporter"

# Menu order in the FX_Collision panel: the block saves the position.
COLLISION_TYPES = ("sphere", "box", "plane", "object", "object_subdiv", "infinite",
                   "object_advanced")
COLLISION_MODES = ("bounce", "stick", "erase", "event", "scatter", "attract")


def _number(line, word, percent=False, signed=False, mirror=None):
    return {"type": "number", "line": line, "word": word, "percent": percent,
            "signed": signed, "mirror": mirror}


def _vector(line, word):
    return {"type": "vector", "line": line, "word": word}


def _name(line):
    return {"type": "name", "line": line}


def _choice(line, word, names):
    return {"type": "choice", "line": line, "word": word, "names": names}


KINDS = {
    "cloth": {
        "plugin": "FX_MotionDrive", "header": "ver 3", "starts": {},
        "fields": {
            "gravity": _vector(4, 0),
            "resolution": _number(4, 3),
            "weight": _number(5, 0, mirror=0),
            "spring": _number(5, 1, mirror=1),
            "viscosity": _number(5, 2, mirror=2),
            "resistance": _number(5, 3, mirror=3),
            "sub_structure": _number(5, 4, mirror=4),
            "hold_structure": _number(5, 5, mirror=5),
            "compress_stress_percent": _number(7, 2, percent=True),
            "stretch_limit_percent": _number(7, 3, percent=True),
            "collision_offset": _number(8, 0),
            "bound_percent": _number(8, 1, percent=True),
            "friction_percent": _number(8, 2, percent=True),
            "fix_force_percent": _number(8, 3, percent=True),
            "fix": _name(30),
            "collision_detect": _name(31),
        },
    },
    "collision": {
        "plugin": "FX_Collision", "header": "format 2",
        "starts": {1: "collision", 2: "collision"},
        "fields": {
            "mode": _choice(1, 1, COLLISION_MODES),
            "radius": _number(1, 2),
            "bounce_percent": _number(1, 3, percent=True),
            "type": _choice(1, 4, COLLISION_TYPES),
            "friction_power": _number(1, 6),
            "fix_power": _number(1, 7),
            "roughness_percent": _number(2, 1, percent=True),
            "probability_percent": _number(2, 2, percent=True),
        },
    },
    "gravity": {
        "plugin": "FX_Gravity", "header": "format 1", "starts": {2: "g0"},
        "fields": {"gravity": _vector(2, 1)},
    },
}


def kind_of(plugin):
    return next((kind for kind, spec in KINDS.items() if spec["plugin"] == plugin), None)


def _is_number(value, signed):
    return (isinstance(value, (int, float)) and not isinstance(value, bool)
            and math.isfinite(value) and (signed or value >= 0))


def check(kind, settings):
    """What is wrong with a request, or None."""
    if kind not in KINDS:
        return "kind must be one of: " + ", ".join(sorted(KINDS))
    fields = KINDS[kind]["fields"]
    if not isinstance(settings, dict) or not settings:
        return "settings must be a non-empty object of: " + ", ".join(fields)
    unknown = [name for name in settings if name not in fields]
    if unknown:
        return "%s has no setting %s - it has: %s" % (kind, ", ".join(map(str, unknown)),
                                                      ", ".join(fields))
    for name, value in settings.items():
        field = fields[name]
        if field["type"] == "number" and not _is_number(value, field["signed"]):
            return "%s must be a number%s" % (name, "" if field["signed"] else " of 0 or more")
        if field["type"] == "vector" and not (
                isinstance(value, list) and len(value) == 3
                and all(_is_number(part, True) for part in value)):
            return "%s must be a list of 3 numbers [x, y, z]" % name
        if field["type"] == "choice" and value not in field["names"]:
            return "%s must be one of: %s" % (name, ", ".join(field["names"]))
        if field["type"] == "name" and not (value is None or (
                isinstance(value, str) and value.strip() and "\n" not in value
                and "\r" not in value)):
            return ('%s must be a point set or surface name, "all", or "none"' % name)
    return None


def _words(line):
    """The line split so that word n is at index 2n+1 and the spacing is kept."""
    return re.split(r"(\S+)", line)


def _value_lines(lines):
    """The lines holding the cloth's six envelope-able values, which repeat the
    numbers of its Basic tab. The same kind of group appears twice earlier."""
    found = [i + 1 for i, line in enumerate(lines[:-1]) if line.strip() == "{ ParameterValue"]
    return found[-6:]


def _expect(kind, lines):
    """Raise ValueError unless `lines` look like the block this was mapped on."""
    spec = KINDS[kind]
    problem = ValueError("this %s block is not in the layout the settings were mapped on, so "
                         "it was left alone - lw_get_plugin_settings shows it" % spec["plugin"])
    if not lines or lines[0].strip() != spec["header"]:
        raise problem
    for field in spec["fields"].values():
        if field["line"] >= len(lines):
            raise problem
        if field["type"] != "name":
            last = field["word"] + (2 if field["type"] == "vector" else 0)
            if len(lines[field["line"]].split()) <= last:
                raise problem
    for number, word in spec["starts"].items():
        if lines[number].split()[:1] != [word]:
            raise problem
    if kind == "cloth":
        values = _value_lines(lines)
        basic = lines[5].split()
        if len(values) != 6 or any(float(lines[at]) != float(basic[n])
                                   for n, at in enumerate(values)):
            raise problem


def decode(kind, lines):
    """The named settings of a block; ValueError when it isn't the known layout."""
    _expect(kind, lines)
    out = {}
    for name, field in KINDS[kind]["fields"].items():
        line = lines[field["line"]]
        if field["type"] == "name":
            text = line.strip()
            out[name] = {"<non>": "none", "<all>": "all"}.get(text, text)
            continue
        words = line.split()
        at = field["word"]
        if field["type"] == "vector":
            out[name] = [float(word) for word in words[at:at + 3]]
        elif field["type"] == "choice":
            number = int(float(words[at]))
            names = field["names"]
            out[name] = names[number] if 0 <= number < len(names) else number
        else:
            out[name] = round(float(words[at]) * (100 if field["percent"] else 1), 7)
    return out


def encode(kind, lines, settings):
    """A copy of the block with `settings` (already passed to check) written in."""
    _expect(kind, lines)
    out = list(lines)

    def put(line, word, value):
        parts = _words(out[line])
        parts[2 * word + 1] = "%.10g" % value
        out[line] = "".join(parts)

    values = _value_lines(lines) if kind == "cloth" else []
    for name, value in settings.items():
        field = KINDS[kind]["fields"][name]
        line = field["line"]
        if field["type"] == "name":
            word = "<non>" if value in (None, "none") else "<all>" if value == "all" else value
            old = out[line]
            out[line] = old[:len(old) - len(old.lstrip())] + word + old[len(old.rstrip()):]
        elif field["type"] == "vector":
            for offset, part in enumerate(value):
                put(line, field["word"] + offset, part)
        elif field["type"] == "choice":
            put(line, field["word"], field["names"].index(value))
        else:
            stored = value / 100.0 if field["percent"] else value
            put(line, field["word"], stored)
            if field["mirror"] is not None:
                put(values[field["mirror"]], 0, stored)
    return out


def window_titles():
    """The titles of the visible windows on this desktop, or None where they
    can't be listed (not Windows)."""
    try:
        import ctypes
        from ctypes import wintypes
        user32 = ctypes.windll.user32
        callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    except (ImportError, AttributeError):
        return None
    titles = []

    def visit(window, _):
        if user32.IsWindowVisible(window):
            title = ctypes.create_unicode_buffer(200)
            user32.GetWindowTextW(window, title, 200)
            titles.append(title.value)
        return True

    user32.EnumWindows(callback(visit), 0)
    return titles
