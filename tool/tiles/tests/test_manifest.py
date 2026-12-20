"""manifest.json の生成・決定性・検証(spec §4 manifestプロトコル)。"""

import json
from pathlib import Path

import pytest

from wk_category_tiles.manifest import (
    MANIFEST_SCHEMA_VERSION,
    ManifestValidationError,
    build_manifest,
    validate_manifest,
    write_manifest,
)
from wk_category_tiles.package import PackageInfo

SHA = "a" * 64
CONTENT_SHA = "c" * 64
FIXTURE_MANIFEST = Path(__file__).resolve().parents[3] / "test" / "fixtures" / "tile_packages" / "manifest.json"
PKGS = [
    PackageInfo((910, 403), "tiles_z10_910_403.sqlite.gz", SHA, 10, 1, CONTENT_SHA),
    PackageInfo((909, 403), "tiles_z10_909_403.sqlite.gz", SHA, 20, 2, "d" * 64),
]
KW = dict(generation=3, base_url="https://example.com/rel/", attribution="attr",
          source="src", generated_at="2026-09-06T00:00:00+00:00")


def test_build_manifest_shape_and_sorted_packages():
    m = build_manifest(PKGS, **KW, source_sha256="b" * 64, tool_commit="abc1234")
    assert m["schemaVersion"] == MANIFEST_SCHEMA_VERSION
    assert m["manifestGeneration"] == 3
    assert m["generatedAt"] == KW["generated_at"]
    assert m["attribution"] == "attr"
    assert m["provenance"] == {
        "source": "src", "sourceSha256": "b" * 64, "toolCommit": "abc1234",
        "pipeline": "osmium extract -> osmium tags-filter -> osmium export -> wk-build-tiles --shard-z10",
    }
    assert [p["shardId"] for p in m["packages"]] == ["tiles_z10_909_403", "tiles_z10_910_403"]
    p = m["packages"][0]
    assert p == {
        "shardId": "tiles_z10_909_403", "x": 909, "y": 403, "shardGeneration": 3,
        "sha256": SHA, "sizeBytes": 20, "contentSha256": "d" * 64,
        "url": "https://example.com/rel/tiles_z10_909_403.sqlite.gz",
    }


def test_base_url_without_trailing_slash_is_joined_correctly():
    m = build_manifest(PKGS[:1], **{**KW, "base_url": "https://example.com/rel"})
    assert m["packages"][0]["url"] == "https://example.com/rel/tiles_z10_910_403.sqlite.gz"


def test_optional_provenance_fields_omitted_when_none():
    m = build_manifest(PKGS, **KW)
    assert "sourceSha256" not in m["provenance"]
    assert "toolCommit" not in m["provenance"]


def test_write_manifest_is_deterministic_and_valid_json(tmp_path):
    m = build_manifest(PKGS, **KW)
    write_manifest(tmp_path / "a.json", m)
    write_manifest(tmp_path / "b.json", m)
    a, b = (tmp_path / "a.json").read_bytes(), (tmp_path / "b.json").read_bytes()
    assert a == b and a.endswith(b"\n")
    assert json.loads(a) == m


def test_validate_accepts_built_manifest():
    validate_manifest(build_manifest(PKGS, **KW))


@pytest.mark.parametrize("mutate, match", [
    (lambda m: m.pop("manifestGeneration"), "manifestGeneration"),
    (lambda m: m.__setitem__("manifestGeneration", "3"), "manifestGeneration"),
    (lambda m: m["packages"][0].__setitem__("sha256", "xyz"), "sha256"),
    (lambda m: m["packages"][0].__setitem__("sizeBytes", 0), "sizeBytes"),
    (lambda m: m["packages"][0].__setitem__("shardId", "tiles_z10_1_1"), "shardId"),
    (lambda m: m["packages"].reverse(), "sorted"),
    (lambda m: m["packages"].append(dict(m["packages"][0])), "duplicate"),
    (lambda m: m["packages"][0].__setitem__("x", 1024), "range"),
    (lambda m: m["packages"][0].__setitem__("x", True), "range"),
    (lambda m: m["packages"][0].__setitem__("shardGeneration", True), "int"),
    (lambda m: m["packages"][0].__setitem__("sizeBytes", True), "sizeBytes"),
    (lambda m: m.__setitem__("manifestGeneration", True), "manifestGeneration"),
])
def test_validate_rejects_bad_manifests(mutate, match):
    m = build_manifest(PKGS, **KW)
    mutate(m)
    with pytest.raises(ManifestValidationError, match=match):
        validate_manifest(m)


@pytest.mark.parametrize("mutate, match", [
    (lambda m: m.__setitem__("schemaVersion", 2), "schemaVersion"),
    (lambda m: m.__setitem__("generatedAt", 123), "generatedAt"),
    (lambda m: m.__setitem__("attribution", 123), "attribution"),
    (lambda m: m.__setitem__("provenance", "not a dict"), "provenance"),
    (lambda m: m["provenance"].pop("source"), "provenance"),
    (lambda m: m["provenance"].__setitem__("source", 123), "provenance"),
    (lambda m: m["provenance"].__setitem__("pipeline", 123), "provenance"),
    (lambda m: m["provenance"].__setitem__("sourceSha256", "xyz"), "sourceSha256"),
    (lambda m: m["packages"].__setitem__(0, None), "packages\\[0\\] must be an object"),
])
def test_validate_rejects_bad_manifests_item4(mutate, match):
    """item4: schemaVersion一致・str型フィールド・provenance形状・sourceSha256形式・packages[i]の型。"""
    m = build_manifest(PKGS, **KW, source_sha256="b" * 64)
    mutate(m)
    with pytest.raises(ManifestValidationError, match=match):
        validate_manifest(m)


def test_build_manifest_includes_content_sha256():
    m = build_manifest(PKGS, **KW)
    by_id = {p["shardId"]: p for p in m["packages"]}
    for info in PKGS:
        assert by_id[f"tiles_z10_{info.shard[0]}_{info.shard[1]}"]["contentSha256"] == info.content_sha256


@pytest.mark.parametrize("key,value", [
    ("contentSha256", "xyz"), ("contentSha256", 1), ("contentSha256", "A" * 64),
    ("contentSha256", "c" * 64 + "\n"),
    ("label", ""), ("label", "  "), ("label", 3),
])
def test_validate_manifest_rejects_bad_optional_fields(key, value):
    m = build_manifest(PKGS, **KW)
    m["packages"][0][key] = value
    with pytest.raises(ManifestValidationError, match=key):
        validate_manifest(m)


@pytest.mark.parametrize("label", ["東京都・神奈川県", " 東京 "])
def test_validate_manifest_accepts_valid_optional_fields(label):
    m = build_manifest(PKGS, **KW)
    m["packages"][0]["label"] = label
    validate_manifest(m)


def test_validate_rejects_sha256_with_trailing_newline():
    for mutate in (
        lambda m: m["packages"][0].__setitem__("sha256", "a" * 64 + "\n"),
        lambda m: m["provenance"].__setitem__("sourceSha256", "a" * 64 + "\n"),
    ):
        m = build_manifest(PKGS, **KW, source_sha256="b" * 64)
        mutate(m)
        with pytest.raises(ManifestValidationError):
            validate_manifest(m)


def test_validate_manifest_accepts_repo_fixture():
    manifest = json.loads(FIXTURE_MANIFEST.read_text(encoding="utf-8"))
    validate_manifest(manifest)


def test_validate_manifest_accepts_manifest_without_optional_fields():
    m = build_manifest(PKGS, **KW)
    for p in m["packages"]:
        del p["contentSha256"]
    validate_manifest(m)
