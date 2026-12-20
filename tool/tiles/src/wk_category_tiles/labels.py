"""区画(z10)の呼び名を都道府県の境界から作る。

配信する地図データは z10 タイルごとの区画で、ID(``tiles_z10_909_403``)は
人が読めない。区画の矩形と重なる都道府県(admin_level=4)の名前を、重なりの
大きい順に最大2つ「・」でつないだものを呼び名にする。
"""

from __future__ import annotations

from collections import defaultdict
from collections.abc import Iterable

from shapely.geometry import box, shape
from shapely.ops import unary_union
from shapely.validation import make_valid

from .mercator import tile_bounds
from .sharding import SHARD_ZOOM, ShardKey, shard_file_stem

#: 2位の都道府県を載せる、1位に対する重なり面積の下限(含む)。
SECOND_PLACE_MIN_RATIO = 0.2

#: 呼び名に載せる都道府県の最大数。
MAX_NAMES = 2

LABEL_SEPARATOR = "・"

_AREA_TYPES = ("Polygon", "MultiPolygon")


def shard_bounds(shard: ShardKey) -> tuple[float, float, float, float]:
    """区画の範囲 (west, south, east, north) を返す。"""
    x, y = shard
    return tile_bounds(SHARD_ZOOM, x, y)


def _prefecture_name(feature: dict) -> str | None:
    """都道府県の地物なら name、そうでなければ None。"""
    geometry = feature.get("geometry")
    if not geometry or geometry.get("type") not in _AREA_TYPES:
        return None
    tags = feature.get("tags") or feature.get("properties") or {}
    if tags.get("boundary") != "administrative" or tags.get("admin_level") != "4":
        return None
    name = tags.get("name")
    if not isinstance(name, str):
        return None
    return name.strip() or None


def _merge_prefectures(features: Iterable[dict]) -> dict:
    """name ごとに図形を結合する(不正な図形は make_valid で直す)。"""
    grouped = defaultdict(list)
    for feature in features:
        name = _prefecture_name(feature)
        if name is None:
            continue
        grouped[name].append(make_valid(shape(feature["geometry"])))
    return {name: unary_union(geoms) for name, geoms in grouped.items()}


def _label_for(rect, prefectures: dict) -> str | None:
    rect_w, rect_s, rect_e, rect_n = rect.bounds
    overlaps = []
    for name, geom in prefectures.items():
        w, s, e, n = geom.bounds
        if e < rect_w or w > rect_e or n < rect_s or s > rect_n:
            continue  # 矩形が重ならない県は交差を計算しない
        area = geom.intersection(rect).area
        if area > 0:
            overlaps.append((area, name))
    if not overlaps:
        return None
    overlaps.sort(key=lambda item: (-item[0], item[1]))
    top_area = overlaps[0][0]
    chosen = [overlaps[0][1]]
    for area, name in overlaps[1:MAX_NAMES]:
        if area >= top_area * SECOND_PLACE_MIN_RATIO:
            chosen.append(name)
    return LABEL_SEPARATOR.join(chosen)


def build_labels(
    prefecture_features: Iterable[dict], shards: Iterable[ShardKey]
) -> dict[str, str]:
    """区画ごとの呼び名を ``shardId -> label`` で返す。重なる県が無い区画は含めない。"""
    prefectures = _merge_prefectures(prefecture_features)
    labels: dict[str, str] = {}
    for shard in sorted(set(shards)):
        label = _label_for(box(*shard_bounds(shard)), prefectures)
        if label is not None:
            labels[shard_file_stem(shard)] = label
    return labels
