"""Tests for 指摘4: zero-area-contact exclusion in cell rasterization.

`_rasterize_one_tile` used to flag a cell whenever the clipped geometry
merely *touched* it, so a geometry whose bounding box grazes a tile/cell
boundary with zero real overlap could produce a "ghost" row for the
neighboring tile/cell. The fix requires both `intersects` and
`not touches`. A cell-center-containment alternative was considered and
rejected (see rasterize.py comment and docs history): it drops the vast
majority of thin linear waterways (ditch/drain/stream, ~1-2m buffered)
because their buffered width is narrower than a cell (~15-19m), so the
`intersects and not touches` approach is intentionally conservative in the
other direction instead.
"""

import json
from pathlib import Path

from shapely.geometry import LineString, box

from wk_category_tiles.classify import GREEN_SPACE, SANCTUARY, WATERSIDE, buffer_meters
from wk_category_tiles.mercator import lat_lon_to_tile, tile_bounds
from wk_category_tiles import rasterize
from wk_category_tiles.rasterize import _rasterize_one_tile, build_tiles

FIXTURE_PATH = Path(__file__).parent / "fixtures" / "known_points.geojson"


def test_polygon_touching_a_tile_west_edge_produces_no_row_for_that_tile():
    # (a) A polygon that lives entirely in the neighboring tile but whose
    # east edge sits exactly on tile (14, 14552, 6451)'s west boundary must
    # not generate any cells for 14552 -- the shared edge is a zero-area
    # intersection, not real coverage.
    west, south, east, north = tile_bounds(14, 14552, 6451)
    touching_only = box(west - 0.01, south + 0.001, west, north - 0.001)

    cells_in_neighbor_tile = _rasterize_one_tile(
        touching_only, 14, 14552, 6451, 128
    )
    assert cells_in_neighbor_tile == set()

    # Sanity check: the same polygon does produce cells in the tile it
    # actually occupies, so the empty result above isn't just "nothing
    # rasterizes at all".
    cells_in_own_tile = _rasterize_one_tile(touching_only, 14, 14551, 6451, 128)
    assert len(cells_in_own_tile) > 0


def test_ditch_width_waterway_still_rasterizes_many_cells():
    # (b) Non-regression: a ditch-width (1m buffer radius, see
    # classify.WATERWAY_BUFFER_M) linear waterway must still cross many
    # cells, not collapse to near-zero the way a cell-center-containment
    # test would (~93% of ditch cells would vanish under that approach).
    line = LineString([(139.75, 35.68), (139.751, 35.681)])
    buffered = buffer_meters(line, 1.0)

    tile_x, tile_y = 14552, 6451
    cells = _rasterize_one_tile(buffered, 14, tile_x, tile_y, 128)

    # The line is roughly 140m long; at ~15-19m per cell that's on the
    # order of 8-15 cells along its length. Assert a conservative lower
    # bound well above what a center-containment test would produce for a
    # sub-cell-width buffer.
    assert len(cells) >= 10


def test_known_points_golden_categories_unchanged():
    # (c) Non-regression for the full pipeline: the existing hand-built
    # known points (see test_pipeline_golden.py for the complete list) must
    # still classify the same way after the touches/area fix, since none of
    # them sit on a tile/cell boundary contact.
    features = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))["features"]
    tiles = build_tiles(features, zoom=14, grid_size=128)

    from wk_category_tiles.mercator import cell_index

    expectations = {
        "inside_park": ((35.6715, 139.6965), {GREEN_SPACE}),
        "at_shrine_node": ((35.6764, 139.6993), {SANCTUARY}),
        "on_river_line": ((35.7125, 139.8030), {WATERSIDE}),
    }
    category_bit = {GREEN_SPACE: 0, WATERSIDE: 1, SANCTUARY: 2}

    for name, ((lat, lon), expected) in expectations.items():
        tile_x, tile_y, cell_x, cell_y = cell_index(lat, lon, 14, 128)
        flags = tiles.get((14, tile_x, tile_y))
        assert flags is not None, f"expected a tile row for {name}"
        byte = flags[cell_y * 128 + cell_x]
        for category, bit in category_bit.items():
            is_set = bool(byte & (1 << bit))
            assert is_set == (category in expected), (
                f"{name}: category {category} bit mismatch (byte={byte:#04x})"
            )


def test_build_tiles_shard_range_returns_only_tiles_in_range():
    # known_points のフィクスチャは区画 (909, 403) に入る
    features = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))["features"]
    whole = build_tiles(features)
    assert whole
    inside = build_tiles(features, shard_range=(909, 403, 909, 403))
    outside = build_tiles(features, shard_range=(0, 0, 10, 10))
    assert inside == whole
    assert outside == {}


def test_build_tiles_shard_range_matches_whole_run_across_a_seam():
    # 区画 (909,403) と (910,403) の境界(z14 の x=14560)をまたぐ公園
    ty = lat_lon_to_tile(35.662, 139.70, 14)[1]
    assert ty >> 4 == 403
    west = tile_bounds(14, 14559, ty)[0]  # 区画 909 の東端のタイル
    east = tile_bounds(14, 14560, ty)[2]  # 区画 910 の西端のタイル
    park = {"type": "Feature", "tags": {"leisure": "park"},
            "geometry": {"type": "Polygon", "coordinates": [[
                [west + 0.001, 35.660], [east - 0.001, 35.660],
                [east - 0.001, 35.664], [west + 0.001, 35.664], [west + 0.001, 35.660]]]}}
    whole = build_tiles([park])
    left = build_tiles([park], shard_range=(909, 403, 909, 403))
    right = build_tiles([park], shard_range=(910, 403, 910, 403))
    assert left and right
    assert set(left).isdisjoint(right)
    assert {**left, **right} == whole


def test_build_tiles_shard_range_does_not_rasterize_tiles_outside_range(monkeypatch):
    calls: list[tuple[int, int]] = []
    real = rasterize._rasterize_one_tile

    def recording(geometry, zoom, tile_x, tile_y, grid_size):
        calls.append((tile_x, tile_y))
        return real(geometry, zoom, tile_x, tile_y, grid_size)

    monkeypatch.setattr(rasterize, "_rasterize_one_tile", recording)

    features = json.loads(FIXTURE_PATH.read_text(encoding="utf-8"))["features"]
    build_tiles(features, shard_range=(0, 0, 10, 10))
    assert calls == []

    ty = lat_lon_to_tile(35.662, 139.70, 14)[1]
    west = tile_bounds(14, 14559, ty)[0]
    east = tile_bounds(14, 14560, ty)[2]
    park = {"type": "Feature", "tags": {"leisure": "park"},
            "geometry": {"type": "Polygon", "coordinates": [[
                [west + 0.001, 35.660], [east - 0.001, 35.660],
                [east - 0.001, 35.664], [west + 0.001, 35.664], [west + 0.001, 35.660]]]}}
    build_tiles([park], shard_range=(909, 403, 909, 403))
    assert calls
    assert all(x >> 4 == 909 for x, _ in calls)
