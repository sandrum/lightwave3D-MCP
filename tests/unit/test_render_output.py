"""Render output tools: lw_get_render_outputs / lw_set_render_output and the
ring functions behind them, run against the fake buffer set in
tests/fake_lwsdk.py. What LightWave does with the values - files landing on
disk - was confirmed live (see PLAN.md "Render output")."""
import json

import pytest

import fake_lwsdk


@pytest.fixture(autouse=True)
def clean_buffers():
    fake_lwsdk.reset_buffers()
    fake_lwsdk.LWBufferSetGlobal.events[:] = []


def reply(text):
    return json.loads(text)


# --- the ring side ---------------------------------------------------------

def test_get_lists_every_buffer_with_its_flags(ring):
    result = ring._get_render_outputs()
    names = [b["name"] for b in result["buffers"]]
    assert names == ["Final_Render", "Alpha"]
    final = result["buffers"][0]
    assert final["flags"] == {"render": True, "save": True,
                              "use_custom_name": False, "use_preferences_output": False}
    assert final["output_path"] is None and final["format"] is None


def test_set_writes_path_filename_and_format(ring):
    out = ring._set_render_output('Final_Render|' + json.dumps(
        {"output_path": "C:/out", "filename": "shot_%###%", "file_format": "LW_PNG24(.png)"}))
    assert out["now"]["output_path"] == "C:/out"
    assert out["now"]["filename"] == "shot_%###%"
    assert out["now"]["format"] == "LW_PNG24(.png)"
    assert out["applied"] == {"output_path": 1, "filename": 1, "file_format": 1}


def test_set_flags_keeps_the_bits_it_was_not_asked_to_change(ring):
    out = ring._set_render_output('Final_Render|' + json.dumps({"save": False}))
    assert out["now"]["save"] is False
    final = fake_lwsdk._buffers[0]
    assert final.flags & fake_lwsdk.LWBUFFERSETFLAG_RENDER
    assert final.flags & fake_lwsdk.LWBUFFERSETFLAG_NOISEFILTER
    ring._set_render_output('Final_Render|' + json.dumps({"use_preferences_output": True}))
    assert final.flags & fake_lwsdk.LWBUFFERSETFLAG_USEPREFOUTPUT
    assert not final.flags & fake_lwsdk.LWBUFFERSETFLAG_SAVE


def test_set_leaves_other_buffers_alone(ring):
    ring._set_render_output('Final_Render|' + json.dumps({"output_path": "C:/out"}))
    assert fake_lwsdk._buffers[1].path is None


def test_empty_string_puts_a_field_back_to_default(ring):
    ring._set_render_output('Final_Render|' + json.dumps({"output_path": "C:/out"}))
    out = ring._set_render_output('Final_Render|' + json.dumps({"output_path": ""}))
    assert out["now"]["output_path"] is None


def test_unknown_buffer_is_reported(ring):
    assert "error" in ring._set_render_output('Bogus|' + json.dumps({"save": True}))


def test_notify_sends_the_changed_event_only_when_asked(ring):
    ring._set_render_output('Final_Render|' + json.dumps({"save": True}))
    assert fake_lwsdk.LWBufferSetGlobal.events == []
    ring._set_render_output('Final_Render|' + json.dumps({"save": True, "notify": True}))
    assert fake_lwsdk.LWBufferSetGlobal.events == [1]


# --- the server side -------------------------------------------------------

def test_server_set_sends_only_what_was_given(server, fake_query):
    fake_query.replies["set_render_output"] = {"result": "ok"}
    server.lw_set_render_output(output_path="C:/out", save=True)
    command, arg = fake_query.asked[-1]
    buffer, _, spec = arg.partition("|")
    assert command == "set_render_output" and buffer == "Final_Render"
    assert json.loads(spec) == {"output_path": "C:/out", "save": True}


def test_server_set_keeps_false_and_empty_values(server, fake_query):
    fake_query.replies["set_render_output"] = {"result": "ok"}
    server.lw_set_render_output(buffer="Alpha", file_format="", save=False)
    _, arg = fake_query.asked[-1]
    assert json.loads(arg.partition("|")[2]) == {"file_format": "", "save": False}


def test_server_set_with_nothing_to_set_sends_nothing(server, fake_query):
    assert "error" in reply(server.lw_set_render_output())
    assert fake_query.asked == []


def test_render_scene_only_touches_auto_advance_when_asked(server, fake_layout):
    server.lw_render_scene()
    assert fake_layout.calls == ["RenderScene"]
    fake_layout.calls[:] = []
    server.lw_render_scene(auto_frame_advance=True)
    assert fake_layout.calls == ["AutoFrameAdvance 1", "RenderScene"]
    fake_layout.calls[:] = []
    server.lw_render_scene(auto_frame_advance=False)
    assert fake_layout.calls == ["AutoFrameAdvance 0", "RenderScene"]
