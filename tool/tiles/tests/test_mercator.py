"""Golden tests for the tile math shared with the Dart reader.

Some of these are fixed (lat, lon) -> (z, x, y, cellX, cellY) mappings that
are duplicated in ``test/core/geo/tile_coordinates_test.dart`` on the
Flutter side. If you change the formulas here, update both.

The larger shared vector set lives in
``test/fixtures/geo/tile_coordinate_vectors.json`` -- 値は共有JSONが正本。
手で複製しない。``test_shared_coordinate_vectors`` below reads it directly;
both this file and ``tile_coordinates_test.dart`` (Dart side) read the
*same* JSON so a formula change only needs the JSON regenerated once (see
``tool/tiles/README.md`` "共有ベクタの再生成").
"""

import json
import math
from pathlib import Path

import pytest

from wk_category_tiles.mercator import (
    WEB_MERCATOR_MAX_LATITUDE,
    cell_index,
    lat_lon_to_tile,
    tile_bounds,
)


def test_tokyo_station_z14_tile_and_cell():
    # Tokyo Station, 35.681236 N / 139.767125 E.
    tile_x, tile_y, cell_x, cell_y = cell_index(35.681236, 139.767125, 14)
    assert (tile_x, tile_y) == (14552, 6451)
    assert (cell_x, cell_y) == (122, 84)
    assert lat_lon_to_tile(35.681236, 139.767125, 14) == (14552, 6451)


def test_far_away_point_different_tile():
    tile_x, tile_y, cell_x, cell_y = cell_index(35.0, 139.0, 14)
    assert (tile_x, tile_y) == (14518, 6489)
    assert (cell_x, cell_y) == (5, 85)


def test_tile_bounds_contains_the_point_it_was_derived_from():
    lat, lon = 35.681236, 139.767125
    tile_x, tile_y = lat_lon_to_tile(lat, lon, 14)
    west, south, east, north = tile_bounds(14, tile_x, tile_y)
    assert west <= lon <= east
    assert south <= lat <= north


def test_cell_index_clamps_at_tile_edges():
    # A point essentially on the north-west corner of the world at this
    # zoom should not overflow to a negative or out-of-range cell index.
    _, _, cell_x, cell_y = cell_index(85.0, -179.999999, 1)
    assert 0 <= cell_x < 128
    assert 0 <= cell_y < 128


# --- 指摘2: coordinate clamping / input validation -------------------------
#
# lat=+/-90, lon=+/-180 are within the documented valid range and must be
# accepted (clamped/normalized, not rejected). lat=NaN and lat=91 are
# outside the valid range and must fail fast with ValueError.


def test_lat_90_is_clamped_to_web_mercator_max_and_stays_in_range():
    tile_x, tile_y = lat_lon_to_tile(90.0, 0.0, 14)
    n = 2**14
    assert 0 <= tile_x < n
    assert 0 <= tile_y < n
    # 90N is beyond the Mercator maximum, so it should project the same as
    # clamping to WEB_MERCATOR_MAX_LATITUDE (tile_y == 0, the top row).
    assert tile_y == lat_lon_to_tile(WEB_MERCATOR_MAX_LATITUDE, 0.0, 14)[1]


def test_lat_minus_90_is_clamped_to_web_mercator_max_and_stays_in_range():
    tile_x, tile_y = lat_lon_to_tile(-90.0, 0.0, 14)
    n = 2**14
    assert 0 <= tile_x < n
    assert 0 <= tile_y < n
    assert tile_y == lat_lon_to_tile(-WEB_MERCATOR_MAX_LATITUDE, 0.0, 14)[1]


def test_lon_180_is_normalized_to_minus_180():
    x_at_180, _ = lat_lon_to_tile(0.0, 180.0, 14)
    x_at_minus_180, _ = lat_lon_to_tile(0.0, -180.0, 14)
    assert x_at_180 == x_at_minus_180 == 0


def test_lon_minus_180_stays_in_range():
    tile_x, _ = lat_lon_to_tile(0.0, -180.0, 14)
    assert 0 <= tile_x < 2**14


def test_lat_nan_raises_value_error():
    with pytest.raises(ValueError):
        lat_lon_to_tile(math.nan, 139.0, 14)


def test_lat_91_raises_value_error():
    with pytest.raises(ValueError):
        lat_lon_to_tile(91.0, 139.0, 14)


def test_lon_181_raises_value_error():
    with pytest.raises(ValueError):
        lat_lon_to_tile(35.0, 181.0, 14)


def test_cell_index_also_validates_and_clamps():
    with pytest.raises(ValueError):
        cell_index(math.nan, 139.0, 14)

    tile_x, tile_y, cell_x, cell_y = cell_index(90.0, 180.0, 14)
    n = 2**14
    assert 0 <= tile_x < n
    assert 0 <= tile_y < n
    assert 0 <= cell_x < 128
    assert 0 <= cell_y < 128


# --- 指摘5: 言語間共有ベクタ ------------------------------------------------
#
# 値は共有JSON(test/fixtures/geo/tile_coordinate_vectors.json)が正本。
# 手で複製しない。同じJSONを ``tile_coordinates_test.dart`` (Dart側) も読む。

_SHARED_VECTORS_PATH = (
    Path(__file__).resolve().parents[3]
    / "test"
    / "fixtures"
    / "geo"
    / "tile_coordinate_vectors.json"
)


def _load_shared_vectors() -> dict:
    if not _SHARED_VECTORS_PATH.exists():
        pytest.fail(
            f"shared vector fixture not found: {_SHARED_VECTORS_PATH}"
        )
    return json.loads(_SHARED_VECTORS_PATH.read_text(encoding="utf-8"))


_SHARED_VECTORS_DOC = _load_shared_vectors()


@pytest.mark.parametrize(
    "vector", _SHARED_VECTORS_DOC["vectors"], ids=lambda v: v["name"]
)
def test_shared_coordinate_vectors(vector):
    zoom = _SHARED_VECTORS_DOC["zoom"]
    grid_size = _SHARED_VECTORS_DOC["gridSize"]

    tile_x, tile_y, cell_x, cell_y = cell_index(
        vector["lat"], vector["lon"], zoom, grid_size
    )

    assert (tile_x, tile_y, cell_x, cell_y) == (
        vector["x"],
        vector["y"],
        vector["cellX"],
        vector["cellY"],
    ), vector["name"]
