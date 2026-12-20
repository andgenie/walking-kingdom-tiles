"""Command-line entry point: GeoJSON -> category_tiles.sqlite.

See README.md for the full pipeline this fits into (Geofabrik download ->
``osmium extract``/``tags-filter`` -> GeoJSON -> this tool).
"""

from __future__ import annotations

import argparse
import datetime
import json
import sys
from pathlib import Path

from .classify import BufferConfig
from .manifest import build_manifest, write_manifest
from .mercator import DEFAULT_GRID_SIZE, DEFAULT_ZOOM
from .package import DISTRIBUTION_GRID_SIZE, DISTRIBUTION_ZOOM, write_package
from .rasterize import build_tiles
from .sharding import parse_shard_range, shard_tiles
from .sqlite_writer import write_sqlite

#: 帰属表記のデフォルト文言(docs/tile-data-license-research.md 6章の文面案)。
#: 実際の生成時は --attribution で地域名・取得元URLを含めた文言に差し替えることを推奨する。
DEFAULT_ATTRIBUTION = (
    "© OpenStreetMap contributors. Contains information from "
    "OpenStreetMap, which is made available under the Open Database "
    "License (ODbL) v1.0 (https://opendatacommons.org/licenses/odbl/1-0/, "
    "https://www.openstreetmap.org/copyright). The derived tile database "
    "is also available under ODbL v1.0."
)


def _load_features(paths: list[Path]) -> list[dict]:
    features: list[dict] = []
    for path in paths:
        data = json.loads(path.read_text(encoding="utf-8"))
        if data.get("type") == "FeatureCollection":
            features.extend(data.get("features", []))
        elif data.get("type") == "Feature":
            features.append(data)
        else:
            raise ValueError(
                f"{path}: expected a GeoJSON Feature or FeatureCollection, "
                f"got type={data.get('type')!r}"
            )
    return features


def _now_iso() -> str:
    return datetime.datetime.now(datetime.timezone.utc).isoformat()


def emit_shards(
    tiles,
    out_dir: Path,
    *,
    generation: int,
    base_url: str,
    version: str,
    source: str,
    attribution: str,
    zoom: int,
    grid_size: int,
    generated_at: str | None,
    source_sha256: str | None,
    tool_commit: str | None,
) -> dict:
    """タイル集合をz10シャードへ分割し、パッケージ群とmanifest.jsonを書く。

    幾何は配信固定値(``DISTRIBUTION_ZOOM``/``DISTRIBUTION_GRID_SIZE``)以外
    受け付けない(Global Constraints)。``out_dir`` は非存在または空でなければ
    ならない(``--force``による上書きは採らない、staging/rename方式はM38cで
    再検討)。途中で失敗した場合、この実行で書いたパッケージとmanifest.jsonは
    すべて削除して例外を再送出する(manifest.jsonは全パッケージ成功後にのみ
    書く)。
    """
    if zoom != DISTRIBUTION_ZOOM or grid_size != DISTRIBUTION_GRID_SIZE:
        raise ValueError(
            f"--shard-z10 requires zoom={DISTRIBUTION_ZOOM}, grid_size={DISTRIBUTION_GRID_SIZE} "
            f"(got zoom={zoom}, grid_size={grid_size})"
        )
    if generation < 1:
        raise ValueError(f"generation must be >= 1, got {generation}")
    if not base_url.startswith("https://"):
        raise ValueError(f"base_url must start with https://, got {base_url!r}")

    generated_at = generated_at or _now_iso()
    out_dir = Path(out_dir)
    if out_dir.exists() and any(out_dir.iterdir()):
        raise ValueError(f"out-dir must be empty: {out_dir}")
    out_dir.mkdir(parents=True, exist_ok=True)

    infos = []
    try:
        for shard, shard_tiles_ in shard_tiles(tiles).items():
            infos.append(
                write_package(
                    out_dir, shard, shard_tiles_,
                    version=version, source=source, attribution=attribution,
                    zoom=zoom, grid_size=grid_size, generated_at=generated_at,
                )
            )
        manifest = build_manifest(
            infos, generation=generation, base_url=base_url, attribution=attribution,
            source=source, generated_at=generated_at,
            source_sha256=source_sha256, tool_commit=tool_commit,
        )
        write_manifest(out_dir / "manifest.json", manifest)
    except BaseException:
        for info in infos:
            (out_dir / info.file_name).unlink(missing_ok=True)
        (out_dir / "manifest.json").unlink(missing_ok=True)
        raise
    return manifest


def add_shard_arguments(parser: argparse.ArgumentParser) -> None:
    """--shard-z10 系の引数(wk-shard-sqlite と共有)。"""
    parser.add_argument("--out-dir", type=Path, help="Output directory for packages + manifest.json")
    parser.add_argument("--generation", type=int, help="manifestGeneration (positive int, monotonically increasing)")
    parser.add_argument("--base-url", help="Base URL where the .sqlite.gz files will be served (https)")
    parser.add_argument("--generated-at", help="ISO8601 UTC timestamp (default: now; pass to make output deterministic)")
    parser.add_argument("--tool-commit", help="Git commit of this tool, recorded in manifest.provenance")
    parser.add_argument("--source-sha256", help="SHA-256 of the source .osm.pbf, recorded in manifest.provenance")


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wk-build-tiles",
        description=(
            "Build category_tiles.sqlite (green space / waterside / "
            "sanctuary bit-flag tiles) from one or more GeoJSON files."
        ),
    )
    parser.add_argument(
        "input",
        nargs="+",
        type=Path,
        help="GeoJSON FeatureCollection file(s), OSM-tagged (see README.md)",
    )
    parser.add_argument(
        "-o",
        "--output",
        type=Path,
        required=False,
        help="Output category_tiles.sqlite path (required unless --shard-z10)",
    )
    parser.add_argument(
        "--shard-z10",
        action="store_true",
        help="Split output into z10 distribution packages + manifest.json instead of a single sqlite file",
    )
    add_shard_arguments(parser)
    parser.add_argument(
        "--shard-range",
        metavar="X0,Y0,X1,Y1",
        help="With --shard-z10: only build packages for z10 shards in this inclusive range",
    )
    parser.add_argument(
        "--version",
        default="1",
        help="meta.version value written to the output file (default: 1)",
    )
    parser.add_argument(
        "--source",
        required=True,
        help=(
            "meta.source value: record the exact Geofabrik extract URL and "
            "download date so the run is reproducible"
        ),
    )
    parser.add_argument(
        "--attribution",
        default=DEFAULT_ATTRIBUTION,
        help="meta.attribution value (default: ODbL/OSM attribution text)",
    )
    parser.add_argument(
        "--zoom",
        type=int,
        default=DEFAULT_ZOOM,
        help=f"Tile zoom level (default: {DEFAULT_ZOOM})",
    )
    parser.add_argument(
        "--grid-size",
        type=int,
        default=DEFAULT_GRID_SIZE,
        help=f"Cells per tile edge (default: {DEFAULT_GRID_SIZE})",
    )
    parser.add_argument(
        "--node-buffer-m",
        type=float,
        default=BufferConfig().node_buffer_m,
        help=(
            "Buffer radius (meters) applied to point features (e.g. shrine "
            "nodes without a mapped precinct polygon). Default: "
            f"{BufferConfig().node_buffer_m}"
        ),
    )
    return parser


def main(argv: list[str] | None = None) -> int:
    parser = build_arg_parser()
    args = parser.parse_args(argv)

    # 引数検査(排他性・必須引数・幾何)は入力読み込み/ラスタライズより前に行う
    # (無駄なI/O・計算の前に早期リターンする、M38b-2最終修正item5)。
    if args.shard_z10:
        if args.output is not None:
            parser.error("--shard-z10 cannot be combined with -o/--output")
        missing = [n for n in ("out_dir", "generation", "base_url") if getattr(args, n) is None]
        if missing:
            parser.error("--shard-z10 requires " + ", ".join("--" + m.replace("_", "-") for m in missing))
        if args.zoom != DISTRIBUTION_ZOOM or args.grid_size != DISTRIBUTION_GRID_SIZE:
            parser.error(
                f"--shard-z10 requires --zoom {DISTRIBUTION_ZOOM} --grid-size {DISTRIBUTION_GRID_SIZE} "
                f"(got --zoom {args.zoom} --grid-size {args.grid_size})"
            )
    elif args.output is None:
        parser.error("-o/--output is required unless --shard-z10 is given")

    shard_range = None
    if args.shard_range is not None:
        if not args.shard_z10:
            parser.error("--shard-range requires --shard-z10")
        try:
            shard_range = parse_shard_range(args.shard_range)
        except ValueError as exc:
            parser.error(f"--shard-range: {exc}")

    features = _load_features(args.input)
    if not features:
        print("warning: no features found in input", file=sys.stderr)

    buffer_config = BufferConfig(node_buffer_m=args.node_buffer_m)
    tiles = build_tiles(
        features,
        zoom=args.zoom,
        grid_size=args.grid_size,
        buffer_config=buffer_config,
        shard_range=shard_range,
    )

    if args.shard_z10:
        manifest = emit_shards(
            tiles, args.out_dir, generation=args.generation, base_url=args.base_url,
            version=args.version, source=args.source, attribution=args.attribution,
            zoom=args.zoom, grid_size=args.grid_size, generated_at=args.generated_at,
            source_sha256=args.source_sha256, tool_commit=args.tool_commit,
        )
        print(f"wrote {len(manifest['packages'])} package(s) + manifest.json to {args.out_dir} "
              f"(generation={args.generation})")
        return 0

    write_sqlite(
        str(args.output),
        tiles,
        version=args.version,
        source=args.source,
        attribution=args.attribution,
        zoom=args.zoom,
        grid_size=args.grid_size,
    )

    print(
        f"wrote {len(tiles)} tile(s) to {args.output} "
        f"(zoom={args.zoom}, grid_size={args.grid_size})"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
