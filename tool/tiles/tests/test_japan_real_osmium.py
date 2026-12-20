"""``wk-build-japan`` を実物の ``osmium`` に通し、分割しない場合と同じ結果になることを確かめる。

人工の小さな OSM データだけを使う(ダウンロードしない)。``osmium`` が無ければ飛ばす。
確かめるのは、コマンドの形(tags-filter / renumber / extract / export)、地物の無い
ブロック、ブロックの継ぎ目をまたぐ地物の一致。
"""

from __future__ import annotations

import hashlib
import json
import shutil
import subprocess

import pytest

from wk_category_tiles import japan_batch
from wk_category_tiles.cli import DEFAULT_ATTRIBUTION, _load_features, emit_shards
from wk_category_tiles.japan_batch import BatchConfig, run, subprocess_runner
from wk_category_tiles.mercator import DEFAULT_GRID_SIZE, DEFAULT_ZOOM, tile_bounds
from wk_category_tiles.rasterize import build_tiles

pytestmark = pytest.mark.skipif(shutil.which("osmium") is None, reason="osmium is not installed")

ROW = 403
SHARDS = (907, 908, 909)  # 907|908 の境をまたぐ公園。909 は地物なし(区画 0 で完了する)
PREFECTURE = "試験県"
GENERATED_AT = "2026-12-20T00:00:00+00:00"
BASE_URL = "https://example.com/tiles/"


def _opl() -> str:
    west, south, _, _ = tile_bounds(10, 908, ROW)
    lines: list[str] = []

    def node(lon: float, lat: float) -> int:
        node_id = len(lines) + 1
        lines.append(f"n{node_id} v1 x{lon:.7f} y{lat:.7f}")
        return node_id

    park = [node(west - 0.05, south + 0.05), node(west + 0.05, south + 0.05),
            node(west + 0.05, south + 0.1), node(west - 0.05, south + 0.1)]
    pref_w, _, _, pref_n = tile_bounds(10, 900, 398)
    _, pref_s, pref_e, _ = tile_bounds(10, 915, 410)
    pref = [node(pref_w, pref_s), node(pref_e, pref_s), node(pref_e, pref_n), node(pref_w, pref_n)]
    ring = lambda ids: ",".join(f"n{i}" for i in [*ids, ids[0]])  # noqa: E731
    ways = [
        f"w1 v1 Tleisure=park N{ring(park)}",
        f"w2 v1 Tboundary=administrative N{ring(pref)}",
    ]
    relation = (f"r1 v1 Ttype=boundary,boundary=administrative,admin_level=4,name={PREFECTURE} "
                "Mw2@outer")
    return "\n".join([*lines, *ways, relation]) + "\n"


def _content_hashes(manifest: dict) -> dict[tuple[int, int], str]:
    return {(p["x"], p["y"]): p["contentSha256"] for p in manifest["packages"]}


def _unsplit_reference(pbf, work) -> dict:
    """同じデータを分割せずに tags-filter → export → build_tiles → emit_shards した manifest。"""
    work.mkdir()
    filtered, geojson = work / "filtered.osm.pbf", work / "all.geojson"
    subprocess.run(["osmium", "tags-filter", str(pbf), *japan_batch.TAGS_FILTER_EXPRESSIONS,
                    "-o", str(filtered), "--overwrite"], check=True)
    subprocess.run(["osmium", "export", str(filtered), "-o", str(geojson), "--overwrite"], check=True)
    tiles = build_tiles(
        _load_features([geojson]), zoom=DEFAULT_ZOOM, grid_size=DEFAULT_GRID_SIZE,
        shard_range=(SHARDS[0], ROW, SHARDS[-1], ROW),
    )
    return emit_shards(
        tiles, work / "out", generation=1, base_url=BASE_URL, version="1", source="reference",
        attribution=DEFAULT_ATTRIBUTION, zoom=DEFAULT_ZOOM, grid_size=DEFAULT_GRID_SIZE,
        generated_at=GENERATED_AT, source_sha256=None, tool_commit=None,
    )


def test_real_osmium_matches_unsplit_build(tmp_path):
    opl = tmp_path / "in.opl"
    opl.write_text(_opl(), encoding="utf-8")
    pbf = tmp_path / "in.osm.pbf"
    subprocess.run(["osmium", "cat", str(opl), "-o", str(pbf), "--overwrite"], check=True)

    west, _, _, north = tile_bounds(10, SHARDS[0], ROW)
    _, south, east, _ = tile_bounds(10, SHARDS[-1], ROW)
    eps = 1e-4
    config = BatchConfig(
        pbf=pbf, work_dir=tmp_path / "work", generation=1, base_url=BASE_URL,
        generated_at=GENERATED_AT, source="synthetic", pbf_sha256=hashlib.sha256(pbf.read_bytes()).hexdigest(),
        block_size=1, bbox=(west + eps, south + eps, east - eps, north - eps), extract_batch_size=2,
    )
    result = run(config, subprocess_runner)

    # (a) 完走する(3ブロック。extract は束の大きさ 2 で 2 回)
    assert result.ok and result.failed_blocks == []
    work = config.work_dir
    assert (work / "renumbered.osm.pbf").is_file()
    # (c) 地物の無いブロックは区画 0 で完了する
    assert (work / "blocks" / "block_909_403" / ".done").read_text() == "0"
    assert result.empty_block_count == 1
    # 継ぎ目をまたぐ公園は、両側の区画に入る
    assert sorted(_content_hashes(result.manifest)) == [(907, ROW), (908, ROW)]
    # (b) 分割しない場合と、区画ごとの中身のハッシュが一致する
    reference = _unsplit_reference(pbf, tmp_path / "reference")
    assert _content_hashes(result.manifest) == _content_hashes(reference)
    # 都道府県の呼び名
    assert {p["label"] for p in result.manifest["packages"]} == {PREFECTURE}
    labels = json.loads((work / "labels.json").read_text(encoding="utf-8"))
    assert set(labels.values()) == {PREFECTURE}
