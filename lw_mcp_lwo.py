"""Reading LightWave object files (LWO2 and LWO3) for server.py. Not a plug-in;
nothing here talks to LightWave."""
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


def bounds(found):
    """(lowest corner, highest corner) of some points."""
    return ([min(point[axis] for point in found) for axis in range(3)],
            [max(point[axis] for point in found) for axis in range(3)])
