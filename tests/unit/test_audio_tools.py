"""The scene's sound (PLAN.md "Sound on the timeline")."""
import json
import struct

import pytest

import lw_mcp_audio


def wav(path, values, rate=3000, bits=16, channels=1, kind=None, extra=b""):
    pack = {8: lambda v: struct.pack("<B", int(128 + v * 127)), 16: lambda v: struct.pack("<h", int(v * 32767)),
            24: lambda v: struct.pack("<i", int(v * 8388607))[:3], 32: lambda v: struct.pack("<f", v)}[bits]
    data = b"".join(pack(value) * channels for value in values)
    step = channels * bits // 8
    head = struct.pack("<HHIIHH", kind or (3 if bits == 32 else 1), channels, rate, rate * step, step, bits)
    body = b"WAVE" + extra + b"fmt " + struct.pack("<I", 16) + head + b"data" + struct.pack("<I", len(data)) + data
    path.write_bytes(b"RIFF" + struct.pack("<I", len(body)) + body)
    return str(path)


# 100 samples a frame at 30 fps: silence, loud on frames 2 and 3, quieter on 4, loud again on 7
SOUND = [level for level in (0, 0, .8, .8, .4, 0, 0, .8) for _ in range(100)]


@pytest.fixture
def layout(server, monkeypatch, fake_layout):
    state = {"line": None, "refuse": False}
    send = fake_layout._send_command

    def record(command, args=None):
        send(command, args)
        if command == "LoadAudio" and not state["refuse"]:
            state["line"] = args[0]
        elif command == "ClearAudio":
            state["line"] = None
    monkeypatch.setattr(fake_layout, "_send_command", record)
    monkeypatch.setattr(server, "_host_is_local", lambda: True)
    monkeypatch.setattr(server, "_content_directory", lambda: None)
    monkeypatch.setattr(server, "_scene_text", lambda: (
        "LWSC\n8\nFramesPerSecond 30\n" + ("LoadAudio %s\nAudioStartTime 0\n" % state["line"] if state["line"] else ""), None))
    return state


@pytest.mark.parametrize("bits, channels", [(8, 1), (16, 1), (16, 2), (24, 2), (32, 1)])
def test_a_sound_is_loaded_and_its_beats_found(server, layout, tmp_path, bits, channels):
    path = wav(tmp_path / "a sound.wav", SOUND, bits=bits, channels=channels, extra=b"LIST\3\0\0\0abc\0")
    out = json.loads(server.lw_load_audio(path))["result"]
    assert (out["file"], out["frames"], out["fps"]) == (path, 8.0, 30.0)
    out = json.loads(server.lw_get_audio(levels=True))["result"]
    assert out["beats"] == [2, 7]
    assert out["levels"] == pytest.approx([0, 0, 1, 1, .5, 0, 0, 1], abs=0.02)


def test_files_layout_would_stop_at_are_refused(server, layout, fake_layout, tmp_path):
    extensible = wav(tmp_path / "x.wav", SOUND, kind=0xFFFE)
    (tmp_path / "song.mp3").write_bytes(b"ID3" + b"x" * 50)
    (tmp_path / "empty.wav").write_bytes(b"RIFF\4\0\0\0WAVE")
    for path, reason in ((extensible, "extensible"), (str(tmp_path / "song.mp3"), "not a WAV"),
                         (str(tmp_path / "empty.wav"), "no sound"), (str(tmp_path / "none.wav"), "nothing was loaded"),
                         ("a.wav", "absolute")):
        assert reason in json.loads(server.lw_load_audio(path))["error"]
    assert fake_layout.calls == []


def test_a_sound_layout_did_not_take_is_an_error(server, layout, tmp_path):
    layout["refuse"] = True
    assert "did not take" in json.loads(server.lw_load_audio(wav(tmp_path / "a.wav", SOUND)))["error"]


def test_clearing_and_an_empty_scene(server, layout, fake_layout, tmp_path):
    server.lw_load_audio(wav(tmp_path / "a.wav", SOUND))
    assert "result" in json.loads(server.lw_clear_audio())
    assert fake_layout.calls[-1] == "ClearAudio"
    assert json.loads(server.lw_get_audio()) == {"result": None}


def test_long_sounds_are_cut_and_lost_files_reported(server, layout, tmp_path):
    path = tmp_path / "a.wav"
    server.lw_load_audio(wav(path, SOUND))
    out = json.loads(server.lw_get_audio(levels=True, max_frames=3))["result"]
    assert len(out["levels"]) == 3 and "first 3 frames" in out["note"]
    path.unlink()
    assert "could not be read" in json.loads(server.lw_get_audio())["result"]["warning"]


def test_silence_has_no_beats():
    assert lw_mcp_audio.beats([0, 0, 0]) == []


def excerpt(path, begin, seconds):
    info = lw_mcp_audio.wav_info(path)
    return lw_mcp_audio.excerpt(path, info, begin, seconds)


@pytest.mark.parametrize("bits", [8, 16, 24, 32])
def test_an_excerpt_is_mono_and_starts_where_asked(tmp_path, bits):
    path = wav(tmp_path / "a.wav", SOUND, bits=bits, channels=2)
    cut = tmp_path / "cut.wav"
    cut.write_bytes(excerpt(path, 2 / 30, 3 / 30))
    info = lw_mcp_audio.wav_info(str(cut))
    assert (info["channels"], info["bits"], info["rate"]) == (1, 16, 3000)
    assert lw_mcp_audio.loudness(str(cut), info, 30, 9) == pytest.approx([.8, .8, .4], abs=0.02)


def test_an_excerpt_from_before_the_sound_begins_with_silence(tmp_path):
    cut = tmp_path / "cut.wav"
    cut.write_bytes(excerpt(wav(tmp_path / "a.wav", SOUND[200:]), -2 / 30, 4 / 30))
    levels = lw_mcp_audio.loudness(str(cut), lw_mcp_audio.wav_info(str(cut)), 30, 9)
    assert levels == pytest.approx([0, 0, .8, .8], abs=0.02)


def test_a_high_rate_is_lowered_and_nothing_is_made_past_the_end(tmp_path):
    path = wav(tmp_path / "a.wav", [.5] * 4800, rate=48000)
    cut = tmp_path / "cut.wav"
    cut.write_bytes(excerpt(path, 0, 5))
    info = lw_mcp_audio.wav_info(str(cut))
    assert info["rate"] == 24000 and info["seconds"] == pytest.approx(0.1)
    assert excerpt(path, 0.2, 1) is None and excerpt(path, -3, 2) is None
