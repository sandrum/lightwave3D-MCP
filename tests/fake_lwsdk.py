"""
A stand-in for LightWave's `lwsdk` module, covering exactly the SDK calls the
plug-in's node tools make (lw_mcp_ring.py's _rewire_nodes, _add_node,
_remove_node, _move_node, _get_node_values, _set_node_input) - plus the few
names its module-level code needs to load.

It is deliberately simple and does not try to imitate LightWave: a surface's
node editor just holds the graph as ASCII text. `save` writes that text and
`load` replaces it, so a tool's whole flow - check names, save, rewrite the
text, load, save again and report - runs for real against it. Node names and
types are read from the text; each node type's sockets come from the small
tables below. Animation channels are whatever a test puts in
`Surface.envelopes`.

Use reset() to start each test from a clean scene, and add_surface() to put a
graph in it.
"""
import re

# --- module-level names lw_mcp_ring.py needs at import --------------------


class IMaster(object):
    def __init__(self, *args, **kwargs):
        pass


class IGeneric(object):
    def __init__(self, *args, **kwargs):
        pass


def MasterFactory(name, cls):
    return (name, cls)


GenericFactory = MasterFactory
AFUNC_OK, SURF_SIDE, SURF_SMAN = 0, "Sidedness", "SmoothingAngle"


SRVTAG_USERNAME = 1
LANGID_USENGLISH = 2
LWMAST_LAYOUT = 0

LWIO_ASCII = 0
# LightWave's real tag numbers (confirmed live: VALUE 0, TIME 1, SHAPE 2).
LWKEY_VALUE, LWKEY_TIME, LWKEY_SHAPE = 0, 1, 2
_KEY_FIELD = {LWKEY_TIME: 0, LWKEY_VALUE: 1, LWKEY_SHAPE: 2}

# --- sockets per node type ------------------------------------------------
# The root "Surface" node lists an unnamed entry at index 0, as the real one
# does (see PLAN.md, Node Editor writing step 2).

INPUTS = {
    "Surface": [None, "Material", "Normal", "Bump", "Displacement", "Clip"],
    "Input": [],
    "Standard": ["Color", "Diffuse", "Bump"],
    "Principled BSDF": ["Color", "Roughness", "Metallic", "Normal", "Bump"],
    # byIndex leaves the last one, Volumetric Color, out like it does for Surface
    "Light Shader": [None, "Luminaire Color", "Illumination Color"],
    "Image": ["Opacity"],
}
OUTPUTS = {
    "Surface": [],
    "Input": ["Item ID"],
    "Standard": ["Material"],
    "Principled BSDF": ["Material"],
    "Light Shader": [],
    "Image": ["Color", "Alpha"],
}

# --- scene state ----------------------------------------------------------


class Surface(object):
    def __init__(self, name, text):
        self.name = name
        self.text = text
        self.envelopes = {}      # {node_name: {channel_name: [(time, value, shape), ...]}}
        # keys are kept sorted by time; a key's ID is its index
        self.loads = 0           # how many times a graph was loaded into it
        self.side = 3
        self.smoothing = 0.0
        self.announced = []      # (setting, value, loads so far) of every setInt


_surfaces = {}
_lights = []                 # Surface objects too: a light is a graph with a name
LWI_LIGHT, LWITEM_NULL = "light", None


def reset():
    _surfaces.clear()
    del _lights[:]


def add_surface(name, text):
    surface = Surface(name, text)
    _surfaces[name] = surface
    return surface


def add_light(name, text):
    light = Surface(name, text)
    light.item_id = "2%07d" % len(_lights)
    _lights.append(light)
    return light


def itemid_to_str(light):
    return light.item_id


def _nodes(surface):
    """[(name, type)] in file order, read from the graph text."""
    nodes, server = [], None
    for line in surface.text.splitlines():
        m = re.match(r'^  Server "([^"]*)"$', line)
        if m:
            server = m.group(1)
        m = re.match(r'^    Name "([^"]*)"$', line)
        if m and server is not None:
            nodes.append((m.group(1), server))
            server = None
    return nodes


class _Node(object):
    def __init__(self, surface, name, server):
        self.surface, self.name, self.server = surface, name, server


class _Socket(object):
    def __init__(self, node, index, name):
        self.node, self.index, self.name = node, index, name


# --- SDK classes ----------------------------------------------------------


class LWSurfaceFuncs(object):
    def byName(self, name, obj):
        return [name] if name in _surfaces else []

    def getNodeEditor(self, surf):
        return _surfaces[surf]

    def getInt(self, surf, setting):
        return _surfaces[surf].side

    def getFlt(self, surf, setting):
        return _surfaces[surf].smoothing

    def setFlt(self, surf, setting, value):
        assert setting == SURF_SMAN
        _surfaces[surf].smoothing = value
        return 1

    def setInt(self, surf, setting, value):
        _surfaces[surf].announced.append((setting, value, _surfaces[surf].loads))
        return 1

    def chanGrp(self, surf):
        return ("top", surf)


class LWItemInfo(object):
    def first(self, kind, parent):
        return _lights[0] if _lights else None

    def next(self, light):
        index = _lights.index(light) + 1
        return _lights[index] if index < len(_lights) else None

    def name(self, light):
        return light.name

    def chanGroup(self, light):
        return ("item", light)


class LWLightInfo(object):
    def nodeEditor(self, light):
        return light


class LWNodeEditorFuncs(object):
    def numberOfNodes(self, editor):
        return len(_nodes(editor))

    def nodeByIndex(self, editor, index):
        name, server = _nodes(editor)[index]
        return _Node(editor, name, server)

    def getRootNodeID(self, editor):
        for name, server in _nodes(editor):
            if server == "Surface":
                return _Node(editor, name, server)
        return None

    def save(self, editor, state):
        state.buffer = editor.text

    def load(self, editor, state):
        editor.text = state.buffer
        editor.loads += 1


class LWNodeFuncs(object):
    def nodeName(self, node):
        return node.name

    def serverUserName(self, node):
        return node.server


class LWNodeInputFuncs(object):
    def numInputs(self, node):
        return len(INPUTS.get(node.server, []))

    def byIndex(self, node, index):
        return _Socket(node, index, INPUTS[node.server][index])

    def type(self, socket):
        return 1

    def name(self, socket):
        return socket.name


class LWNodeOutputFuncs(object):
    def first(self, node):
        names = OUTPUTS.get(node.server, [])
        return _Socket(node, 0, names[0]) if names else None

    def next(self, socket):
        names = OUTPUTS.get(socket.node.server, [])
        i = socket.index + 1
        return _Socket(socket.node, i, names[i]) if i < len(names) else None

    def name(self, socket):
        return socket.name


class _FileState(object):
    def __init__(self, path):
        self.path = path
        self.buffer = None


class LWFileIOFuncs(object):
    def openSave(self, path, mode):
        return _FileState(path)

    def closeSave(self, state):
        with open(state.path, "wb") as f:
            f.write(state.buffer.replace("\n", "\r\n").encode("utf-8", "surrogateescape"))

    def openLoad(self, path, mode):
        state = _FileState(path)
        with open(path, "rb") as f:
            state.buffer = f.read().decode("utf-8", "surrogateescape").replace("\r\n", "\n")
        return state

    def closeLoad(self, state):
        pass


def _owner(key):
    return key if isinstance(key, Surface) else _surfaces[key]


class LWChannelInfo(object):
    """Groups: ("top", surf) -> ("nodes", surf) -> ("node", surf, node_name);
    channels: ("chan", surf, node_name, channel_name)."""

    def nextGroup(self, parent, previous):
        assert isinstance(parent, tuple), "an item ID here crashes Layout"
        kind, surf = parent[0], parent[1]
        if kind in ("top", "item"):
            children = [("nodes", surf)]
        elif kind == "nodes":
            children = [("node", surf, name) for name in sorted(_owner(surf).envelopes)]
        else:
            children = []
        index = 0 if previous is None else children.index(previous) + 1
        return children[index] if index < len(children) else None

    def groupName(self, group):
        return group[2] if group[0] == "node" else group[0]

    def nextChannel(self, group, previous):
        surf, node = group[1], group[2]
        names = sorted(_owner(surf).envelopes.get(node, {}))
        index = 0 if previous is None else names.index(previous[3]) + 1
        return ("chan", surf, node, names[index]) if index < len(names) else None

    def channelName(self, chan):
        return chan[3]

    def channelEnvelope(self, chan):
        return _owner(chan[1]).envelopes[chan[2]][chan[3]]


class LWEnvelopeFuncs(object):
    def nextKey(self, env, previous):
        index = 0 if previous is None else previous + 1
        return index if index < len(env) else None

    def keyGet(self, env, key, tag):
        return 1, env[key][_KEY_FIELD[tag]]

    def findKey(self, env, time):
        for index, key in enumerate(env):
            if abs(key[0] - time) < 1e-6:
                return index
        return None

    def keySet(self, env, key, tag, value):
        entry = list(env[key])
        entry[_KEY_FIELD[tag]] = value
        env[key] = tuple(entry)
        env.sort(key=lambda k: k[0])
        return 1

    def createKey(self, env, time, value):
        env.append((time, value, 0))
        env.sort(key=lambda k: k[0])
        return self.findKey(env, time)

    def destroyKey(self, env, key):
        del env[key]


class LWSceneInfo(object):
    framesPerSecond = 30.0
    frameStart = 0
    frameEnd = 120
    frameStep = 1


class LWBackdropInfo(object):
    type = 1

    def color(self, t):
        # the shape the real binding returns: zenith loose, then three triples
        return (0.6, 0.7, 0.9, (0.9, 0.9, 0.95), (0.8, 0.8, 0.85), (0.4, 0.4, 0.4))

    def squeeze(self, t):
        return (6.0, 0.5)


class LWTimeInfo(object):
    time = 0.0


# --- render outputs (Render Properties > Output tab) ----------------------

BufferSet_INTERNAL = -1
LWBUFFERSETFLAG_RENDER = 0x01
LWBUFFERSETFLAG_SAVE = 0x02
LWBUFFERSETFLAG_USECUSTOMNAME = 0x04
LWBUFFERSETFLAG_USEPREFOUTPUT = 0x08
LWBUFFERSETFLAG_NOISEFILTER = 0x10


class _BufferRecord(object):
    def __init__(self, name, flags):
        self.name = name
        self.flags = flags
        self.path = None
        self.filename = "%buffername%_%###%"
        self.format = None
        self.color_space = None


_buffers = []


def reset_buffers():
    del _buffers[:]
    _buffers.append(_BufferRecord("Final_Render",
                                  LWBUFFERSETFLAG_RENDER | LWBUFFERSETFLAG_SAVE
                                  | LWBUFFERSETFLAG_NOISEFILTER))
    _buffers.append(_BufferRecord("Alpha", LWBUFFERSETFLAG_RENDER))


reset_buffers()


class LWBufferSetGlobal(object):
    """One group holding the buffers above. Setters return 1, like the
    real binding; an empty string puts a field back to None, as seen live."""
    events = []

    def create(self, kind):
        return "internal-set"

    def numberOfGroups(self, bset):
        return 1

    def groupName(self, bset, group):
        return "root"

    def numberOfItems(self, bset, group):
        return len(_buffers)

    def bufferRecord(self, bset, group, item):
        return _buffers[item]

    def getBufferName(self, rec):
        return rec.name

    def getBufferFlags(self, rec):
        return rec.flags

    def setBufferFlags(self, rec, flags):
        rec.flags = flags
        return 1

    def getOutputPath(self, rec):
        return rec.path

    def setOutputPath(self, rec, path):
        rec.path = path or None
        return 1

    def getFilename(self, rec):
        return rec.filename

    def setFilename(self, rec, name):
        rec.filename = name
        return 1

    def getSaveFormat(self, rec):
        return rec.format

    def setSaveFormat(self, rec, name):
        rec.format = name or None
        return 1

    def getColorSpace(self, rec):
        return rec.color_space

    def sendBufferEvent(self, bset, code):
        LWBufferSetGlobal.events.append(code)
        return 1
