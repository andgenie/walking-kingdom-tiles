"""Write the ``category_tiles.sqlite`` distribution format.

Schema per ``docs/architecture.md`` section 4:

- ``tiles(z INTEGER, x INTEGER, y INTEGER, flags BLOB)``: one row per tile
  that contains at least one flagged cell (sparse -- tiles with no matching
  category are simply absent).
- ``meta(version TEXT, source TEXT, attribution TEXT, generated_at TEXT,
  zoom INTEGER, grid_size INTEGER)``: a single row describing how the file
  was produced. ``zoom``/``grid_size`` let the reader (``CategoryTileStore``
  on the Dart side) verify the file was generated with the tile geometry it
  expects, rather than silently misinterpreting flags BLOBs sized for a
  different grid.

The file is uncompressed SQLite (no gzip on the BLOBs); README.md notes
that as a size optimization left for a later milestone if needed.
"""

from __future__ import annotations

import datetime
import sqlite3
from collections.abc import Mapping

TileKey = tuple[int, int, int]

_SCHEMA = """
CREATE TABLE IF NOT EXISTS tiles (
    z INTEGER NOT NULL,
    x INTEGER NOT NULL,
    y INTEGER NOT NULL,
    flags BLOB NOT NULL,
    PRIMARY KEY (z, x, y)
);

CREATE TABLE IF NOT EXISTS meta (
    version TEXT NOT NULL,
    source TEXT NOT NULL,
    attribution TEXT NOT NULL,
    generated_at TEXT NOT NULL,
    zoom INTEGER NOT NULL,
    grid_size INTEGER NOT NULL
);
"""


def write_sqlite(
    output_path: str,
    tiles: Mapping[TileKey, bytes],
    *,
    version: str,
    source: str,
    attribution: str,
    zoom: int,
    grid_size: int,
    generated_at: str | None = None,
) -> None:
    """Write ``tiles`` and a single ``meta`` row to ``output_path``.

    ``zoom``/``grid_size`` are required keyword arguments (not defaulted
    here) so that a caller can never forget to record the actual geometry
    the tiles were rasterized with -- the Dart reader
    (``CategoryTileStore``) rejects a file whose ``meta.zoom``/
    ``meta.grid_size`` don't match what it expects.

    Overwrites ``output_path`` if it already exists (a fresh generation run
    always produces a complete, self-consistent file).
    """

    generated_at = generated_at or datetime.datetime.now(
        datetime.timezone.utc
    ).isoformat()

    connection = sqlite3.connect(output_path)
    try:
        connection.executescript(_SCHEMA)
        connection.execute("DELETE FROM tiles")
        connection.execute("DELETE FROM meta")
        connection.executemany(
            "INSERT INTO tiles (z, x, y, flags) VALUES (?, ?, ?, ?)",
            (
                (z, x, y, sqlite3.Binary(flags))
                for (z, x, y), flags in sorted(tiles.items())
            ),
        )
        connection.execute(
            "INSERT INTO meta (version, source, attribution, generated_at, "
            "zoom, grid_size) VALUES (?, ?, ?, ?, ?, ?)",
            (version, source, attribution, generated_at, zoom, grid_size),
        )
        connection.commit()
    finally:
        connection.close()
