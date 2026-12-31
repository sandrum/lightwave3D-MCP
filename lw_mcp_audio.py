"""Reading WAV files for the audio tools. Not a plug-in; nothing here talks to LightWave."""
import array
import math
import os
import struct

_SAMPLES_PER_FRAME = 400       # enough to tell how loud a frame is


def wav_info(path):
    """{"rate", "channels", "bits", "seconds", "start", "float", "step"} of a WAV file.
    Raises ValueError, saying why, for one Layout would stop at with an error window."""
    size = os.path.getsize(path)
    with open(path, "rb") as handle:
        head = handle.read(12)
        if head[:4] != b"RIFF" or head[8:12] != b"WAVE":
            raise ValueError("not a WAV file")
        layout, at = None, 12
        while at + 8 <= size:
            handle.seek(at)
            tag, length = struct.unpack("<4sI", handle.read(8))
            if tag == b"fmt ":
                layout = struct.unpack("<HHIIHH", handle.read(16))
            elif tag == b"data":
                if layout is None:
                    break
                kind, channels, rate, _bytes, step, bits = layout
                if kind == 0xFFFE:
                    raise ValueError("this WAV is of the 'extensible' type, which Layout refuses; "
                                     "save it as a plain 16-bit WAV")
                if (kind, bits) not in ((1, 8), (1, 16), (1, 24), (3, 32)) or not (channels and rate and step):
                    raise ValueError("this kind of WAV was not tried in Layout (type %d, %d bits); "
                                     "save it as a plain 16-bit WAV" % (kind, bits))
                length = min(length, size - at - 8)
                return {"rate": rate, "channels": channels, "bits": bits, "float": kind == 3,
                        "step": step, "start": at + 8, "seconds": length / step / rate}
            at += 8 + length + (length & 1)
    raise ValueError("the WAV file has no sound in it")


def _values(data, info):
    """The first channel's samples, from -1 to 1."""
    step, bits = info["step"], info["bits"]
    if bits == 24:
        return [int.from_bytes(data[at:at + 3], "little", signed=True) / 8388608.0
                for at in range(0, len(data) - step + 1, step)]
    values = array.array({8: "B", 16: "h", 32: "f"}[bits], data[:len(data) - len(data) % step])
    values = values[::info["channels"]]
    if bits == 8:
        return [(value - 128) / 128.0 for value in values]
    return values if info["float"] else [value / 32768.0 for value in values]


def loudness(path, info, fps, limit):
    """How loud each frame is, 0 to 1, for at most `limit` frames. The first channel only."""
    found = []
    total = int(round(info["seconds"] * info["rate"]))
    with open(path, "rb") as handle:
        for frame in range(limit):
            first, last = (int(round(edge * info["rate"] / fps)) for edge in (frame, frame + 1))
            if first >= total:
                break
            handle.seek(info["start"] + first * info["step"])
            values = _values(handle.read((min(last, total) - first) * info["step"]), info)
            values = values[::max(1, len(values) // _SAMPLES_PER_FRAME)]
            found.append(math.sqrt(sum(value * value for value in values) / len(values)) if len(values) else 0.0)
    return found


def beats(levels):
    """Frames where a sound starts: clearly louder than the frame before. `levels` has 1 as loudest."""
    return [frame for frame, level in enumerate(levels)
            if level >= 0.25 and level - (levels[frame - 1] if frame else 0) >= 0.25]
