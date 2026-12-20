"""Rasterize classified/buffered geometries into per-tile category bit flags.

Output shape matches ``docs/architecture.md`` section 4: one byte per cell,
128x128 cells per z14 tile, one bit per category (see
``classify.CATEGORY_BITS``).
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable

from shapely.geometry import box
from shapely.geometry.base import BaseGeometry
from shapely.ops import unary_union
from shapely.prepared import prep

from .classify import CATEGORY_BITS, BufferConfig, classify_tags, prepare_geometry
from .sharding import ShardRange, shard_in_range, shard_key_for_tile
from .mercator import (
    DEFAULT_GRID_SIZE,
    DEFAULT_ZOOM,
    cell_bounds,
    cell_index,
    cell_index_within_tile,
    tile_bounds,
)

TileKey = tuple[int, int, int]


def build_tiles(
    features: Iterable[dict],
    *,
    zoom: int = DEFAULT_ZOOM,
    grid_size: int = DEFAULT_GRID_SIZE,
    buffer_config: BufferConfig | None = None,
    shard_range: ShardRange | None = None,
) -> dict[TileKey, bytes]:
    """Classify, buffer, and rasterize GeoJSON ``features`` into tiles.

    ``features`` are plain GeoJSON Feature dicts (``geometry`` + ``tags``,
    the latter using the OSM key used by ``osmium`` GeoJSON exports; a
    ``properties`` dict is also accepted as a fallback for other exporters).
    Returns a sparse mapping: only tiles that contain at least one matching
    cell get an entry. Each value is a ``grid_size * grid_size`` bytes
    object (row-major, index = cell_y * grid_size + cell_x).

    ``shard_range`` (z10区画の ``x0, y0, x1, y1``、両端を含む)を渡すと、その
    範囲の区画に属するタイルだけを計算して返す。図形の結合は入力全体に
    対して行うので、区画の境界をまたぐ図形も欠けない。
    """

    from shapely.geometry import shape

    config = buffer_config or BufferConfig()
    per_category_geometries: dict[str, list[BaseGeometry]] = defaultdict(list)

    for feature in features:
        tags = feature.get("tags") or feature.get("properties") or {}
        categories = classify_tags(tags)
        if not categories:
            continue

        raw_geometry = shape(feature["geometry"])
        prepared = prepare_geometry(raw_geometry, tags, config)
        if prepared is None or prepared.is_empty:
            continue

        for category in categories:
            per_category_geometries[category].append(prepared)

    tile_flags: dict[TileKey, bytearray] = {}

    for category, geometries in per_category_geometries.items():
        bit = CATEGORY_BITS[category]
        merged = unary_union(geometries)
        for tile_x, tile_y in _covering_tiles(merged, zoom):
            if shard_range is not None and not shard_in_range(
                shard_key_for_tile(zoom, tile_x, tile_y), shard_range
            ):
                continue
            cells = _rasterize_one_tile(merged, zoom, tile_x, tile_y, grid_size)
            if not cells:
                continue
            key = (zoom, tile_x, tile_y)
            grid = tile_flags.setdefault(key, bytearray(grid_size * grid_size))
            for cell_x, cell_y in cells:
                grid[cell_y * grid_size + cell_x] |= 1 << bit

    return {key: bytes(grid) for key, grid in tile_flags.items()}


def _covering_tiles(geometry: BaseGeometry, zoom: int) -> set[tuple[int, int]]:
    """Every (tile_x, tile_y) whose tile bounds intersect ``geometry``'s bbox."""

    min_lon, min_lat, max_lon, max_lat = geometry.bounds
    # North-west corner -> smallest tile_x/tile_y; south-east -> largest.
    tx_nw, ty_nw, _, _ = cell_index(max_lat, min_lon, zoom)
    tx_se, ty_se, _, _ = cell_index(min_lat, max_lon, zoom)

    tiles = set()
    for tile_x in range(min(tx_nw, tx_se), max(tx_nw, tx_se) + 1):
        for tile_y in range(min(ty_nw, ty_se), max(ty_nw, ty_se) + 1):
            tiles.add((tile_x, tile_y))
    return tiles


def _rasterize_one_tile(
    geometry: BaseGeometry,
    zoom: int,
    tile_x: int,
    tile_y: int,
    grid_size: int,
) -> set[tuple[int, int]]:
    west, south, east, north = tile_bounds(zoom, tile_x, tile_y)
    tile_box = box(west, south, east, north)
    if not geometry.intersects(tile_box):
        return set()

    clipped = geometry.intersection(tile_box)
    if clipped.is_empty or clipped.area <= 0.0:
        # A geometry that merely touches this tile along an edge/corner
        # (e.g. its bounding box grazes the tile boundary without any real
        # overlap) intersects the tile_box with zero area. Without this
        # check that produces a "ghost" tile row for the neighboring tile
        # that has no actual coverage inside it.
        return set()

    prepared_clipped = prep(clipped)

    # Restrict the cell scan to the bbox of the clipped geometry instead of
    # the full grid_size x grid_size tile: real-world category shapes are
    # usually far smaller than a whole tile, so this keeps generation over
    # a city-sized extract fast without changing the result.
    min_lon, min_lat, max_lon, max_lat = clipped.bounds
    cx_nw, cy_nw = cell_index_within_tile(
        max_lat, min_lon, zoom, tile_x, tile_y, grid_size
    )
    cx_se, cy_se = cell_index_within_tile(
        min_lat, max_lon, zoom, tile_x, tile_y, grid_size
    )

    cells: set[tuple[int, int]] = set()
    for cell_x in range(min(cx_nw, cx_se), max(cx_nw, cx_se) + 1):
        for cell_y in range(min(cy_nw, cy_se), max(cy_nw, cy_se) + 1):
            west, south, east, north = cell_bounds(
                zoom, tile_x, tile_y, cell_x, cell_y, grid_size
            )
            cell_geometry = box(west, south, east, north)
            # `intersects and not touches` (rather than plain `intersects`)
            # excludes cells where the clipped geometry only grazes the
            # cell's boundary (a shared edge/corner with zero-area overlap)
            # without any real coverage inside the cell.
            #
            # This is intentionally conservative rather than switching to a
            # cell-center-containment test: category shapes here are often
            # thin linear waterways (ditch/drain/stream) buffered to only a
            # meter or two wide -- narrower than a cell (~15m). A
            # center-containment test would drop the vast majority of such
            # features (measured ~93% of ditch cells vanish), whereas
            # `intersects and not touches` still rasterizes any cell the
            # geometry actually crosses, however thin.
            if prepared_clipped.intersects(
                cell_geometry
            ) and not prepared_clipped.touches(cell_geometry):
                cells.add((cell_x, cell_y))
    return cells
