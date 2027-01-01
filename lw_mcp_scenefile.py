"""Reading and trimming scene files (.lws) for loading items from another scene.
Not a plug-in; nothing here talks to LightWave."""
import os
import re
import struct

import lw_mcp_lwo

KINDS = {"object": 1, "light": 2, "camera": 4}      # LoadElementsFromScene's numbers

_HEAD = re.compile(r"^(LoadObjectLayer\s+(\d+)|AddNullObject|AddLight|AddCamera)\b(?:\s+([1-3][0-9A-Fa-f]{7})(?!\S))?\s*(.*?)\s*$")
_LINK = re.compile(r"^\s*(ParentItem|TargetItem|GoalItem|GoalObject|PoleItem|SplineItem|PositionItem|"
                   r"RotationItem|ScaleItem|UseBonesFrom|ExcludeLight)\s+([0-9A-Fa-f]{8})\s*$")
# The scene's own settings that follow the last object and the last camera.
_SECTION_END = re.compile(r"^(AmbientColor|GlobalMipmapMultiplier|AdaptiveSampling|LimitedRegion|"
                          r"UseBackgroundColor|SolidBackdrop|BackdropColor)\b")
_FILE_NAME = re.compile(r"[\w)][\\/][^\s\"]*|\.(?:png|jpe?g|tga|tiff?|psd|iff|exr|hdr|bmp|mdd|pc2|mov|avi|wav|vdb)\b", re.I)


def version(text):
    """The LWSC number of a scene file, 0 if it isn't one. 3: LightWave 6, 5: 9.5 to 2015,
    8: 2019."""
    lines = text.splitlines()[:2]
    if len(lines) == 2 and lines[0].strip() == "LWSC" and lines[1].strip().isdigit():
        return int(lines[1])
    return 0


def readable(text):
    """True for the scene formats these functions understand (LightWave 6 and later)."""
    return version(text) >= 3


def _owner(item_id):
    """The object a bone id belongs to; any other id is its own."""
    return "1000" + item_id[4:] if item_id[0] == "4" else item_id


def _stem(path):
    return re.split(r"[\\/:]", path)[-1].rsplit(".", 1)[0]


def items(text):
    """Every item, in file order: id, name, kind, layer and file (objects from a file),
    parent, links [(word, id)] and lines (first and last + 1). Bones stay with their object.
    Scenes before LightWave 9.5 (LWSC 3 and 4) number nothing: there a link counts the items
    of a kind from 0, so they get those numbers here, with "numbered" False."""
    found, current, in_bone, counts = [], None, False, {}
    lines = text.splitlines()
    for number, line in enumerate(lines):
        head = _HEAD.match(line)
        if head:
            word, layer, item_id, rest = head.groups()
            kind = {"AddLight": "light", "AddCamera": "camera"}.get(word, "object")
            numbered = item_id is not None
            if not numbered:
                item_id = "%s%07X" % ({"object": 1, "light": 2, "camera": 3}[kind], counts.get(kind, 0))
            counts[kind] = counts.get(kind, 0) + 1
            if current:
                current["lines"][1] = number
            current = {"id": item_id.upper(), "kind": kind, "layer": int(layer) if layer else None,
                       "file": rest if layer else None, "parent": None, "links": [],
                       "name": _stem(rest) if layer else rest, "bones": 0, "numbered": numbered, "lines": [number, len(lines)]}
            found.append(current)
            in_bone = False
            continue
        if current is None:
            continue
        if _SECTION_END.match(line):
            current["lines"][1] = number
            current = None
            continue
        if line.startswith("AddBone"):
            in_bone = True
            current["bones"] += 1
        name = re.match(r"^(LightName|CameraName)\s+(.+?)\s*$", line)
        if name and not current["name"]:
            current["name"] = name.group(2)
        link = _LINK.match(line)
        if link:
            target = _owner(link.group(2).upper())
            if link.group(1) == "ParentItem" and not in_bone:
                current["parent"] = target
            elif target != current["id"]:
                current["links"].append((link.group(1), target))
    return found


def family(found, wanted):
    """`wanted` ids with everything below and above them."""
    parents = {item["id"]: item["parent"] for item in found}
    keep = set(wanted)
    grown = True
    while grown:
        more = {item_id for item_id, parent in parents.items() if parent in keep} - keep
        keep |= more
        grown = bool(more)
    for item_id in list(keep):
        parent = parents.get(item_id)
        while parent in parents and parent not in keep:
            keep.add(parent)
            parent = parents[parent]
    return keep


def lost_links(found, keep):
    """Links from kept items to items that stay behind."""
    names = {item["id"]: item["name"] for item in found}
    return [{"item": item["name"], "link": word, "to": names[target]}
            for item in found if item["id"] in keep
            for word, target in item["links"] if target in names and target not in keep]


def needs_files(text, found, keep):
    """True when a kept item uses a file LightWave has to look up."""
    lines = text.splitlines()
    return any(item["file"] or any(_FILE_NAME.search(line) for line in lines[slice(*item["lines"])][1:])
               for item in found if item["id"] in keep)


def trimmed(text, found, keep):
    """The scene with only the `keep` items, and no links to the others. In a scene
    without numbers the links are counted again."""
    lines, names, drop = text.splitlines(), {item["id"] for item in found}, set()
    counts, renumbered = {}, {}
    for item in found:
        if item["id"] in keep and not item["numbered"]:
            count = counts.get(item["kind"], 0)
            renumbered[item["id"]] = "%s%07X" % (item["id"][0], count)
            counts[item["kind"]] = count + 1
    for item in found:
        first, last = item["lines"]
        if item["id"] not in keep:
            drop.update(range(first, last))
            continue
        for number in range(first + 1, last):
            link = _LINK.match(lines[number])
            if link:
                target = _owner(link.group(2).upper())
                if target in names and target not in keep:
                    drop.add(number)
                elif target in renumbered:
                    old, new = link.group(2).upper(), renumbered[target]
                    new = old[:4] + new[4:] if old[0] == "4" else new
                    lines[number] = lines[number].replace(link.group(2), new)
    return "\n".join(line for number, line in enumerate(lines) if number not in drop) + "\n"


def frames_per_second(text):
    match = re.search(r"^FramesPerSecond\s+(\S+)", text, re.M)
    return float(match.group(1)) if match else None


def project_of(scene):
    """The folder LightWave makes its Content Directory when it loads `scene`, whatever it
    was before: the one holding the nearest "Scenes" folder above the scene, or else the
    scene's own. (PLAN.md "Loading a scene with its project folder")"""
    own = folder = os.path.dirname(os.path.abspath(scene))
    while os.path.dirname(folder) != folder:
        if os.path.basename(folder).lower() == "scenes":
            return os.path.dirname(folder)
        folder = os.path.dirname(folder)
    return own


def folders(scene, content):
    """The folders a relative name is looked for in, best first (see find)."""
    folder = os.path.dirname(os.path.abspath(scene))
    found = ([content] if content else []) + [os.path.dirname(folder)]
    while os.path.dirname(folder) != folder:
        if os.path.basename(folder).lower() == "scenes":
            found.append(os.path.dirname(folder))
            break
        folder = os.path.dirname(folder)
    return found


def find(name, scene, content):
    """The full path LightWave would find `name` at: as given, in the Content Directory,
    or in the scene's own project: the folder above the scene's, or above the "Scenes"
    folder it is somewhere inside. None if nowhere."""
    if re.match(r"^([A-Za-z]:|[\\/])", name):
        full = re.sub(r"^([A-Za-z]):(?![\\/])", r"\1:/", name)
        return full if os.path.isfile(full) else None
    for folder in folders(scene, content):
        if os.path.isfile(os.path.join(folder, name)):
            return os.path.normpath(os.path.join(folder, name))
    return None


def pictures(data):
    """The still images an object file names, and the first tile of UDIM sets."""
    names, new = [], data[8:12] == b"LWO3"
    for tag, body in lw_mcp_lwo.chunks(data):
        if tag != b"CLIP" and not (tag == b"FORM" and body[:4] == b"CLIP"):
            continue
        at = max(body.find(b"STIL"), body.find(b"UDIM") if new else -1)
        if at < 0:
            continue
        start = at + (12 if new else 6)
        size = struct.unpack_from(">I", body, at + 8)[0] if new else struct.unpack_from(">H", body, at + 4)[0]
        name = body[start:start + size].split(b"\0")[0].decode("utf-8", "replace")
        if name:
            names.append(name)
    return names


def is_relative(name):
    return not re.match(r"^([A-Za-z]:|[\\/])", name)


def missing(found, scene, content):
    """Files the items need that LightWave would ask for: objects, then their pictures."""
    return _look_up(found, lambda name: find(name, scene, content))[0]


def missing_in(found, folder):
    """(missing files, whether any name is relative) with `folder` as the only place
    relative names are looked for."""
    def look(name):
        path = os.path.join(folder, name) if is_relative(name) else find(name, folder, None)
        return path if path and os.path.isfile(path) else None
    return _look_up(found, look)


def _look_up(found, look):
    lost, seen = [], set()
    for item in found:
        name = item["file"]
        if not name or name in seen:
            continue
        seen.add(name)
        path = look(name)
        if path is None:
            lost.append(name)
            continue
        try:
            with open(path, "rb") as handle:
                images = pictures(handle.read())
        except (OSError, ValueError, struct.error):
            continue
        for image in images:
            if image not in seen:
                seen.add(image)
                if look(image) is None:
                    lost.append("%s (picture of %s)" % (image, name))
    return lost, any(is_relative(name) for name in seen)
