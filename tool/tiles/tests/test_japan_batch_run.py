"""japan_batch.run の通しテスト(偽の osmium)。"""

from __future__ import annotations

import hashlib
import json
import os
import re
import shutil
import stat
import sys
from pathlib import Path

import pytest

from fake_osmium import FakeOsmium
from wk_category_tiles import japan_batch
from wk_category_tiles.japan_batch import BatchConfig, plan_blocks, run
from wk_category_tiles.manifest import validate_manifest
from wk_category_tiles.mercator import tile_bounds

GENERATED_AT = "2026-12-20T00:00:00+00:00"
BASE_URL = "https://example.com/releases/download/tiles-v1/"
PREF = "甲県"


def _inset_bbox(x0, y0, x1, y1):
    """区画 (x0..x1, y0..y1) をちょうど覆う bbox(境界から少し内側)。"""
    west, _, _, north = tile_bounds(10, x0, y0)
    _, south, east, _ = tile_bounds(10, x1, y1)
    eps = 1e-4
    return (west + eps, south + eps, east - eps, north - eps)


BBOX = _inset_bbox(908, 403, 910, 403)  # 区画 908, 909, 910
BLOCK_A, BLOCK_B = "block_454_201", "block_455_201"  # block_size=2: (908,909) と (910)


def _rect(x, y, fx0, fx1, fy0=0.4, fy1=0.5):
    w, s, e, n = tile_bounds(10, x, y)
    lon0, lon1 = w + (e - w) * fx0, w + (e - w) * fx1
    lat0, lat1 = s + (n - s) * fy0, s + (n - s) * fy1
    return [[[lon0, lat0], [lon1, lat0], [lon1, lat1], [lon0, lat1], [lon0, lat0]]]


def _park(x, y, fx0=0.4, fx1=0.5, name="p"):
    return {
        "type": "Feature",
        "properties": {"leisure": "park", "name": name},
        "geometry": {"type": "Polygon", "coordinates": _rect(x, y, fx0, fx1)},
    }


def _prefectures():
    west, _, _, north = tile_bounds(10, 905, 400)
    _, south, east, _ = tile_bounds(10, 912, 406)
    ring = [[west, south], [east, south], [east, north], [west, north], [west, south]]
    return {"type": "FeatureCollection", "features": [{
        "type": "Feature",
        "properties": {"boundary": "administrative", "admin_level": "4", "name": PREF},
        "geometry": {"type": "Polygon", "coordinates": [ring]},
    }]}


def _two_block_features():
    return {BLOCK_A: [_park(909, 403)], BLOCK_B: [_park(910, 403)]}


def _fake(**kw):
    kw.setdefault("features_by_block", _two_block_features())
    kw.setdefault("prefectures", _prefectures())
    return FakeOsmium(**kw)


def _config(tmp_path, **overrides) -> BatchConfig:
    pbf = tmp_path / "japan.osm.pbf"
    if not pbf.exists():
        pbf.write_bytes(b"fake pbf bytes")
    values = dict(
        pbf=pbf, work_dir=tmp_path / "work", generation=1, base_url=BASE_URL,
        generated_at=GENERATED_AT, source="fixture source",
        pbf_sha256=hashlib.sha256(pbf.read_bytes()).hexdigest(),
        block_size=2, bbox=BBOX, tool_commit="abc1234",
    )
    values.update(overrides)
    return BatchConfig(**values)


def _install_fake_osmium_on_path(tmp_path, monkeypatch, **spec_overrides) -> None:
    """別プロセスでは偽の runner を渡せないため、PATH 上の偽の osmium(スクリプト)を置く。"""
    spec = tmp_path / "spec.json"
    values = {"features_by_block": _two_block_features(), "prefectures": _prefectures()}
    values.update(spec_overrides)
    spec.write_text(json.dumps(values), encoding="utf-8")
    bin_dir = tmp_path / "bin"
    bin_dir.mkdir()
    script = bin_dir / "osmium"
    script.write_text(
        f"#!{sys.executable}\nimport sys\nsys.path.insert(0, {str(Path(__file__).parent)!r})\n"
        "import fake_osmium\nraise SystemExit(fake_osmium.main())\n", encoding="utf-8")
    script.chmod(script.stat().st_mode | stat.S_IEXEC)
    monkeypatch.setenv("PATH", f"{bin_dir}{os.pathsep}{os.environ['PATH']}")
    monkeypatch.setenv("FAKE_OSMIUM_SPEC", str(spec))


def _tree(path: Path) -> dict[str, bytes]:
    return {str(p.relative_to(path)): p.read_bytes() for p in sorted(path.rglob("*")) if p.is_file()}


def test_run_builds_all_blocks_and_assembles(tmp_path):
    config, fake = _config(tmp_path), _fake()
    result = run(config, fake)

    assert result.ok and result.failed_blocks == []
    work = config.work_dir
    manifest = json.loads((work / "release" / "manifest.json").read_text(encoding="utf-8"))
    validate_manifest(manifest)
    assert manifest == result.manifest
    assert [(p["x"], p["y"]) for p in manifest["packages"]] == [(909, 403), (910, 403)]
    assert all(p["label"] == PREF for p in manifest["packages"])
    assert all(p["url"].startswith(BASE_URL) for p in manifest["packages"])
    assert manifest["manifestGeneration"] == 1
    assert manifest["provenance"]["sourceSha256"] == config.pbf_sha256
    assert manifest["provenance"]["toolCommit"] == "abc1234"
    assert (work / "labels.json").is_file()
    # 完成品の中間ファイルだけが残り、書きかけは残らない
    assert (work / "filtered.osm.pbf").is_file() and (work / "prefectures.geojson").is_file()
    assert (work / "renumbered.osm.pbf").is_file()
    assert not list(work.glob("*partial*"))
    for name, count in ((BLOCK_A, "1"), (BLOCK_B, "1")):
        block = work / "blocks" / name
        assert (block / ".done").read_text() == count
        assert not (block / "extract.osm.pbf").exists() and not (block / "extract.geojson").exists()
        assert (block / "out" / "manifest.json").is_file()
    # 要約
    assert result.shard_count == 2 and result.new_file_count == 2 and result.kept_count == 0
    assert result.empty_block_count == 0
    sizes = {p["shardId"] + ".sqlite.gz": p["sizeBytes"] for p in manifest["packages"]}
    assert result.new_bytes == sum(sizes.values())
    assert result.largest_file == max(sizes.items(), key=lambda kv: (kv[1], kv[0]))


def test_run_passes_expected_osmium_commands(tmp_path):
    config, fake = _config(tmp_path), _fake()
    run(config, fake)
    work, pbf = config.work_dir, config.pbf
    filtered = work / "filtered.partial.osm.pbf"
    assert fake.calls[0] == [
        "osmium", "tags-filter", str(pbf), *japan_batch.TAGS_FILTER_EXPRESSIONS,
        "-o", str(filtered), "--overwrite",
    ]
    assert fake.calls[1] == ["osmium", "renumber", str(work / "filtered.osm.pbf"),
                             "-o", str(work / "renumbered.partial.osm.pbf"), "--overwrite"]
    pref_pbf = work / "prefectures.partial.osm.pbf"
    assert fake.calls[2] == ["osmium", "tags-filter", str(pbf), "r/admin_level=4",
                             "-o", str(pref_pbf), "--overwrite"]
    assert fake.calls[3] == ["osmium", "export", str(pref_pbf),
                             "-o", str(work / "prefectures.partial.geojson"), "--overwrite"]
    (extract,) = fake.commands("extract")
    assert extract[:4] == ["osmium", "extract", "--config", str(work / "extract-config.json")]
    assert extract[4:] == ["--strategy", "smart", str(work / "renumbered.osm.pbf"), "--overwrite"]
    exports = [c for c in fake.commands("export") if "prefectures" not in c[2]]
    assert [c[2] for c in exports] == [str(work / "blocks" / n / "extract.osm.pbf") for n in (BLOCK_A, BLOCK_B)]
    assert exports[0][3:] == ["-o", str(work / "blocks" / BLOCK_A / "extract.geojson"), "--overwrite"]
    assert "-R" not in fake.calls[0]


def test_run_resumes_skipping_done_blocks(tmp_path):
    config = _config(tmp_path)
    run(config, _fake())
    release_before = _tree(config.work_dir / "release")
    labels_before = (config.work_dir / "labels.json").read_bytes()

    again = _fake()
    result = run(config, again)
    assert again.calls == [], "done のブロックに対して runner が呼ばれた"
    assert result.ok
    assert _tree(config.work_dir / "release") == release_before
    assert (config.work_dir / "labels.json").read_bytes() == labels_before
    # 並行数を変えて再開してよい
    assert run(_config(tmp_path, jobs=3), _fake()).ok
    # 束の大きさも変えて再開してよい
    assert run(_config(tmp_path, extract_batch_size=1), _fake()).ok


def test_run_rejects_resume_with_different_run_config(tmp_path):
    config = _config(tmp_path)
    run(config, _fake())
    before = _tree(config.work_dir)
    fake = _fake()
    for changed in (
        _config(tmp_path, generated_at="2026-12-21T00:00:00+00:00"),
        _config(tmp_path, generation=2),
        _config(tmp_path, block_size=3),
        _config(tmp_path, bbox=_inset_bbox(908, 403, 909, 403)),
        _config(tmp_path, source="other"),
        _config(tmp_path, version="2"),
        _config(tmp_path, tool_commit="ffff"),
        _config(tmp_path, base_url="https://example.com/other/"),
    ):
        with pytest.raises(ValueError, match="new work-dir"):
            run(changed, fake)
    assert fake.calls == []
    assert _tree(config.work_dir) == before


def test_run_rejects_pbf_checksum_mismatch(tmp_path):
    config = _config(tmp_path, pbf_sha256="0" * 64)
    fake = _fake()
    with pytest.raises(ValueError, match="sha256"):
        run(config, fake)
    assert fake.calls == []
    assert not (config.work_dir / "blocks").exists()


def test_run_rejects_bad_arguments_before_any_work(tmp_path):
    fake = _fake()
    for bad in (
        {"generation": 0},
        {"base_url": "http://example.com/"},
        {"block_size": 0},
        {"jobs": 0},
        {"extract_batch_size": 0},
        {"extract_batch_size": 501},
        {"generated_at": ""},
        {"pbf_sha256": "XYZ"},
        {"bbox": (1.0, 2.0, 0.0, 3.0)},
    ):
        with pytest.raises(ValueError):
            run(_config(tmp_path, **bad), fake)
    assert fake.calls == []
    assert not (tmp_path / "work").exists()


def test_failed_block_is_reported_and_blocks_assembly(tmp_path):
    config = _config(tmp_path)
    fake = _fake(fail_export={BLOCK_B})
    result = run(config, fake)
    work = config.work_dir
    assert not result.ok and result.failed_blocks == [BLOCK_B] and result.manifest is None
    assert not (work / "release").exists() and not (work / "labels.json").exists()
    assert (work / "blocks" / BLOCK_A / ".done").is_file()
    assert not (work / "blocks" / BLOCK_B / ".done").exists()
    assert not (work / "blocks" / BLOCK_B / "out").exists()

    # 直して再実行: 失敗したブロックだけやり直す
    retry = _fake()
    ok = run(config, retry)
    assert ok.ok and (work / "release" / "manifest.json").is_file()
    assert [Path(c[2]).parent.name for c in retry.commands("export")] == [BLOCK_B]
    assert len(retry.commands("extract")) == 1  # 切り出すのは未完了のブロックだけ


def test_failed_extract_fails_every_block_in_the_batch(tmp_path):
    config = _config(tmp_path)
    result = run(config, _fake(fail_extract=True))
    assert not result.ok and result.failed_blocks == [BLOCK_A, BLOCK_B]
    assert not (config.work_dir / "release").exists()


def test_empty_block_counts_as_done(tmp_path):
    config = _config(tmp_path)
    result = run(config, _fake(features_by_block={BLOCK_A: [_park(909, 403)]}))
    assert result.ok and result.empty_block_count == 1
    assert (config.work_dir / "blocks" / BLOCK_B / ".done").read_text() == "0"
    assert [(p["x"], p["y"]) for p in result.manifest["packages"]] == [(909, 403)]


def test_all_empty_blocks_still_succeeds(tmp_path):
    result = run(_config(tmp_path), _fake(features_by_block={}))
    assert result.ok and result.shard_count == 0 and result.empty_block_count == 2
    assert result.largest_file is None and result.manifest["packages"] == []


def test_extract_configs_are_batched_by_100(tmp_path):
    config = _config(tmp_path, block_size=1, bbox=_inset_bbox(800, 400, 849, 404))
    assert len(plan_blocks(config.bbox, 1)) == 250
    fake = _fake(features_by_block={})
    result = run(config, fake)
    assert result.ok and result.empty_block_count == 250
    extracts = fake.commands("extract")
    assert len(extracts) == 3
    # 100 ブロックぶんの処理が終わってから次を切り出す
    kinds = [c[1] for c in fake.calls if c[1] in ("extract", "export")]
    first = kinds.index("extract")
    assert kinds[first + 1: first + 101] == ["export"] * 100
    assert kinds[first + 101] == "extract"


def test_extract_batch_size_is_configurable(tmp_path):
    config = _config(tmp_path, block_size=1, bbox=_inset_bbox(800, 400, 804, 400), extract_batch_size=2)
    assert len(plan_blocks(config.bbox, 1)) == 5
    fake = _fake(features_by_block={})
    assert run(config, fake).ok
    assert len(fake.commands("extract")) == 3
    kinds = [c[1] for c in fake.calls if c[1] in ("extract", "export")]
    first = kinds.index("extract")
    assert kinds[first:first + 6] == ["extract", "export", "export", "extract", "export", "export"]


def test_extract_reads_renumbered_filtered(tmp_path):
    config = _config(tmp_path)
    work = config.work_dir
    fake = _fake()
    run(config, fake)
    (renumber,) = fake.commands("renumber")
    assert renumber[2] == str(work / "filtered.osm.pbf")
    (extract,) = fake.commands("extract")
    assert str(work / "renumbered.osm.pbf") in extract and str(work / "filtered.osm.pbf") not in extract
    # 都道府県の抽出は元の PBF から
    (pref,) = [c for c in fake.commands("tags-filter") if "r/admin_level=4" in c]
    assert pref[2] == str(config.pbf)

    # 同じ引数での再実行(ブロックが残っていても作り直すとき)でも renumber は呼ばない
    again = _fake()
    (work / "blocks" / BLOCK_B / ".done").unlink()
    assert run(config, again).ok
    assert again.commands("renumber") == [] and again.commands("tags-filter") == []


@pytest.mark.parametrize("generated_at", ["", "   ", "not-a-date", "2026-12-20T00:00:00"])
def test_run_rejects_empty_or_invalid_generated_at(tmp_path, generated_at):
    fake = _fake()
    with pytest.raises(ValueError, match="generated_at"):
        run(_config(tmp_path, generated_at=generated_at), fake)
    assert fake.calls == []
    assert not (tmp_path / "work").exists()


def test_done_without_out_manifest_is_redone(tmp_path):
    config = _config(tmp_path)
    run(config, _fake())
    release_before = _tree(config.work_dir / "release")
    shutil.rmtree(config.work_dir / "blocks" / BLOCK_B / "out")

    again = _fake()
    assert run(config, again).ok
    assert [Path(c[2]).parent.name for c in again.commands("export")] == [BLOCK_B]
    assert _tree(config.work_dir / "release") == release_before


def test_out_manifest_without_done_is_redone(tmp_path):
    config = _config(tmp_path)
    run(config, _fake())
    (config.work_dir / "blocks" / BLOCK_A / ".done").unlink()
    again = _fake()
    assert run(config, again).ok
    assert [Path(c[2]).parent.name for c in again.commands("export")] == [BLOCK_A]


@pytest.mark.parametrize("artifact", [
    "filtered.osm.pbf", "renumbered.osm.pbf", "prefectures.geojson", "blocks", "labels.json", "release",
])
def test_run_rejects_artifacts_without_run_json(tmp_path, artifact):
    config = _config(tmp_path)
    work = config.work_dir
    work.mkdir()
    target = work / artifact
    target.mkdir() if artifact in ("blocks", "release") else target.write_bytes(b"x")
    fake = _fake()
    with pytest.raises(ValueError, match="run.json"):
        run(config, fake)
    assert fake.calls == [] and not (work / "run.json").exists()


def test_run_rejects_artifacts_after_run_json_is_removed(tmp_path):
    config = _config(tmp_path)
    run(config, _fake())
    manifest_before = (config.work_dir / "release" / "manifest.json").read_bytes()
    (config.work_dir / "run.json").unlink()
    fake = _fake()
    with pytest.raises(ValueError, match="run.json"):
        run(_config(tmp_path, generated_at="2026-12-21T00:00:00+00:00"), fake)
    assert fake.calls == []
    assert (config.work_dir / "release" / "manifest.json").read_bytes() == manifest_before


def test_run_accepts_work_dir_with_only_partial_files(tmp_path):
    config = _config(tmp_path)
    config.work_dir.mkdir()
    (config.work_dir / "filtered.partial.osm.pbf").write_bytes(b"half")
    (config.work_dir / "notes.txt").write_text("x", encoding="utf-8")
    assert run(config, _fake()).ok


def test_run_rejects_previous_with_shard_generation_above_manifest(tmp_path):
    run(_config(tmp_path), _fake())
    manifest = json.loads((tmp_path / "work" / "release" / "manifest.json").read_text(encoding="utf-8"))
    manifest["packages"][0]["shardGeneration"] = manifest["manifestGeneration"] + 1
    previous = tmp_path / "bad-previous.json"
    previous.write_text(json.dumps(manifest), encoding="utf-8")
    fake = _fake()
    with pytest.raises(ValueError, match="shardGeneration"):
        run(_config(tmp_path, work_dir=tmp_path / "w2", generation=5, previous_manifest=previous), fake)
    assert fake.calls == [] and not (tmp_path / "w2").exists()


def test_progress_lines_are_logged_per_block_and_extract(tmp_path, capsys):
    run(_config(tmp_path), _fake(fail_export={BLOCK_B}))
    err = capsys.readouterr().err
    assert re.search(rf"{BLOCK_A}: 1 shard\(s\), \d+\.\d+s, max RSS \d+ MB", err)
    assert re.search(rf"{BLOCK_B}: FAILED \(RuntimeError: export failed for {BLOCK_B}\), \d+\.\d+s", err)
    assert re.search(r"extract: start \(2 block\(s\)\)", err)
    assert re.search(r"extract: done in \d+\.\d+s", err)


def test_max_rss_is_reported_in_megabytes(monkeypatch):
    import resource
    from types import SimpleNamespace
    monkeypatch.setattr(resource, "getrusage", lambda who: SimpleNamespace(ru_maxrss=512 * 1024 * 1024))
    monkeypatch.setattr(sys, "platform", "darwin")
    assert japan_batch._max_rss_mb() == 512
    monkeypatch.setattr(resource, "getrusage", lambda who: SimpleNamespace(ru_maxrss=512 * 1024))
    monkeypatch.setattr(sys, "platform", "linux")
    assert japan_batch._max_rss_mb() == 512


def test_seam_feature_appears_in_exactly_one_block_output(tmp_path):
    # 区画 909 と 910 の境界(ブロック A/B の境)をまたぐ公園。切り出しの余白で両ブロックに入る
    west909, _, east909, _ = tile_bounds(10, 909, 403)
    w, s, e, n = tile_bounds(10, 910, 403)
    lat = (s + n) / 2
    seam = {"type": "Feature", "properties": {"leisure": "park"}, "geometry": {
        "type": "Polygon", "coordinates": [[
            [w - 0.02, lat - 0.01], [w + 0.02, lat - 0.01], [w + 0.02, lat + 0.01],
            [w - 0.02, lat + 0.01], [w - 0.02, lat - 0.01]]]}}
    config = _config(tmp_path)
    result = run(config, _fake(features_by_block={BLOCK_A: [seam], BLOCK_B: [seam]}))
    assert result.ok
    assert [(p["x"], p["y"]) for p in result.manifest["packages"]] == [(909, 403), (910, 403)]
    for shard in ("tiles_z10_909_403", "tiles_z10_910_403"):
        owners = [b for b in (BLOCK_A, BLOCK_B)
                  if (config.work_dir / "blocks" / b / "out" / f"{shard}.sqlite.gz").exists()]
        assert owners == [BLOCK_A if shard.endswith("909_403") else BLOCK_B]


def test_stale_outputs_are_not_reused(tmp_path):
    config = _config(tmp_path)
    work = config.work_dir
    work.mkdir()
    japan_batch.check_run_record(work / "run.json", japan_batch._run_record(config))  # 同じ条件で始めた作業フォルダ
    stale = work / "blocks" / BLOCK_A / "out"
    stale.mkdir(parents=True)
    (stale / "tiles_z10_1_1.sqlite.gz").write_bytes(b"stale")
    (work / "filtered.partial.osm.pbf").write_bytes(b"half written")
    (work / "prefectures.partial.geojson").write_text("{", encoding="utf-8")
    (work / "renumbered.partial.osm.pbf").write_bytes(b"half written")
    (work / "release").mkdir()
    (work / "release" / "junk.txt").write_text("old", encoding="utf-8")
    fake = _fake()
    result = run(config, fake)
    assert result.ok
    assert not (stale / "tiles_z10_1_1.sqlite.gz").exists()
    assert not (work / "release" / "junk.txt").exists()
    assert len(fake.commands("tags-filter")) == 2  # 書きかけは完成品とみなさない
    assert (work / "filtered.osm.pbf").read_bytes() == b"filtered"
    assert (work / "renumbered.osm.pbf").read_bytes() == b"renumbered"


def test_previous_manifest_keeps_unchanged_shards(tmp_path):
    first = run(_config(tmp_path), _fake())
    previous = tmp_path / "published-manifest.json"
    previous.write_bytes((tmp_path / "work" / "release" / "manifest.json").read_bytes())
    config2 = _config(tmp_path, work_dir=tmp_path / "work2", generation=2, previous_manifest=previous)
    second = run(config2, _fake())
    assert second.ok and second.kept_count == 2 and second.new_file_count == 0
    assert second.largest_file is None and second.new_bytes == 0
    assert {p["shardGeneration"] for p in second.manifest["packages"]} == {1}
    assert [p["url"] for p in second.manifest["packages"]] == [p["url"] for p in first.manifest["packages"]]
    # 別の manifest を渡して同じ work-dir を再開するのは拒否
    other = tmp_path / "other.json"
    other.write_bytes(previous.read_bytes() + b" ")
    with pytest.raises(ValueError, match="new work-dir"):
        run(_config(tmp_path, work_dir=tmp_path / "work2", generation=2, previous_manifest=other), _fake())


def test_previous_manifest_generation_must_be_lower_before_any_work(tmp_path):
    run(_config(tmp_path), _fake())
    previous = tmp_path / "published.json"
    previous.write_bytes((tmp_path / "work" / "release" / "manifest.json").read_bytes())
    fake = _fake()
    with pytest.raises(ValueError, match="generation"):
        run(_config(tmp_path, work_dir=tmp_path / "w2", generation=1, previous_manifest=previous), fake)
    assert fake.calls == [] and not (tmp_path / "w2").exists()


def test_jobs_2_runs_blocks_in_worker_processes(tmp_path, monkeypatch):
    _install_fake_osmium_on_path(tmp_path, monkeypatch)
    result = run(_config(tmp_path, jobs=2))
    assert result.ok and result.shard_count == 2
    reference = run(_config(tmp_path, work_dir=tmp_path / "ref"), _fake())
    assert result.manifest == reference.manifest


def test_parallel_worker_failure_is_reported(tmp_path, monkeypatch):
    _install_fake_osmium_on_path(tmp_path, monkeypatch, fail_export=[BLOCK_B])
    config = _config(tmp_path, jobs=2)
    result = run(config)
    work = config.work_dir
    assert not result.ok and result.failed_blocks == [BLOCK_B]
    assert (work / "blocks" / BLOCK_A / ".done").is_file()
    assert not (work / "blocks" / BLOCK_B / ".done").exists()
    assert not (work / "release").exists()


class _FakeFuturePool:
    """``ProcessPoolExecutor`` の代わり。submit ごとに用意した結果(例外)を返す。"""

    instances: list = []

    def __init__(self, max_workers=None, outcomes=()):
        self.outcomes = list(outcomes)
        self.shutdown_calls = []
        _FakeFuturePool.instances.append(self)

    def submit(self, fn, *args):
        from concurrent.futures import Future
        outcome = self.outcomes.pop(0)
        if outcome == "submit-broken":
            from concurrent.futures.process import BrokenProcessPool
            raise BrokenProcessPool("pool is broken")
        future = Future()
        future.set_exception(outcome)
        return future

    def shutdown(self, wait=True, *, cancel_futures=False):
        self.shutdown_calls.append((wait, cancel_futures))


def test_interrupt_shuts_pool_down_cancelling_pending_futures(tmp_path, monkeypatch):
    _FakeFuturePool.instances = []
    monkeypatch.setattr(
        japan_batch, "ProcessPoolExecutor",
        lambda max_workers=None: _FakeFuturePool(max_workers, [KeyboardInterrupt(), KeyboardInterrupt()]),
    )
    with pytest.raises(KeyboardInterrupt):
        run(_config(tmp_path, jobs=2), _fake())
    (pool,) = _FakeFuturePool.instances
    assert pool.shutdown_calls[0] == (True, True)


def test_broken_pool_fails_the_batch_and_moves_on(tmp_path, monkeypatch, capsys):
    from concurrent.futures.process import BrokenProcessPool
    _FakeFuturePool.instances = []
    outcomes = iter([[BrokenProcessPool("died")], ["submit-broken"]])
    monkeypatch.setattr(
        japan_batch, "ProcessPoolExecutor",
        lambda max_workers=None: _FakeFuturePool(max_workers, next(outcomes)),
    )
    fake = _fake()
    result = run(_config(tmp_path, jobs=2, extract_batch_size=1), fake)
    assert not result.ok and result.failed_blocks == [BLOCK_A, BLOCK_B]
    assert len(fake.commands("extract")) == 2, "壊れた束のあとも次の束へ進む"
    assert len(_FakeFuturePool.instances) == 2, "束ごとにプールを作る"
    assert all(calls[-1] == (True, False) for calls in (p.shutdown_calls for p in _FakeFuturePool.instances))
    assert "BrokenProcessPool" in capsys.readouterr().err


def test_extract_failure_still_logs_elapsed_seconds(tmp_path, capsys):
    result = run(_config(tmp_path), _fake(fail_extract=True))
    assert not result.ok
    err = capsys.readouterr().err
    assert re.search(r"extract: failed after \d+\.\d+s", err)


def test_broken_pool_log_reports_unknown_seconds_and_rss(tmp_path, monkeypatch, capsys):
    from concurrent.futures.process import BrokenProcessPool
    _FakeFuturePool.instances = []
    outcomes = iter([[BrokenProcessPool("died")], ["submit-broken"]])
    monkeypatch.setattr(
        japan_batch, "ProcessPoolExecutor",
        lambda max_workers=None: _FakeFuturePool(max_workers, next(outcomes)),
    )
    run(_config(tmp_path, jobs=2, extract_batch_size=1), _fake())
    err = capsys.readouterr().err
    assert re.search(rf"{BLOCK_A}: FAILED \(BrokenProcessPool[^)]*\), unknown, max RSS unknown", err)
