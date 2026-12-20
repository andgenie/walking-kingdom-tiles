"""Walking Kingdom category tile generation pipeline.

See ``docs/architecture.md`` section 4 (カテゴリタイル方式) and
``docs/tile-data-license-research.md`` in the main repository for the design
rationale (source data selection, licensing, buffering approach).
"""

from .classify import GREEN_SPACE, SANCTUARY, WATERSIDE, classify_tags
from .manifest import build_manifest
from .mercator import cell_index, lat_lon_to_tile, tile_bounds
from .package import verify_package, write_package
from .rasterize import build_tiles
from .sharding import shard_tiles
from .sqlite_writer import read_sqlite, write_sqlite

__all__ = [
    "GREEN_SPACE",
    "WATERSIDE",
    "SANCTUARY",
    "classify_tags",
    "lat_lon_to_tile",
    "tile_bounds",
    "cell_index",
    "build_tiles",
    "write_sqlite",
    "shard_tiles",
    "write_package",
    "verify_package",
    "build_manifest",
    "read_sqlite",
]
