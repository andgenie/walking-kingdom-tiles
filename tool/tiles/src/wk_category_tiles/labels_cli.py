"""``wk-shard-labels``: 都道府県の境界から区画の呼び名(shardId -> label)を作る。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from shapely.errors import ShapelyError

from .labels import build_labels
from .sharding import ShardKey


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wk-shard-labels",
        description="Label each shard with prefecture names from an admin_level=4 GeoJSON",
    )
    parser.add_argument("prefectures", type=Path, metavar="PREFECTURES.geojson",
                        help="GeoJSON FeatureCollection exported by osmium")
    parser.add_argument("--shards-from", nargs="+", type=Path, required=True, metavar="BLOCK_DIR",
                        help="Block output directories (each with manifest.json)")
    parser.add_argument("-o", "--output", type=Path, required=True, help="labels.json to write")
    return parser


def _is_int(value: object) -> bool:
    return isinstance(value, int) and not isinstance(value, bool)


def _read_manifest_packages(path: Path) -> list:
    try:
        manifest = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise ValueError(f"manifest is not valid JSON: {path}: {e}") from e
    packages = manifest.get("packages") if isinstance(manifest, dict) else None
    if not isinstance(packages, list):
        raise ValueError(f"manifest 'packages' must be an array: {path}")
    return packages


def collect_shards(block_dirs: list[Path]) -> set[ShardKey]:
    shards: set[ShardKey] = set()
    for block_dir in block_dirs:
        path = block_dir / "manifest.json"
        if not path.is_file():
            raise ValueError(f"block has no manifest.json: {block_dir}")
        for package in _read_manifest_packages(path):
            if not isinstance(package, dict) or not _is_int(package.get("x")) or not _is_int(package.get("y")):
                raise ValueError(f"package needs integer x and y: {path}")
            shards.add((package["x"], package["y"]))
    return shards


def read_features(path: Path) -> list:
    try:
        collection = json.loads(path.read_text(encoding="utf-8"))
    except (json.JSONDecodeError, UnicodeDecodeError) as e:
        raise ValueError(f"not valid JSON: {path}: {e}") from e
    if not isinstance(collection, dict) or collection.get("type") != "FeatureCollection":
        raise ValueError(f"not a GeoJSON FeatureCollection: {path}")
    features = collection.get("features")
    if not isinstance(features, list):
        raise ValueError(f"'features' must be an array: {path}")
    return features


# 既存の呼び名を残す(全国バッチからは公開名で使う)
_collect_shards = collect_shards
_read_features = read_features


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    try:
        shards = collect_shards(args.shards_from)
        labels = build_labels(read_features(args.prefectures), shards)
        args.output.write_text(
            json.dumps(labels, ensure_ascii=False, indent=2, sort_keys=True) + "\n",
            encoding="utf-8",
        )
    except (ValueError, KeyError, TypeError, OSError, ShapelyError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    print(f"labeled {len(labels)} of {len(shards)} shard(s) -> {args.output}")
    return 0
