"""``wk-build-japan`` の引数と終了コード。"""

from __future__ import annotations

import hashlib

import pytest

from test_japan_batch_run import BASE_URL, BBOX, BLOCK_A, BLOCK_B, GENERATED_AT, _fake
from wk_category_tiles import japan_cli


def _argv(tmp_path, *extra):
    pbf = tmp_path / "japan.osm.pbf"
    pbf.write_bytes(b"fake pbf bytes")
    return [
        "--pbf", str(pbf), "--work-dir", str(tmp_path / "work"), "--generation", "1",
        "--base-url", BASE_URL, "--generated-at", GENERATED_AT, "--source", "fixture",
        "--pbf-sha256", hashlib.sha256(pbf.read_bytes()).hexdigest(),
        "--block-size", "2", "--bbox", ",".join(str(v) for v in BBOX), *extra,
    ]


def test_main_prints_summary_and_returns_zero(tmp_path, capsys):
    rc = japan_cli.main(_argv(tmp_path, "--tool-commit", "abc1234", "--version", "7"), runner=_fake())
    out = capsys.readouterr().out
    assert rc == 0
    assert "shards: 2" in out and "new files: 2" in out and "kept shards: 0" in out
    assert "empty blocks: 0" in out and "largest file: tiles_z10_" in out


def test_main_lists_failed_blocks_and_returns_one(tmp_path, capsys):
    rc = japan_cli.main(_argv(tmp_path), runner=_fake(fail_export={BLOCK_B}))
    captured = capsys.readouterr()
    assert rc == 1
    assert BLOCK_B in captured.err and BLOCK_A not in captured.err.split("failed blocks")[-1]
    assert not (tmp_path / "work" / "release").exists()


def test_main_reports_config_errors_as_exit_one(tmp_path, capsys):
    argv = _argv(tmp_path)
    argv[argv.index("--pbf-sha256") + 1] = "0" * 64
    assert japan_cli.main(argv, runner=_fake()) == 1
    assert "sha256" in capsys.readouterr().err


@pytest.mark.parametrize("bbox", ["1,2,3", "a,b,c,d"])
def test_main_rejects_malformed_bbox(tmp_path, bbox):
    argv = _argv(tmp_path)
    argv[argv.index("--bbox") + 1] = bbox
    with pytest.raises(SystemExit) as exc:
        japan_cli.main(argv, runner=_fake())
    assert exc.value.code == 2


def test_main_defaults(tmp_path):
    args = japan_cli.build_arg_parser().parse_args(
        ["--pbf", "a", "--work-dir", "b", "--generation", "1", "--base-url", "https://x/",
         "--generated-at", "t", "--source", "s", "--pbf-sha256", "0" * 64])
    assert (args.block_size, args.jobs, args.version) == (4, 1, "1")
    assert args.extract_batch_size == 100
    assert args.bbox == (122.0, 20.0, 154.0, 46.0)
    assert args.previous_manifest is None and args.tool_commit is None


def test_main_passes_extract_batch_size(tmp_path):
    fake = _fake()
    assert japan_cli.main(_argv(tmp_path, "--extract-batch-size", "1"), runner=fake) == 0
    assert len(fake.commands("extract")) == 2


@pytest.mark.parametrize("value", ["0", "501"])
def test_main_rejects_extract_batch_size_out_of_range(tmp_path, capsys, value):
    assert japan_cli.main(_argv(tmp_path, "--extract-batch-size", value), runner=_fake()) == 1
    assert "extract_batch_size" in capsys.readouterr().err
