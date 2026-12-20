"""z14カテゴリタイルをz10シャード(配信パッケージ単位)へグループ化する。

docs/superpowers/specs/2026-08-25-tile-distribution-design.md §2:
パッケージ = z10タイル1枚(約30km×24km)に含まれるz14タイル群。
シャードIDは現在位置のz14タイル座標から ``x >> 4, y >> 4`` で機械的に
導出でき、行政境界データや地域インデックスを必要としない。Dart側の
``TilePackageId``(``lib/core/geo/tile_package_id.dart``)と同じ計算。
"""

from __future__ import annotations

import re
from collections import defaultdict
from collections.abc import Mapping

from .sqlite_writer import TileKey

ShardKey = tuple[int, int]

#: z10 区画の範囲 ``(x0, y0, x1, y1)``。両端を含む。
ShardRange = tuple[int, int, int, int]

#: シャードのズームレベル(固定)。
SHARD_ZOOM = 10


def shard_key_for_tile(z: int, x: int, y: int) -> ShardKey:
    """タイル (z, x, y) が属するz10シャードを返す。

    ``z`` が :data:`SHARD_ZOOM` 未満のタイルは1つのシャードに収まらない
    (逆方向の縮約になる)ため ``ValueError``。
    """
    if z < SHARD_ZOOM:
        raise ValueError(
            f"zoom {z} is coarser than shard zoom {SHARD_ZOOM}; cannot shard"
        )
    shift = z - SHARD_ZOOM
    return (x >> shift, y >> shift)


def shard_tiles(
    tiles: Mapping[TileKey, bytes],
) -> dict[ShardKey, dict[TileKey, bytes]]:
    """タイル集合をシャードごとに分割する(純関数、入力順に依存しない)。"""
    grouped: dict[ShardKey, dict[TileKey, bytes]] = defaultdict(dict)
    for (z, x, y), flags in tiles.items():
        grouped[shard_key_for_tile(z, x, y)][(z, x, y)] = flags
    return {key: dict(sorted(value.items())) for key, value in sorted(grouped.items())}


def shard_file_stem(shard: ShardKey) -> str:
    """パッケージファイル名の語幹(spec §2: ``tiles_z10_<x>_<y>``)。"""
    x, y = shard
    return f"tiles_z{SHARD_ZOOM}_{x}_{y}"


def parse_shard_range(text: str) -> ShardRange:
    """``"x0,y0,x1,y1"`` を :data:`ShardRange` にする。

    整数4つでない・``x0 > x1``・``y0 > y1``・z10 の範囲(0..1023)の外は
    ``ValueError``。
    """
    parts = [part.strip() for part in text.split(",")]
    if len(parts) != 4:
        raise ValueError(f"shard range must be 'x0,y0,x1,y1', got {text!r}")
    if not all(re.fullmatch(r"[0-9]+", part) for part in parts):
        raise ValueError(f"shard range must be four integers, got {text!r}")
    x0, y0, x1, y1 = (int(part) for part in parts)
    limit = (1 << SHARD_ZOOM) - 1
    if not all(0 <= v <= limit for v in (x0, y0, x1, y1)):
        raise ValueError(f"shard range values must be within 0..{limit}, got {text!r}")
    if x0 > x1 or y0 > y1:
        raise ValueError(f"shard range must satisfy x0 <= x1 and y0 <= y1, got {text!r}")
    return (x0, y0, x1, y1)


def shard_in_range(shard: ShardKey, shard_range: ShardRange) -> bool:
    """区画 ``shard`` が ``shard_range``(両端を含む)に入るか。"""
    x, y = shard
    x0, y0, x1, y1 = shard_range
    return x0 <= x <= x1 and y0 <= y <= y1
