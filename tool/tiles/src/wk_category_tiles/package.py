"""配信パッケージ(``tiles_z10_<x>_<y>.sqlite.gz``)の書き出しと自己検証。

spec §4「検証チェーン」のうち、生成側でも同じ条件で弾けるもの
((c) meta厳密1行・zoom/grid_size、(d) z10列の一致、(e) 全行z==zoom、
(f) 全行がシャード範囲内、(g) flags長)を :func:`verify_package` で
実装する。アプリ側(M38b-3)はダウンロード後に同じ条件を再検証する。
"""

from __future__ import annotations

import gzip
import hashlib
import shutil
import sqlite3
import struct
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

from .sharding import SHARD_ZOOM, ShardKey, TileKey, shard_file_stem
from .sqlite_writer import write_sqlite


#: 配信パッケージの幾何は固定(spec §2・§4)。``--shard-z10``/``wk-shard-sqlite``
#: はこれ以外のzoom/grid_sizeを拒否する(M38b-2最終修正)。
DISTRIBUTION_ZOOM = 14
DISTRIBUTION_GRID_SIZE = 128


class PackageVerificationError(ValueError):
    """パッケージが spec §4 の検証チェーンを満たさない。"""


@dataclass(frozen=True)
class PackageInfo:
    shard: ShardKey
    file_name: str
    sha256: str
    size_bytes: int
    tile_count: int
    content_sha256: str


def content_sha256(tiles: Mapping[TileKey, bytes], *, zoom: int, grid_size: int) -> str:
    """タイルの中身だけのハッシュ(出典・日時・版・gzipの揺れを含まない)。

    配信データを更新したとき、中身が変わらない区画を端末が取り直さずに
    済むようにするための値。並びを変えると据え置きが全滅するため固定。
    """
    h = hashlib.sha256()
    h.update(f"wk-tiles-content-v1\n{zoom}\n{grid_size}\n".encode("ascii"))
    for (z, x, y), flags in sorted(tiles.items()):
        h.update(struct.pack(">III", z, x, y))
        h.update(struct.pack(">I", len(flags)))
        h.update(flags)
    return h.hexdigest()


def verify_package(
    sqlite_path: str,
    *,
    expected_shard: ShardKey,
    zoom: int = DISTRIBUTION_ZOOM,
    grid_size: int = DISTRIBUTION_GRID_SIZE,
) -> None:
    """展開済みSQLiteを検証する。違反は :class:`PackageVerificationError`。"""
    shift = zoom - SHARD_ZOOM
    expected_len = grid_size * grid_size
    connection = sqlite3.connect(sqlite_path)
    try:
        rows = connection.execute(
            "SELECT zoom, grid_size, z10_x, z10_y FROM meta"
        ).fetchall()
        if len(rows) != 1:
            raise PackageVerificationError(f"meta must have exactly 1 row, got {len(rows)}")
        m_zoom, m_grid, z10_x, z10_y = rows[0]
        if (m_zoom, m_grid) != (zoom, grid_size):
            raise PackageVerificationError(
                f"meta zoom/grid_size {(m_zoom, m_grid)} != expected {(zoom, grid_size)}"
            )
        if z10_x is None or z10_y is None or (z10_x, z10_y) != tuple(expected_shard):
            raise PackageVerificationError(
                f"meta z10_x/z10_y {(z10_x, z10_y)} != expected shard {expected_shard}"
            )
        for z, x, y, flags in connection.execute("SELECT z, x, y, flags FROM tiles"):
            if z != zoom:
                raise PackageVerificationError(f"tile ({z},{x},{y}): zoom {z} != {zoom}")
            if (x >> shift, y >> shift) != tuple(expected_shard):
                raise PackageVerificationError(
                    f"tile ({z},{x},{y}) is outside shard {expected_shard}"
                )
            if len(flags) != expected_len:
                raise PackageVerificationError(
                    f"tile ({z},{x},{y}): flags length {len(flags)} != {expected_len}"
                )
    finally:
        connection.close()


def write_package(
    out_dir: Path,
    shard: ShardKey,
    tiles: Mapping[TileKey, bytes],
    *,
    version: str,
    source: str,
    attribution: str,
    zoom: int,
    grid_size: int,
    generated_at: str,
) -> PackageInfo:
    """1シャード分のタイルを検証付きで ``<stem>.sqlite.gz`` へ書く。

    空のタイル集合は ``ValueError``(空シャードはパッケージを作らない、
    Global Constraints)。gzipは ``mtime=0`` で書き、同じ入力から同じ
    バイト列(=同じsha256)が得られるようにする。
    """
    if not tiles:
        raise ValueError(f"shard {shard}: empty tile set (refusing to write an empty package)")
    out_dir = Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    stem = shard_file_stem(shard)
    sqlite_path = out_dir / f"{stem}.sqlite"
    gz_path = out_dir / f"{stem}.sqlite.gz"
    try:
        write_sqlite(
            str(sqlite_path), tiles,
            version=version, source=source, attribution=attribution,
            zoom=zoom, grid_size=grid_size, generated_at=generated_at, shard=shard,
        )
        verify_package(str(sqlite_path), expected_shard=shard, zoom=zoom, grid_size=grid_size)
        raw = sqlite_path.read_bytes()
        try:
            with open(gz_path, "wb") as fh, gzip.GzipFile(
                filename="", mode="wb", fileobj=fh, mtime=0
            ) as gz:
                gz.write(raw)
        except BaseException:
            # 途中まで書かれた.gzを中途半端な状態のまま残さない(M38b-2最終修正)。
            gz_path.unlink(missing_ok=True)
            raise
    finally:
        if sqlite_path.exists():
            sqlite_path.unlink()
    data = gz_path.read_bytes()
    return PackageInfo(
        shard=tuple(shard),
        file_name=gz_path.name,
        sha256=hashlib.sha256(data).hexdigest(),
        size_bytes=len(data),
        tile_count=len(tiles),
        content_sha256=content_sha256(tiles, zoom=zoom, grid_size=grid_size),
    )


def gunzip_to(gz_path: Path, sqlite_path: Path) -> None:
    """``.sqlite.gz`` を展開する(テスト・フィクスチャ検証用)。"""
    with gzip.open(gz_path, "rb") as src, open(sqlite_path, "wb") as dst:
        shutil.copyfileobj(src, dst)
