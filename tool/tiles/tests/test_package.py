"""パッケージ書き出し(gzip+sha256)と自己検証(spec §4 検証チェーン)のテスト。"""

import gzip
import hashlib
import sqlite3

import pytest

from wk_category_tiles.package import (
    content_sha256,
    PackageVerificationError,
    gunzip_to,
    verify_package,
    write_package,
)
from wk_category_tiles.sqlite_writer import read_sqlite, write_sqlite

FLAGS = bytes([1]) * (128 * 128)
SHARD = (909, 403)
TILES = {(14, 909 * 16 + 5, 403 * 16 + 3): FLAGS, (14, 909 * 16 + 6, 403 * 16 + 3): FLAGS}
META = dict(version="7", source="unit", attribution="attr", zoom=14, grid_size=128,
            generated_at="2026-09-06T00:00:00+00:00")


def test_write_package_produces_gz_with_matching_sha256_and_size(tmp_path):
    info = write_package(tmp_path, SHARD, TILES, **META)
    gz = tmp_path / info.file_name
    assert info.file_name == "tiles_z10_909_403.sqlite.gz"
    assert gz.exists()
    data = gz.read_bytes()
    assert info.sha256 == hashlib.sha256(data).hexdigest()
    assert info.size_bytes == len(data)
    assert info.tile_count == 2
    assert not (tmp_path / "tiles_z10_909_403.sqlite").exists(), "一時sqliteは残さない"


def test_write_package_is_deterministic(tmp_path):
    a = write_package(tmp_path / "a", SHARD, TILES, **META)
    b = write_package(tmp_path / "b", SHARD, TILES, **META)
    assert a.sha256 == b.sha256 and a.size_bytes == b.size_bytes


def test_gunzip_roundtrip_keeps_tiles_and_shard_meta(tmp_path):
    info = write_package(tmp_path, SHARD, TILES, **META)
    out = tmp_path / "unpacked.sqlite"
    gunzip_to(tmp_path / info.file_name, out)
    tiles, meta = read_sqlite(str(out))
    assert tiles == TILES
    assert (meta["z10_x"], meta["z10_y"]) == SHARD


def _sqlite_with(tmp_path, tiles, shard=SHARD, zoom=14, grid_size=128):
    p = tmp_path / "x.sqlite"
    write_sqlite(str(p), tiles, version="1", source="s", attribution="a",
                 zoom=zoom, grid_size=grid_size, shard=shard)
    return p


def test_verify_accepts_valid_package(tmp_path):
    verify_package(str(_sqlite_with(tmp_path, TILES)), expected_shard=SHARD)


def test_verify_rejects_tile_outside_shard(tmp_path):
    p = _sqlite_with(tmp_path, {**TILES, (14, 910 * 16, 403 * 16): FLAGS})
    with pytest.raises(PackageVerificationError, match="shard"):
        verify_package(str(p), expected_shard=SHARD)


def test_verify_rejects_wrong_zoom_row(tmp_path):
    p = _sqlite_with(tmp_path, {**TILES, (13, 909 * 8, 403 * 8): FLAGS})
    with pytest.raises(PackageVerificationError, match="zoom"):
        verify_package(str(p), expected_shard=SHARD)


def test_verify_rejects_bad_flags_length(tmp_path):
    p = _sqlite_with(tmp_path, {(14, 909 * 16, 403 * 16): b"\x01" * 100})
    with pytest.raises(PackageVerificationError, match="flags"):
        verify_package(str(p), expected_shard=SHARD)


def test_verify_rejects_meta_shard_mismatch(tmp_path):
    p = _sqlite_with(tmp_path, TILES, shard=(908, 403))
    with pytest.raises(PackageVerificationError, match="z10"):
        verify_package(str(p), expected_shard=SHARD)


def test_verify_rejects_null_shard_columns(tmp_path):
    p = _sqlite_with(tmp_path, TILES, shard=None)
    with pytest.raises(PackageVerificationError, match="z10"):
        verify_package(str(p), expected_shard=SHARD)


def test_verify_rejects_multiple_meta_rows(tmp_path):
    p = _sqlite_with(tmp_path, TILES)
    c = sqlite3.connect(str(p))
    c.execute("INSERT INTO meta SELECT * FROM meta")
    c.commit(); c.close()
    with pytest.raises(PackageVerificationError, match="meta"):
        verify_package(str(p), expected_shard=SHARD)


def test_write_package_refuses_empty_tiles(tmp_path):
    with pytest.raises(ValueError, match="empty"):
        write_package(tmp_path, SHARD, {}, **META)


def test_write_package_removes_partial_gz_on_gzip_write_failure(tmp_path, monkeypatch):
    def boom(self, data):
        raise OSError("disk full")

    monkeypatch.setattr(gzip.GzipFile, "write", boom)
    with pytest.raises(OSError):
        write_package(tmp_path, SHARD, TILES, **META)
    assert not list(tmp_path.glob("*.sqlite.gz")), "途中まで書かれた.gzを残さない"
    assert not list(tmp_path.glob("*.sqlite")), "一時sqliteも残さない"


def test_content_sha256_ignores_meta_but_not_tiles(tmp_path):
    tiles = {(14, 14552, 6451): bytes([1]) * (128 * 128)}
    a = write_package(tmp_path / "a", (909, 403), tiles, version="1", source="src A",
                      attribution="x", zoom=14, grid_size=128, generated_at="2026-01-01T00:00:00+00:00")
    b = write_package(tmp_path / "b", (909, 403), tiles, version="2", source="src B",
                      attribution="y", zoom=14, grid_size=128, generated_at="2027-01-01T00:00:00+00:00")
    assert a.sha256 != b.sha256                   # ファイルは出典と日時で変わる
    assert a.content_sha256 == b.content_sha256   # 中身のハッシュは変わらない
    changed = {(14, 14552, 6451): bytes([2]) * (128 * 128)}
    c = write_package(tmp_path / "c", (909, 403), changed, version="1", source="src A",
                      attribution="x", zoom=14, grid_size=128, generated_at="2026-01-01T00:00:00+00:00")
    assert c.content_sha256 != a.content_sha256


def test_content_sha256_is_order_independent_and_pinned():
    t1 = {(14, 1, 2): b"\x01" * 4, (14, 1, 3): b"\x02" * 4}
    t2 = dict(reversed(list(t1.items())))
    assert content_sha256(t1, zoom=14, grid_size=2) == content_sha256(t2, zoom=14, grid_size=2)
    # 値を固定する(計算の並びを変えたら落ちる)。実装後に出た値をここへ書き、以後変えない
    assert content_sha256(t1, zoom=14, grid_size=2) == "ad4327416d724002794e71eb0ab58428b4637b75594b33515054496fc0b35bc1"


def test_content_sha256_depends_on_zoom_and_grid_size():
    t = {(14, 1, 2): b"\x01" * 4}
    base = content_sha256(t, zoom=14, grid_size=2)
    assert content_sha256(t, zoom=15, grid_size=2) != base
    assert content_sha256(t, zoom=14, grid_size=4) != base


def test_write_package_content_sha256_matches_function(tmp_path):
    info = write_package(tmp_path, SHARD, TILES, **META)
    assert info.content_sha256 == content_sha256(TILES, zoom=14, grid_size=128)
