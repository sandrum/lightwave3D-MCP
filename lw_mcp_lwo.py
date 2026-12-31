"""Reading LightWave object files (LWO2 and LWO3) for server.py. Not a plug-in;
nothing here talks to LightWave."""
import math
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
