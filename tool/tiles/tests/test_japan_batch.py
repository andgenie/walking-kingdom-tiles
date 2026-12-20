"""wk-build-japan(全国バッチ)のテスト。osmium は偽の runner に差し替え、実物は呼ばない。"""

from __future__ import annotations

import json
import re
import shlex
from pathlib import Path

import pytest

from wk_category_tiles import japan_batch
from wk_category_tiles.japan_batch import (
    Block,
    BatchConfig,
    TAGS_FILTER_EXPRESSIONS,
    _validate_arguments,
    build_extract_config,
    check_run_record,
    extract_bbox,
    plan_blocks,
)
from wk_category_tiles.mercator import lat_lon_to_tile, tile_bounds
from wk_category_tiles.sharding import SHARD_ZOOM

README = Path(__file__).parents[1] / "README.md"


def _shards_of(bbox):
    west, south, east, north = bbox
    x0, y0 = lat_lon_to_tile(north, west, SHARD_ZOOM)
    x1, y1 = lat_lon_to_tile(south, east, SHARD_ZOOM)
    return {(x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1)}


# --- plan_blocks / extract_bbox --------------------------------------------


def test_plan_blocks_aligns_to_shard_grid_and_covers_bbox():
    bbox = (139.0, 35.0, 140.5, 36.2)
    blocks = plan_blocks(bbox, 4)
    covered: dict = {}
    for block in blocks:
        x0, y0, x1, y1 = block.shard_range
        assert x1 - x0 + 1 <= 4 and y1 - y0 + 1 <= 4
        assert block.name == f"block_{block.bx}_{block.by}"
        for x in range(x0, x1 + 1):
            for y in range(y0, y1 + 1):
                assert (x, y) not in covered, "区画が2つのブロックに入っている"
                covered[(x, y)] = block.name
    assert set(covered) == _shards_of(bbox)
    # (by, bx) 順
    keys = [(b.by, b.bx) for b in blocks]
    assert keys == sorted(keys)


def test_plan_blocks_single_shard_bbox():
    x, y = 909, 403
    w, s, e, n = tile_bounds(10, x, y)
    blocks = plan_blocks(((w + e) / 2, (s + n) / 2, (w + e) / 2 + 1e-4, (s + n) / 2 + 1e-4), 4)
    assert [b.shard_range for b in blocks] == [(909, 403, 909, 403)]


def test_plan_blocks_rejects_bad_arguments():
    with pytest.raises(ValueError):
        plan_blocks((139.0, 35.0, 140.0, 36.0), 0)
    with pytest.raises(ValueError):
        plan_blocks((140.0, 35.0, 139.0, 36.0), 4)
    with pytest.raises(ValueError):
        plan_blocks((139.0, 36.0, 140.0, 35.0), 4)


def test_extract_bbox_adds_one_shard_margin_and_clamps():
    block = Block(bx=227, by=100, shard_range=(908, 400, 911, 403))
    west, south, east, north = extract_bbox(block)
    assert west == tile_bounds(10, 907, 0)[0]
    assert east == tile_bounds(10, 912, 0)[2]
    assert north == tile_bounds(10, 0, 399)[3]
    assert south == tile_bounds(10, 0, 404)[1]
    # マージンを変えられる
    assert extract_bbox(block, margin_shards=0)[0] == tile_bounds(10, 908, 0)[0]
    # 0..1023 で切る
    edge = Block(bx=0, by=0, shard_range=(0, 0, 3, 3))
    w, _, _, n = extract_bbox(edge)
    assert w == tile_bounds(10, 0, 0)[0] and n == tile_bounds(10, 0, 0)[3]
    last = Block(bx=255, by=255, shard_range=(1020, 1020, 1023, 1023))
    _, s, e, _ = extract_bbox(last)
    assert e == tile_bounds(10, 1023, 0)[2] and s == tile_bounds(10, 0, 1023)[1]


def test_build_extract_config_lists_each_block_with_bbox(tmp_path):
    blocks = [Block(1, 2, (4, 8, 7, 11)), Block(2, 2, (8, 8, 9, 9))]
    config = build_extract_config(blocks, tmp_path / "blocks")
    assert config["directory"] == str(tmp_path / "blocks")
    assert [e["output"] for e in config["extracts"]] == [
        "block_1_2/extract.osm.pbf", "block_2_2/extract.osm.pbf",
    ]
    assert config["extracts"][0]["bbox"] == list(extract_bbox(blocks[0]))
    json.dumps(config)  # JSON にできる


# --- タグの式 --------------------------------------------------------------


def _readme_tags_filter_expressions() -> list[str]:
    text = README.read_text(encoding="utf-8")
    section = text.split("### 3. カテゴリタグのみ抽出", 1)[1]
    block = re.search(r"```bash\n(.*?)```", section, re.S).group(1)
    tokens = shlex.split(block.replace("\\\n", " "))
    assert tokens[:2] == ["osmium", "tags-filter"]
    assert "-o" in tokens
    return tokens[3: tokens.index("-o")]


def test_tags_filter_expression_matches_readme():
    assert list(TAGS_FILTER_EXPRESSIONS) == _readme_tags_filter_expressions()


# --- run.json --------------------------------------------------------------


def test_check_run_record_writes_then_accepts_same_and_rejects_different(tmp_path):
    path = tmp_path / "run.json"
    record = {"generation": 3, "bbox": [1.0, 2.0, 3.0, 4.0], "tool_commit": None}
    check_run_record(path, record)
    assert json.loads(path.read_text(encoding="utf-8")) == record
    before = path.read_bytes()
    check_run_record(path, dict(record))  # 同じなら通る
    with pytest.raises(ValueError, match="generation"):
        check_run_record(path, {**record, "generation": 4})
    with pytest.raises(ValueError, match="work-dir"):
        check_run_record(path, {**record, "bbox": [1.0, 2.0, 3.0, 5.0]})
    assert path.read_bytes() == before


def test_check_run_record_without_write_does_not_create_file(tmp_path):
    path = tmp_path / "run.json"
    check_run_record(path, {"a": 1}, write=False)
    assert not path.exists()


def test_plan_blocks_default_bbox_is_552_blocks_8280_shards():
    blocks = plan_blocks(BatchConfig.__dataclass_fields__["bbox"].default, 4)
    assert len(blocks) == 552
    shards = []
    for block in blocks:
        x0, y0, x1, y1 = block.shard_range
        shards.extend((x, y) for x in range(x0, x1 + 1) for y in range(y0, y1 + 1))
    assert len(shards) == 8280
    assert len(set(shards)) == 8280


@pytest.mark.parametrize("base_url", [
    "https://:443/", "https://h:99999/", "https://h/x?", "https://h/#", "https://h/a b/",
])
def test_base_url_rejects_empty_host_bad_port_and_bare_query(tmp_path, base_url):
    config = BatchConfig(
        pbf=tmp_path / "a.pbf", work_dir=tmp_path / "w", generation=1, base_url=base_url,
        generated_at="2026-12-20T00:00:00+00:00", source="s", pbf_sha256="0" * 64,
    )
    with pytest.raises(ValueError, match="base_url"):
        _validate_arguments(config)


def test_base_url_accepts_release_download_url(tmp_path):
    config = BatchConfig(
        pbf=tmp_path / "a.pbf", work_dir=tmp_path / "w", generation=1,
        base_url="https://github.com/andgenie/walking-kingdom-tiles/releases/download/tiles-v20261220/",
        generated_at="2026-12-20T00:00:00+00:00", source="s", pbf_sha256="0" * 64,
    )
    assert _validate_arguments(config) is None
