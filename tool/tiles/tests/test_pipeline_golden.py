"""End-to-end golden test: fixture GeoJSON -> tiles -> sqlite -> known points.

This is the "既知地点ゴールデンテスト" required by docs/architecture.md
section 4: a small, hand-built set of representative locations (park,
shrine node, river) whose expected category is checked after running the
full classify -> buffer -> rasterize -> sqlite write/read pipeline. No real
OSM data is downloaded as part of the test (see
docs/tile-data-license-research.md section 4's note that this is
acceptable -- the fixture is invented but geographically plausible).
"""

import json
import sqlite3
from pathlib import Path

import pytest

from wk_category_tiles.classify import GREEN_SPACE, SANCTUARY, WATERSIDE
from wk_category_tiles.mercator import cell_index
from wk_category_tiles.rasterize import build_tiles
from wk_category_tiles.sqlite_writer import write_sqlite

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "known_points.geojson"

CATEGORY_BIT = {GREEN_SPACE: 0, WATERSIDE: 1, SANCTUARY: 2}

KNOWN_POINTS = {
    "inside_park": {
        "lat": 35.6715,
        "lon": 139.6965,
        "expected": {GREEN_SPACE},
    },
    "at_shrine_node": {
        "lat": 35.6764,
        "lon": 139.6993,
        "expected": {SANCTUARY},
    },
    "near_shrine_node_20m_away": {
        "lat": 35.67658,
        "lon": 139.69935,
        "expected": {SANCTUARY},
    },
    "on_river_line": {
        "lat": 35.7125,
        "lon": 139.8030,
        "expected": {WATERSIDE},
    },
    "far_from_everything": {
        "lat": 35.0000,
        "lon": 139.0000,
        "expected": set(),
    },
}


@pytest.fixture(scope="module")
def category_tiles_sqlite(tmp_path_factory) -> Path:
    features = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))["features"]
    tiles = build_tiles(features, zoom=14, grid_size=128)

    output_path = tmp_path_factory.mktemp("golden") / "category_tiles.sqlite"
    write_sqlite(
        str(output_path),
        tiles,
        version="test-fixture-1",
        source="tests/fixtures/known_points.geojson (invented fixture, not real OSM data)",
        attribution="test fixture -- not for distribution",
        zoom=14,
        grid_size=128,
    )
    return output_path


def _flags_for(db_path: Path, z: int, x: int, y: int) -> bytes | None:
    connection = sqlite3.connect(str(db_path))
    try:
        row = connection.execute(
            "SELECT flags FROM tiles WHERE z = ? AND x = ? AND y = ?", (z, x, y)
        ).fetchone()
        return row[0] if row else None
    finally:
        connection.close()


@pytest.mark.parametrize("name", KNOWN_POINTS.keys())
def test_known_point_categories(category_tiles_sqlite, name):
    point = KNOWN_POINTS[name]
    tile_x, tile_y, cell_x, cell_y = cell_index(point["lat"], point["lon"], 14)
    flags = _flags_for(category_tiles_sqlite, 14, tile_x, tile_y)

    if not point["expected"]:
        # A location far from every fixture feature should not even have a
        # tile row (sparse storage) -- and if it somehow did, none of its
        # bits should be set.
        if flags is not None:
            byte = flags[cell_y * 128 + cell_x]
            assert byte == 0
        return

    assert flags is not None, f"expected a tile row for {name}"
    byte = flags[cell_y * 128 + cell_x]
    for category, bit in CATEGORY_BIT.items():
        is_set = bool(byte & (1 << bit))
        assert is_set == (category in point["expected"]), (
            f"{name}: category {category} bit mismatch (byte={byte:#04x})"
        )


def test_meta_row_is_written(category_tiles_sqlite):
    connection = sqlite3.connect(str(category_tiles_sqlite))
    try:
        row = connection.execute(
            "SELECT version, source, attribution, generated_at, zoom, "
            "grid_size FROM meta"
        ).fetchone()
    finally:
        connection.close()
    assert row is not None
    version, source, attribution, generated_at, zoom, grid_size = row
    assert version == "test-fixture-1"
    assert "known_points.geojson" in source
    assert attribution
    assert generated_at
    # 指摘3: meta records the zoom/grid_size the tiles were actually
    # rasterized with, so the Dart reader can reject a mismatched file.
    assert zoom == 14
    assert grid_size == 128
