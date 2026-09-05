"""Command-line entry point: GeoJSON -> category_tiles.sqlite.

See README.md for the full pipeline this fits into (Geofabrik download ->
``osmium extract``/``tags-filter`` -> GeoJSON -> this tool).
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .classify import BufferConfig
from .mercator import DEFAULT_GRID_SIZE, DEFAULT_ZOOM
from .rasterize import build_tiles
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
        required=True,
        help="Output category_tiles.sqlite path",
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

    features = _load_features(args.input)
    if not features:
        print("warning: no features found in input", file=sys.stderr)

    buffer_config = BufferConfig(node_buffer_m=args.node_buffer_m)
    tiles = build_tiles(
        features,
        zoom=args.zoom,
        grid_size=args.grid_size,
        buffer_config=buffer_config,
    )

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
