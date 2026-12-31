"""Read tools report rotations in degrees, the unit the write tools take. The
ring answers in the SDK's radians, single precision, and the tools that
compare or bake those numbers keep using them (PLAN.md "Rotations read back in
degrees")."""
import copy
import json
import math

import pytest

SDK_45 = 0.7853981852531433  # 45 degrees as the ring really sends it


def reply(text):
    return json.loads(text)


def rad(*degrees):
    return [math.radians(v) for v in degrees]


def test_a_transform_reads_in_degrees_and_says_so(server, fake_query):
    fake_query.replies["get_transform"] = {"result": {
        "name": "Box", "position": [1.0, 2.0, 3.0], "rotation": [SDK_45, -0.0, math.radians(-780)],
        "scale": [1.0, 1.0, 1.0], "evaluated_at_time": 0.0}}
    out = reply(server.lw_get_transform("Box"))["result"]
    assert out["rotation"] == [45.0, 0.0, -780.0] and out["rotation_unit"] == "degrees"
    assert out["position"] == [1.0, 2.0, 3.0] and out["scale"] == [1.0, 1.0, 1.0]


@pytest.mark.parametrize("tool,command", [
    ("lw_get_transform", "get_transform"), ("lw_get_channels", "get_channels"),
    ("lw_get_motion_options", "get_motion_options"),
    ("lw_get_camera_properties", "get_camera_properties")])
@pytest.mark.parametrize("answer", [{"error": "timed out"},
                                    {"result": {"error": "item not found: Ghost"}}])
def test_a_failed_read_is_passed_on_unchanged(server, fake_query, tool, command, answer):
    fake_query.replies[command] = answer
    assert reply(getattr(server, tool)("Ghost")) == answer


def test_motion_options_convert_rotation_and_pivot_only(server, fake_query):
    part = {"offset": [0.5, 0.0, 0.0], "limit_min": [-1.0, -1.0, -1.0],
            "limit_max": [1.0, 1.0, 1.0], "multiplier": [1.0, 1.0, 1.0],
            "controller": ["keyframes"] * 3, "controller_codes": [0, 0, 0]}
    turn = dict(part, offset=rad(5, 0, 0), limit_min=rad(-90, -180, -180),
                limit_max=rad(45, 180, 180))
    answer = {"result": {"item": "Box", "position": part, "rotation": turn, "scale": part,
                         "pivot_position": [1.0, 2.0, 3.0], "pivot_rotation": rad(10, 20, 30)}}
    fake_query.replies["get_motion_options"] = answer
    before = copy.deepcopy(answer)
    out = reply(server.lw_get_motion_options("Box"))["result"]
    assert out["rotation"]["limit_min"] == [-90, -180, -180]
    assert out["rotation"]["limit_max"] == [45, 180, 180]
    assert out["rotation"]["offset"] == [5, 0, 0]
    assert out["rotation"]["multiplier"] == [1, 1, 1]  # a factor, not an angle
    assert out["pivot_rotation"] == [10, 20, 30] and out["pivot_position"] == [1, 2, 3]
    assert out["position"] == part and out["scale"] == part
    assert out["rotation_unit"] == "degrees"
    assert answer == before  # the raw reading the write tools compare is untouched


def test_only_rotation_channels_convert_in_the_key_list(server, fake_query):
    def channel(name, value):
        return {"name": name, "type": 5, "keys": [
            {"time_seconds": 1.0, "frame": 30.0, "value": value, "shape": 0}]}
    cone = channel("ConeAngle", 0.5)
    fake_query.replies["get_channels"] = {"result": {"name": "Spot", "channels": [
        channel("Position.X", 2.0), channel("Rotation.B", math.radians(-780)), cone]}}
    x, bank, angle = reply(server.lw_get_channels("Spot"))["result"]["channels"]
    assert bank["unit"] == "degrees" and bank["keys"][0]["value"] == -780
    assert bank["keys"][0]["time_seconds"] == 1.0 and bank["keys"][0]["frame"] == 30.0
    assert x["keys"][0]["value"] == 2.0 and "unit" not in x
    assert angle == cone  # lw_set_envelope_key takes radians here


def test_bone_rest_rotations_read_in_degrees(server, fake_query):
    fake_query.replies["get_bones_info"] = {"result": {"object": "Rig", "bones": [
        {"name": "B1", "id": "40000000", "rest_rotation": rad(10, 20, 30), "limits": [0.5, 1.0]},
        {"name": "B2", "id": "40010000", "rest_rotation_error": "unreadable"}]}}
    out = reply(server.lw_get_bones("Rig"))["result"]
    assert out["bones"][0]["rest_rotation"] == [10, 20, 30] and out["rotation_unit"] == "degrees"
    assert out["bones"][0]["limits"] == [0.5, 1.0]
    assert out["bones"][1]["rest_rotation_error"] == "unreadable"


def test_camera_angles_read_in_degrees(server, fake_query):
    fake_query.replies["get_camera_properties"] = {"result": {
        "diaphragm": [5, math.radians(20)], "fov_angles": rad(45, 30), "zoom_factor": 3.2}}
    out = reply(server.lw_get_camera_properties("Camera"))["result"]
    assert out == {"diaphragm": [5, 20], "fov_angles": [45, 30], "fov_unit": "degrees", "zoom_factor": 3.2}
    fake_query.replies["get_camera_info"] = {"result": {"fov_angles_h_v": rad(45, 30), "f_stop": 4.0}}
    assert reply(server.lw_get_camera_info())["result"] == {
        "fov_angles_h_v": [45, 30], "fov_unit": "degrees", "f_stop": 4.0}
    fake_query.replies["get_camera_info"] = {"result": {"error": "camera not found: X"}}
    assert reply(server.lw_get_camera_info("X")) == {"result": {"error": "camera not found: X"}}
    fake_query.replies["get_camera_properties"] = {"result": {"diaphragm_error": "no"}}
    assert reply(server.lw_get_camera_properties("Camera"))["result"] == {"diaphragm_error": "no"}


def test_a_new_bone_is_reported_in_degrees_too(server, fake_layout, fake_query):
    fake_query.replies["ids"] = {"Rig": "10000000"}
    new = {"name": "B1", "id": "40000000", "rest_rotation": rad(0, 90, 0)}
    fake_query.replies["get_bones_info"] = [{"result": {"object": "Rig", "bones": []}},
                                            {"result": {"object": "Rig", "bones": [new]}}]
    out = reply(server.lw_add_bone("Rig", "B1"))["result"]
    assert out["bone"]["rest_rotation"] == [0, 90, 0] and out["rotation_unit"] == "degrees"
