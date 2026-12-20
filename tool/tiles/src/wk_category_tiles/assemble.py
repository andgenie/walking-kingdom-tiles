"""ブロックごとの出力を1つの配信用 manifest にまとめる(M42 計画1)。

全国分のタイルはブロック(z10 区画の範囲)ごとに ``wk-build-tiles --shard-range`` で
作る。ここではそれらを集約し、前回の配信から中身(``contentSha256``)が変わらない
区画は ``shardGeneration``・``url``・``sha256``・``sizeBytes`` を前回のまま据え置く
(端末が取り直さずに済む)。``out_dir`` には今回新しく上げる ``.sqlite.gz`` だけを置く。
"""

from __future__ import annotations

import hashlib
import json
import shutil
import urllib.parse
from collections.abc import Mapping, Sequence
from pathlib import Path

from .manifest import validate_manifest, write_manifest

#: ブロックの ``out/manifest.json`` に japan_batch が書く仮の URL のホスト。公開物には入れない。
PLACEHOLDER_HOST = "invalid.example"

_SHARED_KEYS = ("attribution", "generatedAt", "provenance")
_CHUNK = 1 << 20


def _file_sha256(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as f:
        while chunk := f.read(_CHUNK):
            h.update(chunk)
    return h.hexdigest()


def _read_block(block_dir: Path) -> dict:
    path = block_dir / "manifest.json"
    if not path.is_file():
        raise ValueError(f"block has no manifest.json: {block_dir}")
    manifest = json.loads(path.read_text(encoding="utf-8"))
    validate_manifest(manifest)
    for p in manifest["packages"]:
        if "contentSha256" not in p:
            raise ValueError(f"block package has no contentSha256: {block_dir} ({p['shardId']})")
    return manifest


def check_base_url(base_url: str) -> None:
    """配信の base URL を検査する(``ValueError``)。

    https で、ホストが空でなく、ポートが正しく、``?``・``#``・空白・制御文字を含まないこと。
    """
    message = f"base_url must be a clean https URL with a host, got {base_url!r}"
    if any(ch in "?#" or ch.isspace() or not ch.isprintable() for ch in base_url):
        raise ValueError(message)
    try:
        parts = urllib.parse.urlsplit(base_url)
        _ = parts.port
    except ValueError as e:
        raise ValueError(message) from e
    if parts.scheme != "https" or not parts.hostname:
        raise ValueError(message)


def _check_no_placeholder_url(package: dict, where: str) -> None:
    host = urllib.parse.urlsplit(package["url"]).hostname
    if host == PLACEHOLDER_HOST:
        raise ValueError(
            f"{where} {package['shardId']} has the placeholder url {package['url']!r} ({PLACEHOLDER_HOST})"
        )


def check_previous_manifest(previous: dict, *, generation: int) -> None:
    """前回の manifest が妥当で、``generation`` がそれより新しいことを検査する(``ValueError``)。"""
    validate_manifest(previous)
    if generation <= previous["manifestGeneration"]:
        raise ValueError(
            f"generation {generation} must be above previous manifestGeneration "
            f"{previous['manifestGeneration']}"
        )
    for p in previous["packages"]:
        _check_no_placeholder_url(p, "previous shard")
        if p["shardGeneration"] > previous["manifestGeneration"]:
            raise ValueError(
                f"previous shard {p['shardId']} has shardGeneration {p['shardGeneration']} "
                f"above manifestGeneration {previous['manifestGeneration']}"
            )


def _check_arguments(
    out_dir: Path, generation: int, base_url: str, previous: dict | None
) -> None:
    if generation < 1:
        raise ValueError(f"generation must be >= 1, got {generation}")
    check_base_url(base_url)
    if previous is not None:
        check_previous_manifest(previous, generation=generation)
    if out_dir.exists() and any(out_dir.iterdir()):
        raise ValueError(f"out-dir must be empty: {out_dir}")


def _collect_blocks(block_dirs: Sequence[Path]) -> tuple[dict, list[tuple[Path, dict]]]:
    """共通のメタ情報と、(区画の出どころのブロック, package項目) の一覧を返す。"""
    if not block_dirs:
        raise ValueError("at least one block dir is required")
    blocks = [(Path(d), _read_block(Path(d))) for d in block_dirs]
    non_empty = [(d, m) for d, m in blocks if m["packages"]]
    reference_dir, reference = blocks[0]
    for block_dir, manifest in blocks[1:]:
        for key in _SHARED_KEYS:
            if manifest[key] != reference[key]:
                raise ValueError(
                    f"blocks disagree on {key}: {reference_dir} vs {block_dir}"
                )
    shared = {key: reference[key] for key in _SHARED_KEYS}
    owner: dict[tuple[int, int], Path] = {}
    entries: list[tuple[Path, dict]] = []
    for block_dir, manifest in non_empty:
        for p in manifest["packages"]:
            key = (p["x"], p["y"])
            if key in owner:
                raise ValueError(
                    f"shard {p['shardId']} is in both {owner[key]} and {block_dir}"
                )
            owner[key] = block_dir
            entries.append((block_dir, p))
    return shared, entries


def _is_unchanged(entry: dict, prev: dict | None) -> bool:
    if prev is None:
        return False
    current, before = entry.get("contentSha256"), prev.get("contentSha256")
    return current is not None and current == before


def _kept_entry(prev: dict) -> dict:
    return {
        key: prev[key]
        for key in ("shardId", "x", "y", "shardGeneration", "sha256", "sizeBytes", "url", "contentSha256")
    }


def _copy_package(block_dir: Path, entry: dict, out_dir: Path, written: list[Path]) -> None:
    name = entry["shardId"] + ".sqlite.gz"
    src, dst = block_dir / name, out_dir / name
    if not src.is_file():
        raise ValueError(f"package file missing: {src}")
    written.append(dst)
    shutil.copyfile(src, dst)
    if _file_sha256(dst) != entry["sha256"] or dst.stat().st_size != entry["sizeBytes"]:
        raise ValueError(f"package does not match its manifest entry (sha256/size): {src}")


def assemble_release(
    block_dirs: Sequence[Path],
    out_dir: Path,
    *,
    generation: int,
    base_url: str,
    previous: dict | None = None,
    labels: Mapping[str, str] | None = None,
) -> dict:
    """ブロックの出力を集約して最終の manifest を ``out_dir`` に書き、返す。

    ``previous`` と ``contentSha256`` が等しい区画は前回の項目を据え置いて
    ファイルをコピーしない。それ以外は ``generation`` と ``base_url`` で新しくし、
    ``.sqlite.gz`` をコピーする。失敗したら ``out_dir`` に書いたものを消す。
    """
    out_dir = Path(out_dir)
    _check_arguments(out_dir, generation, base_url, previous)
    base = base_url if base_url.endswith("/") else base_url + "/"
    shared, found = _collect_blocks(block_dirs)
    prev_by_key = {(p["x"], p["y"]): p for p in (previous or {}).get("packages", [])}
    labels = labels or {}

    created = not out_dir.exists()
    out_dir.mkdir(parents=True, exist_ok=True)
    written: list[Path] = []
    try:
        packages = []
        for block_dir, entry in sorted(found, key=lambda e: (e[1]["x"], e[1]["y"])):
            prev = prev_by_key.get((entry["x"], entry["y"]))
            if _is_unchanged(entry, prev):
                new = _kept_entry(prev)
            else:
                _copy_package(block_dir, entry, out_dir, written)
                new = {
                    **{k: entry[k] for k in ("shardId", "x", "y", "sha256", "sizeBytes", "contentSha256")},
                    "shardGeneration": generation,
                    "url": base + entry["shardId"] + ".sqlite.gz",
                }
            if entry["shardId"] in labels:
                new["label"] = labels[entry["shardId"]]
            packages.append(new)
        manifest = {
            "schemaVersion": 1,
            "manifestGeneration": generation,
            **shared,
            "packages": packages,
        }
        for package in packages:
            _check_no_placeholder_url(package, "release shard")
        manifest_path = out_dir / "manifest.json"
        written.append(manifest_path)
        write_manifest(manifest_path, manifest)
    except BaseException:
        for path in written:
            path.unlink(missing_ok=True)
        if created:
            try:
                out_dir.rmdir()
            except OSError:
                pass
        raise
    return manifest
