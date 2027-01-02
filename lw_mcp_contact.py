"""Setting one shape down on another, for lw_stand_on and lw_place_in_view(on=...). Plain maths;
see PLAN.md "Standing on objects". A shape is a list of polygons, each a list of (x, y, z) in the
world. Points that run clockwise face the viewer, as in LightWave."""
import math


def triangles(shape):
    for polygon in shape:
        for n in range(1, len(polygon) - 1):
            yield polygon[0], polygon[n], polygon[n + 1]


def normal(a, b, c):
    p, q = [v - w for v, w in zip(b, a)], [v - w for v, w in zip(c, a)]
    return [p[1] * q[2] - p[2] * q[1], p[2] * q[0] - p[0] * q[2], p[0] * q[1] - p[1] * q[0]]


def slope(way):
    """Degrees between a face and level ground."""
    size = math.sqrt(sum(v * v for v in way))
    return math.degrees(math.acos(min(1, abs(way[1]) / size))) if size else 0.0


def hit(shape, start, way):
    """(point, slope of the face) where a line from `start` along `way` meets the shape first,
    or None. Faces seen from behind aren't drawn, so they count only if there is nothing else."""
    best = [None, None]
    sx, sy, sz = start
    wx, wy, wz = way
    for a, b, c in triangles(shape):
        nx, ny, nz = face = normal(a, b, c)
        against = nx * wx + ny * wy + nz * wz
        if not against:
            continue
        far = (nx * (a[0] - sx) + ny * (a[1] - sy) + nz * (a[2] - sz)) / against
        side = against > 0          # 0 seen from the front
        if far <= 1e-9 or best[side] and far >= best[side][0]:
            continue
        x, y, z = point = (sx + wx * far, sy + wy * far, sz + wz * far)
        slack = -1e-9 * (nx * nx + ny * ny + nz * nz)
        for p, q in ((a, b), (b, c), (c, a)):
            ex, ey, ez = q[0] - p[0], q[1] - p[1], q[2] - p[2]
            fx, fy, fz = x - p[0], y - p[1], z - p[2]
            if nx * (ey * fz - ez * fy) + ny * (ez * fx - ex * fz) + nz * (ex * fy - ey * fx) < slack:
                break
        else:
            best[side] = far, point, face
    found = best[0] or best[1]
    return (list(found[1]), slope(found[2])) if found else None


class _Cells(object):
    """Things by where they are seen from above, so that only near ones are compared."""

    def __init__(self, things, low, high):
        self.low = low
        self.count = max(1, min(200, int(math.sqrt(len(things)))))
        self.step = [max((h - l) / self.count, 1e-9) for l, h in zip(low, high)]
        self.cells = {}
        for thing in things:
            for cell in self._under(thing):
                self.cells.setdefault(cell, []).append(thing)

    def _under(self, points):
        first, last = [], []
        for k, axis in enumerate((0, 2)):
            values = [(point[axis] - self.low[k]) / self.step[k] for point in points]
            first.append(max(0, int(math.floor(min(values) - 1e-6))))
            last.append(min(self.count - 1, int(math.floor(max(values) + 1e-6))))
        return [(i, j) for i in range(first[0], last[0] + 1) for j in range(first[1], last[1] + 1)]

    def near(self, points):
        seen = set()
        for cell in self._under(points):
            for thing in self.cells.get(cell, ()):
                if id(thing) not in seen:
                    seen.add(id(thing))
                    yield thing


def _height(triangle, x, z):
    """How high a triangle is at a place seen from above, or None beside it or if upright."""
    (ax, ay, az), (bx, by, bz), (cx, cy, cz) = triangle
    area = (bx - ax) * (cz - az) - (bz - az) * (cx - ax)
    if abs(area) < 1e-14:
        return None
    u = ((x - ax) * (cz - az) - (z - az) * (cx - ax)) / area
    v = ((bx - ax) * (z - az) - (bz - az) * (x - ax)) / area
    return ay + u * (by - ay) + v * (cy - ay) if u >= -1e-7 and v >= -1e-7 and u + v <= 1 + 1e-7 else None


def _crossing(one, other):
    """(x, height on one, height on other, z) where two edges cross seen from above, or None."""
    (ax, ay, az), (bx, by, bz) = one
    (cx, cy, cz), (dx, dy, dz) = other
    px, pz, qx, qz = bx - ax, bz - az, dx - cx, dz - cz
    area = px * qz - pz * qx
    if abs(area) < 1e-14:
        return None
    t = ((cx - ax) * qz - (cz - az) * qx) / area
    u = ((cx - ax) * pz - (cz - az) * px) / area
    if not (-1e-9 <= t <= 1 + 1e-9 and -1e-9 <= u <= 1 + 1e-9):
        return None
    return ax + t * px, ay + t * (by - ay), cy + u * (dy - cy), az + t * pz


def _edges(shape):
    found = {}
    for polygon in shape:
        for n, point in enumerate(polygon):
            other = polygon[n - 1]
            if other != point:
                found[(other, point) if other < point else (point, other)] = None
    return list(found)


def rest(shape, ground, ceiling):
    """(how far up `shape` must go to just stand on `ground`, the point of contact), the first
    below 0 for down, or None with nothing under it. Ground higher than `ceiling` is left out: the
    lamp over the table it stands on. Two shapes touch first at a point of one of them or where
    two edges cross, so those are all the places looked at."""
    # A hair narrower than it is, so that a wall it stands right up against isn't under it.
    sides = [[point[axis] for polygon in shape for point in polygon] for axis in (0, 2)]
    mx, mz = [(min(side) + max(side)) / 2 for side in sides]
    shape = [[(mx + (x - mx) * .9999, y, mz + (z - mz) * .9999) for x, y, z in polygon]
             for polygon in shape]
    points = list({point for polygon in shape for point in polygon})
    low = [min(point[axis] for point in points) for axis in (0, 2)]
    high = [max(point[axis] for point in points) for axis in (0, 2)]

    def over(polygon):
        return all(max(p[axis] for p in polygon) >= l and min(p[axis] for p in polygon) <= h
                   for axis, l, h in zip((0, 2), low, high))
    ground = [[tuple(point) for point in polygon] for polygon in ground
              if min(point[1] for point in polygon) <= ceiling and over(polygon)]
    if not ground:
        return None
    bottom = min(point[1] for point in points)
    top = min(ceiling, max(point[1] for polygon in ground for point in polygon))
    best = [-math.inf, None]

    def touch(x, under, level, z):
        if level - under > best[0] and level <= ceiling:
            best[:] = level - under, [x, level, z]

    single = [(point,) for point in points]
    cells = _Cells(single, low, high)
    for triangle in triangles(ground):
        for (x, y, z), in cells.near(triangle):
            level = _height(triangle, x, z)
            if level is not None:
                touch(x, y, level, z)
    # Whatever can't beat the contact found so far is left out of the rest.
    peaks = list({point for polygon in ground for point in polygon if bottom + best[0] < point[1] <= ceiling
                  and low[0] <= point[0] <= high[0] and low[1] <= point[2] <= high[1]})
    cells = _Cells([(point,) for point in peaks], low, high)
    for triangle in triangles(shape) if peaks else ():
        if min(point[1] for point in triangle) < top - best[0]:
            for (x, y, z), in cells.near(triangle):
                under = _height(triangle, x, z)
                if under is not None:
                    touch(x, under, y, z)
    lowest = [edge for edge in _edges(shape) if min(edge[0][1], edge[1][1]) < top - best[0]]
    cells = _Cells(lowest, low, high)
    for edge in _edges(ground) if lowest else ():
        if max(edge[0][1], edge[1][1]) > bottom + best[0] and over(edge):
            for own in cells.near(edge):
                found = _crossing(own, edge)
                if found:
                    touch(*found)
    return (best[0], best[1]) if best[1] else None
