"""``wk-build-japan``: 日本全体の PBF から配信用の manifest まで、再開できる形で作る。"""

from __future__ import annotations

import argparse
import subprocess
import sys
from pathlib import Path

from .japan_batch import DEFAULT_EXTRACT_BATCH_SIZE, BatchConfig, Runner, format_summary, run, subprocess_runner

DEFAULT_BBOX = (122.0, 20.0, 154.0, 46.0)


def _bbox(text: str) -> tuple[float, float, float, float]:
    parts = text.split(",")
    try:
        values = tuple(float(part) for part in parts)
    except ValueError:
        values = ()
    if len(values) != 4:
        raise argparse.ArgumentTypeError(f"expected W,S,E,N (four numbers), got {text!r}")
    return values  # type: ignore[return-value]


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wk-build-japan",
        description="Build every z10 shard of Japan from one OSM PBF in resumable blocks, then assemble release/",
    )
    parser.add_argument("--pbf", type=Path, required=True, help="Japan .osm.pbf")
    parser.add_argument("--work-dir", type=Path, required=True,
                        help="Working directory (resumable; use a new one when settings change)")
    parser.add_argument("--generation", type=int, required=True, help="manifestGeneration (above previous)")
    parser.add_argument("--base-url", required=True, help="Base URL where new .sqlite.gz files will be served (https)")
    parser.add_argument("--generated-at", required=True, help="ISO8601 UTC timestamp (fixed, for deterministic output)")
    parser.add_argument("--source", required=True, help="Provenance text: exact PBF URL and download date")
    parser.add_argument("--pbf-sha256", required=True, help="SHA-256 of --pbf (checked against the real file)")
    parser.add_argument("--previous-manifest", type=Path,
                        help="The manifest.json published last time (byte-identical to the live one)")
    parser.add_argument("--block-size", type=int, default=4, help="Shards per block edge (default: 4)")
    parser.add_argument("--extract-batch-size", type=int, default=DEFAULT_EXTRACT_BATCH_SIZE,
                        help="Blocks per osmium extract run, 1-500 (default: 100; may change on resume)")
    parser.add_argument("--jobs", type=int, default=1, help="Blocks to process in parallel (default: 1)")
    parser.add_argument("--bbox", type=_bbox, default=DEFAULT_BBOX, metavar="W,S,E,N",
                        help="Area to build (default: all of Japan)")
    parser.add_argument("--tool-commit", help="Git commit of this tool, recorded in provenance")
    parser.add_argument("--version", default="1", help="meta.version of each package (default: 1)")
    return parser


def main(argv: list[str] | None = None, runner: Runner = subprocess_runner) -> int:
    args = build_arg_parser().parse_args(argv)
    config = BatchConfig(
        pbf=args.pbf, work_dir=args.work_dir, generation=args.generation, base_url=args.base_url,
        generated_at=args.generated_at, source=args.source, pbf_sha256=args.pbf_sha256,
        previous_manifest=args.previous_manifest, block_size=args.block_size, jobs=args.jobs,
        extract_batch_size=args.extract_batch_size,
        bbox=args.bbox, tool_commit=args.tool_commit, version=args.version,
    )
    try:
        result = run(config, runner)
    except (ValueError, OSError, subprocess.CalledProcessError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    if not result.ok:
        print("failed blocks (fix and run again with the same arguments):", file=sys.stderr)
        for name in result.failed_blocks:
            print(f"  {name}", file=sys.stderr)
        return 1
    print(format_summary(result))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
