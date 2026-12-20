"""sqlite_writer: z10列の書き込み・読み戻し・旧スキーマ互換(M38b-2、spec §4)。"""

import sqlite3
from pathlib import Path

import pytest

from wk_category_tiles.sqlite_writer import read_sqlite, write_sqlite

FLAGS = bytes([1]) * (128 * 128)
TILES = {(14, 14552, 6451): FLAGS, (14, 14553, 6451): FLAGS}


def _write(path, shard):
    write_sqlite(
        str(path),
        TILES,
        version="7",
        source="unit test",
        attribution="test attribution",
        zoom=14,
        grid_size=128,
        generated_at="2026-09-06T00:00:00+00:00",
        shard=shard,
    )


def test_shard_columns_written_when_shard_given(tmp_path):
    db = tmp_path / "s.sqlite"
    _write(db, (909, 403))
    row = sqlite3.connect(str(db)).execute(
        "SELECT zoom, grid_size, z10_x, z10_y FROM meta"
    ).fetchall()
    assert row == [(14, 128, 909, 403)]


def test_shard_columns_null_when_shard_omitted(tmp_path):
    db = tmp_path / "b.sqlite"
    _write(db, None)
    row = sqlite3.connect(str(db)).execute("SELECT z10_x, z10_y FROM meta").fetchall()
    assert row == [(None, None)]


def test_read_sqlite_roundtrip(tmp_path):
    db = tmp_path / "s.sqlite"
    _write(db, (909, 403))
    tiles, meta = read_sqlite(str(db))
    assert tiles == TILES
    assert meta["zoom"] == 14
    assert meta["grid_size"] == 128
    assert meta["version"] == "7"
    assert meta["generated_at"] == "2026-09-06T00:00:00+00:00"
    assert (meta["z10_x"], meta["z10_y"]) == (909, 403)


def _write_legacy_schema_db(path):
    # M35同梱ファイルと同じ旧スキーマ(z10列なし)を手で作る
    conn = sqlite3.connect(str(path))
    conn.executescript(
        """
        CREATE TABLE tiles (z INTEGER NOT NULL, x INTEGER NOT NULL, y INTEGER NOT NULL,
                            flags BLOB NOT NULL, PRIMARY KEY (z, x, y));
        CREATE TABLE meta (version TEXT NOT NULL, source TEXT NOT NULL,
                           attribution TEXT NOT NULL, generated_at TEXT NOT NULL,
                           zoom INTEGER NOT NULL, grid_size INTEGER NOT NULL);
        """
    )
    conn.execute("INSERT INTO tiles VALUES (14, 1, 2, ?)", (sqlite3.Binary(FLAGS),))
    conn.execute("INSERT INTO meta VALUES ('2026-08-17', 's', 'a', 't', 14, 128)")
    conn.commit()
    conn.close()


def test_read_sqlite_accepts_legacy_schema_without_z10_columns(tmp_path):
    db = tmp_path / "legacy.sqlite"
    _write_legacy_schema_db(db)

    tiles, meta = read_sqlite(str(db))
    assert tiles == {(14, 1, 2): FLAGS}
    assert meta["z10_x"] is None and meta["z10_y"] is None
    assert meta["version"] == "2026-08-17"


def test_write_sqlite_overwrites_legacy_schema_file(tmp_path):
    # README workflow writes to a fixed -o path that may already exist from
    # a pre-upgrade run with the old 6-column meta schema. write_sqlite must
    # replace it with a fresh, complete file under the current schema rather
    # than crashing on ALTER-less INSERT into the old table shape.
    db = tmp_path / "legacy.sqlite"
    _write_legacy_schema_db(db)

    _write(db, (909, 403))

    tiles, meta = read_sqlite(str(db))
    assert tiles == TILES
    assert (14, 1, 2) not in tiles
    assert (meta["z10_x"], meta["z10_y"]) == (909, 403)


def test_read_sqlite_missing_file_raises_and_creates_nothing(tmp_path):
    missing = tmp_path / "nope.sqlite"
    with pytest.raises(FileNotFoundError):
        read_sqlite(str(missing))
    assert not missing.exists()


def test_write_sqlite_leaves_old_file_untouched_and_no_tmp_left_on_failure(tmp_path):
    db = tmp_path / "s.sqlite"
    _write(db, (909, 403))
    original = db.read_bytes()

    # flagsがbytes-likeでない -> sqlite3.Binary(=memoryview)がexecutemany中に例外を送出
    bad_tiles = {(14, 1, 2): 12345}
    with pytest.raises(Exception):
        write_sqlite(
            str(db), bad_tiles, version="x", source="s", attribution="a",
            zoom=14, grid_size=128, generated_at="2026-09-06T00:00:00+00:00",
        )

    assert db.read_bytes() == original, "書き込み失敗時、既存ファイルは変更されない"
    assert not Path(f"{db}.tmp").exists(), ".tmpを残さない"


def test_read_sqlite_of_real_bundled_m35_file():
    # 本体リポジトリ同梱の渋谷DB(旧スキーマ)がそのまま読めること
    from pathlib import Path

    bundled = Path(__file__).resolve().parents[3] / "assets" / "tiles" / "category_tiles.sqlite"
    tiles, meta = read_sqlite(str(bundled))
    assert len(tiles) == 35
    assert meta["zoom"] == 14 and meta["grid_size"] == 128
    assert meta["z10_x"] is None
