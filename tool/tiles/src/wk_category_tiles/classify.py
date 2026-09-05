"""OSM tag -> category classification, and geometry preparation (buffering).

Tag rules follow ``docs/architecture.md`` section 4 and
``docs/proposal.md`` section 7.1/18.3:

- 緑地 (green space): ``leisure=park|garden``, ``landuse=forest|grass|
  recreation_ground``, ``natural=wood``
- 水域 (waterside): ``natural=water``, ``waterway=*`` (line, buffered by
  width), coastline (``natural=coastline``, buffered)
- 聖域 (sanctuary): ``amenity=place_of_worship``, ``landuse=religious``,
  ``historic=*`` (any value)

``docs/tile-data-license-research.md`` section 3 notes that shrines/temples
in Japan are frequently mapped as a single node rather than a building
outline, so node (Point) geometries are buffered into a small polygon
(default 40m radius, within the 30-50m range that report recommends) before
rasterization. The same buffering is applied to any other point/line feature
that doesn't already carry an area geometry.
"""

from __future__ import annotations

import math
from dataclasses import dataclass

from shapely.geometry.base import BaseGeometry
from shapely.ops import transform

GREEN_SPACE = "green_space"
WATERSIDE = "waterside"
SANCTUARY = "sanctuary"

# Bit position within a cell's flag byte. Must match
# lib/core/geo/category_tile_flags.dart on the Dart side exactly -- this is
# the wire format persisted into category_tiles.sqlite.
CATEGORY_BITS: dict[str, int] = {
    GREEN_SPACE: 0,
    WATERSIDE: 1,
    SANCTUARY: 2,
}

_GREEN_LEISURE = {"park", "garden"}
_GREEN_LANDUSE = {"forest", "grass", "recreation_ground"}
_GREEN_NATURAL = {"wood"}

_SANCTUARY_AMENITY = {"place_of_worship"}
_SANCTUARY_LANDUSE = {"religious"}

#: メートル単位のノード(Point)バッファ半径。研究レポート(tile-data-license-
#: research.md 3章)推奨の30-50mレンジ内。
DEFAULT_NODE_BUFFER_M = 40.0

#: waterway種別ごとのバッファ半幅(メートル)。水面ポリゴンのないライン水路
#: (waterway.md 3章参照)向けの近似値。未知の種別は DEFAULT_WATERWAY_BUFFER_M。
WATERWAY_BUFFER_M: dict[str, float] = {
    "river": 15.0,
    "canal": 6.0,
    "stream": 4.0,
    "drain": 2.0,
    "ditch": 1.0,
}
DEFAULT_WATERWAY_BUFFER_M = 5.0
COASTLINE_BUFFER_M = 25.0


def _has_value(tags: dict, key: str) -> bool:
    """Return whether ``tags[key]`` is present and holds a non-blank value.

    Used for "key presence regardless of value" rules (``waterway=*``,
    ``historic=*``): a bare ``key in tags`` check would also match rows
    where an upstream exporter wrote ``None`` or an empty/whitespace-only
    string for the tag, which is not a real tag value and should not
    classify the feature.
    """

    value = tags.get(key)
    return isinstance(value, str) and value.strip() != ""


def classify_tags(tags: dict) -> set[str]:
    """Return the set of category codes that ``tags`` matches.

    A feature can match more than one category (e.g. a shrine within a
    wooded precinct); the caller rasterizes each matched category
    independently. For "key presence regardless of value" rules
    (``waterway=*``, ``historic=*``), a present-but-empty/null value
    (``None``, ``""``, whitespace-only) does not count as a match -- see
    [_has_value].
    """

    categories: set[str] = set()

    if tags.get("leisure") in _GREEN_LEISURE:
        categories.add(GREEN_SPACE)
    if tags.get("landuse") in _GREEN_LANDUSE:
        categories.add(GREEN_SPACE)
    if tags.get("natural") in _GREEN_NATURAL:
        categories.add(GREEN_SPACE)

    if tags.get("natural") == "water":
        categories.add(WATERSIDE)
    if _has_value(tags, "waterway"):
        categories.add(WATERSIDE)
    if tags.get("natural") == "coastline":
        categories.add(WATERSIDE)

    if tags.get("amenity") in _SANCTUARY_AMENITY:
        categories.add(SANCTUARY)
    if tags.get("landuse") in _SANCTUARY_LANDUSE:
        categories.add(SANCTUARY)
    if _has_value(tags, "historic"):
        categories.add(SANCTUARY)

    return categories


@dataclass(frozen=True)
class BufferConfig:
    """Buffer radii (meters) used when turning point/line features into
    polygons for rasterization."""

    node_buffer_m: float = DEFAULT_NODE_BUFFER_M
    waterway_buffer_m: dict[str, float] | None = None
    default_waterway_buffer_m: float = DEFAULT_WATERWAY_BUFFER_M
    coastline_buffer_m: float = COASTLINE_BUFFER_M

    def waterway_buffer_for(self, waterway_type: str | None) -> float:
        table = self.waterway_buffer_m or WATERWAY_BUFFER_M
        return table.get(waterway_type or "", self.default_waterway_buffer_m)


def prepare_geometry(
    geometry: BaseGeometry, tags: dict, config: BufferConfig
) -> BaseGeometry | None:
    """Turn a raw GeoJSON geometry into a polygon suitable for rasterization.

    Points and lines are buffered by an approximate real-world distance
    (see [BufferConfig]); polygons are returned unchanged. Returns ``None``
    if the geometry type is unsupported or the buffered result is empty.
    """

    geom_type = geometry.geom_type

    if geom_type == "Point":
        return buffer_meters(geometry, config.node_buffer_m)

    if geom_type in ("LineString", "MultiLineString"):
        if tags.get("natural") == "coastline":
            radius = config.coastline_buffer_m
        else:
            radius = config.waterway_buffer_for(tags.get("waterway"))
        return buffer_meters(geometry, radius)

    if geom_type in ("Polygon", "MultiPolygon"):
        return geometry if not geometry.is_empty else None

    return None


def buffer_meters(geometry: BaseGeometry, meters: float) -> BaseGeometry:
    """Buffer ``geometry`` (in lon/lat degrees) by an approximate distance
    in meters.

    Shapely's ``buffer`` operates in the geometry's own coordinate units, so
    a naive ``geometry.buffer(degrees)`` call would produce a
    latitude-dependent distortion (a degree of longitude is shorter than a
    degree of latitude away from the equator). To keep the buffer close to
    a true metric circle, the geometry is projected into a local
    equirectangular meters approximation centered on its own latitude,
    buffered there, then projected back. This is accurate to within a few
    percent at the tens-of-meters buffer radii this pipeline uses, which is
    well within the tolerance of a 15-20m rasterization cell.
    """

    representative_lat = geometry.centroid.y
    to_meters, to_lonlat = _local_meters_projection(representative_lat)

    projected = transform(to_meters, geometry)
    buffered = projected.buffer(meters)
    return transform(to_lonlat, buffered)


_METERS_PER_DEGREE_LAT = 111_320.0


def _local_meters_projection(representative_lat: float):
    cos_lat = max(math.cos(math.radians(representative_lat)), 1e-6)

    def to_meters(lon: float, lat: float) -> tuple[float, float]:
        x = lon * _METERS_PER_DEGREE_LAT * cos_lat
        y = lat * _METERS_PER_DEGREE_LAT
        return x, y

    def to_lonlat(x: float, y: float) -> tuple[float, float]:
        lon = x / (_METERS_PER_DEGREE_LAT * cos_lat)
        lat = y / _METERS_PER_DEGREE_LAT
        return lon, lat

    return to_meters, to_lonlat
