"""The picture a light projects, as text in its node graph: an Image node wired
into the Light Shader's Illumination Color. Used by server.py; not a plug-in, and
nothing here talks to LightWave. The layout of the text is what LightSaveNodes
wrote (PLAN.md "Light nodes and projected pictures")."""
import re

from lw_mcp_nodevalues import TILES

ROOT = "Light Shader"
INPUT = "Illumination Color"
_KEYS = ("NodeName", "InputName", "InputNodeName", "InputOutputName")

# Planar mapping along the light's own axis (Axis 2 is Z). Settings left out of a
# node keep LightWave's defaults.
_BLOCK = """  Server "Image"
  { Tag
    RealName "Image"
    Name "%(name)s"
    Coordinates -300 0
    Mode 1
    Selected 0
    { Data
      { Image
        { Clip
          { Still
            "%(path)s"
          }
        }
      }
      Mapping 0
      Axis 2
      { Scale
        { VariantParameter
          3
          0
          { ParameterValue
            %(scale)s
            0
          }
        }
      }
      WorldCoordinates 0
      ReferenceObject ""
      UTiling %(tiling)d
      VTiling %(tiling)d
    }
  }"""


def _split(text):
    """(lines, [(name, type, first line, last line)], index of the line closing
    Nodes, wires, (first, last) line of the Connections block)."""
    lines = text.replace("\r\n", "\n").rstrip("\n").split("\n")
    try:
        start = lines.index("{ Nodes")
        end = lines.index("}", start)
        wires_start = lines.index("{ Connections", end)
        wires_end = lines.index("}", wires_start)
    except ValueError:
        raise ValueError("the light's node graph is not laid out as expected")
    nodes, at = [], start + 1
    while at < end:
        match = re.match(r'^  Server "(.*)"$', lines[at])
        if not match:
            at += 1
            continue
        last = lines.index("  }", at)
        name = next(line[len('    Name "'):-1] for line in lines[at:last]
                    if line.startswith('    Name "'))
        nodes.append((name, match.group(1), at, last))
        at = last + 1
    values = []
    for line in lines[wires_start + 1:wires_end]:
        match = re.match(r'^\s*(\w+) "(.*)"$', line)
        if not match or match.group(1) != _KEYS[len(values) % 4]:
            raise ValueError("unexpected line in the light's connections: %s" % line.strip())
        values.append(match.group(2))
    wires = [tuple(values[i:i + 4]) for i in range(0, len(values), 4)]
    return lines, nodes, end, wires, (wires_start, wires_end)


def _feeding(nodes, wires):
    """The node wired into the light's color, or None."""
    source = next((wire[2] for wire in wires if wire[:2] == (ROOT, INPUT)), None)
    return next((node for node in nodes if node[0] == source), None)


def _join(lines, wires, wires_at, dropped=None, block=None, nodes_end=None):
    first, last = wires_at
    out = lines[:first + 1] + ['  %s "%s"' % pair for wire in wires for pair in zip(_KEYS, wire)]
    out += lines[last:]
    if block:
        out[nodes_end:nodes_end] = block.split("\n")
    if dropped:
        del out[dropped[2]:dropped[3] + 1]
    return "\n".join(out) + "\n"


def with_picture(text, path, scale, repeat):
    """The graph with `path` as the projected picture, in place of an Image node
    that fed the color before. Another kind of node there is only unwired."""
    lines, nodes, end, wires, wires_at = _split(text)
    old = _feeding(nodes, wires)
    dropped = old if old and old[1] == "Image" and not _used_elsewhere(old, wires) else None
    if dropped:
        name = old[0]
        wires = [wire for wire in wires if wire[0] != name]
    else:
        taken = {node[0] for node in nodes}
        name = next("Image (%d)" % n for n in range(1, len(taken) + 2)
                    if "Image (%d)" % n not in taken)
    wires = [wire for wire in wires if wire[:2] != (ROOT, INPUT)] + [(ROOT, INPUT, name, "Color")]
    block = _BLOCK % {"name": name, "path": path.replace("\\", "/"),
                      "scale": "%.9g %.9g 1" % tuple(scale), "tiling": 1 if repeat else 0}
    return _join(lines, wires, wires_at, dropped, block, end)


def without_picture(text):
    """The graph without the projected picture, or None if it has none."""
    lines, nodes, _, wires, wires_at = _split(text)
    old = _feeding(nodes, wires)
    if old is None or old[1] != "Image":
        return None
    kept = [wire for wire in wires if wire[:2] != (ROOT, INPUT)]
    dropped = None if _used_elsewhere(old, wires) else old
    if dropped:
        kept = [wire for wire in kept if wire[0] != old[0]]
    return _join(lines, kept, wires_at, dropped)


def _used_elsewhere(node, wires):
    return any(wire[2] == node[0] and wire[:2] != (ROOT, INPUT) for wire in wires)


def picture(text):
    """{"node", "type", "filename", "scale", "repeat"} of the projected picture;
    {"node", "type"} when something else feeds the color; None when nothing does.
    The filename of a tile set has TILES for the tile's number."""
    lines, nodes, _, wires, _ = _split(text)
    node = _feeding(nodes, wires)
    if node is None:
        return None
    if node[1] != "Image":
        return {"node": node[0], "type": node[1]}
    body = "\n".join(lines[node[2]:node[3]])

    def find(pattern):
        match = re.search(pattern, body, re.S)
        return match.group(1) if match else None

    filename = find(r'\{ Image\n\s*\{ Clip\n\s*\{ Still\n\s*"([^"\n]*)"')
    tiled = find(r'\{ Image\n\s*\{ Clip\n\s*\{ UDIM\n\s*"([^"\n]*)"')
    if tiled:
        filename = re.sub(r"\d{4}(?=\.[^./\\]+$)", TILES, tiled)
    scale = find(r"\{ Scale\n.*?\{ ParameterValue\n\s*([^\n]+)")
    return {"node": node[0], "type": node[1],
            "filename": filename,
            "scale": [float(word) for word in scale.split()[:2]] if scale else None,
            "repeat": find(r"\n      UTiling (\d+)") == "1"}
