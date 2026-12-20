"""``wk-shard-sqlite``: 既存の category_tiles.sqlite をz10パッケージ群へ再分割する。

Geofabrikからの再取得なしに、同梱済みDB(M35渋谷)から配信パッケージと
manifestを作るための入口。M38b-3(アプリ側)のフィクスチャ生成にも使う。
"""

from __future__ import annotations

import argparse
from pathlib import Path

from .cli import add_shard_arguments, emit_shards
from .package import DISTRIBUTION_GRID_SIZE, DISTRIBUTION_ZOOM
from .sqlite_writer import read_sqlite


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wk-shard-sqlite",
        description="Re-shard an existing category_tiles.sqlite into z10 packages + manifest.json",
    )
    parser.add_argument("input", type=Path, help="Existing category_tiles.sqlite")
    add_shard_arguments(parser)
    parser.add_argument("--version", help="Override meta.version (default: value from input)")
    parser.add_argument("--source", help="Override meta.source (default: value from input)")
    parser.add_argument("--attribution", help="Override meta.attribution (default: value from input)")
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)
    missing = [n for n in ("out_dir", "generation", "base_url") if getattr(args, n) is None]
    if missing:
        parser.error("requires " + ", ".join("--" + m.replace("_", "-") for m in missing))

    tiles, meta = read_sqlite(str(args.input))
    zoom, grid_size = int(meta["zoom"]), int(meta["grid_size"])
    if zoom != DISTRIBUTION_ZOOM or grid_size != DISTRIBUTION_GRID_SIZE:
        parser.error(
            f"input meta zoom/grid_size ({zoom}, {grid_size}) != required "
            f"({DISTRIBUTION_ZOOM}, {DISTRIBUTION_GRID_SIZE})"
        )
    manifest = emit_shards(
        tiles, args.out_dir,
        generation=args.generation, base_url=args.base_url,
        version=args.version or str(meta["version"]),
        source=args.source or str(meta["source"]),
        attribution=args.attribution or str(meta["attribution"]),
        zoom=zoom, grid_size=grid_size,
        generated_at=args.generated_at,
        source_sha256=args.source_sha256, tool_commit=args.tool_commit,
    )
    print(f"re-sharded {len(tiles)} tile(s) into {len(manifest['packages'])} package(s) at {args.out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
