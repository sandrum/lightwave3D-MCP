"""Envelopes on settings: the server tools against canned ring replies, and the
ring's key editing against stand-in envelopes."""
import json

import pytest


def channels(*names):
    return {"result": {"name": "Light", "channels": [
        {"name": n, "keys": [{"frame": 0.0, "value": 1.0, "shape": 0}]} for n in names]}}


MOTION = ("Position.X", "Rotation.H")
COLOUR = ("Color.R", "Color.G", "Color.B")


@pytest.fixture
def light(fake_query):
    fake_query.replies["ids"] = {"Light": "20000000"}
    return fake_query


def key_reply(action="added"):
    return {"result": {"action": action, "keys": []}}


def test_add_selects_the_item_and_reports_what_appeared(server, fake_layout, light):
    light.replies["get_channels"] = [channels(*MOTION), channels(*(MOTION + COLOUR))]
    out = json.loads(server.lw_add_envelope("Light", "Color"))
    assert fake_layout.calls == ["SelectItem 20000000", "AddEnvelope Color"]
    assert sorted(out["result"]["added"]) == sorted(COLOUR)


def test_add_reports_a_name_that_adds_nothing(server, fake_layout, light):
    light.replies["get_channels"] = channels(*MOTION)
    out = json.loads(server.lw_add_envelope("Light", "Nonsense"))
    assert "nothing was added" in out["error"]


@pytest.mark.parametrize("name", ["Color", "Color.G", "Position.X"])
def test_add_sends_nothing_for_an_existing_envelope(server, fake_layout, light, name):
    light.replies["get_channels"] = channels(*(MOTION + COLOUR))
    assert "already" in json.loads(server.lw_add_envelope("Light", name))["error"]
    assert fake_layout.calls == []


def test_remove_reports_what_went(server, fake_layout, light):
    light.replies["get_channels"] = [channels(*(MOTION + COLOUR)), channels(*MOTION)]
    out = json.loads(server.lw_remove_envelope("Light", "Color.R"))
    assert fake_layout.calls == ["SelectItem 20000000", "RemoveEnvelope Color.R"]
    assert out["result"]["removed"] == sorted(COLOUR)


def test_remove_warns_when_the_envelope_stays(server, fake_layout, light):
    light.replies["get_channels"] = channels(*(MOTION + ("Intensity",)))
    assert "dialog" in json.loads(server.lw_remove_envelope("Light", "Intensity"))["error"]


@pytest.mark.parametrize("name", ["Position.X", "Scale.Y", "ZoomFactor"])
def test_remove_sends_nothing_for_transforms_or_missing(server, fake_layout, light, name):
    light.replies["get_channels"] = channels(*MOTION)
    assert "error" in json.loads(server.lw_remove_envelope("Light", name))
    assert fake_layout.calls == []


def test_a_colour_key_sets_all_three_parts(server, fake_layout, light):
    light.replies["get_channels"] = channels(*COLOUR)
    light.replies["set_envelope_key"] = key_reply()
    out = json.loads(server.lw_set_envelope_key("Light", "Color", 30, [1.0, 0.5, 0], "linear"))
    sent = [arg for command, arg in light.asked if command == "set_envelope_key"]
    assert sent == ["Light|Color.R|30|1.0|linear", "Light|Color.G|30|0.5|linear",
                    "Light|Color.B|30|0.0|linear"]
    assert sorted(out["result"]["channels"]) == sorted(COLOUR)


@pytest.mark.parametrize("channel,value,shape", [
    ("Color", 1.0, None), ("Intensity", [1, 2, 3], None), ("Intensity", 1.0, "hermite"),
    ("Position.X", 1.0, None), ("ZoomFactor", 1.0, None)])
def test_a_bad_key_request_writes_nothing(server, fake_layout, light, channel, value, shape):
    light.replies["get_channels"] = channels("Position.X", "Intensity", *COLOUR)
    assert "error" in json.loads(server.lw_set_envelope_key("Light", channel, 30, value, shape))
    assert not [c for c, _ in light.asked if c == "set_envelope_key"]


def test_delete_passes_the_rings_refusal_on(server, fake_layout, light):
    light.replies["get_channels"] = channels("Intensity")
    light.replies["delete_envelope_key"] = {"result": {"error": "no key at frame 5"}}
    out = json.loads(server.lw_delete_envelope_key("Light", "Intensity", 5))
    assert out["error"] == "no key at frame 5"


@pytest.fixture
def envelope(ring, monkeypatch):
    env = [(0.0, 1.0, 0)]
    monkeypatch.setattr(ring, "_item_envelopes", lambda name: ({"Intensity": env}, None))
    return env


def test_the_ring_adds_changes_and_deletes_keys(ring, envelope):
    assert ring._set_envelope_key("Light", "Intensity", 30, 0.5, "linear")["action"] == "added"
    assert envelope == [(0.0, 1.0, 0), (1.0, 0.5, 3)]
    assert ring._set_envelope_key("Light", "Intensity", 30, 0.25)["action"] == "changed"
    assert envelope == [(0.0, 1.0, 0), (1.0, 0.25, 3)]
    assert ring._delete_envelope_key("Light", "Intensity", 30)["action"] == "deleted"
    assert envelope == [(0.0, 1.0, 0)]


def test_the_ring_refuses_bad_requests(ring, envelope):
    assert "no Color.R" in ring._set_envelope_key("Light", "Color.R", 0, 1.0)["error"]
    assert "shape" in ring._set_envelope_key("Light", "Intensity", 0, 1.0, "bezier")["error"]
    assert "no key" in ring._delete_envelope_key("Light", "Intensity", 9)["error"]
    assert "last key" in ring._delete_envelope_key("Light", "Intensity", 0)["error"]
    assert envelope == [(0.0, 1.0, 0)]
