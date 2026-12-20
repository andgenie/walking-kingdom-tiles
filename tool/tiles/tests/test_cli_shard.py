"""CLI end-to-end: GeoJSON/既存sqlite -> シャード群 + manifest(既知地点ゴールデン込み)。"""

import json
import sqlite3
from pathlib import Path

import pytest

from wk_category_tiles import cli as cli_module
from wk_category_tiles.cli import emit_shards
from wk_category_tiles.cli import main as build_main
from wk_category_tiles.manifest import validate_manifest
from wk_category_tiles.mercator import cell_index
from wk_category_tiles.package import content_sha256, gunzip_to, verify_package
from wk_category_tiles.shard_cli import main as shard_main
from wk_category_tiles.sharding import parse_shard_range
from wk_category_tiles.sqlite_writer import read_sqlite, write_sqlite

from test_pipeline_golden import CATEGORY_BIT, KNOWN_POINTS  # 既存テストの定義を再利用

FIXTURE = Path(__file__).parent / "fixtures" / "known_points.geojson"
COMMON = ["--generation", "2", "--base-url", "https://example.com/r/",
          "--generated-at", "2026-09-06T00:00:00+00:00", "--source", "fixture"]


def _flags(db: Path, z, x, y):
    c = sqlite3.connect(str(db))
    try:
        row = c.execute("SELECT flags FROM tiles WHERE z=? AND x=? AND y=?", (z, x, y)).fetchone()
        return row[0] if row else None
    finally:
        c.close()


def test_build_tiles_shard_z10_writes_packages_and_manifest(tmp_path):
    out = tmp_path / "out"
    rc = build_main([str(FIXTURE), "--shard-z10", "--out-dir", str(out), *COMMON])
    assert rc == 0
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    validate_manifest(manifest)
    assert manifest["manifestGeneration"] == 2
    gz_files = sorted(p.name for p in out.glob("*.sqlite.gz"))
    assert gz_files == [p["shardId"] + ".sqlite.gz" for p in manifest["packages"]]
    assert not list(out.glob("*.sqlite")), "展開済みsqliteは残さない"
    # 既知地点フィクスチャは渋谷周辺+遠方点: 少なくとも(909,403)を含む
    assert any(p["x"] == 909 and p["y"] == 403 for p in manifest["packages"])


def test_each_package_verifies_and_known_points_resolve(tmp_path):
    out = tmp_path / "out"
    build_main([str(FIXTURE), "--shard-z10", "--out-dir", str(out), *COMMON])
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    unpacked = {}
    for p in manifest["packages"]:
        sqlite_path = tmp_path / (p["shardId"] + ".sqlite")
        gunzip_to(out / (p["shardId"] + ".sqlite.gz"), sqlite_path)
        verify_package(str(sqlite_path), expected_shard=(p["x"], p["y"]))
        unpacked[(p["x"], p["y"])] = sqlite_path
    # 既存の test_pipeline_golden.test_known_point_categories と同じ参照方法
    # (cell_index は (tile_x, tile_y, cell_x, cell_y) を返す。flagsは行優先)
    for name, point in KNOWN_POINTS.items():
        tile_x, tile_y, cell_x, cell_y = cell_index(point["lat"], point["lon"], 14)
        shard = (tile_x >> 4, tile_y >> 4)
        flags = _flags(unpacked[shard], 14, tile_x, tile_y) if shard in unpacked else None
        expected_bits = {CATEGORY_BIT[c] for c in point["expected"]}
        if not expected_bits:
            assert flags is None or flags[cell_y * 128 + cell_x] == 0, name
            continue
        assert flags is not None, name
        byte = flags[cell_y * 128 + cell_x]
        assert {b for b in range(3) if byte & (1 << b)} == expected_bits, name


def test_shard_z10_requires_out_dir_generation_base_url_and_forbids_o(tmp_path):
    with pytest.raises(SystemExit) as e:
        build_main([str(FIXTURE), "--shard-z10", "-o", str(tmp_path / "x.sqlite"), "--source", "s"])
    assert e.value.code == 2


def test_wk_shard_sqlite_reshards_existing_db_using_its_meta(tmp_path):
    src = tmp_path / "category_tiles.sqlite"
    flags = bytes([1]) * (128 * 128)
    write_sqlite(str(src), {(14, 14552, 6451): flags, (14, 14560, 6451): flags},
                 version="2026-08-17", source="orig-source", attribution="orig-attr",
                 zoom=14, grid_size=128)
    out = tmp_path / "out"
    rc = shard_main([str(src), "--out-dir", str(out), "--generation", "1",
                     "--base-url", "https://example.com/r",
                     "--generated-at", "2026-09-06T00:00:00+00:00"])
    assert rc == 0
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    validate_manifest(manifest)
    assert [(p["x"], p["y"]) for p in manifest["packages"]] == [(909, 403), (910, 403)]
    assert manifest["provenance"]["source"] == "orig-source"
    assert manifest["attribution"] == "orig-attr"
    # 展開した各パッケージのmeta.versionは元DBの値を引き継ぐ
    sq = tmp_path / "p.sqlite"
    gunzip_to(out / "tiles_z10_909_403.sqlite.gz", sq)
    assert sqlite3.connect(str(sq)).execute("SELECT version FROM meta").fetchone() == ("2026-08-17",)


def test_shard_z10_rejects_non_distribution_geometry_before_writing(tmp_path):
    out = tmp_path / "out"
    with pytest.raises(SystemExit) as e:
        build_main([str(FIXTURE), "--shard-z10", "--out-dir", str(out),
                    "--zoom", "12", "--grid-size", "64", *COMMON])
    assert e.value.code == 2
    assert not out.exists() or not list(out.iterdir())


def test_wk_shard_sqlite_rejects_non_distribution_geometry(tmp_path):
    src = tmp_path / "category_tiles.sqlite"
    flags = bytes([1]) * (64 * 64)
    write_sqlite(str(src), {(12, 100, 100): flags}, version="1", source="s",
                 attribution="a", zoom=12, grid_size=64)
    out = tmp_path / "out"
    with pytest.raises(SystemExit) as e:
        shard_main([str(src), "--out-dir", str(out), "--generation", "1",
                    "--base-url", "https://example.com/r"])
    assert e.value.code == 2
    assert not out.exists() or not list(out.iterdir())


def test_emit_shards_requires_out_dir_nonexistent_or_empty(tmp_path):
    out = tmp_path / "out"
    out.mkdir()
    (out / "stray.txt").write_text("x", encoding="utf-8")
    flags = bytes([1]) * (128 * 128)
    tiles = {(14, 909 * 16, 403 * 16): flags}
    with pytest.raises(ValueError, match="empty"):
        emit_shards(
            tiles, out, generation=1, base_url="https://example.com/r/",
            version="v", source="s", attribution="a", zoom=14, grid_size=128,
            generated_at="2026-09-06T00:00:00+00:00", source_sha256=None, tool_commit=None,
        )
    assert [p.name for p in out.iterdir()] == ["stray.txt"]


def test_emit_shards_cleans_up_on_manifest_write_failure(tmp_path, monkeypatch):
    out = tmp_path / "out"
    flags = bytes([1]) * (128 * 128)
    tiles = {
        (14, 909 * 16, 403 * 16): flags,
        (14, 910 * 16, 403 * 16): flags,
    }

    def boom(*args, **kwargs):
        raise RuntimeError("manifest boom")

    monkeypatch.setattr(cli_module, "write_manifest", boom)

    with pytest.raises(RuntimeError):
        emit_shards(
            tiles, out, generation=1, base_url="https://example.com/r/",
            version="v", source="s", attribution="a", zoom=14, grid_size=128,
            generated_at="2026-09-06T00:00:00+00:00", source_sha256=None, tool_commit=None,
        )

    assert not list(out.glob("*.sqlite.gz"))
    assert not (out / "manifest.json").exists()


def test_emit_shards_with_no_tiles_writes_empty_manifest(tmp_path):
    out = tmp_path / "out"
    manifest = emit_shards(
        {}, out, generation=1, base_url="https://example.com/r/",
        version="v", source="s", attribution="a", zoom=14, grid_size=128,
        generated_at="2026-09-06T00:00:00+00:00", source_sha256=None, tool_commit=None,
    )
    assert manifest["packages"] == []
    assert (out / "manifest.json").exists()


def test_cli_with_empty_feature_collection_writes_manifest(tmp_path):
    empty = tmp_path / "empty.geojson"
    empty.write_text(json.dumps({"type": "FeatureCollection", "features": []}), encoding="utf-8")
    out = tmp_path / "out"
    rc = build_main([str(empty), "--shard-z10", "--out-dir", str(out), *COMMON])
    assert rc == 0
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["packages"] == []


@pytest.mark.parametrize("omit", ["out_dir", "generation", "base_url"])
def test_shard_z10_missing_one_required_arg_exits_before_load_features(tmp_path, monkeypatch, omit):
    calls = {"n": 0}

    def fake_load_features(*args, **kwargs):
        calls["n"] += 1
        raise AssertionError("_load_features must not be called")

    monkeypatch.setattr(cli_module, "_load_features", fake_load_features)

    flag_args = {
        "out_dir": ["--out-dir", str(tmp_path / "out")],
        "generation": ["--generation", "1"],
        "base_url": ["--base-url", "https://example.com/r/"],
    }
    argv = [str(FIXTURE), "--shard-z10", "--source", "s"]
    for key, value in flag_args.items():
        if key != omit:
            argv += value

    with pytest.raises(SystemExit) as e:
        build_main(argv)
    assert e.value.code == 2
    assert calls["n"] == 0


def test_emit_shards_rejects_non_positive_generation(tmp_path):
    with pytest.raises(ValueError, match="generation"):
        emit_shards(
            {}, tmp_path / "out", generation=0, base_url="https://example.com/r/",
            version="v", source="s", attribution="a", zoom=14, grid_size=128,
            generated_at="2026-09-06T00:00:00+00:00", source_sha256=None, tool_commit=None,
        )


def test_emit_shards_rejects_non_https_base_url(tmp_path):
    with pytest.raises(ValueError, match="https"):
        emit_shards(
            {}, tmp_path / "out", generation=1, base_url="http://example.com/r/",
            version="v", source="s", attribution="a", zoom=14, grid_size=128,
            generated_at="2026-09-06T00:00:00+00:00", source_sha256=None, tool_commit=None,
        )


def test_emit_shards_cleans_up_partial_output_on_mid_run_failure(tmp_path, monkeypatch):
    out = tmp_path / "out"
    flags = bytes([1]) * (128 * 128)
    tiles = {
        (14, 909 * 16, 403 * 16): flags,
        (14, 910 * 16, 403 * 16): flags,
    }

    real_write_package = cli_module.write_package
    calls = {"n": 0}

    def flaky_write_package(*args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 2:
            raise RuntimeError("boom")
        return real_write_package(*args, **kwargs)

    monkeypatch.setattr(cli_module, "write_package", flaky_write_package)

    with pytest.raises(RuntimeError):
        emit_shards(
            tiles, out,
            generation=1, base_url="https://example.com/r/",
            version="v", source="s", attribution="a",
            zoom=14, grid_size=128, generated_at="2026-09-06T00:00:00+00:00",
            source_sha256=None, tool_commit=None,
        )

    assert not list(out.glob("*.sqlite.gz"))
    assert not (out / "manifest.json").exists()


def test_shard_range_limits_packages(tmp_path):
    out = tmp_path / "out"
    rc = build_main([str(FIXTURE), "--shard-z10", "--out-dir", str(out),
                     "--shard-range", "0,0,10,10", *COMMON])
    assert rc == 0
    manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
    assert manifest["packages"] == []
    assert list(out.glob("*.sqlite.gz")) == []


def test_shard_range_requires_shard_z10(tmp_path, capsys):
    with pytest.raises(SystemExit) as e:
        build_main([str(FIXTURE), "-o", str(tmp_path / "a.sqlite"),
                    "--shard-range", "0,0,1,1", "--source", "fixture"])
    assert e.value.code == 2
    assert "--shard-range requires --shard-z10" in capsys.readouterr().err


@pytest.mark.parametrize("bad", ["1,2,3", "a,b,c,d", "5,0,4,0", "0,5,0,4", "0,0,1024,0", "-1,0,0,0",
                                 "1_0,0,1,1", "1_0,0,10,0", "９０９,0,909,0", "+1,0,1,0"])
def test_parse_shard_range_rejects(bad):
    with pytest.raises(ValueError):
        parse_shard_range(bad)


def test_parse_shard_range_accepts():
    assert parse_shard_range("909, 403,910,403") == (909, 403, 910, 403)


def test_parse_shard_range_accepts_surrounding_whitespace():
    assert parse_shard_range(" 909 , 403 , 909 , 403 ") == (909, 403, 909, 403)


def test_shard_manifest_content_sha256_matches_package_contents(tmp_path):
    out_build = tmp_path / "build"
    build_main([str(FIXTURE), "--shard-z10", "--out-dir", str(out_build), *COMMON])

    src = tmp_path / "category_tiles.sqlite"
    flags = bytes([1]) * (128 * 128)
    write_sqlite(str(src), {(14, 14552, 6451): flags, (14, 14560, 6451): flags},
                 version="v", source="s", attribution="a", zoom=14, grid_size=128)
    out_shard = tmp_path / "shard"
    shard_main([str(src), "--out-dir", str(out_shard), "--generation", "1",
                "--base-url", "https://example.com/r/"])

    for out in (out_build, out_shard):
        manifest = json.loads((out / "manifest.json").read_text(encoding="utf-8"))
        assert manifest["packages"]
        for p in manifest["packages"]:
            sq = tmp_path / (out.name + "_" + p["shardId"] + ".sqlite")
            gunzip_to(out / (p["shardId"] + ".sqlite.gz"), sq)
            tiles, _meta = read_sqlite(str(sq))
            assert content_sha256(tiles, zoom=14, grid_size=128) == p["contentSha256"]
