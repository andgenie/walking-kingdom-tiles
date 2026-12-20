"""osmium の偽物(テスト用)。実データを使わず、コマンドの形だけを検査する。

- ``tags-filter``: 出力先に空でないダミーを作る
- ``renumber``: 出力先に空でないダミーを作る
- ``export``: 入力のパスからブロック名(または prefectures)を見分け、用意した GeoJSON を書く
- ``extract --config``: 設定ファイルを読んで各 ``output`` にダミーを作る。出力先のディレクトリが
  無ければ実物と同じく失敗する(osmium はディレクトリを作らない)
"""

from __future__ import annotations

import json
import os
import sys
from pathlib import Path

EMPTY = {"type": "FeatureCollection", "features": []}


def _out_of(argv: list[str]) -> Path:
    return Path(argv[argv.index("-o") + 1])


class FakeOsmium:
    def __init__(self, features_by_block=None, prefectures=None, fail_export=(), fail_extract=False):
        self.features_by_block = dict(features_by_block or {})
        self.prefectures = prefectures if prefectures is not None else EMPTY
        self.fail_export = set(fail_export)
        self.fail_extract = fail_extract
        self.calls: list[list[str]] = []

    def commands(self, name: str) -> list[list[str]]:
        return [c for c in self.calls if c[1] == name]

    def __call__(self, argv: list[str]) -> None:
        self.calls.append(list(argv))
        assert argv[0] == "osmium"
        command = argv[1]
        if command == "tags-filter":
            _out_of(argv).write_bytes(b"filtered")
        elif command == "renumber":
            _out_of(argv).write_bytes(b"renumbered")
        elif command == "export":
            self._export(argv)
        elif command == "extract":
            self._extract(argv)
        else:
            raise AssertionError(f"unexpected osmium command: {argv}")

    def _export(self, argv: list[str]) -> None:
        source = Path(argv[2])
        out = _out_of(argv)
        if source.name.startswith("prefectures"):
            data = self.prefectures
        else:
            block = source.parent.name
            if block in self.fail_export:
                raise RuntimeError(f"export failed for {block}")
            data = {"type": "FeatureCollection", "features": self.features_by_block.get(block, [])}
        out.write_text(json.dumps(data), encoding="utf-8")

    def _extract(self, argv: list[str]) -> None:
        if self.fail_extract:
            raise RuntimeError("extract failed")
        assert argv[argv.index("--strategy") + 1] == "smart"
        config = json.loads(Path(argv[argv.index("--config") + 1]).read_text(encoding="utf-8"))
        base = Path(config["directory"])
        for extract in config["extracts"]:
            target = base / extract["output"]
            if not target.parent.is_dir():
                raise FileNotFoundError(f"osmium does not create directories: {target.parent}")
            target.write_bytes(b"extract")


def main() -> int:
    """PATH 上の ``osmium`` として呼ばれたとき(別プロセスのテスト用)。"""
    spec = json.loads(Path(os.environ["FAKE_OSMIUM_SPEC"]).read_text(encoding="utf-8"))
    FakeOsmium(**spec)(["osmium", *sys.argv[1:]])
    return 0
