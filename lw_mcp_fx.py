"""LightWave's FX plug-ins: which number in a
saved plug-in block is which panel setting, and LightWave's FX windows
(PLAN.md "FX plug-ins").

The blocks carry no field names. Each position below was found by changing the
setting in Layout's panel and comparing the saved scene before and after, or by
loading known numbers and reading them off the panel."""
import math
import re

# The progress window Generic_FX_Start opens, and LightWave's crash dialog.
BUSY_WINDOW = "Dynamics Calculating"
CRASH_WINDOW = "LightWave crash reporter"

# Menu order in the FX_Collision panel: the block saves the position.
COLLISION_TYPES = ("sphere", "box", "plane", "object", "object_subdiv", "infinite",
                   "object_advanced")
COLLISION_MODES = ("bounce", "stick", "erase", "event", "scatter", "attract")
WIND_MODES = ("direction", "explosion", "rotation_y", "cylinder_explosion", "turbulence",
              "doughnut", "drag", "random", "vortex", "sticky_wind", "hemisphere", "path",
              "animation_path")
NOZZLES = ("box", "sphere", "object_vertices", "object_normal", "cone", "object_surface",
           "object_line", "parent_collision", "parent_emitter", "parent_emitter_end",
           "child_pivots")
PARTICLE_INTERACTIONS = ("none", "push", "bounce", "drag", "crowd")
OPERATOR_MODES = ("none", "square", "invert", "quad", "inverse_square", "inverse_quad")
VECTOR_LIMITS = ("none", "x", "y", "z", "x_local", "y_local", "z_local", "xy", "yz", "zx",
                 "xy_local", "yz_local", "zx_local", "object_radius", "normal", "normal_front",
                 "normal_back")
IMPACT_EFFECTS = ("roll", "force", "none", "stop")


def _number(line, word, percent=False, signed=False, mirror=None):
    return {"type": "number", "line": line, "word": word, "percent": percent,
            "signed": signed, "mirror": mirror}


def _vector(line, word):
    return {"type": "vector", "line": line, "word": word}


def _whole(line, word, signed=False):
    """A number saved without decimals. LightWave takes the rest of one written
    with decimals for the next value: ".25" was asked for as a file, and Layout
    crashed."""
    return {"type": "whole", "line": line, "word": word, "signed": signed}


def _flag(line, word):
    return {"type": "flag", "line": line, "word": word}


def _name(line, numbered=False):
    """A map or surface. A `numbered` line has a number before the name."""
    return {"type": "name", "line": line, "numbered": numbered}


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
    "metalink": {
        "plugin": "FX_MetaLink", "header": "ver 1", "length": 2, "starts": {},
        "fields": {"smoothing": _flag(1, 0)},
    },
    "metalink_morph": {
        "plugin": "FX_MetaLink_Morph", "header": "ver 1", "length": 2, "starts": {},
        "fields": {"morph_mode": _choice(1, 0, ("off", "one_time", "every_time"))},
    },
    # Header, number of links, one line per link, piece mode. Written by
    # server._put_hard_link, as another mode needs an empty list of links.
    "hardlink": {
        "plugin": "FX_HardLink", "header": "ver 3", "starts": {},
        "fields": {"piece_mode": _choice(-1, 0, ("parts", "one_piece", "point_set"))},
    },
    "wind": {
        "plugin": "FX_Wind", "header": "format 1",
        "starts": {1: "windflag", 2: "w0", 3: "ts", 4: "tv"},
        "fields": {
            "mode": _choice(1, 1, WIND_MODES),
            "blend": _choice(1, 5, ("add", "max", "overwrite", "heavy_wind")),
            "size_effect": _choice(1, 6, ("wind", "region")),
            "falloff": _choice(1, 4, ("linear", "inverse_distance", "off", "distance")),
            "radius": _number(1, 2),
            "power_percent": _number(1, 3, percent=True, signed=True),
            "spiral_amount_percent": _number(3, 4, percent=True, signed=True),
            "spiral_thickness_percent": _number(3, 5, percent=True),
            "wind": _vector(2, 1),
            "turbulence_size": _vector(3, 1),
            "turbulence_vector": _vector(4, 1),
        },
    },
    "particles": {
        "plugin": "FX_Emitter", "header": "format 1",
        "starts": {1: "s0", 2: "p0", 3: "v0", 4: "g0", 5: "b0", 6: "ve"},
        "fields": {
            "birth_rate": _number(5, 2),
            "generate_by": _choice(5, 5, ("frame", "second", "speed", "collision_event",
                                          "wind", "wind_speed")),
            "nozzle": _choice(5, 3, NOZZLES),
            "size_effect": _choice(5, 4, ("size", "size_density_mass", "size_density_speed",
                                          "speed", "speed_density_mass", "mass",
                                          "mass_density_speed")),
            "key_effect": _choice(5, 10, ("none", "key", "key_envelope", "parent_key",
                                          "parent_key_envelope")),
            "generator_size": _vector(1, 1),
            "particle_limit": _whole(2, 4),
            "fixed_start": _flag(5, 12),
            "start_frame": _whole(5, 11, signed=True),
            "weight": _number(6, 1),
            "weight_random": _number(6, 3),
            "particle_size": _number(6, 8),
            "particle_size_random": _number(6, 9),
            "resistance": _number(6, 2),
            "resistance_random": _number(6, 4),
            "life_frames": _number(5, 6),
            "life_random": _number(5, 7),
            "fixed_random": _flag(4, 4),
            "show_id": _flag(5, 18),
            "show_size": _flag(5, 19),
            "output_size": _flag(6, 17),
            "show_particles": _flag(5, 22),
            "world_coordinates": _flag(5, 1),
            "velocity_percent": _number(5, 9, percent=True, signed=True),
            "velocity": _vector(3, 1),
            "explosion": _number(5, 8, signed=True),
            "vibration": _number(6, 5),
            "vibration_min_percent": _number(6, 10, percent=True),
            "threshold1": _number(6, 6),
            "threshold2": _number(6, 7),
            "gravity": _vector(4, 1),
            "center": _vector(2, 1),
            "position_blur_percent": _number(3, 5, percent=True),
            "parent_motion_percent": _number(3, 4, percent=True, signed=True),
            "max_speed": _number(6, 12),
            "loop_frame": _whole(5, 13),
            "record_step": _whole(5, 20),
            "rotation": _choice(6, 16, ("none", "align_to_path", "random")),
            "self_interaction": _choice(5, 15, PARTICLE_INTERACTIONS),
            "interaction": _choice(5, 16, PARTICLE_INTERACTIONS),
            "interaction_force_percent": _number(6, 14, percent=True, signed=True),
            "interaction_viscosity_percent": _number(6, 13, percent=True),
            "detect_interaction": _flag(5, 17),
        },
    },
    "soft": {
        "plugin": "FX_Distortion", "header": "ver 4", "starts": {}, "length": 120,
        "fields": {
            "delay_frames": _whole(27, 0),
            "delay_map": _name(26, numbered=True),
            "motion_force_percent": _number(6, 0, percent=True, signed=True),
            "motion_delay": _flag(27, 1),
            "wind_force_percent": _number(14, 0, percent=True, signed=True),
            "wind_delay": _flag(27, 2),
            "force": _number(22, 0, signed=True),
            "force_direction": _choice(27, 4, ("x", "y", "z")),
            "force_delay": _flag(27, 3),
            "force_by_key": _flag(27, 5),
            "operator1_map": _name(28),
            "operator1_mode": _choice(30, 0, OPERATOR_MODES),
            "operator1_size_percent": _number(30, 2, percent=True, signed=True),
            "operator1_wave_cycle": _number(30, 3),
            "operator1_wave_size": _number(30, 4),
            "operator2_map": _name(29),
            "operator2_mode": _choice(30, 1, OPERATOR_MODES),
            "operator2_size_percent": _number(30, 5, percent=True, signed=True),
            "operator2_wave_cycle": _number(30, 6),
            "operator2_wave_size": _number(30, 7),
            "operator1_motion_operator2_wind": _flag(30, 8),
            "operator2_last": _flag(30, 9),
            "operator_switch_percent": _number(108, 0, percent=True),
            "collision_detect": _name(31),
            "collision_size": _number(36, 0),
            "collision_delay": _number(41, 0),
            "fix_by_event": _flag(41, 9),
            "keep_root": _name(40),
            "follow_to": _choice(41, 4, ("none", "path", "wind", "gravity")),
            "ring": _choice(41, 8, ("none", "1", "2", "3", "4")),
            "path_shift": _number(116, 0, signed=True),
            "limit": _choice(41, 2, ("none", "max", "resize")),
            "limit_size": _number(41, 6),
            "vector_limit": _choice(41, 1, VECTOR_LIMITS),
            "limit_ratio_percent": _number(41, 3, percent=True),
            "compress_bump_percent": _number(47, 0, percent=True, signed=True),
            "compress_bump_map": _name(42, numbered=True),
            "negative_bump_percent": _number(55, 0, percent=True, signed=True),
            "cycle_bump_map": _name(59, numbered=True),
            "cycle": _number(64, 0),
            "bump_offset_percent": _number(72, 0, percent=True, signed=True),
            "bump_limit": _number(41, 7),
            "wave_by": _name(76),
            "wave_map": _name(77, numbered=True),
            "wave_size": _number(82, 0, signed=True),
            "loop_cycle": _number(90, 0, signed=True),
            "loop_speed": _number(98, 0, signed=True),
        },
    },
    "hard": {
        "plugin": "FX_Break", "header": "ver 7", "starts": {}, "length": 49,
        "fields": {
            "piece_mode": _choice(21, 3, ("one_piece", "parts", "break_on_collision",
                                          "break_on_event")),
            "size_percent": _number(3, 0, percent=True),
            "weight": _number(3, 2),
            "weight_by_size": _flag(3, 1),
            "resistance": _number(3, 4),
            "resistance_by_size": _flag(3, 3),
            "advanced_resistance": _flag(23, 7),
            "fix": _choice(22, 7, ("free", "spring", "fix", "spring_x", "spring_y", "spring_z")),
            "spring": _number(37, 0),
            "spring_length": _number(45, 0),
            "gravity": _number(23, 2, signed=True),
            "axis": _choice(22, 9, ("free", "x", "y", "z", "xz", "xy", "yz", "fix")),
            "impact_effect": _choice(21, 4, IMPACT_EFFECTS),
            "wind_effect": _choice(20, 1, ("none", "accelerate", "roll", "spin")),
            "torque_by_size": _flag(21, 5),
            "torque_min_percent": _number(22, 0, percent=True),
            "torque_max_percent": _number(22, 1, percent=True),
            "shift": _choice(22, 6, ("random", "x", "y", "z", "object_pivot")),
            "pivot_shift_percent": _number(20, 0, percent=True, signed=True),
            "spin_resistance": _number(22, 2),
            "spin_resistance_when": _choice(21, 6, ("always", "collide", "collide_axis")),
            "swing": _choice(22, 8, ("free", "swing", "swing_wind")),
            "swing_spring": _number(29, 0),
            "switch_by": _choice(20, 5, ("none", "changed_group", "event")),
            "new_impact_effect": _choice(20, 6, IMPACT_EFFECTS),
            "collision_by": _choice(21, 1, ("node", "box", "sphere")),
            "collision_node": _name(24),
            "stop_by": _choice(20, 9, ("none", "event", "stabilizer")),
            "start_by_collision": _choice(21, 0, ("off", "start", "restart")),
            "break_distance": _number(20, 8),
            "self_interaction": _choice(22, 3, ("none", "sphere", "box")),
            "interaction": _choice(22, 4, ("none", "sphere", "box")),
            "bounce_percent": _number(22, 5, percent=True),
            "force_mode": _choice(20, 7, ("start", "break", "event", "rotation_control",
                                          "rotation_control_size")),
            "initial_axis": _choice(20, 2, ("random", "x", "y", "z")),
            "local_axis": _flag(22, 10),
            "velocity": _vector(8, 0),
            "rotation_percent": _number(16, 0, percent=True, signed=True),
            "resolution": _number(23, 3),
        },
    },
}


_NUMBERED = re.compile(r"^-?[0-9.]+(?:e[-+]?[0-9]+)?\s+(?=\S)")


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
        if field["type"] == "whole" and not (
                _is_number(value, field["signed"]) and value == int(value)
                and abs(value) < 2 ** 31):
            return "%s must be a whole number%s" % (name,
                                                    "" if field["signed"] else " of 0 or more")
        if field["type"] == "flag" and not isinstance(value, bool):
            return "%s must be true or false" % name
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
    # An envelope or texture adds lines, which moves every setting after it.
    if len(lines) != spec.get("length", len(lines)):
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
    if kind == "hardlink" and lines[1].strip() != str(len(lines) - 3):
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
            if field["numbered"]:
                text = _NUMBERED.sub("", text)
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
        elif field["type"] == "whole":
            out[name] = int(float(words[at]))
        elif field["type"] == "flag":
            out[name] = float(words[at]) != 0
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

    # Unless it is fixed, the start frame is worked out from the scene.
    if kind == "particles" and "start_frame" in settings:
        settings = dict({"fixed_start": True}, **settings)
    values = _value_lines(lines) if kind == "cloth" else []
    for name, value in settings.items():
        field = KINDS[kind]["fields"][name]
        line = field["line"]
        if field["type"] == "name":
            word = "<non>" if value in (None, "none") else "<all>" if value == "all" else value
            old = out[line]
            if field["numbered"] and word != "<non>":
                number = _NUMBERED.match(old.strip())
                word = (number.group() if number else "0 ") + word
            out[line] = old[:len(old) - len(old.lstrip())] + word + old[len(old.rstrip()):]
        elif field["type"] == "vector":
            for offset, part in enumerate(value):
                put(line, field["word"] + offset, part)
        elif field["type"] == "choice":
            put(line, field["word"], field["names"].index(value))
        elif field["type"] in ("whole", "flag"):
            put(line, field["word"], int(value))
        else:
            stored = value / 100.0 if field["percent"] else value
            put(line, field["word"], stored)
            if field["mirror"] is not None:
                put(values[field["mirror"]], 0, stored)
    return out


def differences(kind, wanted, found):
    """The names of the settings that differ between two blocks."""
    def same(a, b):
        if isinstance(a, list):
            return all(map(same, a, b))
        if type(a) in (int, float) and type(b) in (int, float):
            return math.isclose(a, b, rel_tol=1e-5, abs_tol=1e-6)      # saved as 32 bit
        return a == b

    before, after = decode(kind, wanted), decode(kind, found)
    return [name for name in before if not same(before[name], after[name])]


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
