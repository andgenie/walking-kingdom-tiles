"""Write the ``category_tiles.sqlite`` distribution format.

Schema per ``docs/architecture.md`` section 4:

- ``tiles(z INTEGER, x INTEGER, y INTEGER, flags BLOB)``: one row per tile
  that contains at least one flagged cell (sparse -- tiles with no matching
  category are simply absent).
- ``meta(version TEXT, source TEXT, attribution TEXT, generated_at TEXT,
  zoom INTEGER, grid_size INTEGER, z10_x INTEGER, z10_y INTEGER)``: a single
  row describing how the file was produced. ``zoom``/``grid_size`` let the
  reader (``CategoryTileStore`` on the Dart side) verify the file was
  generated with the tile geometry it expects, rather than silently
  misinterpreting flags BLOBs sized for a different grid. ``z10_x``/
  ``z10_y`` (nullable) record which z10 shard a distribution package
  covers (M38b-2); they are NULL for the app-bundled, unsharded format.

The file is uncompressed SQLite (no gzip on the BLOBs); README.md notes
that as a size optimization left for a later milestone if needed.
"""

from __future__ import annotations

import datetime
import os
import sqlite3
from collections.abc import Mapping
from pathlib import Path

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
    grid_size INTEGER NOT NULL,
    z10_x INTEGER,
    z10_y INTEGER
);
"""

META_COLUMNS = (
    "version",
    "source",
    "attribution",
    "generated_at",
    "zoom",
    "grid_size",
    "z10_x",
    "z10_y",
)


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
    shard: tuple[int, int] | None = None,
) -> None:
    """Write ``tiles`` and a single ``meta`` row to ``output_path``.

    ``zoom``/``grid_size`` are required keyword arguments (not defaulted
    here) so that a caller can never forget to record the actual geometry
    the tiles were rasterized with -- the Dart reader
    (``CategoryTileStore``) rejects a file whose ``meta.zoom``/
    ``meta.grid_size`` don't match what it expects.

    ``shard`` (the z10 ``(x, y)`` the tiles belong to) is written to
    ``meta.z10_x``/``meta.z10_y`` when given (required for distribution
    packages -- spec §4 verification chain (d)). When omitted, both columns
    are NULL (the app-bundled M35 format). The Dart reader
    (``CategoryTileStore._validateMeta``) only reads ``zoom``/``grid_size``,
    so adding these columns is backward compatible.

    Overwrites ``output_path`` if it already exists (a fresh generation run
    always produces a complete, self-consistent file) -- including a file
    written under an older ``meta`` schema (e.g. pre-M38b-2, without
    ``z10_x``/``z10_y``): the existing file is removed first rather than
    reused, so the schema is always the current one, not migrated in
    place.

    書き込みは ``<output_path>.tmp`` に対して行い、成功時のみ
    ``os.replace`` で ``output_path`` に反映する(M38b-2最終修正item7)。
    途中で失敗した場合は ``.tmp`` を削除し、``output_path`` は(既存であれば)
    変更しないまま残す -- 生成中のクラッシュ等で古いファイルが失われない
    ようにするため。
    """

    generated_at = generated_at or datetime.datetime.now(
        datetime.timezone.utc
    ).isoformat()
    z10_x, z10_y = shard if shard is not None else (None, None)

    tmp_path = f"{output_path}.tmp"
    Path(tmp_path).unlink(missing_ok=True)

    try:
        connection = sqlite3.connect(tmp_path)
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
                "zoom, grid_size, z10_x, z10_y) VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (
                    version,
                    source,
                    attribution,
                    generated_at,
                    zoom,
                    grid_size,
                    z10_x,
                    z10_y,
                ),
            )
            connection.commit()
        finally:
            connection.close()
        os.replace(tmp_path, output_path)
    except BaseException:
        Path(tmp_path).unlink(missing_ok=True)
        raise


def read_sqlite(path: str) -> tuple[dict[TileKey, bytes], dict[str, object]]:
    """Read back a ``category_tiles.sqlite`` file (tiles dict and meta row).

    Also reads the legacy schema (no ``z10_x``/``z10_y`` columns, as in the
    M35 app-bundled file): missing columns come back as ``None`` in the
    returned meta dict (keyed by :data:`META_COLUMNS`). Raises
    ``ValueError`` if ``meta`` does not have exactly one row.

    Raises ``FileNotFoundError`` if ``path`` does not exist -- ``sqlite3.
    connect`` would otherwise silently create an empty file at ``path``
    before failing on the first query, leaving a stray 0-byte file behind
    (M38b-2最終修正item6)。
    """
    if not Path(path).is_file():
        raise FileNotFoundError(path)

    connection = sqlite3.connect(path)
    try:
        present = {
            row[1] for row in connection.execute("PRAGMA table_info(meta)")
        }
        selected = [column for column in META_COLUMNS if column in present]
        rows = connection.execute(
            f"SELECT {', '.join(selected)} FROM meta"
        ).fetchall()
        if len(rows) != 1:
            raise ValueError(
                f"{path}: meta must have exactly 1 row, got {len(rows)}"
            )
        meta: dict[str, object] = dict.fromkeys(META_COLUMNS)
        meta.update(dict(zip(selected, rows[0])))
        tiles = {
            (z, x, y): bytes(flags)
            for z, x, y, flags in connection.execute(
                "SELECT z, x, y, flags FROM tiles ORDER BY z, x, y"
            )
        }
        return tiles, meta
    finally:
        connection.close()
