"""The ring's particle reader against a stand-in that copies raw memory, as
LightWave does (PLAN.md "Particles in snapshots")."""
import ctypes
import json

import pytest

POS, SIZ, ENB = 1, 2, 4096


@pytest.fixture
def emitter(ring, monkeypatch):
    class State(object):
        positions = [(0.5, 1, 2), (3, 4, 5), (6, 7, 8), (9, 10, 11)]
        states, sizes, whole = [1, 0, 1, 2], [.1, .2, .3, .4], True
    state = State()
    sdk = ring.lwsdk

    def raw(flag, index=None):
        pick = slice(None) if index is None else slice(index, index + 1)
        if flag == POS:
            flat = [v for p in state.positions[pick] for v in p]
            return (ctypes.c_float * len(flat))(*flat)
        if flag == SIZ:
            return (ctypes.c_float * len(state.sizes[pick]))(*state.sizes[pick])
        return (ctypes.c_ubyte * len(state.states[pick]))(*state.states[pick])

    def copy(data, target):
        if target:
            ctypes.memmove(target, data, ctypes.sizeof(data))
        return ctypes.sizeof(data)

    class PSys(object):
        def getPSys(self, item):
            return ("system",) if item == "E" else None

        def getPCount(self, system):
            return len(state.positions)

        def getBufID(self, system, flag):
            return None if flag == SIZ and state.sizes is None else flag

        def getBufData(self, buf, target):
            if not state.whole:
                raise AttributeError("not in this version")
            return copy(raw(buf), target)

        def getParticle(self, buf, index, target):
            return copy(raw(buf, index), target)

    class Items(object):
        def first(self, kind, parent):
            return "N"

        def next(self, item):
            return {"N": "E"}.get(item)

        def name(self, item):
            return {"N": "null", "E": "emitter"}[item]
    for name, value in (("LWPSysFuncs", PSys), ("LWItemInfo", Items), ("LWPSB_POS", POS), ("LWPSB_SIZ", SIZ),
                        ("LWPSB_ENB", ENB), ("LWI_OBJECT", 0), ("LWITEM_NULL", None),
                        ("itemid_to_str", lambda item: {"N": "10000000", "E": "10000001"}[item])):
        monkeypatch.setattr(sdk, name, value, raising=False)
    monkeypatch.setattr(sdk.LWTimeInfo, "frame", 12, raising=False)

    def ask(arg):
        ring._handle_query("get_particles " + arg)
        with open(ring.RESPONSE_PATH) as handle:
            return json.load(handle)["result"]
    state.ask = ask
    return state


@pytest.mark.parametrize("whole", [True, False])
@pytest.mark.parametrize("name", ["emitter", "10000001"])
def test_living_particles_are_read(emitter, whole, name):
    emitter.whole = whole
    out = emitter.ask(name + "|100")
    assert out["positions"] == [[0.5, 1, 2], [6, 7, 8]] and out["sizes"] == [0.1, 0.3]
    assert (out["frame"], out["count"], out["alive"], out["systems"]) == (12, 4, 2, 1)


def test_an_emitter_without_sizes_and_with_too_many_particles(emitter):
    emitter.sizes, emitter.states = None, [1, 1, 1, 1]
    out = emitter.ask("emitter|2")
    assert out["positions"] == [[0.5, 1, 2], [6, 7, 8]] and out["sizes"] == [None, None]
    assert out["alive"] == 4


def test_no_particles_yet_and_no_emitter(emitter):
    emitter.positions = []
    assert emitter.ask("emitter|9")["alive"] == 0
    out = emitter.ask("null|9")
    assert (out["systems"], out["positions"]) == (0, [])
    assert "not found" in emitter.ask("gone|9")["error"]
