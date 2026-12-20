"""wk-assemble-manifest: ブロックの集約と、中身が変わらない区画の世代・URLの据え置き。"""

import json
import shutil
from pathlib import Path

import pytest

from wk_category_tiles import assemble as assemble_module
from wk_category_tiles.assemble import assemble_release, check_base_url, check_previous_manifest
from wk_category_tiles.assemble_cli import main as assemble_main
from wk_category_tiles.cli import main as build_main
from wk_category_tiles.manifest import validate_manifest

BASE_A = "https://example.com/a/"
BASE_B = "https://example.com/b/"
# 緯度 35.67 の z10 区画 x: 908=139.34, 909=139.694, 910=140.05, 911=140.4(y は全て 403)
LON = {908: 139.34, 909: 139.694, 910: 140.05, 911: 140.4}


def _park(lon: float, size: float = 0.004) -> dict:
    lat = 35.67
    ring = [[lon, lat], [lon + size, lat], [lon + size, lat + size], [lon, lat + size], [lon, lat]]
    return {"type": "Feature", "tags": {"leisure": "park"},
            "geometry": {"type": "Polygon", "coordinates": [ring]}}


def make_block(tmp_path: Path, name: str, shards: dict[int, float], *, x_range=None,
               source="src-1", generated_at="2026-12-01T00:00:00+00:00",
               attribution="attr") -> Path:
    """shards: z10 の x -> 公園の大きさ。ブロックの出力ディレクトリを返す。"""
    xs = sorted(shards)
    x0, x1 = x_range or (xs[0], xs[-1])
    geo = tmp_path / f"{name}.geojson"
    geo.write_text(json.dumps({"type": "FeatureCollection",
                               "features": [_park(LON[x], s) for x, s in shards.items()]}),
                   encoding="utf-8")
    out = tmp_path / f"block_{name}"
    rc = build_main([str(geo), "--shard-z10", "--out-dir", str(out), "--shard-range", f"{x0},403,{x1},403",
                     "--generation", "1", "--base-url", "https://tmp.invalid/",
                     "--generated-at", generated_at, "--source", source, "--attribution", attribution])
    assert rc == 0
    return out


def read_manifest(d: Path) -> dict:
    return json.loads((d / "manifest.json").read_text(encoding="utf-8"))


def gz_names(d: Path) -> list[str]:
    return sorted(p.name for p in d.glob("*.sqlite.gz"))


def test_assemble_merges_blocks_sorted_and_copies_packages(tmp_path):
    b1 = make_block(tmp_path, "b1", {910: 0.004, 911: 0.004})
    b2 = make_block(tmp_path, "b2", {908: 0.004, 909: 0.004})
    out = tmp_path / "out"
    manifest = assemble_release([b1, b2], out, generation=1, base_url=BASE_A)
    validate_manifest(manifest)
    assert [p["x"] for p in manifest["packages"]] == [908, 909, 910, 911]
    assert gz_names(out) == [p["shardId"] + ".sqlite.gz" for p in manifest["packages"]]
    assert read_manifest(out) == manifest
    assert all(p["shardGeneration"] == 1 and p["url"].startswith(BASE_A) for p in manifest["packages"])


def test_assemble_keeps_generation_and_url_for_unchanged_content(tmp_path):
    shards = {908: 0.004, 909: 0.004}
    first = assemble_release([make_block(tmp_path, "r1", shards)], tmp_path / "out1",
                             generation=1, base_url=BASE_A)
    block2 = make_block(tmp_path, "r2", shards, source="src-2", generated_at="2026-12-20T00:00:00+00:00",
                        attribution="attr2")
    out2 = tmp_path / "out2"
    second = assemble_release([block2], out2, generation=2, base_url=BASE_B, previous=first)
    assert second["manifestGeneration"] == 2
    assert second["attribution"] == "attr2"
    assert {p["x"] for p in first["packages"]} == {908, 909}
    assert {p["x"] for p in second["packages"]} == {908, 909}
    assert len(second["packages"]) == len(first["packages"]) == 2
    block2_manifest = read_manifest(block2)
    assert second["generatedAt"] == block2_manifest["generatedAt"]
    assert second["provenance"] == block2_manifest["provenance"]
    for new, old in zip(second["packages"], first["packages"], strict=True):
        assert new["contentSha256"] == old["contentSha256"]
        assert new["shardGeneration"] == 1
        assert new["url"] == old["url"] and new["url"].startswith(BASE_A)
        assert new["sha256"] == old["sha256"] and new["sizeBytes"] == old["sizeBytes"]
    assert gz_names(out2) == []


def test_assemble_bumps_changed_and_new_shards(tmp_path):
    first = assemble_release([make_block(tmp_path, "r1", {908: 0.004, 909: 0.004})], tmp_path / "out1",
                             generation=1, base_url=BASE_A)
    block2 = make_block(tmp_path, "r2", {908: 0.004, 909: 0.006, 910: 0.004})
    out2 = tmp_path / "out2"
    second = assemble_release([block2], out2, generation=2, base_url=BASE_B, previous=first)
    by_x = {p["x"]: p for p in second["packages"]}
    assert by_x[908]["shardGeneration"] == 1 and by_x[908]["url"].startswith(BASE_A)
    for x in (909, 910):
        assert by_x[x]["shardGeneration"] == 2
        assert by_x[x]["url"] == BASE_B + f"tiles_z10_{x}_403.sqlite.gz"
    assert gz_names(out2) == ["tiles_z10_909_403.sqlite.gz", "tiles_z10_910_403.sqlite.gz"]


def test_assemble_treats_previous_without_content_hash_as_changed(tmp_path):
    shards = {908: 0.004}
    first = assemble_release([make_block(tmp_path, "r1", shards)], tmp_path / "out1",
                             generation=1, base_url=BASE_A)
    for p in first["packages"]:
        del p["contentSha256"]
    out2 = tmp_path / "out2"
    second = assemble_release([make_block(tmp_path, "r2", shards)], out2, generation=2,
                              base_url=BASE_B, previous=first)
    assert [p["shardGeneration"] for p in second["packages"]] == [2]
    assert gz_names(out2) == ["tiles_z10_908_403.sqlite.gz"]


def test_assemble_drops_shards_missing_from_new_run(tmp_path):
    first = assemble_release([make_block(tmp_path, "r1", {908: 0.004, 909: 0.004})], tmp_path / "out1",
                             generation=1, base_url=BASE_A)
    second = assemble_release([make_block(tmp_path, "r2", {909: 0.004})], tmp_path / "out2",
                              generation=2, base_url=BASE_B, previous=first)
    assert [p["x"] for p in second["packages"]] == [909]


def test_assemble_rejects_generation_not_above_previous(tmp_path):
    block = make_block(tmp_path, "r1", {908: 0.004})
    first = assemble_release([block], tmp_path / "out1", generation=3, base_url=BASE_A)
    for i, gen in enumerate((3, 2)):
        with pytest.raises(ValueError, match="generation"):
            assemble_release([block], tmp_path / f"out_bad{i}", generation=gen, base_url=BASE_B,
                             previous=first)


@pytest.mark.parametrize("generation,base_url", [
    (0, BASE_A), (1, "http://example.com/"), (1, "https:///r/"),
    (1, "https://e.com/r?x=1"), (1, "https://e.com/r#x"),
])
def test_assemble_rejects_bad_generation_or_base_url(tmp_path, generation, base_url):
    block = make_block(tmp_path, "r1", {908: 0.004})
    with pytest.raises(ValueError):
        assemble_release([block], tmp_path / "out", generation=generation, base_url=base_url)


def test_assemble_rejects_non_empty_out_dir(tmp_path):
    block = make_block(tmp_path, "r1", {908: 0.004})
    out = tmp_path / "out"
    out.mkdir()
    (out / "stray").write_text("x")
    with pytest.raises(ValueError, match="empty"):
        assemble_release([block], out, generation=1, base_url=BASE_A)
    assert (out / "stray").exists()


def test_assemble_rejects_duplicate_shard_across_blocks(tmp_path):
    b1 = make_block(tmp_path, "b1", {908: 0.004, 909: 0.004})
    b2 = make_block(tmp_path, "b2", {909: 0.004, 910: 0.004})
    with pytest.raises(ValueError, match="tiles_z10_909_403"):
        assemble_release([b1, b2], tmp_path / "out", generation=1, base_url=BASE_A)


@pytest.mark.parametrize("changes", [{"source": "other"}, {"generated_at": "2026-12-02T00:00:00+00:00"},
                                     {"attribution": "other"}])
def test_assemble_rejects_mismatched_provenance_or_generated_at(tmp_path, changes):
    b1 = make_block(tmp_path, "b1", {908: 0.004})
    b2 = make_block(tmp_path, "b2", {909: 0.004}, **changes)
    with pytest.raises(ValueError, match="disagree"):
        assemble_release([b1, b2], tmp_path / "out", generation=1, base_url=BASE_A)


def test_assemble_applies_labels_and_omits_missing(tmp_path):
    shards = {908: 0.004, 909: 0.004}
    first = assemble_release([make_block(tmp_path, "r1", shards)], tmp_path / "out1",
                             generation=1, base_url=BASE_A, labels={"tiles_z10_908_403": "old"})
    out2 = tmp_path / "out2"
    second = assemble_release([make_block(tmp_path, "r2", shards)], out2, generation=2, base_url=BASE_B,
                              previous=first, labels={"tiles_z10_909_403": "新しい名前"})
    by_x = {p["x"]: p for p in second["packages"]}
    assert "label" not in by_x[908]            # 据え置いた区画でも今回の labels に無ければ持たない
    assert by_x[909]["label"] == "新しい名前"
    assert by_x[909]["shardGeneration"] == 1   # label だけでは世代を上げない
    validate_manifest(read_manifest(out2))


def test_assemble_skips_empty_blocks_and_all_empty_yields_zero_packages(tmp_path):
    full = make_block(tmp_path, "full", {908: 0.004})
    empty = make_block(tmp_path, "empty", {908: 0.004}, x_range=(911, 911))
    assert read_manifest(empty)["packages"] == []
    manifest = assemble_release([empty, full], tmp_path / "out1", generation=1, base_url=BASE_A)
    assert [p["x"] for p in manifest["packages"]] == [908]

    out2 = tmp_path / "out2"
    only_empty = assemble_release([empty], out2, generation=1, base_url=BASE_A)
    assert only_empty["packages"] == []
    assert gz_names(out2) == []
    validate_manifest(read_manifest(out2))


def test_assemble_rejects_no_blocks_and_block_without_manifest(tmp_path):
    with pytest.raises(ValueError):
        assemble_release([], tmp_path / "out1", generation=1, base_url=BASE_A)
    bare = tmp_path / "bare"
    bare.mkdir()
    with pytest.raises(ValueError, match="bare"):
        assemble_release([bare], tmp_path / "out2", generation=1, base_url=BASE_A)


def test_assemble_failure_on_corrupt_package_leaves_out_dir_clean(tmp_path):
    good = make_block(tmp_path, "good", {908: 0.004})
    bad = make_block(tmp_path, "bad", {909: 0.004})
    gz = bad / "tiles_z10_909_403.sqlite.gz"
    data = bytearray(gz.read_bytes())
    data[-1] ^= 0xFF  # 大きさは同じで1バイトだけ違う
    gz.write_bytes(bytes(data))
    out = tmp_path / "out"
    with pytest.raises(ValueError, match="sha256"):
        assemble_release([good, bad], out, generation=1, base_url=BASE_A)
    assert not out.exists() or list(out.iterdir()) == []


def test_assemble_failure_on_manifest_size_mismatch_leaves_out_dir_clean(tmp_path):
    good = make_block(tmp_path, "good", {908: 0.004})
    bad = make_block(tmp_path, "bad", {909: 0.004})
    mpath = bad / "manifest.json"
    m = read_manifest(bad)
    m["packages"][0]["sizeBytes"] += 1
    mpath.write_text(json.dumps(m), encoding="utf-8")
    out = tmp_path / "out"
    with pytest.raises(ValueError, match="size"):
        assemble_release([good, bad], out, generation=1, base_url=BASE_A)
    assert not out.exists() or list(out.iterdir()) == []


def test_assemble_rejects_mismatched_meta_in_empty_block(tmp_path):
    full = make_block(tmp_path, "full", {908: 0.004})
    empty = make_block(tmp_path, "empty", {908: 0.004}, x_range=(911, 911), source="other")
    assert read_manifest(empty)["packages"] == []
    with pytest.raises(ValueError, match="disagree"):
        assemble_release([full, empty], tmp_path / "out", generation=1, base_url=BASE_A)


def test_assemble_rejects_empty_blocks_with_different_generated_at(tmp_path):
    e1 = make_block(tmp_path, "e1", {908: 0.004}, x_range=(910, 910))
    e2 = make_block(tmp_path, "e2", {908: 0.004}, x_range=(911, 911),
                    generated_at="2026-12-02T00:00:00+00:00")
    with pytest.raises(ValueError, match="disagree"):
        assemble_release([e1, e2], tmp_path / "out", generation=1, base_url=BASE_A)


@pytest.mark.parametrize("fresh_out_dir", [True, False])
def test_assemble_cleans_partial_copy_on_oserror(tmp_path, monkeypatch, fresh_out_dir):
    block = make_block(tmp_path, "b", {908: 0.004})
    out = tmp_path / "out"
    if not fresh_out_dir:
        out.mkdir()

    def failing_copy(src, dst, *a, **k):
        Path(dst).write_bytes(b"partial")
        raise OSError("disk full")

    monkeypatch.setattr(assemble_module.shutil, "copyfile", failing_copy)
    with pytest.raises(OSError):
        assemble_release([block], out, generation=1, base_url=BASE_A)
    if fresh_out_dir:
        assert not out.exists()
    else:
        assert out.is_dir() and list(out.iterdir()) == []


def test_assemble_appends_slash_to_base_url(tmp_path):
    block = make_block(tmp_path, "b", {908: 0.004})
    manifest = assemble_release([block], tmp_path / "out", generation=1,
                                base_url="https://example.com/a")
    assert [p["url"] for p in manifest["packages"]] == ["https://example.com/a/tiles_z10_908_403.sqlite.gz"]


def test_assemble_rejects_previous_with_shard_generation_above_manifest(tmp_path):
    shards = {908: 0.004, 909: 0.004}
    first = assemble_release([make_block(tmp_path, "r1", shards)], tmp_path / "out1",
                             generation=1, base_url=BASE_A)
    first["packages"][1]["shardGeneration"] = 5
    with pytest.raises(ValueError, match="tiles_z10_909_403"):
        assemble_release([make_block(tmp_path, "r2", shards)], tmp_path / "out2",
                         generation=2, base_url=BASE_B, previous=first)


def test_assemble_rejects_block_without_content_hash(tmp_path):
    block = make_block(tmp_path, "b", {908: 0.004})
    m = read_manifest(block)
    del m["packages"][0]["contentSha256"]
    (block / "manifest.json").write_text(json.dumps(m), encoding="utf-8")
    with pytest.raises(ValueError, match="tiles_z10_908_403") as excinfo:
        assemble_release([block], tmp_path / "out", generation=1, base_url=BASE_A)
    assert str(block) in str(excinfo.value)


def test_assemble_cli_rejects_null_previous_manifest(tmp_path, capsys):
    block = make_block(tmp_path, "b", {908: 0.004})
    prev = tmp_path / "prev.json"
    prev.write_text("null", encoding="utf-8")
    out = tmp_path / "out"
    rc = assemble_main([str(block), "--out-dir", str(out), "--generation", "2",
                        "--base-url", BASE_A, "--previous-manifest", str(prev)])
    assert rc == 1
    assert "error:" in capsys.readouterr().err
    assert not out.exists() or list(out.iterdir()) == []


def test_assemble_is_deterministic(tmp_path):
    blocks = [make_block(tmp_path, "b1", {908: 0.004, 909: 0.004}), make_block(tmp_path, "b2", {910: 0.004})]
    for name in ("o1", "o2"):
        assemble_release(blocks, tmp_path / name, generation=1, base_url=BASE_A)
    assert (tmp_path / "o1" / "manifest.json").read_bytes() == (tmp_path / "o2" / "manifest.json").read_bytes()


def test_assemble_cli_end_to_end(tmp_path, capsys):
    shards = {908: 0.004, 909: 0.004}
    out1 = tmp_path / "out1"
    assert assemble_main([str(make_block(tmp_path, "r1", shards)), "--out-dir", str(out1),
                          "--generation", "1", "--base-url", BASE_A]) == 0
    labels = tmp_path / "labels.json"
    labels.write_text(json.dumps({"tiles_z10_908_403": "渋谷"}), encoding="utf-8")
    out2 = tmp_path / "out2"
    rc = assemble_main([str(make_block(tmp_path, "r2", shards)), "--out-dir", str(out2),
                        "--generation", "2", "--base-url", BASE_B,
                        "--previous-manifest", str(out1 / "manifest.json"), "--labels", str(labels)])
    assert rc == 0
    manifest = read_manifest(out2)
    assert manifest["packages"][0]["label"] == "渋谷"
    assert gz_names(out2) == []
    # 失敗は終了コード1(世代が上がっていない)
    rc = assemble_main([str(make_block(tmp_path, "r3", shards)), "--out-dir", str(tmp_path / "out3"),
                        "--generation", "2", "--base-url", BASE_B,
                        "--previous-manifest", str(out2 / "manifest.json")])
    assert rc == 1
    assert "generation" in capsys.readouterr().err


def test_check_previous_manifest_rejects_placeholder_url(tmp_path):
    # ブロックの out/manifest.json は仮の URL(invalid.example)を持つ。前回として渡してはいけない
    block = make_block(tmp_path, "b", {908: 0.004})
    previous = read_manifest(block)
    previous["packages"][0]["url"] = "https://invalid.example/tiles_z10_908_403.sqlite.gz"
    with pytest.raises(ValueError, match="invalid.example"):
        check_previous_manifest(previous, generation=2)


def test_assemble_never_emits_placeholder_url(tmp_path):
    # 前回にブロックの out/manifest.json(仮 URL)を渡し、中身が同じ区画があると据え置きで仮 URL が漏れる
    block = make_block(tmp_path, "b", {908: 0.004})
    previous = read_manifest(block)
    for p in previous["packages"]:
        p["url"] = "https://invalid.example/" + p["shardId"] + ".sqlite.gz"
    out = tmp_path / "out"
    with pytest.raises(ValueError, match="invalid.example"):
        assemble_release([block], out, generation=2, base_url=BASE_B, previous=previous)
    assert not out.exists()


def test_assemble_final_check_rejects_placeholder_in_new_entries(tmp_path):
    # base_url の検査をすり抜けた仮の値が manifest に入る場合も、書く直前に止める
    block = make_block(tmp_path, "b", {908: 0.004})
    out = tmp_path / "out"
    with pytest.raises(ValueError, match="invalid.example"):
        assemble_release([block], out, generation=1, base_url="https://invalid.example/")
    assert not out.exists()


@pytest.mark.parametrize("base_url", [
    "https://:443/", "https://h:99999/", "https://h/x?", "https://h/#", "https://h/a b/",
])
def test_base_url_rejects_empty_host_bad_port_and_bare_query(tmp_path, base_url):
    with pytest.raises(ValueError):
        check_base_url(base_url)
    block = make_block(tmp_path, "b", {908: 0.004})
    with pytest.raises(ValueError):
        assemble_release([block], tmp_path / "out", generation=1, base_url=base_url)


def test_base_url_accepts_release_download_url():
    check_base_url("https://github.com/andgenie/walking-kingdom-tiles/releases/download/tiles-v20261220/")


FIXTURE_MANIFEST = Path(__file__).parents[3] / "test" / "fixtures" / "tile_packages" / "manifest.json"


def test_assemble_chain_fixture_gen1_to_gen3(tmp_path):
    gen1 = json.loads(FIXTURE_MANIFEST.read_text(encoding="utf-8"))
    assert all("contentSha256" not in p for p in gen1["packages"])
    shards = {909: 0.004, 910: 0.004}
    gen2 = assemble_release([make_block(tmp_path, "g2", shards)], tmp_path / "out2",
                            generation=2, base_url=BASE_A, previous=gen1)
    assert [p["shardGeneration"] for p in gen2["packages"]] == [2, 2]
    changed = {909: 0.005, 910: 0.004}
    out3 = tmp_path / "out3"
    gen3 = assemble_release([make_block(tmp_path, "g3", changed)], out3,
                            generation=3, base_url=BASE_B, previous=gen2)
    old = {p["x"]: p for p in gen2["packages"]}
    new = {p["x"]: p for p in gen3["packages"]}
    assert new[910] == old[910] and new[910]["shardGeneration"] == 2
    assert new[909]["shardGeneration"] == 3
    assert new[909]["url"] == BASE_B + "tiles_z10_909_403.sqlite.gz"
    assert new[909]["url"] != old[909]["url"]
    assert gz_names(out3) == ["tiles_z10_909_403.sqlite.gz"]
