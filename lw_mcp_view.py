"""Where things are in a camera's picture, for lw_place_in_view, lw_fit_camera and
lw_locate_in_view. Plain maths, nothing of LightWave in here; see PLAN.md "Placing by view".

Spots in the picture are fractions: x from 0 (left edge) to 1 (right), y from 0 (top) to 1
(bottom). Depth is metres straight ahead of the camera, so everything at one depth is drawn
at one scale. LightWave's axes: x right, y up, z ahead."""
import math


def dot(a, b):
    return sum(p * q for p, q in zip(a, b))


def along(start, *steps):
    """`start` moved by each (direction, length)."""
    return [s + sum(way[k] * length for way, length in steps) for k, s in enumerate(start)]


def unit(a):
    size = math.sqrt(dot(a, a))
    if not size:
        raise ValueError("an axis has no length - is something scaled to 0?")
    return [v / size for v in a]


def cross(a, b):
    return [a[1] * b[2] - a[2] * b[1], a[2] * b[0] - a[0] * b[2], a[0] * b[1] - a[1] * b[0]]


def into(axes, move):
    """A move in the world as amounts along three axes, which may be scaled or skewed."""
    right, up, ahead = axes
    size = dot(right, cross(up, ahead))
    if abs(size) < 1e-12:
        raise ValueError("the parent is scaled to 0 in some direction, so nothing can be placed in it")
    return [dot(move, cross(up, ahead)) / size, dot(move, cross(ahead, right)) / size,
            dot(move, cross(right, up)) / size]


def view(place, lens):
    """The camera as the functions below take it: `place` has its world_position and axes,
    `lens` its field of view (radians, across and down)."""
    # An unevenly scaled parent skews the axes. The renderer then keeps the way ahead, and
    # squares the picture up from the up axis (measured).
    _, up, ahead = place["axes"]
    ahead = unit(ahead)
    right = unit(cross(up, ahead))
    up = cross(ahead, right)
    return {"eye": place["world_position"], "right": right, "up": up, "ahead": ahead,
            "across": math.tan(lens[0] / 2), "down": math.tan(lens[1] / 2)}


def seen(camera, point):
    """(metres right of the camera, above it, ahead of it) of a point in the world."""
    off = [p - e for p, e in zip(point, camera["eye"])]
    return dot(off, camera["right"]), dot(off, camera["up"]), dot(off, camera["ahead"])


def spot(camera, point):
    """(x, y, depth) of a point; x and y are None for one that isn't ahead of the camera."""
    right, up, depth = seen(camera, point)
    if depth <= 1e-9:
        return None, None, depth
    return .5 + right / depth / camera["across"] / 2, .5 - up / depth / camera["down"] / 2, depth


def ray(camera, x, y):
    """The way from the camera through a spot of the picture, one metre ahead."""
    return along(camera["ahead"], (camera["right"], (2 * x - 1) * camera["across"]),
                 (camera["up"], (1 - 2 * y) * camera["down"]))


def at_depth(camera, x, y, depth):
    return along(camera["eye"], (ray(camera, x, y), depth))


def on_height(camera, x, y, height):
    """The point of the level plane at `height` seen at a spot, or None where the plane
    isn't seen: at the horizon and beyond it."""
    way = ray(camera, x, y)
    rise = height - camera["eye"][1]
    if abs(way[1]) < 1e-9 or rise / way[1] <= 1e-9:
        return None
    return along(camera["eye"], (way, rise / way[1]))


def outline(camera, points):
    """What `points` cover in the picture."""
    spots = [spot(camera, point) for point in points]
    ahead = [one for one in spots if one[0] is not None]
    if not ahead:
        return {"where": "behind the camera"}
    left, right = min(x for x, _, _ in ahead), max(x for x, _, _ in ahead)
    top, bottom = min(y for _, y, _ in ahead), max(y for _, y, _ in ahead)
    slack = 1e-6
    where = ("inside" if left >= -slack and top >= -slack and right <= 1 + slack and bottom <= 1 + slack
             else "outside" if right <= 0 or left >= 1 or bottom <= 0 or top >= 1 else "partly outside")
    found = {"left": left, "right": right, "top": top, "bottom": bottom,
             "nearest": min(depth for _, _, depth in ahead), "farthest": max(depth for _, _, depth in ahead)}
    found = {key: round(value, 4) + 0.0 for key, value in found.items()}
    if len(ahead) < len(spots):
        where, found["part_behind_camera"] = "partly outside", True
    return dict(found, where=where)


def fit(camera, points, margin=.05, straight=False):
    """Where the camera has to stand, looking the same way, for `points` to just fill the
    picture with `margin` (a part of its size) free on each side. `straight`: only forward or
    back, for a camera that turns to keep a target in sight."""
    across, down = (camera[key] * (1 - 2 * margin) for key in ("across", "down"))
    places = [seen(camera, point) for point in points]
    near = min(z for _, _, z in places)
    size = max(max(one[k] for one in places) - min(one[k] for one in places) for k in range(3))
    if size < 1e-9:
        raise ValueError("these items are a single point, which has no size to fit")
    if straight:
        aside = lift = 0.0
        ahead = min(z - max(abs(x) / across, abs(y) / down) for x, y, z in places)
    else:
        # Each edge of the picture is a plane through the camera, and the point farthest
        # out decides where that plane may be. Two opposite planes meet where it must stand.
        right, left = (max(s * x - across * z for x, _, z in places) for s in (1, -1))
        top, bottom = (max(s * y - down * z for _, y, z in places) for s in (1, -1))
        aside, lift = (right - left) / 2, (top - bottom) / 2
        ahead = min(-(right + left) / (2 * across), -(top + bottom) / (2 * down))
    ahead = min(ahead, near - size * .01)
    return along(camera["eye"], (camera["right"], aside), (camera["up"], lift), (camera["ahead"], ahead))
