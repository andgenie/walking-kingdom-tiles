"""``wk-assemble-manifest``: ブロックの出力を集約し、前回から変わらない区画を据え置く。"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

from .assemble import assemble_release


def build_arg_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="wk-assemble-manifest",
        description="Assemble block outputs into one distribution manifest, keeping unchanged shards' generation/url",
    )
    parser.add_argument("block_dirs", nargs="+", type=Path, metavar="BLOCK_DIR",
                        help="Block output directories (each with manifest.json)")
    parser.add_argument("--out-dir", type=Path, required=True,
                        help="Empty directory for the new packages + final manifest.json")
    parser.add_argument("--generation", type=int, required=True, help="manifestGeneration (above previous)")
    parser.add_argument("--base-url", required=True, help="Base URL for the new packages (https)")
    parser.add_argument("--previous-manifest", type=Path, help="Previously published manifest.json")
    parser.add_argument("--labels", type=Path, help="JSON object: shardId -> label")
    return parser


def _read_json(path: Path) -> object:
    return json.loads(path.read_text(encoding="utf-8"))


def main(argv: list[str] | None = None) -> int:
    args = build_arg_parser().parse_args(argv)
    try:
        previous = _read_json(args.previous_manifest) if args.previous_manifest else None
        if args.previous_manifest and not isinstance(previous, dict):
            raise ValueError(f"--previous-manifest must be a JSON object: {args.previous_manifest}")
        labels = _read_json(args.labels) if args.labels else None
        if labels is not None and not isinstance(labels, dict):
            raise ValueError("--labels must be a JSON object of shardId -> label")
        manifest = assemble_release(
            args.block_dirs, args.out_dir,
            generation=args.generation, base_url=args.base_url,
            previous=previous, labels=labels,
        )
    except (ValueError, OSError) as e:
        print(f"error: {e}", file=sys.stderr)
        return 1
    new_files = len(list(args.out_dir.glob("*.sqlite.gz")))
    print(f"assembled {len(manifest['packages'])} package(s), {new_files} new file(s) at {args.out_dir}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
