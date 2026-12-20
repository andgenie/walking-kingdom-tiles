"""配信manifest(``manifest.json``)の生成と検証(spec §4 manifestプロトコル)。

- ``manifestGeneration``: manifest文書自体の世代(単調増加の整数)。
  アプリはこれを保持値と比較してダウングレードを防ぐ。
- ``packages[].shardGeneration``: シャード単位の世代。本ツール(M38b)では
  フレッシュな一括生成のため ``manifestGeneration`` と同値。前回manifestとの
  差分で据え置く運用はM38c。
- ``contentSha256``(任意): タイルの中身だけのハッシュ。``label``(任意): 区画の表示名。
- sha256 類(``sha256``・``contentSha256``・``provenance.sourceSha256``)は
  小文字の16進64桁(大文字は受け付けない)。
- ``sha256``/``sizeBytes`` は ``.sqlite.gz`` 本体の値。
"""

from __future__ import annotations

import json
import re
from collections.abc import Sequence
from pathlib import Path

from .package import PackageInfo
from .sharding import SHARD_ZOOM, shard_file_stem

MANIFEST_SCHEMA_VERSION = 1
PIPELINE_DESCRIPTION = (
    "osmium extract -> osmium tags-filter -> osmium export -> wk-build-tiles --shard-z10"
)
_SHA256_RE = re.compile(r"[0-9a-f]{64}")
_MAX_INDEX = (1 << SHARD_ZOOM) - 1


class ManifestValidationError(ValueError):
    """manifestが期待する形式を満たさない。"""


def build_manifest(
    packages: Sequence[PackageInfo],
    *,
    generation: int,
    base_url: str,
    attribution: str,
    source: str,
    generated_at: str,
    source_sha256: str | None = None,
    tool_commit: str | None = None,
) -> dict:
    """パッケージ一覧からmanifestを組み立てる(``(x, y)`` 昇順で決定的)。"""
    base = base_url if base_url.endswith("/") else base_url + "/"
    provenance: dict[str, str] = {"source": source, "pipeline": PIPELINE_DESCRIPTION}
    if source_sha256:
        provenance["sourceSha256"] = source_sha256
    if tool_commit:
        provenance["toolCommit"] = tool_commit
    entries = [
        {
            "shardId": shard_file_stem(p.shard),
            "x": p.shard[0],
            "y": p.shard[1],
            "shardGeneration": generation,
            "sha256": p.sha256,
            "sizeBytes": p.size_bytes,
            "url": base + p.file_name,
            "contentSha256": p.content_sha256,
        }
        for p in sorted(packages, key=lambda p: p.shard)
    ]
    return {
        "schemaVersion": MANIFEST_SCHEMA_VERSION,
        "manifestGeneration": generation,
        "generatedAt": generated_at,
        "attribution": attribution,
        "provenance": provenance,
        "packages": entries,
    }


def write_manifest(path: Path, manifest: dict) -> None:
    """manifestを検証した上で決定的なJSON(末尾改行付き)として書き出す。"""
    validate_manifest(manifest)
    Path(path).write_text(
        json.dumps(manifest, indent=2, ensure_ascii=False, sort_keys=True) + "\n",
        encoding="utf-8",
    )


def _require(cond: bool, message: str) -> None:
    if not cond:
        raise ManifestValidationError(message)


def _is_int(value: object) -> bool:
    """``bool`` は ``int`` のサブクラスだが整数フィールドとしては不正とする。"""
    return isinstance(value, int) and not isinstance(value, bool)


def validate_manifest(manifest: dict) -> None:
    """manifestがspec §4の形式・順序制約を満たすか検証する。

    違反は :class:`ManifestValidationError`。
    """
    _require(isinstance(manifest, dict), "manifest must be an object")
    for key in ("schemaVersion", "manifestGeneration", "generatedAt", "attribution", "provenance", "packages"):
        _require(key in manifest, f"missing required key: {key}")
    _require(
        manifest["schemaVersion"] == MANIFEST_SCHEMA_VERSION,
        f"schemaVersion must be {MANIFEST_SCHEMA_VERSION}",
    )
    _require(
        _is_int(manifest["manifestGeneration"]) and manifest["manifestGeneration"] >= 1,
        "manifestGeneration must be a positive int",
    )
    _require(isinstance(manifest["generatedAt"], str), "generatedAt must be a string")
    _require(isinstance(manifest["attribution"], str), "attribution must be a string")

    provenance = manifest["provenance"]
    _require(isinstance(provenance, dict), "provenance must be an object")
    for key in ("source", "pipeline"):
        _require(
            key in provenance and isinstance(provenance[key], str),
            f"provenance.{key} must be a string",
        )
    if "sourceSha256" in provenance:
        _require(
            isinstance(provenance["sourceSha256"], str) and bool(_SHA256_RE.fullmatch(provenance["sourceSha256"])),
            "provenance.sourceSha256 must be 64 hex chars",
        )

    _require(isinstance(manifest["packages"], list), "packages must be a list")
    seen: set[tuple[int, int]] = set()
    previous: tuple[int, int] | None = None
    for i, p in enumerate(manifest["packages"]):
        _require(isinstance(p, dict), f"packages[{i}] must be an object")
        for key in ("shardId", "x", "y", "shardGeneration", "sha256", "sizeBytes", "url"):
            _require(key in p, f"packages[{i}]: missing key {key}")
        x, y = p["x"], p["y"]
        _require(
            _is_int(x) and _is_int(y) and 0 <= x <= _MAX_INDEX and 0 <= y <= _MAX_INDEX,
            f"packages[{i}]: x/y out of range 0..{_MAX_INDEX}",
        )
        _require(p["shardId"] == shard_file_stem((x, y)), f"packages[{i}]: shardId does not match x/y")
        _require(
            _is_int(p["shardGeneration"]) and p["shardGeneration"] >= 1,
            f"packages[{i}]: shardGeneration must be a positive int",
        )
        _require(
            isinstance(p["sha256"], str) and bool(_SHA256_RE.fullmatch(p["sha256"])),
            f"packages[{i}]: sha256 must be 64 hex chars",
        )
        _require(_is_int(p["sizeBytes"]) and p["sizeBytes"] > 0, f"packages[{i}]: sizeBytes must be > 0")
        _require(isinstance(p["url"], str) and p["url"].startswith("https://"), f"packages[{i}]: url must be https")
        if "contentSha256" in p:
            _require(
                isinstance(p["contentSha256"], str) and bool(_SHA256_RE.fullmatch(p["contentSha256"])),
                f"packages[{i}]: contentSha256 must be 64 hex chars",
            )
        if "label" in p:
            _require(
                isinstance(p["label"], str) and bool(p["label"].strip()),
                f"packages[{i}]: label must be a non-empty string",
            )
        _require((x, y) not in seen, f"packages[{i}]: duplicate shard {(x, y)}")
        _require(previous is None or (x, y) > previous, "packages must be sorted by (x, y)")
        seen.add((x, y))
        previous = (x, y)
