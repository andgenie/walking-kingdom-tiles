"""Web Mercator (slippy-map) tile math.

Implements the standard z/x/y tile scheme
(https://wiki.openstreetmap.org/wiki/Slippy_map_tilenames) plus the
128x128-cell subdivision within a single z14 tile that
``docs/architecture.md`` section 4 defines for category tiles.

The Dart port used by the app
(``lib/core/geo/tile_coordinates.dart``) implements the exact same formulas
so that a (lat, lng) always maps to the same (z, x, y, cellX, cellY) on both
sides of the pipeline. If you change the math here, mirror the change there
and re-check the shared golden coordinates documented in both test suites.
"""

from __future__ import annotations

import math

DEFAULT_ZOOM = 14
DEFAULT_GRID_SIZE = 128

#: Web Mercator投影で表現できる緯度の上限(絶対値、度)。投影の性質上、極
#: (±90°)は無限遠に発散するため表現できない。``_frac_tile_coords`` はこの
#: 値を超える緯度をこの上限にクランプする。Dart側の
#: ``lib/core/geo/tile_coordinates.dart`` の ``kWebMercatorMaxLatitude`` と
#: 同値。
WEB_MERCATOR_MAX_LATITUDE = 85.0511287798066


def lat_lon_to_tile(lat: float, lon: float, zoom: int = DEFAULT_ZOOM) -> tuple[int, int]:
    """Return the (x, y) tile index containing (lat, lon) at ``zoom``.

    ``lat`` is clamped to the Web Mercator maximum
    (``WEB_MERCATOR_MAX_LATITUDE``) before projecting; see
    ``_frac_tile_coords``. The resulting tile indices are clamped to
    ``[0, 2**zoom - 1]`` so that a clamped/normalized edge input never
    overflows the valid tile range.
    """

    x_frac, y_frac = _frac_tile_coords(lat, lon, zoom)
    n = 2**zoom
    tile_x = min(max(int(x_frac), 0), n - 1)
    tile_y = min(max(int(y_frac), 0), n - 1)
    return tile_x, tile_y


def tile_bounds(
    z: int, x: int, y: int
) -> tuple[float, float, float, float]:
    """Return (west, south, east, north) lon/lat bounds of tile (z, x, y)."""

    west, north = _frac_to_lonlat(x, y, z)
    east, south = _frac_to_lonlat(x + 1, y + 1, z)
    return west, south, east, north


def cell_bounds(
    z: int,
    x: int,
    y: int,
    cell_x: int,
    cell_y: int,
    grid_size: int = DEFAULT_GRID_SIZE,
) -> tuple[float, float, float, float]:
    """Return (west, south, east, north) lon/lat bounds of one cell."""

    west, north = _frac_to_lonlat(
        x + cell_x / grid_size, y + cell_y / grid_size, z
    )
    east, south = _frac_to_lonlat(
        x + (cell_x + 1) / grid_size, y + (cell_y + 1) / grid_size, z
    )
    return west, south, east, north


def cell_index(
    lat: float,
    lon: float,
    z: int,
    grid_size: int = DEFAULT_GRID_SIZE,
) -> tuple[int, int, int, int]:
    """Return (tile_x, tile_y, cell_x, cell_y) for (lat, lon) at ``z``.

    ``lat`` is clamped to the Web Mercator maximum
    (``WEB_MERCATOR_MAX_LATITUDE``) before projecting; see
    ``_frac_tile_coords``. ``tile_x``/``tile_y`` are clamped to
    ``[0, 2**z - 1]`` and ``cell_x``/``cell_y`` are clamped to
    ``[0, grid_size - 1]`` so that floating point rounding at a tile/pole
    edge never produces an out-of-range index.
    """

    x_frac, y_frac = _frac_tile_coords(lat, lon, z)
    n = 2**z
    tile_x = min(max(int(x_frac), 0), n - 1)
    tile_y = min(max(int(y_frac), 0), n - 1)
    px = (x_frac - tile_x) * grid_size
    py = (y_frac - tile_y) * grid_size
    cell_x = min(max(int(px), 0), grid_size - 1)
    cell_y = min(max(int(py), 0), grid_size - 1)
    return tile_x, tile_y, cell_x, cell_y


def cell_index_within_tile(
    lat: float,
    lon: float,
    z: int,
    tile_x: int,
    tile_y: int,
    grid_size: int = DEFAULT_GRID_SIZE,
) -> tuple[int, int]:
    """Return (cell_x, cell_y) of (lat, lon) *relative to a known tile*.

    Unlike [cell_index], this does not re-derive which tile (lat, lon)
    naturally belongs to -- it always projects into ``(tile_x, tile_y)`` and
    clamps to ``[0, grid_size - 1]``. This matters at/near a tile boundary:
    a point exactly on the south edge of tile Y can, due to floating point
    rounding, be reported by [cell_index] as belonging to tile Y+1 with
    cell_y=0, which is the wrong tile when the caller already knows it is
    working within tile Y (e.g. rasterizing a geometry that has been
    clipped to that tile's bounds).

    ``lat`` is still validated and clamped to the Web Mercator maximum via
    ``_frac_tile_coords`` (see there); only the *tile number* computation is
    intentionally left unchanged here, since ``tile_x``/``tile_y`` are
    caller-supplied, not re-derived.
    """

    x_frac, y_frac = _frac_tile_coords(lat, lon, z)
    px = (x_frac - tile_x) * grid_size
    py = (y_frac - tile_y) * grid_size
    cell_x = min(max(int(px), 0), grid_size - 1)
    cell_y = min(max(int(py), 0), grid_size - 1)
    return cell_x, cell_y


def flag_index(cell_x: int, cell_y: int, grid_size: int = DEFAULT_GRID_SIZE) -> int:
    """Row-major byte offset of (cell_x, cell_y) within a tile's flags blob.

    This is the wire format shared with the Dart reader: index = cell_y *
    grid_size + cell_x.
    """

    return cell_y * grid_size + cell_x


def _frac_tile_coords(lat: float, lon: float, zoom: int) -> tuple[float, float]:
    """Convert (lat, lon) into fractional (x, y) tile coordinates.

    Validates that ``lat``/``lon`` are finite and within the standard
    geographic range (fail fast on nonsensical input -- mirrors the
    ``latLngToTileCoordinates`` validation on the Dart side), then clamps
    ``lat`` to the Web Mercator maximum (``WEB_MERCATOR_MAX_LATITUDE``,
    since the projection cannot represent the poles) and normalizes
    ``lon == 180.0`` to ``-180.0`` (the antimeridian) before projecting.
    """

    if (
        not math.isfinite(lat)
        or not math.isfinite(lon)
        or abs(lat) > 90
        or abs(lon) > 180
    ):
        raise ValueError(
            "lat/lon out of range: "
            f"lat={lat!r}, lon={lon!r} "
            "(expected finite lat in [-90, 90], lon in [-180, 180])"
        )

    clamped_lat = min(max(lat, -WEB_MERCATOR_MAX_LATITUDE), WEB_MERCATOR_MAX_LATITUDE)
    normalized_lon = -180.0 if lon == 180.0 else lon

    lat_rad = math.radians(clamped_lat)
    n = 2**zoom
    x_frac = (normalized_lon + 180.0) / 360.0 * n
    y_frac = (
        1.0 - math.log(math.tan(lat_rad) + 1.0 / math.cos(lat_rad)) / math.pi
    ) / 2.0 * n
    return x_frac, y_frac


def _frac_to_lonlat(x_frac: float, y_frac: float, zoom: int) -> tuple[float, float]:
    n = 2**zoom
    lon = x_frac / n * 360.0 - 180.0
    lat_rad = math.atan(math.sinh(math.pi * (1 - 2 * y_frac / n)))
    lat = math.degrees(lat_rad)
    return lon, lat
