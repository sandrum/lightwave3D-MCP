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


class Ground(object):
    """Ground that is asked about many times, in different places."""

    def __init__(self, shape):
        points = [point for polygon in shape for point in polygon]
        self.cells = _Cells(shape, [min(p[k] for p in points) for k in (0, 2)],
                            [max(p[k] for p in points) for k in (0, 2)])

    def near(self, base, reach):
        """Its polygons that may be within `reach` of a place, seen from above."""
        return list(self.cells.near([[v - reach for v in base], [v + reach for v in base]]))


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
    lamp over the table it stands on."""
    found = touches(shape, ground, ceiling, 0)
    return max(found, key=lambda one: one[0]) if found else None


def touches(shape, ground, ceiling, slack):
    """[(how far up, point of contact, what meets there)] for every place where the two could touch first, as far as
    it is within `slack` of the one that does. Two shapes meet at a point of one of them or where
    two edges cross, so those are all the places looked at. What meets there is the face that the
    point is on, or the two edges."""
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
        return []
    bottom = min(point[1] for point in points)
    top = min(ceiling, max(point[1] for polygon in ground for point in polygon))
    best, found = [-math.inf], []

    def touch(x, under, level, z, meets):
        if level - under > best[0] and level <= ceiling:
            found.append((level - under, [x, level, z], meets))
            best[0] = max(best[0], level - under - slack)

    single = [(point,) for point in points]
    cells = _Cells(single, low, high)
    for triangle in triangles(ground):
        for (x, y, z), in cells.near(triangle):
            level = _height(triangle, x, z)
            if level is not None:
                touch(x, y, level, z, triangle)
    # Whatever can't beat the contact found so far is left out of the rest.
    peaks = list({point for polygon in ground for point in polygon if bottom + best[0] < point[1] <= ceiling
                  and low[0] <= point[0] <= high[0] and low[1] <= point[2] <= high[1]})
    cells = _Cells([(point,) for point in peaks], low, high)
    for triangle in triangles(shape) if peaks else ():
        if min(point[1] for point in triangle) < top - best[0]:
            for (x, y, z), in cells.near(triangle):
                under = _height(triangle, x, z)
                if under is not None:
                    touch(x, under, y, z, triangle)
    lowest = [edge for edge in _edges(shape) if min(edge[0][1], edge[1][1]) < top - best[0]]
    cells = _Cells(lowest, low, high)
    for edge in _edges(ground) if lowest else ():
        if max(edge[0][1], edge[1][1]) > bottom + best[0] and over(edge):
            for own in cells.near(edge):
                place = _crossing(own, edge)
                if place:
                    touch(*place, meets=(own, edge))
    return [one for one in found if one[0] >= best[0]]


def _lever(contact, base, size):
    """(x, z) from `base`: how much higher something comes at a contact for each bit that it leans
    towards +x or +z. Leaning also moves it sideways there, as far as the contact is above or below
    the base, and on a slope that takes it up or down as well."""
    up, (x, level, z), meets = contact
    if len(meets) == 3:
        way = normal(*meets)
    else:
        (a, b), (c, d) = meets
        way = normal((0, 0, 0), [q - p for p, q in zip(a, b)], [q - p for p, q in zip(c, d)])
    high = level - up - base[1]
    return [max(-50 * size, min(50 * size, at - high * across / way[1]))
            for at, across in ((x - base[0], way[0]), (z - base[2], way[2]))]


def turned(turn, point, about=(0, 0, 0)):
    """`point` turned by a matrix (its rows) about another point."""
    off = [p - a for p, a in zip(point, about)]
    return tuple(a + sum(r * o for r, o in zip(row, off)) for a, row in zip(about, turn))


def times(one, other):
    return [[sum(one[i][k] * other[k][j] for k in range(3)) for j in range(3)] for i in range(3)]


def _upright_to(way):
    """The smallest turn that takes straight up to the direction `way`, a unit vector."""
    x, y, z = way
    k = 1 / (1 + y)
    return [[1 - x * x * k, x, -x * z * k], [-x, y, -z], [-x * z * k, z, 1 - z * z * k]]


def _plane(three):
    """(a, b, c) of height = a x + b z + c through three (x, z, height), or None if in line."""
    (ax, az, ah), (bx, bz, bh), (cx, cz, ch) = three
    area = (bx - ax) * (cz - az) - (bz - az) * (cx - ax)
    if abs(area) < 1e-14:
        return None
    a = ((bh - ah) * (cz - az) - (ch - ah) * (bz - az)) / area
    b = ((bx - ax) * (ch - ah) - (cx - ax) * (bh - ah)) / area
    return a, b, ah - a * ax - b * az


def _holds(three):
    """Whether 0, 0 is between three (x, z, height)."""
    sides = [p[0] * q[1] - p[1] * q[0] for p, q in zip(three, three[1:] + three[:1])]
    return all(s >= -1e-12 for s in sides) or all(s <= 1e-12 for s in sides)


def support(places, size):
    """The plane a level-bottomed thing comes to rest on: no (x, z, height) is over it, it goes
    through three of them, and 0, 0, where the weight is, lies between those. Of all planes over
    the places that is the one lowest at 0, 0. ((a, b, c), the three), or None where nothing holds the
    thing on one side, so that it falls."""
    far, deep = size * 1e3, min(h for _, _, h in places) - size * 1e5
    three = [(-far, -far, deep), (far, -far, deep), (0, far, deep)]     # below everything
    for _ in range(1000):
        a, b, c = plane = _plane(three)
        over, place = max(((h - a * x - b * z - c, (x, z, h)) for x, z, h in places), key=lambda one: one[0])
        if over <= size * 1e-7:
            return None if any(h == deep for _, _, h in three) else (plane, three)
        best = None
        for n in range(3):
            new = three[:n] + [place] + three[n + 1:]
            fits = _plane(new)
            if fits and _holds(new) and (best is None or fits[2] > best[0]):
                best = fits[2], new
        if best is None or best[0] <= c + size * 1e-12 and place in three:
            return None
        three = best[1]
    return None


def _apart(points, size):
    """Those of the points that aren't close to an earlier one, at most eight."""
    found = []
    for point in points:
        if all(math.dist(point, one) > .05 * size for one in found):
            found.append(list(point))
    return found[:8]


def settle(shape, ground, ceiling, base):
    """How `shape` comes to rest on `ground` when it may tilt. It turns about `base`, which stays at
    the same place seen from above. Its weight counts as being there too: with the weight higher up, tall
    things on a slope would fall over instead of following the ground. (turn as matrix rows, metres
    up, points of contact, why it stays as it was or None), or None with nothing under it.

    It rests where its base is as low as it gets. Turning changes what is under what, so this goes step
    by step, and only takes turns that do bring it lower: else it can swing between two places."""
    points = [point for polygon in shape for point in polygon]
    size = max(max(p[k] for p in points) - min(p[k] for p in points) for k in range(3))
    level = [[1, 0, 0], [0, 1, 0], [0, 0, 1]]
    first = rest(shape, ground, ceiling)
    if first is None:
        return None
    reach = max(math.dist(point, base) for point in points)
    ground = [polygon for polygon in ground if all(
        min(p[k] for p in polygon) <= base[k] + reach and max(p[k] for p in polygon) >= base[k] - reach
        for k in (0, 2))]
    if not size > 0:
        return level, first[0], [first[1]], "it has no size"

    def state(turn):
        now = [[turned(turn, point, base) for point in polygon] for polygon in shape]
        found = {(*_lever(one, base, size), one[0]): one[1] for one in touches(now, ground, ceiling, size * 4)}
        return turn, found, max((up for _, _, up in found), default=None)

    def holds(places):
        """support, also for what is balanced exactly on a ridge."""
        for x, z in ((0, 0), (1, 0), (-1, 0), (0, 1), (0, -1)):
            held = support([(one[0] + x * 1e-5 * size, one[1] + z * 1e-5 * size, one[2]) for one in places], size)
            if held:
                return held[0]
        return None

    def leant(here, a, b):
        long = math.sqrt(a * a + b * b + 1)
        return state(times(_upright_to((-a / long, 1 / long, -b / long)), here[0]))

    def lower(here, way):
        """Where it is lower after leaning (up by how much towards +x and +z), or None."""
        known, first = list(here[1]), way
        for _ in range(4):
            there = leant(here, *way)
            if there[2] is not None and there[2] < here[2] - 1e-6 * size:
                return there
            # It met something else on the way: count that in from here on.
            known += [(x, z, up + way[0] * x + way[1] * z) for x, z, up in there[1]]
            plane = holds(known)
            if plane is None or plane[2] > here[2] - 1e-6 * size:
                break
            way = plane[:2]
        for a, b in [(first[0] * part, first[1] * part) for part in (.5, .2, .05, .01, .002)] + [
                (.01 * math.cos(n * math.pi / 4), .01 * math.sin(n * math.pi / 4)) for n in range(8)]:
            there = leant(here, a, b)
            if there[2] is not None and there[2] < here[2] - 1e-6 * size:
                return there
        return None
    here, why, heights = state(level), None, []
    for _ in range(60):
        turn, found, up = here
        plane = holds(found) if found else None
        if plane is None:
            why = "its middle is not between points that hold it up, so it would fall over an edge"
            break
        if turn[1][1] < .17:
            why = "it would tip or roll over by more than 80 degrees"
            break
        heights.append(up)
        if math.degrees(math.atan(math.hypot(*plane[:2]))) < .01 or (
                len(heights) > 8 and heights[-9] - up < 2e-4 * size):
            break
        there = lower(here, plane[:2])
        if there is None:
            break       # higher whichever way it leans: it rests, if only just
        here = there
    else:
        why = "no place was found where it comes to rest"
    if why:
        return level, first[0], [first[1]], why
    return turn, up, _apart([at for (_, _, high), at in found.items() if high > up - 1e-4 * size], size), None
