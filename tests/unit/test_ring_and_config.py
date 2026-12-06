"""
The Layout plug-in's query handling, the shared .env settings, and the
weight-mapped test asset.
"""
import json
import os
import struct
import sys

import pytest


# --- lw_mcp_ring.py: query dispatch ---------------------------------------

def read_reply(ring):
    with open(ring.RESPONSE_PATH) as f:
        return json.load(f)


def test_ping_answers_pong(ring):
    ring._handle_query("ping")
    assert read_reply(ring) == {"result": "pong"}


def test_empty_query_is_a_ping(ring):
    ring._handle_query("")
    assert read_reply(ring) == {"result": "pong"}


def test_unknown_command_is_reported_not_raised(ring):
    ring._handle_query("no_such_command whatever")
    assert read_reply(ring) == {"error": "unknown command: no_such_command"}


def test_reply_file_lives_in_the_exchange_folder(ring):
    import lw_mcp_config
    assert os.path.dirname(ring.RESPONSE_PATH) == lw_mcp_config.EXCHANGE_DIR


def test_topic_regex_takes_the_first_brace_pair(ring):
    # The ring regex was once greedy and swallowed JSON in the payload.
    m = ring._TOPIC_RE.match('{MCP} set_surface X|{"diffuse": 0.5}')
    assert m.group(1) == "MCP"
    assert m.group(2) == 'set_surface X|{"diffuse": 0.5}'


# --- lw_mcp_config.py: .env loading ---------------------------------------

@pytest.fixture
def config(monkeypatch, tmp_path):
    import lw_mcp_config
    for key in lw_mcp_config.DEFAULTS:
        monkeypatch.delenv(key, raising=False)
    env_file = tmp_path / ".env"
    monkeypatch.setattr(lw_mcp_config, "ENV_PATH", str(env_file))
    return lw_mcp_config, env_file


def test_defaults_without_env_file(config):
    cfg, _ = config
    settings = cfg.load()
    assert settings["LW_MCP_HOST"] == "localhost"
    assert settings["LW_MCP_LAYOUT_PORT"] == "9735"
    assert settings["LW_MCP_MODELER_PORT"] == "9736"


def test_env_file_format(config):
    cfg, env_file = config
    env_file.write_text(
        "# a comment\n"
        "\n"
        "LW_MCP_LAYOUT_PORT =  9800 \n"
        'LW_MCP_HOST="127.0.0.1"\n'
        "LW_MCP_MODELER_PORT=\n"          # empty means "use the default"
    )
    settings = cfg.load()
    assert settings["LW_MCP_LAYOUT_PORT"] == "9800"
    assert settings["LW_MCP_HOST"] == "127.0.0.1"
    assert settings["LW_MCP_MODELER_PORT"] == "9736"


def test_environment_variable_beats_env_file(config, monkeypatch):
    cfg, env_file = config
    env_file.write_text("LW_MCP_LAYOUT_PORT=9800\n")
    monkeypatch.setenv("LW_MCP_LAYOUT_PORT", "9900")
    assert cfg.load()["LW_MCP_LAYOUT_PORT"] == "9900"


def test_bad_port_names_the_setting(config):
    cfg, _ = config
    with pytest.raises(ValueError, match="LW_MCP_MODELER_PORT"):
        cfg._port({"LW_MCP_MODELER_PORT": "abc"}, "LW_MCP_MODELER_PORT")


# --- test_assets/make_weight_test.py --------------------------------------

def test_weight_test_object_generates_and_parses(tmp_path):
    from conftest import ROOT as root
    sys.path.insert(0, os.path.join(root, "test_assets"))
    try:
        import make_weight_test
    finally:
        sys.path.pop(0)
    data, n_points, n_polys = make_weight_test.build()
    assert (n_points, n_polys) == (44, 42)
    assert data[:4] == b"FORM" and data[8:12] == b"LWO2"
    assert struct.unpack(">I", data[4:8])[0] == len(data) - 8

    points, maps, i = [], {}, 12
    while i < len(data):
        tag, size = data[i:i + 4], struct.unpack(">I", data[i + 4:i + 8])[0]
        body = data[i + 8:i + 8 + size]
        if tag == b"PNTS":
            points = [struct.unpack(">3f", body[k:k + 12]) for k in range(0, size, 12)]
        elif tag == b"VMAP":
            end = body.index(b"\x00", 6)
            name = body[6:end].decode()
            start = end + 1 + ((end + 1 - 6) % 2)
            maps[name] = {struct.unpack(">H", body[k:k + 2])[0]: struct.unpack(">f", body[k + 2:k + 6])[0]
                          for k in range(start, size, 6)}
        i += 8 + size + (size % 2)

    assert sorted(maps) == ["Lower", "Upper"]
    for index, (_x, y, _z) in enumerate(points):
        assert maps["Upper"][index] == pytest.approx(y)
        assert maps["Lower"][index] == pytest.approx(1 - y)


def test_scene_timing_reads_range_rate_and_playhead(ring):
    import fake_lwsdk
    fake_lwsdk.LWTimeInfo.time = 0.5
    try:
        out = ring._get_scene_timing()
    finally:
        fake_lwsdk.LWTimeInfo.time = 0.0
    assert out == {"fps": 30.0, "first_frame": 0, "last_frame": 120, "frame_step": 1,
                   "time": 0.5, "frame": 15.0}


def test_object_flag_words_decode_into_named_bits(ring):
    # LWOBJF_UNSEEN_BY_RAYS (1<<1) | LWOBJF_MATTE (1<<5) | UNSEEN_BY_RADIOSITY (1<<19)
    flags = ring._bits((1 << 1) | (1 << 5) | (1 << 19), ring._OBJECT_FLAG_BITS)
    assert flags["unseen_by_rays"] and flags["matte"] and flags["unseen_by_radiosity"]
    assert not flags["unseen_by_camera"] and not flags["bump_enable"]


def test_shadow_and_edge_words_decode(ring):
    assert ring._bits(0b110, ring._SHADOW_BITS) == {"self": False, "cast": True, "receive": True}
    edges = ring._bits((1 << 0) | (1 << 8), ring._EDGE_BITS)
    assert edges["silhouette"] and edges["shrink_with_distance"] and not edges["crease"]


def test_thickness_types_follow_the_sdk_numbering(ring):
    assert ring._THICKNESS_TYPES[0] == "silhouette" and ring._THICKNESS_TYPES[5] == "line"
    assert ring._THICKNESS_TYPES[9] == "intersection" and len(ring._THICKNESS_TYPES) == 10


def test_light_flag_words_decode_into_named_bits(ring):
    # LWLFL_NO_DIFFUSE (1<<1) | LWLFL_VISIBLE_TO_CAMERA (1<<9) | LWLFL_CAST_SHADOWS (1<<10)
    flags = ring._bits((1 << 1) | (1 << 9) | (1 << 10), ring._LIGHT_FLAG_BITS)
    assert flags["no_diffuse"] and flags["visible_to_camera"] and flags["cast_shadows"]
    assert not flags["no_specular"] and not flags["lens_flare"] and not flags["fit_cone"]
    assert len(ring._LIGHT_FLAG_BITS) == 11


def test_light_shadow_types_follow_the_sdk_numbering(ring):
    assert ring._LIGHT_SHADOW_TYPES == {0: "off", 1: "raytrace", 2: "map"}


def test_camera_flag_words_decode_into_named_bits(ring):
    # LWCAMF_STEREO (1<<0) | LWCAMF_DOF (1<<3) | LWCAMF_SUPPORTS_STEREO (1<<10)
    flags = ring._bits((1 << 0) | (1 << 3) | (1 << 10), ring._CAMERA_FLAG_BITS)
    assert flags["stereo"] and flags["depth_of_field"] and flags["supports_stereo"]
    assert not flags["limited_region"] and not flags["particle_blur"] and not flags["field"]
    assert len(ring._CAMERA_FLAG_BITS) == 11


def test_render_option_bits_decode_the_whole_word_including_bit_31(ring):
    # LWROPT_ZBUFFERAA (1<<13) | LWROPT_LIMITDYNAMICRANGE (1<<25) | LWROPT_UNPREMULTIPLIEDALPHA (1<<31)
    word = (1 << 13) | (1 << 25) | (1 << 31)
    flags = ring._bits(word - (1 << 32), ring._RENDER_OPT_BITS)   # the int field comes back signed
    assert flags["zbuffer_aa"] and flags["limit_dynamic_range"] and flags["unpremultiplied_alpha"]
    assert not flags["radiosity"] and not flags["cache_radiosity"]
    assert len(ring._RENDER_OPT_BITS) == 32
