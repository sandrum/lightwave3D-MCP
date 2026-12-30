"""lw_create_object (PLAN.md "Making objects"): the shapes, the object file and
the tool's refusals, with Layout replaced."""
import json
import struct

import pytest

import lw_mcp_lwo as lwo


def facing(points, polygon):
    """The direction a polygon faces (Newell's normal)."""
    n = [0.0, 0.0, 0.0]
    for i, first in enumerate(polygon):
        a, b = points[first], points[polygon[(i + 1) % len(polygon)]]
        n[0] += (a[1] - b[1]) * (a[2] + b[2])
        n[1] += (a[2] - b[2]) * (a[0] + b[0])
        n[2] += (a[0] - b[0]) * (a[1] + b[1])
    return n


@pytest.mark.parametrize("kind", ["box", "sphere", "cylinder", "cone"])
def test_a_solid_faces_outward_and_is_closed(kind):
    points, polygons = lwo.shape(kind, (2, 4, 6), 8)
    for polygon in polygons:
        middle = [sum(points[i][k] for i in polygon) / len(polygon) for k in range(3)]
        assert sum(a * b for a, b in zip(facing(points, polygon), middle)) > 0
    edges = [(p[i], p[(i + 1) % len(p)]) for p in polygons for i in range(len(p))]
    assert sorted(edges) == sorted((b, a) for a, b in edges)     # each edge met from both sides
    low, high = lwo.bounds(points)
    assert low == pytest.approx([-1, -2, -3], abs=1e-9)
    assert high == pytest.approx([1, 2, 3], abs=1e-9)


def test_a_plane_faces_up():
    points, polygons = lwo.shape("plane", (4, 9, 2))
    assert facing(points, polygons[0])[1] > 0
    assert lwo.bounds(points) == ([-2, 0, -1], [2, 0, 1])


def test_the_object_file_reads_back():
    points, polygons = lwo.shape("box", (1, 1, 1))
    found = dict(lwo.chunks(lwo.build(points, polygons, "crate", (1, 0.5, 0), 40)))
    assert lwo.points(lwo.build(points, polygons, "crate")) == [tuple(p) for p in points]
    assert found[b"TAGS"] == b"crate\0"
    assert found[b"SURF"].startswith(b"crate\0\0\0COLR" + struct.pack(">H3f", 14, 1, 0.5, 0))
    assert found[b"POLS"][:4] == b"FACE" and len(found[b"PTAG"]) == 4 + 6 * 4


@pytest.fixture
def layout(server, fake_query, monkeypatch):
    state = type("State", (), {"loaded": [], "items": ["Light"], "appears": True})()

    class Layout:
        def LoadObject(self, path):
            state.loaded.append(path)
            if state.appears:
                state.items.append("crate")

    fake_query.replies["get_scene_info"] = {"result": {"items": []}}
    monkeypatch.setattr(server, "_scene_items", lambda: list(state.items))
    monkeypatch.setattr(server, "_layout", Layout)
    monkeypatch.setattr(server, "_host_is_local", lambda: True)
    monkeypatch.setattr(server.time, "sleep", lambda seconds: None)
    return state


def test_an_object_is_written_then_loaded(server, layout, tmp_path):
    path = str(tmp_path / "crate.lwo")
    out = json.loads(server.lw_create_object(path, size=[2, 1, 1], color=[1, 0, 0]))["result"]
    assert out["created"] == ["crate"] and out["surface"] == "crate"
    assert out["points"] == 8 and out["polygons"] == 6
    assert layout.loaded == [path]
    with open(path, "rb") as handle:
        assert lwo.bounds(lwo.points(handle.read())) == ([-1, -0.5, -0.5], [1, 0.5, 0.5])


def test_a_custom_mesh(server, layout, tmp_path):
    out = json.loads(server.lw_create_object(
        str(tmp_path / "tri.lwo"), kind="mesh", points=[[0, 0, 0], [0, 1, 0], [1, 0, 0]],
        polygons=[[0, 1, 2]]))["result"]
    assert out["points"] == 3 and out["polygons"] == 1


@pytest.mark.parametrize("kwargs", [
    {"kind": "torus"}, {"size": 0}, {"size": [1, 1]}, {"size": "big"}, {"sides": 2},
    {"color": [2, 0, 0]}, {"points": [[0, 0, 0]]},
    {"kind": "mesh"}, {"kind": "mesh", "points": [[0, 0, 0]], "polygons": [[0, 1, 2]]},
    {"kind": "mesh", "points": [[0, 0, 0], [1, 0, 0]], "polygons": [[0, 1, 1]]},
    {"kind": "mesh", "points": [[0, 0, float("nan")]], "polygons": []},
])
def test_a_bad_request_writes_and_loads_nothing(server, layout, tmp_path, kwargs):
    path = tmp_path / "thing.lwo"
    assert "error" in json.loads(server.lw_create_object(str(path), **kwargs))
    assert not path.exists() and layout.loaded == []


@pytest.mark.parametrize("name", ["crate.obj", "missing/crate.lwo", "old.lwo"])
def test_a_bad_filename_is_refused(server, layout, tmp_path, name):
    (tmp_path / "old.lwo").write_bytes(b"keep")
    assert "error" in json.loads(server.lw_create_object(str(tmp_path / name)))
    assert layout.loaded == [] and (tmp_path / "old.lwo").read_bytes() == b"keep"


def test_nothing_appearing_is_an_error(server, layout, tmp_path):
    layout.appears = False
    out = json.loads(server.lw_create_object(str(tmp_path / "crate.lwo")))
    assert "no item appeared" in out["error"]
