"""区画の呼び名(wk-shard-labels)のテスト。都道府県は区画の矩形から作った合成の四角形。"""

from __future__ import annotations

import json

import pytest

from shapely.errors import ShapelyError
from shapely.geometry import box

from wk_category_tiles.labels import _label_for, build_labels, shard_bounds
from wk_category_tiles.mercator import tile_bounds
from wk_category_tiles import labels_cli
from wk_category_tiles.labels_cli import main

SHARD = (909, 403)
SHARD_ID = "tiles_z10_909_403"


def _slice(shard, f0, f1):
    """区画の矩形を経度方向に [f0, f1] の割合で切り出した四角形のリング。"""
    w, s, e, n = shard_bounds(shard)
    x0 = w + (e - w) * f0
    x1 = w + (e - w) * f1
    return [[[x0, s], [x1, s], [x1, n], [x0, n], [x0, s]]]


def _pref(name, rings, **extra):
    props = {"boundary": "administrative", "admin_level": "4", "name": name}
    props.update(extra)
    return {
        "type": "Feature",
        "properties": props,
        "geometry": {"type": "Polygon", "coordinates": rings},
    }


def test_shard_bounds_is_z10_tile_rectangle():
    assert shard_bounds(SHARD) == tile_bounds(10, 909, 403)
    w, s, e, n = shard_bounds(SHARD)
    assert w < e and s < n
    assert w <= 139.70 <= e and s <= 35.66 <= n


def test_single_prefecture_label():
    feats = [_pref("甲県", _slice(SHARD, -0.5, 1.5))]
    assert build_labels(feats, [SHARD]) == {SHARD_ID: "甲県"}


def test_two_prefectures_ordered_by_area():
    feats = [_pref("乙県", _slice(SHARD, 0.7, 1.0)), _pref("甲県", _slice(SHARD, 0.0, 0.7))]
    assert build_labels(feats, [SHARD]) == {SHARD_ID: "甲県・乙県"}


def test_minor_second_prefecture_is_dropped():
    feats = [_pref("甲県", _slice(SHARD, 0.0, 0.9)), _pref("乙県", _slice(SHARD, 0.9, 1.0))]
    assert build_labels(feats, [SHARD]) == {SHARD_ID: "甲県"}


def test_third_prefecture_is_never_listed():
    feats = [
        _pref("甲県", _slice(SHARD, 0.0, 0.4)),
        _pref("乙県", _slice(SHARD, 0.4, 0.75)),
        _pref("丙県", _slice(SHARD, 0.75, 1.0)),
    ]
    assert build_labels(feats, [SHARD]) == {SHARD_ID: "甲県・乙県"}


def test_tie_is_broken_by_name():
    # 同一形状(面積が完全に等しい)。name の昇順(コードポイント順)で 乙県 が先
    w, s, e, n = shard_bounds(SHARD)
    box = [[[w, s], [e, s], [e, n], [w, n], [w, s]]]
    feats = [_pref("甲県", box), _pref("乙県", box)]
    assert build_labels(feats, [SHARD]) == {SHARD_ID: "乙県・甲県"}
    assert build_labels(list(reversed(feats)), [SHARD]) == {SHARD_ID: "乙県・甲県"}


def test_no_overlap_yields_no_key():
    far = (0, 0)
    feats = [_pref("甲県", _slice(SHARD, 0.0, 1.0))]
    assert build_labels(feats, [far]) == {}


def test_non_prefecture_features_are_ignored():
    ring = _slice(SHARD, -0.5, 1.5)
    good = _pref("甲県", ring)
    feats = [
        good,
        _pref("市", ring, admin_level="7"),
        {"type": "Feature", "properties": {"name": "無境界", "admin_level": "4"},
         "geometry": {"type": "Polygon", "coordinates": ring}},
        _pref("", ring),
        {"type": "Feature",
         "properties": {"boundary": "administrative", "admin_level": "4", "name": "線県"},
         "geometry": {"type": "LineString", "coordinates": ring[0]}},
    ]
    assert build_labels(feats, [SHARD]) == {SHARD_ID: "甲県"}


def test_tags_key_is_also_accepted():
    f = _pref("甲県", _slice(SHARD, -0.5, 1.5))
    f["tags"] = f.pop("properties")
    assert build_labels([f], [SHARD]) == {SHARD_ID: "甲県"}


def test_split_prefecture_features_are_merged():
    # 甲県は 0-0.35 と 0.35-0.65 の2地物(合計65%)、乙県 35%。分割のままなら乙県が1位になる
    feats = [
        _pref("甲県", _slice(SHARD, 0.0, 0.35)),
        _pref("乙県", _slice(SHARD, 0.65, 1.0)),
        _pref("甲県", _slice(SHARD, 0.35, 0.65)),
    ]
    assert build_labels(feats, [SHARD]) == {SHARD_ID: "甲県・乙県"}


def test_invalid_geometry_is_repaired():
    w, s, e, n = shard_bounds(SHARD)
    bowtie = [[[w, s], [e, n], [e, s], [w, n], [w, s]]]  # 自己交差
    assert build_labels([_pref("甲県", bowtie)], [SHARD]) == {SHARD_ID: "甲県"}


def _block(tmp_path, name, shards):
    d = tmp_path / name
    d.mkdir()
    pk = [{"x": x, "y": y} for x, y in shards]
    (d / "manifest.json").write_text(json.dumps({"packages": pk}), encoding="utf-8")
    return d


def test_cli_writes_sorted_json(tmp_path):
    other = (910, 403)
    geo = tmp_path / "pref.geojson"
    geo.write_text(json.dumps({"type": "FeatureCollection", "features": [
        _pref("甲県", _slice(SHARD, 0.0, 1.0)),  # 隣の区画とは辺で接するだけ
        _pref("乙県", _slice(other, 0.0, 1.0)),
    ]}), encoding="utf-8")
    b1 = _block(tmp_path, "b1", [other, SHARD])
    b2 = _block(tmp_path, "b2", [SHARD])
    out = tmp_path / "labels.json"
    assert main([str(geo), "--shards-from", str(b1), str(b2), "-o", str(out)]) == 0
    text = out.read_text(encoding="utf-8")
    assert text == json.dumps(
        {SHARD_ID: "甲県", "tiles_z10_910_403": "乙県"},
        ensure_ascii=False, indent=2, sort_keys=True) + "\n"


def test_cli_reports_block_without_manifest(tmp_path, capsys):
    geo = tmp_path / "pref.geojson"
    geo.write_text('{"type":"FeatureCollection","features":[]}', encoding="utf-8")
    empty = tmp_path / "empty"
    empty.mkdir()
    assert main([str(geo), "--shards-from", str(empty), "-o", str(tmp_path / "o.json")]) == 1
    assert "empty" in capsys.readouterr().err


def test_far_prefecture_is_skipped_without_changing_result():
    near = _pref("甲県", _slice(SHARD, -0.5, 1.5))
    far = _pref("遠県", _slice((0, 0), 0.0, 1.0))
    assert build_labels([near, far], [SHARD]) == build_labels([near], [SHARD]) == {SHARD_ID: "甲県"}


def test_far_prefecture_intersection_is_not_computed():
    class Far:
        bounds = (0.0, 0.0, 1.0, 1.0)

        def intersection(self, other):
            raise AssertionError("intersection must not be called for a far prefecture")

    rect = box(*shard_bounds(SHARD))
    assert _label_for(rect, {"遠県": Far()}) is None


def test_prefecture_name_is_stripped():
    ring = _slice(SHARD, -0.5, 1.5)
    assert build_labels([_pref(" 甲県 ", ring)], [SHARD]) == {SHARD_ID: "甲県"}
    assert build_labels([_pref("  ", ring)], [SHARD]) == {}


def test_second_prefecture_at_exactly_20_percent_is_listed():
    feats = [_pref("甲県", _slice(SHARD, 0.0, 5 / 6)), _pref("乙県", _slice(SHARD, 5 / 6, 1.0))]
    assert build_labels(feats, [SHARD]) == {SHARD_ID: "甲県・乙県"}


def test_second_prefecture_just_below_20_percent_is_dropped():
    feats = [_pref("甲県", _slice(SHARD, 0.0, 0.84)), _pref("乙県", _slice(SHARD, 0.84, 1.0))]
    assert build_labels(feats, [SHARD]) == {SHARD_ID: "甲県"}


def test_multipolygon_prefecture_is_used():
    # 甲県は 0〜0.25 と 0.4〜0.65 の2部分(合計0.5、どの部分も乙県より小さい)、乙県は 0.7〜1.0(0.3)
    multi = {
        "type": "Feature",
        "properties": {"boundary": "administrative", "admin_level": "4", "name": "甲県"},
        "geometry": {"type": "MultiPolygon",
                     "coordinates": [_slice(SHARD, 0.0, 0.25), _slice(SHARD, 0.4, 0.65)]},
    }
    feats = [_pref("乙県", _slice(SHARD, 0.7, 1.0)), multi]
    assert build_labels(feats, [SHARD]) == {SHARD_ID: "甲県・乙県"}


def _geo(tmp_path, content, name="pref.geojson"):
    p = tmp_path / name
    p.write_text(content, encoding="utf-8")
    return p


def test_cli_reports_broken_manifest_path(tmp_path, capsys):
    geo = _geo(tmp_path, '{"type":"FeatureCollection","features":[]}')
    d = tmp_path / "blk"
    d.mkdir()
    (d / "manifest.json").write_text("{broken", encoding="utf-8")
    assert main([str(geo), "--shards-from", str(d), "-o", str(tmp_path / "o.json")]) == 1
    err = capsys.readouterr().err
    assert err.startswith("error:") and str(d / "manifest.json") in err


@pytest.mark.parametrize("manifest", [
    {"packages": "x"},
    {"packages": [{"y": 403}]},
    {"packages": [{"x": True, "y": 403}]},
    {"packages": [{"x": 909, "y": "403"}]},
    {"packages": [{"x": 909.0, "y": 403}]},
])
def test_cli_rejects_package_without_xy(tmp_path, capsys, manifest):
    geo = _geo(tmp_path, '{"type":"FeatureCollection","features":[]}')
    d = tmp_path / "blk"
    d.mkdir()
    (d / "manifest.json").write_text(json.dumps(manifest), encoding="utf-8")
    assert main([str(geo), "--shards-from", str(d), "-o", str(tmp_path / "o.json")]) == 1
    err = capsys.readouterr().err
    assert err.startswith("error:") and str(d / "manifest.json") in err


@pytest.mark.parametrize("content", [
    '{"type": "Feature", "properties": {}, "geometry": null}',
    "[]",
    "{broken",
    '{"type": "FeatureCollection", "features": {}}',
    '{"type": "FeatureCollection"}',
])
def test_cli_rejects_non_feature_collection(tmp_path, capsys, content):
    geo = _geo(tmp_path, content, name="bad_pref.geojson")
    blk = _block(tmp_path, "b", [SHARD])
    assert main([str(geo), "--shards-from", str(blk), "-o", str(tmp_path / "o.json")]) == 1
    err = capsys.readouterr().err
    assert err.startswith("error:") and "bad_pref.geojson" in err


def test_cli_reports_shapely_error(tmp_path, capsys, monkeypatch):
    def fail(features, shards):
        raise ShapelyError("geometry failure")

    monkeypatch.setattr(labels_cli, "build_labels", fail)
    geo = _geo(tmp_path, '{"type":"FeatureCollection","features":[]}')
    blk = _block(tmp_path, "b", [SHARD])
    assert main([str(geo), "--shards-from", str(blk), "-o", str(tmp_path / "o.json")]) == 1
    err = capsys.readouterr().err
    assert err.startswith("error:") and "geometry failure" in err


def test_cli_reports_undecodable_geojson_with_path(tmp_path, capsys):
    geo = tmp_path / "bad.geojson"
    geo.write_bytes(b'{"type": "\xff"}')
    blk = _block(tmp_path, "b", [SHARD])
    assert main([str(geo), "--shards-from", str(blk), "-o", str(tmp_path / "o.json")]) == 1
    err = capsys.readouterr().err
    assert err.startswith("error:") and str(geo) in err


def test_cli_reports_undecodable_manifest_with_path(tmp_path, capsys):
    geo = _geo(tmp_path, '{"type":"FeatureCollection","features":[]}')
    d = tmp_path / "blk"
    d.mkdir()
    (d / "manifest.json").write_bytes(b'{"packages": "\xff"}')
    assert main([str(geo), "--shards-from", str(d), "-o", str(tmp_path / "o.json")]) == 1
    err = capsys.readouterr().err
    assert err.startswith("error:") and str(d / "manifest.json") in err
