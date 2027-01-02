"""Reading LightWave object files (LWO2 and LWO3) for server.py. Not a plug-in;
nothing here talks to LightWave."""
import math
import re
import struct


def chunks(data):
    """(tag, body) for every top-level chunk of an object file."""
    if len(data) < 12 or data[:4] != b"FORM" or data[8:12] not in (b"LWO2", b"LWO3"):
        raise ValueError("not an LWO2 or LWO3 object file")
    at = 12
    while at + 8 <= len(data):
        tag, size = data[at:at + 4], struct.unpack_from(">I", data, at + 4)[0]
        yield tag, data[at + 8:at + 8 + size]
        at += 8 + size + (size & 1)


def points(data):
    """Every point of every layer, as (x, y, z)."""
    found = []
    for tag, body in chunks(data):
        if tag == b"PNTS":
            found.extend(struct.unpack_from(">fff", body, at)
                         for at in range(0, len(body) - 11, 12))
    return found


def layer_sizes(data):
    """{layer number: how many points it has}, numbered from 1 as in a scene
    file's LoadObjectLayer line."""
    sizes, current = {}, 1
    for tag, body in chunks(data):
        if tag == b"LAYR":
            current = struct.unpack_from(">H", body)[0] + 1
        elif tag == b"PNTS":
            sizes[current] = sizes.get(current, 0) + len(body) // 12
    return sizes


def surface_names(data):
    """The names of the surfaces an object file holds."""
    names = []
    for tag, body in chunks(data):
        if tag == b"SURF":                                  # LWO2
            name = body
        elif tag == b"FORM" and body[:4] == b"SURF":        # LWO3: a sized name
            name = body[12:12 + struct.unpack_from(">I", body, 8)[0]]
        else:
            continue
        names.append(name.split(b"\0")[0].decode("utf-8", "surrogateescape"))
    return names


def glossy_reflections(data, surface):
    """Whether a surface's Glossy Reflections option is on, None if the file doesn't tell. An
    LWO2 surface has none, and LightWave turns it off when it converts one."""
    if surface not in surface_names(data):
        return None
    if data[8:12] == b"LWO2":
        return False
    for tag, body in chunks(data):
        if tag == b"FORM" and body[:4] == b"SURF" and \
                body[12:12 + struct.unpack_from(">I", body, 8)[0]].split(b"\0")[0] == \
                surface.encode("utf-8", "surrogateescape"):
            at = body.find(b"Glossy Reflections\0")
            at = body.find(b"int\0", at) if at >= 0 else -1
            return None if at < 0 else struct.unpack_from(">I", body, at + 4)[0] != 0
    return None


def _read_index(body, at):
    """(a point or polygon number, where the next value starts)"""
    if body[at] == 0xFF:
        return struct.unpack_from(">I", body, at)[0] & 0xFFFFFF, at + 4
    return struct.unpack_from(">H", body, at)[0], at + 2


def _map_name(body):
    """(name, where the values start) of a VMAP or VMAD chunk"""
    end = body.index(b"\0", 6)
    return body[6:end].decode("utf-8", "surrogateescape"), end + 1 + (end + 1) % 2


def _layers(data):
    """([{"number": from 1, "maps": UV maps, "polygons": [[POLS, its surface PTAG]]}],
    surface names)."""
    layers, tags = [{"number": 1, "maps": [], "polygons": []}], []
    for tag, body in chunks(data):
        if tag == b"TAGS":
            at = 0
            while at < len(body):
                end = body.index(b"\0", at)
                tags.append(body[at:end].decode("utf-8", "surrogateescape"))
                at = end + 1 + (end + 1 - at) % 2
        elif tag == b"LAYR":
            layers.append({"number": struct.unpack_from(">H", body)[0] + 1, "maps": [], "polygons": []})
        elif tag == b"POLS":
            layers[-1]["polygons"].append([body, b""])
        elif tag == b"PTAG" and body[:4] == b"SURF" and layers[-1]["polygons"]:
            layers[-1]["polygons"][-1][1] = body
        elif tag in (b"VMAP", b"VMAD") and body[:4] == b"TXUV":
            layers[-1]["maps"].append((_map_name(body)[0], tag, body))
    return layers, tags


def polygons(data, surface):
    """{layer number: [plain polygons, subpatches]} of a surface, layers without it left
    out. Only subpatches can be divided further by Layout."""
    layers, tags = _layers(data)
    found = {}
    if surface in tags:
        for layer in layers:
            for body, owners in layer["polygons"]:
                at = 4
                while at < len(owners):
                    _, at = _read_index(owners, at)
                    if struct.unpack_from(">H", owners, at)[0] == tags.index(surface):
                        found.setdefault(layer["number"], [0, 0])[body[:4] in (b"PTCH", b"SUBD")] += 1
                    at += 2
    return found


def faces(data):
    """Every polygon of every layer as its points, [(x, y, z), ...]. Curves and single points
    are left out."""
    found, own = [], []
    for tag, body in chunks(data):
        if tag == b"PNTS":
            own = [struct.unpack_from(">fff", body, at) for at in range(0, len(body) - 11, 12)]
        elif tag == b"POLS" and body[:4] in (b"FACE", b"PTCH", b"SUBD"):
            at = 4
            while at < len(body):
                count, at = struct.unpack_from(">H", body, at)[0] & 0x3FF, at + 2
                polygon = []
                for _ in range(count):
                    point, at = _read_index(body, at)
                    polygon.append(own[point])
                if count > 2:
                    found.append(polygon)
    return found


def uv_maps(data, surface, sample=2000):
    """(every UV map of the object, those the surface's points are in, best first). Looks at
    the surface's first `sample` polygons of each layer, and only when there is a choice."""
    layers, tags = _layers(data)
    names = list(dict.fromkeys(name for layer in layers for name, _, _ in layer["maps"]))
    if len(names) < 2 or surface not in tags:
        return names, list(names)
    wanted, hits = tags.index(surface), {}
    for layer in layers:
        used = set()
        for body, owners in layer["polygons"]:
            picked, at = set(), 4
            while at < len(owners) and len(picked) < sample:
                polygon, at = _read_index(owners, at)
                if struct.unpack_from(">H", owners, at)[0] == wanted:
                    picked.add(polygon)
                at += 2
            at, polygon, last = 4, 0, max(picked, default=-1)
            while at < len(body) and polygon <= last:
                count, at = struct.unpack_from(">H", body, at)[0] & 0x3FF, at + 2
                for _ in range(count):
                    point, at = _read_index(body, at)
                    if polygon in picked:
                        used.add(point)
                polygon += 1
        for name, tag, body in layer["maps"]:
            at, found = _map_name(body)[1], set()
            while used and at < len(body):
                point, at = _read_index(body, at)
                if tag == b"VMAD":
                    _, at = _read_index(body, at)
                at += 8
                if point in used:
                    found.add(point)
            hits.setdefault(name, 0)
            hits[name] += len(found)
    return names, sorted((n for n in names if hits.get(n)), key=lambda n: -hits[n])


# A texture layer's picture in a binary node graph: a number in the scene's list.
_PICTURE = re.compile(rb"IMAG\x00\x02(..)", re.S)


def picture_numbers(graph):
    """The picture numbers in a binary node graph, 0 for a layer without one."""
    return [int.from_bytes(found, "big") for found in _PICTURE.findall(graph)]


def with_picture_numbers(graph, numbers):
    """The graph with these picture numbers. LightWave loads 0 as some picture, not as
    none; a number no picture has stays empty."""
    numbers = iter(numbers)
    return _PICTURE.sub(lambda _: b"IMAG\0\2" + (next(numbers) or 0xFFFF).to_bytes(2, "big"), graph)


def _sorted_out(data):
    """([geometry and other chunks], {surface: ([its plain settings], [its groups])}).
    Picture lists are left out: their order and number change with every load."""
    rest, surfaces = [], {}
    for tag, body in chunks(data):
        if tag == b"FORM" and body[:4] == b"SURF":
            at = 12 + struct.unpack_from(">I", body, 8)[0]
            name, plain, groups = body[12:at].split(b"\0")[0], [], [body[at:]]
            while at + 8 <= len(body):
                kind, size = body[at:at + 4], struct.unpack_from(">I", body, at + 4)[0]
                if kind != b"FORM":
                    plain.append(body[at:at + 8 + size])
                at += 8 + size + (size & 1)
            surfaces[name.decode("utf-8", "surrogateescape")] = (plain, groups)
        elif not (tag == b"CLIP" or tag == b"FORM" and body[:4] == b"CLIP"):
            rest.append((tag, body))
    return rest, surfaces


def smoothing(data, name):
    """A surface's smoothing angle in radians, in an object as LightWave 2019 saves it."""
    plain = _sorted_out(data)[1].get(name, ([], []))[0]
    return next((struct.unpack_from(">f", chunk, 8)[0] for chunk in plain
                 if chunk[:4] == b"SMAN"), 0.0)


def same_as_file(saved, copy):
    """True when LightWave's copy of an object in the scene says what its file does, so
    reading the file again would lose nothing. Only sure for objects whose nodes
    LightWave writes back unchanged; pictures must be listed alike, as surfaces may
    refer to them by number. The subdivision levels in an APSL map are left out:
    LightWave puts the scene's there when it loads the object."""
    def held(data):
        rest, surfaces = _sorted_out(data)
        pictures = [body for tag, body in chunks(data)
                    if tag == b"CLIP" or tag == b"FORM" and body[:4] == b"CLIP"]
        return [chunk for chunk in rest
                if not (chunk[0] == b"VMAD" and chunk[1][:4] == b"APSL")], surfaces, pictures
    return held(saved) == held(copy)


_SHADER_NOTES = (b"COLR", b"LUMI", b"DIFF", b"SPEC", b"GLOS", b"REFL", b"TRAN")


def same_besides_graphs(before, after, checked):
    """True when two copies of an object say the same. For the surfaces in `checked`,
    whose node graphs were compared already, only their other settings count, and
    LightWave may have written some more of those. Not counted are its notes of what
    the shader node held when something last read the surface: they can be out of date."""
    def own(plain):
        return {chunk for chunk in plain if chunk[:4] not in _SHADER_NOTES}

    (rest, old), (now, new) = _sorted_out(before), _sorted_out(after)
    return rest == now and set(old) == set(new) and all(
        own(old[name][0]) <= own(new[name][0]) if name in checked else old[name] == new[name]
        for name in old)


def bounds(found):
    """(lowest corner, highest corner) of some points."""
    return ([min(point[axis] for point in found) for axis in range(3)],
            [max(point[axis] for point in found) for axis in range(3)])


# --- Making objects -----------------------------------------------------------
# LightWave is Y up and left-handed, and shows a polygon from the side where its
# points run clockwise. In plain numbers that is the side cross(b - a, c - a)
# points to.

def _box(width, height, depth):
    x, y, z = width / 2.0, height / 2.0, depth / 2.0
    points = [(-x, -y, -z), (x, -y, -z), (x, y, -z), (-x, y, -z),
              (-x, -y, z), (x, -y, z), (x, y, z), (-x, y, z)]
    polygons = [[3, 2, 1, 0], [6, 7, 4, 5], [7, 3, 0, 4],      # front, back, left
                [2, 6, 5, 1], [7, 6, 2, 3], [0, 1, 5, 4]]      # right, top, bottom
    return points, polygons


def _plane(width, depth):
    x, z = width / 2.0, depth / 2.0
    return [(-x, 0.0, -z), (x, 0.0, -z), (x, 0.0, z), (-x, 0.0, z)], [[3, 2, 1, 0]]


def _ring(x, y, z, sides):
    return [(x * math.cos(2 * math.pi * n / sides), y, z * math.sin(2 * math.pi * n / sides))
            for n in range(sides)]


def _sphere(width, height, depth, sides):
    x, y, z = width / 2.0, height / 2.0, depth / 2.0
    rows = max(2, sides // 2)
    points = [(0.0, -y, 0.0)]
    for row in range(1, rows):
        angle = math.pi * row / rows
        points += _ring(x * math.sin(angle), -y * math.cos(angle), z * math.sin(angle), sides)
    points.append((0.0, y, 0.0))
    top = len(points) - 1
    at = lambda row, n: 1 + (row - 1) * sides + n % sides       # noqa: E731
    polygons = []
    for n in range(sides):
        polygons.append([0, at(1, n), at(1, n + 1)])
        for row in range(1, rows - 1):
            polygons.append([at(row, n), at(row + 1, n), at(row + 1, n + 1), at(row, n + 1)])
        polygons.append([at(rows - 1, n + 1), at(rows - 1, n), top])
    return points, polygons


def _cylinder(width, height, depth, sides):
    x, y, z = width / 2.0, height / 2.0, depth / 2.0
    points = _ring(x, -y, z, sides) + _ring(x, y, z, sides)
    polygons = [[n, sides + n, sides + (n + 1) % sides, (n + 1) % sides] for n in range(sides)]
    polygons.append(list(range(sides)))                              # bottom
    polygons.append([sides + n for n in reversed(range(sides))])     # top
    return points, polygons


def _cone(width, height, depth, sides):
    x, y, z = width / 2.0, height / 2.0, depth / 2.0
    points = _ring(x, -y, z, sides) + [(0.0, y, 0.0)]
    polygons = [[n, sides, (n + 1) % sides] for n in range(sides)]
    polygons.append(list(range(sides)))
    return points, polygons


SHAPES = ("box", "plane", "sphere", "cylinder", "cone")
# The smoothing angle in degrees that suits each shape; 0 leaves it faceted.
SMOOTHING = {"sphere": 89.5, "cylinder": 40.0, "cone": 40.0}


def shape(kind, size, sides=24):
    """(points, polygons) of a primitive centred on the origin. `size` is
    (width, height, depth); a plane lies flat and ignores the height."""
    width, height, depth = size
    if kind == "box":
        return _box(width, height, depth)
    if kind == "plane":
        return _plane(width, depth)
    make = {"sphere": _sphere, "cylinder": _cylinder, "cone": _cone}[kind]
    return make(width, height, depth, sides)


def _name(text):
    data = text.encode("utf-8") + b"\0"
    return data + b"\0" * (len(data) & 1)


def _chunk(tag, body):
    return tag + struct.pack(">I", len(body)) + body + b"\0" * (len(body) & 1)


def _index(number):
    if number < 0xFF00:
        return struct.pack(">H", number)
    return struct.pack(">I", 0xFF000000 | number)


def build(points, polygons, surface, colour=None, smoothing=0.0):
    """The bytes of a one-layer LWO2 object with one surface."""
    attributes = b""
    if colour is not None:
        attributes += b"COLR" + struct.pack(">H3fH", 14, colour[0], colour[1], colour[2], 0)
        attributes += b"DIFF" + struct.pack(">HfH", 6, 1.0, 0)
    if smoothing:
        attributes += b"SMAN" + struct.pack(">Hf", 4, math.radians(smoothing))
    faces = b"".join(struct.pack(">H", len(polygon)) + b"".join(_index(n) for n in polygon)
                     for polygon in polygons)
    tags = b"".join(_index(number) + struct.pack(">H", 0) for number in range(len(polygons)))
    body = (b"LWO2"
            + _chunk(b"TAGS", _name(surface))
            + _chunk(b"LAYR", struct.pack(">HHfff", 0, 0, 0, 0, 0) + _name(""))
            + _chunk(b"PNTS", b"".join(struct.pack(">fff", *point) for point in points))
            + _chunk(b"POLS", b"FACE" + faces)
            + _chunk(b"PTAG", b"SURF" + tags)
            + _chunk(b"SURF", _name(surface) + _name("") + attributes))
    return b"FORM" + struct.pack(">I", len(body)) + body
